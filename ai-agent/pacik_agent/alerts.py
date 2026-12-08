"""Instant Telegram alerts between morning plans (owner's request 2026-12-08).

After every import the agent looks for:
- a new high-priority lead (score >= 65, page read so the score is not a guess);
- a PACIK.LV owner who answered "wants to sell soon" and has not been called yet;
- a price cut of at least 5 % on a WARM/HOT listing.

Each event is sent once (table `alerts_sent`). Between 22:00 and 08:00 Riga time
nothing is sent; those events are only marked, and the 07:00 plan covers them.
The very first run only marks what already exists, so linking does not flood the chat.

Same privacy rule as the morning plan: property facts only, never names or phones.
"""
import html
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from .daily_plan import _line, _pack
from .service import AgentService

logger = logging.getLogger("pacik_agent.alerts")
RIGA = ZoneInfo("Europe/Riga")
QUIET_FROM, QUIET_TO = 22, 8
DROP_MIN = 0.05
MAX_LINES = 15

HEADINGS = {
    "pacik": "📝 <b>PACIK.LV: īpašnieks grib pārdot drīz</b> — zvani šodien (kontakts panelī)",
    "hot": "🔥 <b>Jauns HOT klients</b>",
    "drop": "📉 <b>Cena samazināta (≥5 %)</b>",
}


def events(svc: AgentService) -> list[tuple[str, str, dict]]:
    """(key, kind, card); the key changes only when the event is new (e.g. a new lower price)."""
    found: dict[int, tuple[str, str, dict]] = {}
    for c in svc.leads(source="pacik_submissions", limit=500):
        if c["declared_intent"] == "sell_soon" and not c["contact_outcome"]:
            found[c["id"]] = (f"pacik:{c['id']}", "pacik", c)
    for c in svc.leads(min_score=65, limit=200, callable_only=True):
        guess = c["source"] == "ss_com" and (not c.get("page") or c.get("score_confidence") == "zema")
        if c["priority"] == "HOT" and c["id"] not in found and not guess:
            found[c["id"]] = (f"hot:{c['id']}", "hot", c)
    for c in svc.leads(min_score=50, only_price_drops=True, limit=200, callable_only=True):
        prices = [p["price"] for p in c.get("price_history") or [] if p["price"]]
        if c["id"] in found or len(prices) < 2 or not c["price"]:
            continue
        previous = prices[-2]
        if previous > c["price"] and (previous - c["price"]) / previous >= DROP_MIN:
            found[c["id"]] = (f"drop:{c['id']}:{round(c['price'])}", "drop", c)
    return list(found.values())


def quiet(now: datetime) -> bool:
    hour = now.astimezone(RIGA).hour
    return hour >= QUIET_FROM or hour < QUIET_TO


TYPE_LV = {"apartment": "Dzīvoklis", "house": "Māja", "land": "Zeme"}
MAX_CARDS = 8


def _eur(value) -> str:
    return "—" if value is None else f"{value:,.0f} €".replace(",", " ")


def card_text(c: dict) -> str:
    """One lead as a Telegram card: facts, problems, why call, opening line. No contact data."""
    esc = lambda t: html.escape(str(t or ""), quote=False)  # noqa: E731
    title = esc(c["address"] or c["city"])
    if (c.get("url") or "").startswith("https://www.ss.com/"):
        title = f'<a href="{html.escape(c["url"])}">{title}</a>'
    head = (f"🔥 <b>{esc((c.get('score_band') or c['priority'] or '').capitalize())} prioritāte · "
            f"Lead Score {c['score']}/100</b>")
    if c.get("score_confidence"):
        head += f" (ticamība: {esc(c['score_confidence'])})"
    if c["source"] == "pacik_submissions":
        intent = {"sell_soon": "grib pārdot drīz", "sell_3_6m": "apsver pārdošanu 3–6 mēn.",
                  "just_curious": "tikai interesējas"}.get(c.get("declared_intent"), "")
        head = f"📝 <b>PACIK.LV: īpašnieks {intent} · {c['score']}/100</b> — kontakts panelī"
    size = " · ".join(x for x in [
        TYPE_LV.get(c["property_type"], ""), f"{c['area']:g} m²" if c.get("area") else "",
        f"zeme {c['land_area']:g} m²" if c.get("land_area") else "",
        f"{c['rooms']} ist." if c.get("rooms") else "", f"{c['floor']}. stāvs" if c.get("floor") else ""] if x)
    lines = [head, title, size]
    money = f"Cena: {_eur(c['price'])}" + (f" ({_eur(c['price_per_m2'])}/m²)" if c.get("price_per_m2") else "")
    valuation = c.get("valuation") or {}
    if valuation.get("status") == "ok":
        money += f" · PACIK aprēķins: {_eur(valuation['estimated_value'])}"
        if c.get("price_vs_value") is not None:
            money += f" ({c['price_vs_value']:+.0%})"
    lines.append(money)
    analysis = c.get("analysis") or {}
    photo = analysis.get("photo_quality") or {}
    published = (c.get("page") or {}).get("date") or c.get("first_seen")
    meta = [f"Publicēts: {esc(published)}"] if published else []
    if photo:
        meta.append(f"Foto: {photo.get('score')}/100")
    meta.append(f"Tirgū {c['days_on_market']} d.")
    lines.append(" · ".join(meta))
    problems = (photo.get("issues") or [])[:2] + ((analysis.get("text_quality") or {}).get("issues") or [])[:1]
    if not problems and (c.get("page") or {}).get("text_rules"):
        problems = c["page"]["text_rules"].get("issues", [])[:2]
    if problems:
        lines.append("<b>Problēmas:</b>\n" + "\n".join(f"• {esc(p)}" for p in problems))
    strategy = c.get("strategy") or {}
    why = strategy.get("why_call") or "; ".join(r["reason"] for r in (c.get("score_reasons") or [])[:3])
    if why:
        lines.append(f"<b>Kāpēc zvanīt:</b> {esc(why)}")
    if strategy.get("opening"):
        lines.append(f"<b>Sarunas ievads:</b> <i>{esc(strategy['opening'])}</i>")
    lines.append("<i>Automātisks aprēķins, nav sertificēts vērtējums. Pilns zvana plāns — panelī.</i>")
    return "\n".join(line for line in lines if line)[:4000]


def render(items: list[tuple[str, str, dict]]) -> list[str]:
    blocks = []
    for kind in ("pacik", "hot", "drop"):
        cards = [c for _, k, c in items if k == kind]
        if not cards:
            continue
        lines = [_line(c) for c in cards[:MAX_LINES]]
        if len(cards) > MAX_LINES:
            lines.append(f"… un vēl {len(cards) - MAX_LINES} — panelī.")
        blocks.append(HEADINGS[kind] + "\n" + "\n".join(lines))
    return _pack(blocks) if blocks else []


def notify(svc: AgentService, bot=None, chat_id=None, now: datetime | None = None) -> dict:
    """Send new events. `bot` is None when Telegram is not set up: events are still marked."""
    now = now or datetime.now(RIGA)
    store, tenant = svc.store, svc.tenant
    first_run = store.one("SELECT COUNT(*) n FROM alerts_sent WHERE tenant_id=?", (tenant,))["n"] == 0
    sent_keys = {r["key"] for r in store.query("SELECT key FROM alerts_sent WHERE tenant_id=?", (tenant,))}
    new = [e for e in events(svc) if e[0] not in sent_keys]
    report = {"new": len(new), "sent": 0, "reason": None}
    if not new:
        return report
    if first_run:
        report["reason"] = "first_run"
    elif quiet(now):
        report["reason"] = "quiet_hours"
    elif bot is None or chat_id is None:
        report["reason"] = "telegram_not_linked"
    else:
        from .telegram import lead_buttons
        priority = [e for e in new if e[1] in ("pacik", "hot")]
        cards, rest = priority[:MAX_CARDS], [e for e in new if e not in priority[:MAX_CARDS]]
        for _, _, card in cards:
            bot.send(chat_id, card_text(card), buttons=lead_buttons(card["id"]))
            report["sent"] += 1
        for text in render(rest):
            bot.send(chat_id, text)
            report["sent"] += 1
    with store.tx() as conn:
        conn.executemany("INSERT OR IGNORE INTO alerts_sent (tenant_id, key, kind, listing_id, at, delivered) "
                         "VALUES (?,?,?,?, datetime('now'), ?)",
                         [(tenant, key, kind, card["id"], int(report["sent"] > 0)) for key, kind, card in new])
        conn.execute("DELETE FROM alerts_sent WHERE tenant_id=? AND at < datetime('now', '-180 days')", (tenant,))
    logger.info("alerts: %s", report)
    return report
