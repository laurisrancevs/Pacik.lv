"""Instant Telegram alerts (owner's requests of 2026-12-08: 15-minute import, then 24/7 ss.com).

After every import / page read the agent looks for:
- **new** (stage 1): a new ss.com advert in one of the owner's priority segments
  (segments.py, tiers 1–5; tier 5 = rest of Riga, without AI), as soon as its page was read and the seller checked
  (sellers.py; at the latest 10 minutes after detection). Sent with the main photo,
  before the AI analysis. Agency adverts (AGENT_*) and "brokers don't call" adverts are
  not sent at all; UNKNOWN sellers only after the company check, with a warning.
  Owner's bar (2026-12-09): price >= 100 000 EUR and Lead Score >= 35 for every property type.
  Owner (2026-12-11): asking price at most 10 % above the agent's valuation (any amount below is fine);
  adverts without a valuation are sent with a "nav PACIK vērtējuma" mark (owner, same day).
  Agent's exception (owner allowed it, 2026-12-11): an owner's advert that is overpriced but whose seller is
  struggling (price cut, long on market, "cena runājama / steidzami") still goes, up to +35 % with one such
  sign and up to +60 % with two — exactly the seller who may need an agent. Such adverts already on the
  market are announced once as **motivated**.
- **fix**: an advert announced as owner/unknown that later turned out to be an agency's
  gets a short silent correction under the first message.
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

from . import segments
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
SELLER_WAIT_MIN = 10      # a likely owner waits this long for the page; everyone else waits for the company check
MAX_CARDS = 8

HEADINGS = {
    "pacik": "📝 <b>PACIK.LV: īpašnieks grib pārdot drīz</b> — zvani šodien (kontakts panelī)",
    "hot": "🔥 <b>Jauns HOT klients</b>",
    "drop": "📉 <b>Cena samazināta (≥5 %)</b>",
    "new": "🆕 <b>Vēl jauni sludinājumi</b>",
    "motivated": "⭐ <b>Pārdevējam var vajadzēt palīdzību</b>",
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


def _ai_max_segment() -> int:
    from .enrich import AI_MAX_SEGMENT
    return AI_MAX_SEGMENT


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


MIN_PRICE = 100_000  # owner, 2026-12-09: nothing cheaper than 100 000 EUR goes to Telegram (all property types)
MIN_SCORE = 35       # owner, 2026-12-09: Lead Score from 35/100 (was > 30, flats only)
MAX_OVER_VALUE = 0.10  # owner, 2026-12-11: price at most 10 % above our valuation, everything below passes
OWNER_CLASSES = ("OWNER_CONFIRMED", "OWNER_LIKELY")
# Agent's exception (2026-12-11): signs that the seller is struggling, from the Lead Score criteria
STRUGGLE = (("price_drops", 0.4, "cena samazināta"), ("long_on_market", 0.7, "ilgi tirgū"),
            ("motivation", 0.6, "pārdevējs raksta, ka cena runājama / steidzami"))
STRETCH_ONE, STRETCH_TWO = 0.35, 0.60
SUSPICIOUS_LOW = -0.40   # this far below the valuation: check the advert (share, ruin, wrong data)


def struggle_signs(c: dict) -> list[str]:
    criteria = c.get("score_criteria") or {}
    return [label for name, bar, label in STRUGGLE if ((criteria.get(name) or {}).get("fraction") or 0) >= bar]


def stretch(c: dict) -> list[str] | None:
    """Signs that let an overpriced owner's advert through, or None."""
    gap = c.get("price_vs_value")
    if gap is None or gap <= MAX_OVER_VALUE or c.get("seller_class") not in OWNER_CLASSES:
        return None
    signs = struggle_signs(c)
    if (signs and gap <= STRETCH_ONE) or (len(signs) >= 2 and gap <= STRETCH_TWO):
        return signs
    return None


def agency_suspect(c: dict) -> bool:
    """Any sign of a brokerage (owner, 2026-12-09: watch for broker companies): ss.com company block,
    agency wording, the AI reading of the text, or an agency watermark on the photos."""
    if c.get("seller_type") == "agent" or str(c.get("seller_class") or "").startswith("AGENT"):
        return True
    if c.get("seller_class") in OWNER_CLASSES or c.get("seller_class_manual"):
        return False
    analysis = c.get("analysis") or {}
    looks = ((analysis.get("seller") or {}).get("looks_like") or "").lower()
    return looks in ("agent", "developer") or bool(str(analysis.get("agency_watermark") or "").strip())


def wanted(c: dict | None) -> bool:
    """Owner's Telegram filter: no brokerages, price >= 100 000 EUR, Lead Score >= 35 (2026-12-09),
    price at most 10 % above the valuation (2026-12-11).
    PACIK.LV's own submissions are the owner's leads and always pass."""
    if not c:
        return False
    if c.get("source") == "pacik_submissions":
        return True
    if agency_suspect(c):
        return False
    gap = c.get("price_vs_value")  # price / valuation - 1; None when there is no valuation
    if gap is not None and gap > MAX_OVER_VALUE and not stretch(c):
        return False  # no valuation: sent, marked "nav PACIK vērtējuma" (owner, 2026-12-11)
    return (c.get("price") or 0) >= MIN_PRICE and (c.get("score") or 0) >= MIN_SCORE


def events(svc: AgentService, now: datetime | None = None) -> list[tuple[str, str, dict]]:
    """(key, kind, card); the key changes only when the event is new (e.g. a new lower price)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    store, tenant = svc.store, svc.tenant
    found: dict[str, tuple[str, str, dict]] = {}
    since = (now - timedelta(hours=NEW_WINDOW_H)).isoformat(timespec="seconds")
    waited = (now - timedelta(minutes=SELLER_WAIT_MIN)).isoformat(timespec="seconds")
    for row in store.query(
            "SELECT l.id FROM listings l LEFT JOIN listing_pages p ON p.listing_id=l.id "
            "WHERE l.tenant_id=? AND l.source='ss_com' AND l.status='active' "
            f"AND COALESCE(l.segment,6)<={segments.ALERT_MAX_SEGMENT} AND l.detected_at>=? AND COALESCE(l.published_ts, l.detected_at)>=? "
            "AND COALESCE(l.contact_outcome,'')!='ignored' "  # a newly added feed's older adverts are not news
            "AND COALESCE(l.seller_type,'unknown')!='agent' AND COALESCE(p.do_not_contact,0)=0 "
            # company check first: only a confirmed owner may go out before the page (ss.com company block) is read
            "AND (p.seller_signals_json IS NOT NULL OR p.page_status IS NOT NULL "
            "OR (l.seller_class IN ('OWNER_CONFIRMED','OWNER_LIKELY') AND l.detected_at<=?)) "
            "ORDER BY CASE l.seller_class WHEN 'OWNER_CONFIRMED' THEN 0 WHEN 'OWNER_LIKELY' THEN 1 ELSE 2 END, "
            "l.segment, l.detected_at DESC", (tenant, since, since, waited)):
        card = svc.card(row["id"])
        if wanted(card):  # below the flat price/score bar: re-checked while new, as the score grows
            found[f"new:{row['id']}"] = (f"new:{row['id']}", "new", card)
    for row in store.query(  # announced, then found to be an agency's: correct it once
            "SELECT a.listing_id FROM alerts_sent a JOIN listings l ON l.id=a.listing_id WHERE a.tenant_id=? "
            "AND a.kind='new' AND a.delivered=1 AND l.seller_type='agent' "
            "AND a.at >= datetime('now', '-3 days')", (tenant,)):
        card = svc.card(row["listing_id"])
        found[f"fix:{card['id']}"] = (f"fix:{card['id']}", "fix", card)
    for row in store.query(
            "SELECT listing_id FROM alerts_sent WHERE tenant_id=? AND kind='new' AND delivered=1 "
            "AND listing_id NOT IN (SELECT listing_id FROM alerts_sent WHERE tenant_id=? AND kind='enriched' "
            "AND listing_id IS NOT NULL) AND at >= datetime('now', '-3 days')", (tenant, tenant)):
        card = svc.card(row["listing_id"])
        if card and (card.get("seller_type") == "agent" or card.get("do_not_contact")):
            continue  # agency (gets a "fix") or asks brokers not to call: no call card
        if card and not card.get("analysis") and (card.get("segment") or 6) > _ai_max_segment() \
                and card.get("seller_type") != "owner":
            continue  # rest of Riga: no AI analysis, so no second message
        if card and not wanted(card):
            continue  # score fell below the bar or the AI found an agency: no second message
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
        if c["priority"] == "HOT" and c["id"] not in two_stage and not guess and wanted(c) \
                and f"pacik:{c['id']}" not in found:
            found[f"hot:{c['id']}"] = (f"hot:{c['id']}", "hot", c)
    announced = two_stage | {r["listing_id"] for r in store.query(
        "SELECT DISTINCT listing_id FROM alerts_sent WHERE tenant_id=? AND listing_id IS NOT NULL", (tenant,))}
    for row in store.query(  # overpriced owner adverts whose seller is struggling: announce once
            "SELECT l.id FROM listings l LEFT JOIN listing_pages p ON p.listing_id=l.id "
            "WHERE l.tenant_id=? AND l.source='ss_com' AND l.status='active' "
            f"AND COALESCE(l.segment,6)<={segments.ALERT_MAX_SEGMENT} AND l.price>=? AND COALESCE(l.score,0)>=? "
            "AND l.seller_class IN ('OWNER_CONFIRMED','OWNER_LIKELY') AND COALESCE(l.contact_outcome,'')='' "
            "AND COALESCE(p.do_not_contact,0)=0", (tenant, MIN_PRICE, MIN_SCORE)):
        if row["id"] in announced or any(e[2]["id"] == row["id"] for e in found.values()):
            continue
        card = svc.card(row["id"])
        if card and stretch(card) and wanted(card):
            found[f"mot:{row['id']}"] = (f"mot:{row['id']}", "motivated", card)
    taken = {e[2]["id"] for e in found.values() if e[1] in ("pacik", "hot", "motivated")}
    for c in svc.leads(min_score=50, only_price_drops=True, limit=200, callable_only=True):
        prices = [p["price"] for p in c.get("price_history") or [] if p["price"]]
        if c["id"] in taken or len(prices) < 2 or not c["price"] or not wanted(c):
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
    from .sellers import LABEL_LV
    reasons = c.get("seller_reasons") or []
    why = f" — {_esc(reasons[0])}" if reasons else ""
    klass = c.get("seller_class")
    if klass in ("OWNER_CONFIRMED", "OWNER_LIKELY"):
        return f"👤 <b>{LABEL_LV[klass]}</b>{why}"
    if klass in ("AGENT_CONFIRMED", "AGENT_LIKELY"):
        return f"🏢 <b>{LABEL_LV[klass]}</b>{why} — nav aukstā zvana prioritāte"
    if klass == "UNKNOWN":
        return "⚠️ <b>Pārdevējs nav noteikts</b> — pārbaudi sludinājumā, vai tas nav mākleris"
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
    elif c.get("source") != "pacik_submissions":
        money += " · ⚠️ nav PACIK vērtējuma"
    out = [size, money]
    signs = stretch(c)
    if signs:
        out.append(f"⭐ Cena virs vērtējuma, bet {', '.join(signs)} — pārdevējam var vajadzēt aģentu")
    elif c.get("price_vs_value") is not None and c["price_vs_value"] <= SUSPICIOUS_LOW:
        out.append("🔎 Cena daudz zem vērtējuma — pārbaudi (domājamā daļa, stāvoklis vai kļūda sludinājumā)")
    return out


def _era_mark(c: dict) -> str:
    """Owner's priority (2026-12-09): pre-war and Stalin-era flats stand out."""
    label = c.get("segment_label") or ""
    return "🏛 " if ("pirmskara" in label or "Staļina" in label) else ""


def new_text(c: dict) -> str:
    """Stage 1: what the RSS feed told us, at once. Short: Telegram photo captions stop at 1024."""
    lines = [f"{_era_mark(c)}🆕 <b>Jauns · {_esc(c.get('segment_label') or 'sludinājums')}</b>", _title(c), *_facts(c)]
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


def fix_text(c: dict) -> str:
    reasons = c.get("seller_reasons") or []
    return ("🏢 <b>Labojums: šo sludinājumu ievietojis mākleris / aģentūra</b>"
            + (f"\n{_esc(reasons[0])}" if reasons else "") + "\nIzslēgts no zvanu saraksta.")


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
        lines.append(f"{_era_mark(c) or '📍 '}{_esc(c['segment_label'])}")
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
    if c["source"] == "ss_com" and not c.get("do_not_contact"):
        lines += report_lines(c)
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
        if strategy.get("arguments"):
            lines.append("<b>3 argumenti sarunai:</b>\n" + "\n".join(
                f"{i}. {_esc(a)}" for i, a in enumerate(strategy["arguments"][:3], 1)))
        if strategy.get("opening"):
            lines.append(f"<b>Sarunas ievads:</b> <i>{_esc(strategy['opening'])}</i>")
    links = c.get("links") or {}
    sources = [f'<a href="{_esc(c["url"])}">ss.com</a>'] if c.get("url") else []
    if links.get("tirgusdati"):
        sources.append(f'<a href="{_esc(links["tirgusdati"])}">sludinājuma vēsture</a>')
    if links.get("kadastrakarte"):
        sources.append(f'<a href="{_esc(links["kadastrakarte"])}">kadastra karte</a>')
    if sources:
        lines.append("🔗 " + " · ".join(sources))
    lines.append("<i>Automātisks aprēķins, nav sertificēts vērtējums. Pilns zvana plāns — panelī.</i>")
    return _fit("\n".join(line for line in lines if line))


def _fit(text: str, limit: int = 4000) -> str:
    """Telegram stops at 4096; cut at a line break so no HTML tag is left open."""
    if len(text) <= limit:
        return text
    return text[:text.rfind("\n", 0, limit)]


def report_lines(c: dict) -> list[str]:
    """Property report (owner's spec of 2026-12-08, point 6): value levels, history, deals, register, risks.

    Deal prices (VZD), asking prices (ss.com) and cadastral values (VZD) are labelled separately.
    """
    out = []
    v = c.get("valuation") or {}
    levels = v.get("levels") or {}
    if v.get("status") == "ok" and levels.get("likely"):
        gap = f" · cena {c['price_vs_value']:+.0%} pret ticamāko" if c.get("price_vs_value") is not None else ""
        out.append(f"💶 <b>Tirgus vērtība:</b> {_eur(levels.get('conservative'))} / <b>{_eur(levels['likely'])}</b> / "
                   f"{_eur(levels.get('optimistic'))}{gap}\n<i>(konservatīvā / ticamākā / optimistiskā; "
                   f"{_esc(levels.get('basis') or '')}, ticamība {_esc(v.get('confidence') or '—')})</i>")
    hist = [p["price"] for p in c.get("price_history") or [] if p.get("price")]
    steps = [hist[0]] + [b for a, b in zip(hist, hist[1:]) if b != a] if hist else []
    ext = c.get("external_history") or {}
    ext_steps = [r["price"] for r in ext.get("rows") or [] if r.get("price")]
    ext_steps = [ext_steps[0]] + [b for a, b in zip(ext_steps, ext_steps[1:]) if b != a] if ext_steps else []
    if c.get("history_source") == "tirgusdati" and c.get("first_seen"):
        story = [f"tirgū kopš {_esc(c['first_seen'])} ({c.get('days_on_market')} d., pēc Tirgus Dati)"]
        steps = ext_steps if len(ext_steps) > len(steps) else steps
    else:
        story = [f"pirmoreiz redzēts {_esc(c['first_seen'])}"] if c.get("days_on_market") and c.get("first_seen") \
            else []
    if len(steps) > 1:
        story.append("prasītā cena " + " → ".join(_eur(x) for x in steps[-4:]))
    if c.get("times_relisted"):
        story.append(f"♻️ atkārtoti publicēts {c['times_relisted']}x")
    if c.get("earlier_agency"):
        story.append("agrāk to reklamēja aģentūra")
    if c.get("other_listings"):
        story.append(f"arī citur: {len(c['other_listings'])}")
    if story:
        out.append("📈 " + " · ".join(story))
    comps = (v.get("comparables") or [])[:3]
    if comps:
        out.append("<b>Darījumi (VZD):</b>\n" + "\n".join(
            f"• {_esc((x.get('address') or 'tuvumā').split(',')[0])}, {_esc((x.get('date') or '')[:7])}: "
            f"{_eur(x.get('price'))}" + (f" ({_eur(x['price_per_m2'])}/m²)" if x.get("price_per_m2") else "")
            for x in comps) + (f"\n<i>tajā pašā ēkā: {v['same_building_deals']}</i>"
                               if v.get("same_building_deals") else ""))
    p = c.get("cadastre") or {}
    if p.get("status") == "ok":
        facts = []
        b, parcel, flat = p.get("building") or {}, p.get("parcel") or {}, p.get("flat") or {}
        if b.get("year"):
            facts.append(f"ēka {b['year']}. g.")
        if b.get("floors"):
            facts.append(f"{b['floors']} stāvi")
        if c["property_type"] == "house" and b.get("area"):
            facts.append(f"{b['area']:g} m²")
        if b.get("walls"):
            facts.append(_esc(b["walls"].split(",")[0].lower()))
        if flat:
            facts.append(f"dzīvoklis {flat.get('area')} m², {flat.get('floor')}. st.")
        if parcel.get("area") and c["property_type"] in ("house", "land"):
            facts.append(f"zeme {parcel['area']:g} m²" + (
                f" ({_esc(parcel['purpose'].split(' (')[0])})" if parcel.get("purpose") else ""))
        cv = p.get("cadastral_value")
        if cv:
            facts.append(f"kadastrālā vērtība {_eur(cv['value'])}")
        if facts:
            out.append("🏛 <b>Kadastrs:</b> " + ", ".join(facts))
    card = c.get("building_card") or {}
    if card.get("status") == "ok":
        bits = [f"renovēta {card['year_renovated']}. g."] if card.get("year_renovated") else []
        if card.get("risks"):
            bits.append("riski: " + "; ".join(_esc(r) for r in card["risks"][:3]))
        elif card.get("risks_none"):
            bits.append("nav zināmu plūdu, trokšņa vai piesārņojuma risku")
        if bits:
            out.append("🗺 <b>Kadastra karte:</b> " + ", ".join(bits))
    risks = list(p.get("mismatches") or []) + list(dict.fromkeys(p.get("risks") or []))[:3]
    risks += [r for r in ((c.get("strategy") or {}).get("risks") or []) if r not in risks][:2]
    if risks:
        out.append("⚠️ <b>Riski:</b>\n" + "\n".join(f"• {_esc(r)}" for r in risks[:5]))
    adv = (c.get("strategy") or {}).get("advantages") or ((c.get("analysis") or {}).get("highlights") or [])
    if adv:
        out.append("✅ <b>Priekšrocības:</b> " + "; ".join(_esc(a) for a in adv[:4]))
    return out


def callable_card(c: dict) -> bool:
    agent = c.get("seller_type") == "agent" and c.get("source") == "ss_com"
    return not c.get("do_not_contact") and not agent and \
        (c.get("contact_outcome") or "") not in ("ignored", "signed", "has_agent", "not_interested")


def render(items: list[tuple[str, str, dict]]) -> list[str]:
    blocks = []
    for kind in ("pacik", "hot", "motivated", "drop", "new"):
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
        for key, _, card in [e for e in new if e[1] == "fix"]:
            delivered[key] = _message_id(bot.send(chat_id, fix_text(card), silent=True,
                                                  reply_to=replies.get(card["id"])))
            report["sent"] += 1
        for key, _, card in [e for e in new if e[1] == "enriched"]:
            ok = callable_card(card)
            result = bot.send(chat_id, card_text(card), buttons=lead_buttons(card["id"]) if ok else None,
                              silent=silent or not ok, reply_to=replies.get(card["id"]))
            delivered[key] = _message_id(result)
            report["sent"] += 1
        priority = [e for e in new if e[1] in ("pacik", "hot", "motivated")]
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
