"""Health of the 24/7 ss.com monitor: feed freshness, possible gaps, watchdog, statistics.

The ss.com feeds are read by the owner's PC (ss.com does not answer Google Cloud),
so the cloud side cannot read them itself. What it can do is notice when they stop
arriving and say so in Telegram, and notice when a feed moved faster than it was read
(its oldest item is newer than the previous read = some adverts may have been missed).
"""
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from .telegram import get_setting, set_setting

STALE_AFTER_MIN = 15        # fast feeds come every 2 minutes; 15 minutes silent = something is wrong
FEED_SIZE = 20


def _now(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def record_feeds(store, tenant: str, feeds: dict[str, str], now: datetime | None = None) -> list[str]:
    """Remember when each feed was read; return feeds that may have skipped adverts since the last read."""
    now = _now(now)
    state = get_setting(store, tenant, "feed_state") or {}
    gaps = []
    for name, xml in feeds.items():
        stamps = []
        for raw in re.findall(r"<pubDate>([^<]+)</pubDate>", xml):
            try:
                stamps.append(parsedate_to_datetime(raw.strip()).astimezone(timezone.utc))
            except (TypeError, ValueError):
                continue
        previous = (state.get(name) or {}).get("read_at")
        if previous and len(stamps) >= FEED_SIZE and min(stamps) > datetime.fromisoformat(previous):
            gaps.append(name)
        state[name] = {"read_at": now.isoformat(timespec="seconds"), "items": len(stamps),
                       "gaps": (state.get(name) or {}).get("gaps", 0) + (name in gaps)}
    set_setting(store, tenant, "feed_state", state)
    if gaps:
        log = get_setting(store, tenant, "feed_gaps") or []
        log = [g for g in log if g["at"] >= (now - timedelta(days=7)).isoformat()]
        log += [{"at": now.isoformat(timespec="seconds"), "feed": g} for g in gaps]
        set_setting(store, tenant, "feed_gaps", log[-200:])
    return gaps


def last_read(store, tenant: str) -> datetime | None:
    state = get_setting(store, tenant, "feed_state") or {}
    times = [datetime.fromisoformat(v["read_at"]) for v in state.values() if v.get("read_at")]
    return max(times) if times else None


def watchdog(store, tenant: str, now: datetime | None = None) -> str | None:
    """A Telegram message when the feeds stop or start again (each change reported once)."""
    now = _now(now)
    last = last_read(store, tenant)
    if last is None:
        return None
    down = now - last > timedelta(minutes=STALE_AFTER_MIN)
    was_down = bool(get_setting(store, tenant, "monitor_down"))
    if down and not was_down:
        set_setting(store, tenant, "monitor_down", last.isoformat())
        minutes = int((now - last).total_seconds() // 60)
        return (f"⚠️ <b>ss.com monitorings apstājies</b> — jauni dati nav saņemti {minutes} min.\n"
                "Visticamāk dators ir izslēgts, aizmidzis vai bez interneta. Ieslēdz to — darbs atsāksies pats.")
    if not down and was_down:
        set_setting(store, tenant, "monitor_down", None)
        return "✅ <b>ss.com monitorings atkal darbojas.</b> Starplaikā publicētos sludinājumus pārbaudu tagad."
    return None


def stats(store, tenant: str, now: datetime | None = None) -> dict:
    now = _now(now)
    from zoneinfo import ZoneInfo
    riga_midnight = now.astimezone(ZoneInfo("Europe/Riga")).replace(hour=0, minute=0, second=0, microsecond=0)
    since = riga_midnight.astimezone(timezone.utc).isoformat(timespec="seconds")
    q = store.one
    by_segment = {r["segment"]: r["n"] for r in store.query(
        "SELECT COALESCE(segment,5) segment, COUNT(*) n FROM listings WHERE tenant_id=? AND source='ss_com' "
        "AND detected_at>=? GROUP BY 1", (tenant, since))}
    sellers = {r["s"]: r["n"] for r in store.query(
        "SELECT COALESCE(seller_type,'unknown') s, COUNT(*) n FROM listings WHERE tenant_id=? AND source='ss_com' "
        "AND detected_at>=? GROUP BY 1", (tenant, since))}
    classes = {r["c"]: r["n"] for r in store.query(
        "SELECT COALESCE(seller_class,'UNKNOWN') c, COUNT(*) n FROM listings WHERE tenant_id=? AND source='ss_com' "
        "AND detected_at>=? GROUP BY 1", (tenant, since))}
    ai = q("SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) usd FROM ai_analyses WHERE tenant_id=? AND created_at>=?",
           (tenant, since))
    alerts = q("SELECT COUNT(*) n FROM alerts_sent WHERE tenant_id=? AND delivered=1 AND at>=?",
               (tenant, since.replace("T", " ")[:19]))
    runs = q("SELECT COUNT(*) n FROM import_runs WHERE tenant_id=? AND source='ss_com' AND started_at>=?",
             (tenant, since.replace("T", " ")[:19]))
    pages = q("SELECT COUNT(*) n FROM listing_pages WHERE fetched_at>=?", (since,))
    gaps = [g for g in get_setting(store, tenant, "feed_gaps") or [] if g["at"] >= since]
    last = last_read(store, tenant)
    return {"since": since, "new_by_segment": by_segment, "new_total": sum(by_segment.values()),
            "sellers": sellers, "seller_classes": classes, "ai_calls": ai["n"], "ai_usd": round(ai["usd"], 4), "alerts": alerts["n"],
            "feed_runs": runs["n"], "pages_read": pages["n"], "gaps": len(gaps),
            "last_read": last.isoformat(timespec="seconds") if last else None,
            "minutes_since_read": int((now - last).total_seconds() // 60) if last else None,
            "paused": bool(get_setting(store, tenant, "alerts_paused"))}
