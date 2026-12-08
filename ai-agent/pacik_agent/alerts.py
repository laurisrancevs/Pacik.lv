"""Instant Telegram alerts between morning plans (owner's request 2026-12-08).

After every import the agent looks for:
- a new HOT lead (score >= 70);
- a PACIK.LV owner who answered "wants to sell soon" and has not been called yet;
- a price cut of at least 5 % on a WARM/HOT listing.

Each event is sent once (table `alerts_sent`). Between 22:00 and 08:00 Riga time
nothing is sent; those events are only marked, and the 07:00 plan covers them.
The very first run only marks what already exists, so linking does not flood the chat.

Same privacy rule as the morning plan: property facts only, never names or phones.
"""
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
    for c in svc.leads(min_score=70, limit=200):
        if c["priority"] == "HOT" and c["id"] not in found:
            found[c["id"]] = (f"hot:{c['id']}", "hot", c)
    for c in svc.leads(min_score=45, only_price_drops=True, limit=200):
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
        for text in render(new):
            bot.send(chat_id, text)
            report["sent"] += 1
    with store.tx() as conn:
        conn.executemany("INSERT OR IGNORE INTO alerts_sent (tenant_id, key, kind, listing_id, at, delivered) "
                         "VALUES (?,?,?,?, datetime('now'), ?)",
                         [(tenant, key, kind, card["id"], int(report["sent"] > 0)) for key, kind, card in new])
        conn.execute("DELETE FROM alerts_sent WHERE tenant_id=? AND at < datetime('now', '-180 days')", (tenant,))
    logger.info("alerts: %s", report)
    return report
