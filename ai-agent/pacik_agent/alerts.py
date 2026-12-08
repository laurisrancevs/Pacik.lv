"""Instant Telegram alerts (owner's requests of 2026-12-08: 15-minute import, then 24/7 ss.com).

After every import / page read the agent looks for:
- **new** (stage 1): a new ss.com advert in one of the owner's priority segments
  (segments.py, tiers 1–4). Sent at once with the main photo, before any AI analysis.
  An agency advert is labelled as such and sent without sound.
- **enriched** (stage 2): the same advert after its page, photos and text were analysed;
  sent as a reply to the stage-1 message, with problems, why call and the opening line.
- **pacik**: a PACIK.LV owner who answered "wants to sell soon" and has not been called yet.
- **hot**: a high-priority lead (score >= 65) outside the two-stage flow.
- **drop**: a price cut of at least 5 % on a WARM/HOT listing.

Each event is sent once (table `alerts_sent`). At night (22:00–08:00 Riga) messages
are delivered silently instead of being held back. "/pause" in Telegram stops
sending (events are only marked) until "/resume". The very first run only marks what
already exists, so linking does not flood the chat.

Privacy: property facts only, never names or phones. Telegram stores the messages.
"""
import html
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .daily_plan import _line, _pack
from .service import AgentService

logger = logging.getLogger("pacik_agent.alerts")
RIGA = ZoneInfo("Europe/Riga")
QUIET_FROM, QUIET_TO = 22, 8
DROP_MIN = 0.05
MAX_LINES = 15
NEW_WINDOW_H = 6          # only adverts first seen in the last 6 hours count as "new"
MAX_NEW_PER_RUN = 15      # stage-1 messages per run; more are summarised in one message
STAGE2_WAIT_MIN = 45      # send stage 2 without AI after this long (budget out, PC slow …)
MAX_CARDS = 8

HEADINGS = {
    "pacik": "📝 <b>PACIK.LV: īpašnieks grib pārdot drīz</b> — zvani šodien (kontakts panelī)",
    "hot": "🔥 <b>Jauns HOT klients</b>",
    "drop": "📉 <b>Cena samazināta (≥5 %)</b>",
    "new": "🆕 <b>Vēl jauni sludinājumi prioritārajos segmentos</b>",
}
TYPE_LV = {"apartment": "Dzīvoklis", "house": "Māja", "land": "Zeme"}


def _utc(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(str(text).replace(" ", "T"))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def stage2_ready(c: dict, now: datetime) -> bool:
    """Enough is known for the follow-up: AI analysis, or it will not come (agent, do-not-contact, waited long)."""
    if c.get("status") != "active":
        return False
    if c.get("analysis"):
        return True
    page = c.get("page")
    if not page:
        detected = _utc(c.get("detected_at"))
        return bool(detected and now - detected > timedelta(hours=3))  # page never read: give what we have
    if c.get("do_not_contact") or c.get("seller_type") == "agent":
        return True
    fetched = _utc(page.get("fetched_at"))
    return bool(fetched and now - fetched > timedelta(minutes=STAGE2_WAIT_MIN))


def events(svc: AgentService, now: datetime | None = None) -> list[tuple[str, str, dict]]:
    """(key, kind, card); the key changes only when the event is new (e.g. a new lower price)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    store, tenant = svc.store, svc.tenant
    found: dict[str, tuple[str, str, dict]] = {}
    since = (now - timedelta(hours=NEW_WINDOW_H)).isoformat(timespec="seconds")
    for row in store.query(
            "SELECT id FROM listings WHERE tenant_id=? AND source='ss_com' AND status='active' "
            "AND COALESCE(segment,5)<=4 AND detected_at>=? AND COALESCE(published_ts, detected_at)>=? "
            "AND COALESCE(contact_outcome,'')!='ignored' "  # a newly added feed's older adverts are not news
            "ORDER BY segment, detected_at DESC", (tenant, since, since)):
        found[f"new:{row['id']}"] = (f"new:{row['id']}", "new", svc.card(row["id"]))
    for row in store.query(
            "SELECT listing_id FROM alerts_sent WHERE tenant_id=? AND kind='new' AND delivered=1 "
            "AND listing_id NOT IN (SELECT listing_id FROM alerts_sent WHERE tenant_id=? AND kind='enriched' "
            "AND listing_id IS NOT NULL) AND at >= datetime('now', '-3 days')", (tenant, tenant)):
        card = svc.card(row["listing_id"])
        if card and card.get("seller_type") == "agent" and not card.get("page"):
            continue  # stage 1 already said "agency"; its page is not read, so there is nothing to add
        if card and stage2_ready(card, now):
            found[f"enr:{card['id']}"] = (f"enr:{card['id']}", "enriched", card)
    two_stage = {e[2]["id"] for e in found.values()} | {
        r["listing_id"] for r in store.query(
            "SELECT listing_id FROM alerts_sent WHERE tenant_id=? AND kind IN ('new','enriched')", (tenant,))}
    for c in svc.leads(source="pacik_submissions", limit=500):
        if c["declared_intent"] == "sell_soon" and not c["contact_outcome"]:
            found[f"pacik:{c['id']}"] = (f"pacik:{c['id']}", "pacik", c)
    for c in svc.leads(min_score=65, limit=200, callable_only=True):
        guess = c["source"] == "ss_com" and (not c.get("page") or c.get("score_confidence") == "zema")
        if c["priority"] == "HOT" and c["id"] not in two_stage and not guess \
                and f"pacik:{c['id']}" not in found:
            found[f"hot:{c['id']}"] = (f"hot:{c['id']}", "hot", c)
    taken = {e[2]["id"] for e in found.values() if e[1] in ("pacik", "hot")}
    for c in svc.leads(min_score=50, only_price_drops=True, limit=200, callable_only=True):
        prices = [p["price"] for p in c.get("price_history") or [] if p["price"]]
        if c["id"] in taken or len(prices) < 2 or not c["price"]:
            continue
        previous = prices[-2]
        if previous > c["price"] and (previous - c["price"]) / previous >= DROP_MIN:
            found[f"drop:{c['id']}"] = (f"drop:{c['id']}:{round(c['price'])}", "drop", c)
    return list(found.values())


def quiet(now: datetime) -> bool:
    hour = now.astimezone(RIGA).hour
    return hour >= QUIET_FROM or hour < QUIET_TO


def _eur(value) -> str:
    return "—" if value is None else f"{value:,.0f} €".replace(",", " ")


def _esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def riga_time(text: str | None) -> str:
    value = _utc(text)
    return value.astimezone(RIGA).strftime("%d.%m. %H:%M") if value else ""


def seller_line(c: dict) -> str:
    confidence = c.get("seller_confidence")
    pct = f" (ticamība {confidence:.0%})" if confidence else ""
    if c.get("seller_type") == "agent":
        return f"🏢 <b>Mākleris / aģentūra</b>{pct} — nav aukstā zvana prioritāte"
    if c.get("seller_type") == "owner":
        return f"👤 <b>Iespējams īpašnieks</b>{pct}"
    return "❔ Pārdevējs vēl nav noteikts"


def _title(c: dict) -> str:
    title = _esc(c["address"] or c["city"])
    if (c.get("url") or "").startswith("https://www.ss.com/"):
        title = f'<a href="{html.escape(c["url"])}">{title}</a>'
    return title


def _facts(c: dict) -> list[str]:
    size = " · ".join(x for x in [
        TYPE_LV.get(c["property_type"], ""), f"{c['area']:g} m²" if c.get("area") else "",
        f"zeme {c['land_area']:g} m²" if c.get("land_area") else "",
        f"{c['rooms']} ist." if c.get("rooms") else "", f"{c['floor']}. stāvs" if c.get("floor") else ""] if x)
    money = f"Cena: {_eur(c['price'])}" + (f" ({_eur(c['price_per_m2'])}/m²)" if c.get("price_per_m2") else "")
    valuation = c.get("valuation") or {}
    if valuation.get("status") == "ok":
        money += f" · PACIK: ~{_eur(valuation['estimated_value'])}"
        if c.get("price_vs_value") is not None:
            money += f" ({c['price_vs_value']:+.0%})"
    return [size, money]


def new_text(c: dict) -> str:
    """Stage 1: what the RSS feed told us, at once. Short: Telegram photo captions stop at 1024."""
    lines = [f"🆕 <b>Jauns · {_esc(c.get('segment_label') or 'sludinājums')}</b>", _title(c), *_facts(c)]
    when = []
    if c.get("published_ts"):
        when.append(f"Publicēts {riga_time(c['published_ts'])}")
    if c.get("detected_at"):
        when.append(f"konstatēts {riga_time(c['detected_at'])}")
    if c.get("relisted_from"):
        when.append("♻️ atkārtoti publicēts")
    lines.append(" · ".join(when))
    lines.append(seller_line(c))
    if c.get("score") is not None and c.get("seller_type") != "agent":
        lines.append(f"Lead Score: {c['score']}/100 (provizorisks — gaidu foto un teksta analīzi)")
    return "\n".join(line for line in lines if line)[:1020]


def card_text(c: dict) -> str:
    """One lead as a Telegram card: facts, problems, why call, opening line. No contact data."""
    if c.get("seller_type") == "agent" and c["source"] == "ss_com":
        head = "🏢 <b>Mākleris / aģentūra — nav aukstā zvana prioritāte</b>"
    else:
        head = (f"🔥 <b>{_esc((c.get('score_band') or c['priority'] or '').capitalize())} prioritāte · "
                f"Lead Score {c['score']}/100</b>")
        if c.get("score_confidence"):
            head += f" (ticamība: {_esc(c['score_confidence'])})"
    if c["source"] == "pacik_submissions":
        intent = {"sell_soon": "grib pārdot drīz", "sell_3_6m": "apsver pārdošanu 3–6 mēn.",
                  "just_curious": "tikai interesējas"}.get(c.get("declared_intent"), "")
        head = f"📝 <b>PACIK.LV: īpašnieks {intent} · {c['score']}/100</b> — kontakts panelī"
    lines = [head]
    if c.get("segment_label") and c["source"] == "ss_com":
        lines.append(f"📍 {_esc(c['segment_label'])}")
    lines += [_title(c), *_facts(c)]
    analysis = c.get("analysis") or {}
    photo = analysis.get("photo_quality") or {}
    published = (c.get("page") or {}).get("date") or c.get("first_seen")
    meta = [f"Publicēts: {_esc(published)}"] if published else []
    if photo:
        meta.append(f"Foto: {photo.get('score')}/100")
    meta.append(f"Tirgū {c['days_on_market']} d.")
    lines.append(" · ".join(meta))
    if c["source"] == "ss_com":
        lines.append(seller_line(c))
    if c.get("do_not_contact"):
        lines.append("🚫 <b>Pārdevējs lūdz mākleriem nezvanīt</b> — piedāvājumus nesūtām.")
    problems = (photo.get("issues") or [])[:2] + ((analysis.get("text_quality") or {}).get("issues") or [])[:1]
    if not problems and (c.get("page") or {}).get("text_rules"):
        problems = c["page"]["text_rules"].get("issues", [])[:2]
    if problems:
        lines.append("<b>Problēmas:</b>\n" + "\n".join(f"• {_esc(p)}" for p in problems))
    if callable_card(c):
        strategy = c.get("strategy") or {}
        why = strategy.get("why_call") or "; ".join(r["reason"] for r in (c.get("score_reasons") or [])[:3])
        if why:
            lines.append(f"<b>Kāpēc zvanīt:</b> {_esc(why)}")
        if strategy.get("opening"):
            lines.append(f"<b>Sarunas ievads:</b> <i>{_esc(strategy['opening'])}</i>")
    lines.append("<i>Automātisks aprēķins, nav sertificēts vērtējums. Pilns zvana plāns — panelī.</i>")
    return "\n".join(line for line in lines if line)[:4000]


def callable_card(c: dict) -> bool:
    agent = c.get("seller_type") == "agent" and c.get("source") == "ss_com"
    return not c.get("do_not_contact") and not agent and \
        (c.get("contact_outcome") or "") not in ("ignored", "signed", "has_agent", "not_interested")


def render(items: list[tuple[str, str, dict]]) -> list[str]:
    blocks = []
    for kind in ("pacik", "hot", "drop", "new"):
        cards = [c for _, k, c in items if k == kind]
        if not cards:
            continue
        lines = [_line(c) for c in cards[:MAX_LINES]]
        if len(cards) > MAX_LINES:
            lines.append(f"… un vēl {len(cards) - MAX_LINES} — panelī vai /new.")
        blocks.append(HEADINGS[kind] + "\n" + "\n".join(lines))
    return _pack(blocks) if blocks else []


def paused(svc: AgentService) -> bool:
    from .telegram import get_setting
    return bool(get_setting(svc.store, svc.tenant, "alerts_paused"))


def _message_id(result) -> int | None:
    return result.get("message_id") if isinstance(result, dict) else None


def notify(svc: AgentService, bot=None, chat_id=None, now: datetime | None = None) -> dict:
    """Send new events. `bot` is None when Telegram is not set up: events are still marked."""
    now = now or datetime.now(RIGA)
    store, tenant = svc.store, svc.tenant
    first_run = store.one("SELECT COUNT(*) n FROM alerts_sent WHERE tenant_id=?", (tenant,))["n"] == 0
    sent_keys = {r["key"] for r in store.query("SELECT key FROM alerts_sent WHERE tenant_id=?", (tenant,))}
    new = [e for e in events(svc, now) if e[0] not in sent_keys]
    report = {"new": len(new), "sent": 0, "reason": None}
    if not new:
        return report
    delivered: dict[str, int | None] = {}  # key -> Telegram message id
    if first_run:
        report["reason"] = "first_run"
    elif paused(svc):
        report["reason"] = "paused"
    elif bot is None or chat_id is None:
        report["reason"] = "telegram_not_linked"
    else:
        from .telegram import lead_buttons
        silent = quiet(now)
        if silent:
            report["reason"] = "silent_night"
        replies = {r["listing_id"]: r["message_id"] for r in store.query(
            "SELECT listing_id, message_id FROM alerts_sent WHERE tenant_id=? AND kind='new'", (tenant,))}
        stage1 = [e for e in new if e[1] == "new"]
        for key, _, card in stage1[:MAX_NEW_PER_RUN]:
            agent = card.get("seller_type") == "agent"
            delivered[key] = _message_id(_send_photo_or_text(bot, chat_id, card, silent or agent))
            report["sent"] += 1
        for key, _, card in [e for e in new if e[1] == "enriched"]:
            ok = callable_card(card)
            result = bot.send(chat_id, card_text(card), buttons=lead_buttons(card["id"]) if ok else None,
                              silent=silent or not ok, reply_to=replies.get(card["id"]))
            delivered[key] = _message_id(result)
            report["sent"] += 1
        priority = [e for e in new if e[1] in ("pacik", "hot")]
        for key, _, card in priority[:MAX_CARDS]:
            delivered[key] = _message_id(bot.send(chat_id, card_text(card), buttons=lead_buttons(card["id"]),
                                                  silent=silent))
            report["sent"] += 1
        rest = [e for e in new if e[1] == "drop" or e in priority[MAX_CARDS:] or e in stage1[MAX_NEW_PER_RUN:]]
        for text in render(rest):
            bot.send(chat_id, text, silent=silent)
            report["sent"] += 1
        for key, _, _ in rest:
            delivered.setdefault(key, None)
    with store.tx() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO alerts_sent (tenant_id, key, kind, listing_id, at, delivered, message_id) "
            "VALUES (?,?,?,?, datetime('now'), ?, ?)",
            [(tenant, key, kind, card["id"], int(key in delivered), delivered.get(key))
             for key, kind, card in new])
        conn.execute("DELETE FROM alerts_sent WHERE tenant_id=? AND at < datetime('now', '-180 days')", (tenant,))
    logger.info("alerts: %s", report)
    return report


def _send_photo_or_text(bot, chat_id, card: dict, silent: bool):
    text = new_text(card)
    photo = card.get("photo_url") or ""
    if photo.startswith("https://i.ss.com/") and hasattr(bot, "send_photo"):
        try:
            return bot.send_photo(chat_id, photo, text, silent=silent)
        except Exception as err:  # Telegram could not fetch the picture: the facts still go out
            logger.info("photo not sent (%s), text only", type(err).__name__)
    return bot.send(chat_id, text, silent=silent)
