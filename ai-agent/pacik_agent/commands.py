"""Telegram commands for the owner (/new, /centrs, /majas, /hot, … — spec of 2026-12-08).

Only the linked private chat is answered (checked in telegram.poll). Replies carry
property facts and links only, never contact data.
"""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import enrich, monitor
from .daily_plan import _line, _pack
from .service import AgentService
from .telegram import get_setting, set_setting

RIGA = ZoneInfo("Europe/Riga")
LIST = 15
SELLER_ICON = {"agent": "🏢", "owner": "👤"}

HELP = (
    "<b>PACIK AI Agent — komandas</b>\n"
    "/new — jaunākie sludinājumi\n/centrs — jaunākie dzīvokļi Rīgas centrā\n"
    "/majas — jaunākās mājas Rīgā un Pierīgā\n/hot — perspektīvākie klienti\n"
    "/owners — iespējamie īpašnieku sludinājumi\n/pricecuts — samazināta cena\n"
    "/badphotos — vājas fotogrāfijas\n/today — šodienas sludinājumi\n"
    "/parbaude — iespējamie mākleri (pārbaudes saraksts)\n"
    "/stats — monitoringa statistika\n/status — sistēmas statuss\n"
    "/pause — apturēt paziņojumus\n/resume — atjaunot paziņojumus"
)


def _ago(hours: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")


def _riga_midnight_utc() -> str:
    midnight = datetime.now(RIGA).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc).isoformat(timespec="seconds")


def _list(title: str, cards: list[dict], empty: str) -> list[str]:
    if not cards:
        return [f"{title}\n{empty}"]
    lines = [f"{SELLER_ICON.get(c.get('seller_type'), '❔')} {_line(c)}" for c in cards[:LIST]]
    note = "\n<i>👤 iespējams īpašnieks · 🏢 mākleris · ❔ nav zināms. Kontakti — panelī.</i>"
    return _pack([f"{title} ({len(cards)})\n" + "\n".join(lines) + note])


def _bad_photos(svc: AgentService) -> list[dict]:
    rows = svc.store.query(
        "SELECT a.listing_id, a.result_json FROM ai_analyses a JOIN listings l ON l.id=a.listing_id "
        "WHERE a.tenant_id=? AND a.kind='listing' AND a.status='ok' AND l.status='active' "
        "ORDER BY a.created_at DESC LIMIT 400", (svc.tenant,))
    seen, cards = set(), []
    for r in rows:
        if r["listing_id"] in seen:
            continue
        seen.add(r["listing_id"])
        score = (json.loads(r["result_json"] or "{}").get("photo_quality") or {}).get("score")
        if score is not None and score < 50:
            card = svc.card(r["listing_id"])
            if card and not card.get("do_not_contact") and card.get("seller_type") != "agent":
                cards.append(card)
    return sorted(cards, key=lambda c: -(c["score"] or 0))


def stats_text(svc: AgentService) -> str:
    s = monitor.stats(svc.store, svc.tenant)
    seg = s["new_by_segment"]
    k = s["seller_classes"]
    return (
        "📊 <b>Monitorings šodien</b>\n"
        f"Jauni ss.com sludinājumi: <b>{s['new_total']}</b>\n"
        f"• Rīgas centrs (dzīvokļi): {seg.get(1, 0)}\n• Mājas Rīgā: {seg.get(2, 0)}\n"
        f"• Mājas Pierīgā: {seg.get(3, 0)}\n• Jūrmala / rindu mājas / jaunbūves: {seg.get(4, 0)}\n"
        f"• Pārējā Rīga: {seg.get(5, 0)}\n• Citi: {seg.get(6, 0)}\n"
        f"Pārdevēji: 👤 apstiprināti {k.get('OWNER_CONFIRMED', 0)}, iespējami {k.get('OWNER_LIKELY', 0)} · "
        f"🏢 izslēgti {k.get('AGENT_CONFIRMED', 0)}, pārbaudei {k.get('AGENT_LIKELY', 0)} · "
        f"❔ {k.get('UNKNOWN', 0)}\n"
        f"Plūsmu nolasījumi: {s['feed_runs']} · lapas: {s['pages_read']} · iespējami izlaidumi: {s['gaps']}\n"
        f"AI analīzes: {s['ai_calls']} ({s['ai_usd']:.2f} USD) · paziņojumi: {s['alerts']}")


def status_text(svc: AgentService) -> str:
    s = monitor.stats(svc.store, svc.tenant)
    usage = enrich.usage(svc.store, svc.tenant)
    if s["minutes_since_read"] is None:
        feed = "⚪ ss.com dati vēl nav saņemti"
    elif s["minutes_since_read"] <= monitor.STALE_AFTER_MIN:
        feed = f"🟢 ss.com nolasīts pirms {s['minutes_since_read']} min"
    else:
        feed = f"🔴 ss.com nav nolasīts {s['minutes_since_read']} min — vai dators ir ieslēgts?"
    return (
        "🛠 <b>Sistēmas statuss</b>\n" + feed + "\n"
        + ("⏸ Paziņojumi apturēti (/resume)" if s["paused"] else "🔔 Paziņojumi ieslēgti") + "\n"
        f"AI šomēnes: {usage['month']['usd']:.2f} / {usage['limits']['monthly_usd']:.0f} USD · "
        f"šodien {usage['today']['calls']} analīzes\n"
        "Mākonis: Cloud Run darbojas (atbild uz šo komandu).")


def handle(svc: AgentService, text: str) -> list[str]:
    """Reply messages for one command; [] when the text is not a command we know."""
    command = (text or "").strip().split()[0].split("@")[0].lower() if (text or "").strip() else ""
    leads = svc.leads
    if command in ("/help", "/start", "/komandas"):
        return [HELP]
    if command == "/new":
        return _list("🆕 <b>Jaunākie sludinājumi (24 h)</b>",
                     leads(source="ss_com", detected_since=_ago(24), order="newest", limit=LIST),
                     "Pēdējās 24 h jaunu nav.")
    if command == "/centrs":
        cards = leads(source="ss_com", max_segment=1, property_type="apartment",
                      detected_since=_ago(72), order="newest", limit=LIST)
        return _list("🏙 <b>Jaunākie dzīvokļi Rīgas centrā (3 dienas)</b>", cards, "Jaunu nav.")
    if command == "/majas":
        cards = [c for c in leads(source="ss_com", max_segment=3, property_type="house",
                                  detected_since=_ago(72), order="newest", limit=LIST * 2)
                 if c.get("segment") in (2, 3)]
        return _list("🏡 <b>Jaunākās mājas Rīgā un Pierīgā (3 dienas)</b>", cards, "Jaunu nav.")
    if command == "/hot":
        cards = leads(min_score=65, callable_only=True, limit=LIST) or leads(min_score=50, callable_only=True,
                                                                             limit=LIST)
        return _list("🔥 <b>Perspektīvākie klienti</b>", cards, "Pagaidām nav klientu ar Lead Score ≥ 50.")
    if command == "/owners":
        return _list("👤 <b>Iespējamie īpašnieku sludinājumi</b>",
                     leads(source="ss_com", seller="owner", callable_only=True, order="newest", limit=LIST),
                     "Nav atrasts.")
    if command == "/pricecuts":
        return _list("📉 <b>Samazināta cena</b>",
                     leads(only_price_drops=True, callable_only=True, limit=LIST), "Nav.")
    if command == "/badphotos":
        return _list("📷 <b>Vājas fotogrāfijas (foto < 50/100)</b>", _bad_photos(svc),
                     "Vēl nav analizētu sludinājumu ar vājām fotogrāfijām.")
    if command == "/today":
        cards = leads(source="ss_com", detected_since=_riga_midnight_utc(),
                      order="newest", limit=40)
        return _list("📅 <b>Šodienas sludinājumi</b>", cards, "Šodien vēl nav.")
    if command in ("/parbaude", "/check"):
        cards = leads(source="ss_com", include_agents=True, seller_class="AGENT_LIKELY", order="newest", limit=LIST)
        lines = []
        for c in cards:
            why = (c.get("seller_reasons") or [""])[0]
            lines.append(f"🏢? {_line(c)}\n    <i>{why}</i>")
        if not lines:
            return ["🔎 <b>Iespējamie mākleri</b>\nPārbaudes sarakstā nav neviena."]
        return _pack(["🔎 <b>Iespējamie mākleri — pārbaudi (" + str(len(cards)) + ")</b>\n" + "\n".join(lines)
                      + "\n<i>Ja kāds ir īpašnieks, atzīmē to panelī — aģents mācīsies.</i>"])
    if command == "/stats":
        return [stats_text(svc)]
    if command == "/status":
        return [status_text(svc)]
    if command == "/pause":
        set_setting(svc.store, svc.tenant, "alerts_paused", datetime.now(timezone.utc).isoformat())
        return ["⏸ Paziņojumi apturēti. Monitorings turpinās; /resume — atjaunot. Rīta un vakara atskaites nāks."]
    if command == "/resume":
        was = get_setting(svc.store, svc.tenant, "alerts_paused")
        set_setting(svc.store, svc.tenant, "alerts_paused", None)
        return ["▶️ Paziņojumi atjaunoti." + (" Apturēšanas laikā atrastos skaties ar /today." if was else "")]
    if command.startswith("/"):
        return ["Nezināma komanda.\n\n" + HELP]
    return []
