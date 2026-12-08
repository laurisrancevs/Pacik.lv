"""The morning sales plan (07:00 Riga), built from the agent's own data.

Deterministic: every line comes from stored facts (scores, price history, call
outcomes). The "strategy" section is rule-based; phase 2b may let Gemini word it,
but never invent facts.

Privacy: the plan goes to Telegram (an outside service), so it carries property
facts only — address, type, price, score, reason, ss.com link. Names, phone
numbers and e-mails stay in the dashboard.
"""
import html
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .service import AgentService

RIGA = ZoneInfo("Europe/Riga")
TYPE_LV = {"apartment": "dz.", "house": "māja", "land": "zeme"}
MIN_GOOD = 20
MAX_LIST = 50


def plural(n: int, one: str, many: str) -> str:
    """Latvian: 1, 21, 31… take the singular, 11 does not."""
    return f"{n} {one if n % 10 == 1 and n % 100 != 11 else many}"


def _esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def _eur(value) -> str:
    return "—" if value is None else f"{value:,.0f} €".replace(",", " ")


def _line(card: dict) -> str:
    size = f"{card['area']:g} m²" if card.get("area") else (
        f"{card['land_area']:g} m² zeme" if card.get("land_area") else "")
    reason = card["score_reasons"][0]["reason"] if card.get("score_reasons") else ""
    link = card.get("url") if (card.get("url") or "").startswith("https://www.ss.com/") else None
    head = _esc(card["address"] or card["city"])
    if link:
        head = f'<a href="{html.escape(link)}">{head}</a>'
    valuation = card.get("valuation") or {}
    if card["price"]:
        money = _eur(card["price"])
    elif valuation.get("status") == "ok":
        money = f"vērtējums {_eur(valuation['estimated_value'])}"
    else:
        money = ""
    photo = ((card.get("analysis") or {}).get("photo_quality") or {}).get("score")
    parts = [f"<b>{card['score']}</b> {head}", TYPE_LV.get(card["property_type"], ""), size, money,
             f"foto {photo}/100" if photo is not None else ""]
    text = " · ".join(p for p in parts if p)
    if reason:
        text += f"\n    <i>{_esc(reason)}</i>"
    return text


def build(svc: AgentService, now: datetime | None = None) -> dict:
    now = (now or datetime.now(RIGA)).astimezone(RIGA)
    today = now.date()
    yesterday = (today - timedelta(days=1)).isoformat()

    new = svc.leads(since=yesterday, limit=500)
    priority = svc.leads(min_score=50, limit=MAX_LIST, callable_only=True)
    watch = [] if len(priority) >= MIN_GOOD else [
        c for c in svc.leads(limit=60) if c["score"] is not None and c["score"] < 50
        and c["source"] != "pacik_submissions"][:10]
    week_ago = (today - timedelta(days=7)).isoformat()
    drops = [c for c in svc.leads(only_price_drops=True, limit=500)
             if c["price_history"] and c["price_history"][-1]["observed_at"] >= week_ago]
    callbacks = [c for c in svc.leads(limit=500) if c["contact_outcome"] == "callback"]
    pacik_new = [c for c in svc.leads(source="pacik_submissions", limit=500) if not c["contact_outcome"]]
    commission_total = sum(c["commission_eur"] or 0 for c in priority)
    from . import crm
    drafts = crm.actions(svc.store, svc.tenant, "draft")
    stale = crm.stale_leads(priority, days=3, today=today)

    return {"date": today, "new": new, "priority": priority, "watch": watch, "drops": drops,
            "callbacks": callbacks, "pacik_new": pacik_new, "commission_total": commission_total,
            "drafts": drafts, "stale": stale,
            "strategy": strategy(priority, drops, callbacks, pacik_new, new)}


def strategy(priority, drops, callbacks, pacik_new, new) -> list[str]:
    tips = []
    hot_pacik = [c for c in pacik_new if c["declared_intent"] in {"sell_soon", "sell_3_6m"}]
    if hot_pacik:
        tips.append(f"Sāc ar PACIK.LV pieteikumiem ({len(hot_pacik)}), kur īpašnieks pats teica, ka plāno "
                    "pārdot — viņi gaida zvanu, un katra diena samazina iespēju.")
    if callbacks:
        tips.append(f"Atkārtotie zvani ({len(callbacks)}) — līdz 12:00, kamēr cilvēki vēl atceras sarunu.")
    if drops:
        tips.append(f"Cenu samazinājumi nedēļā: {len(drops)}. Piedāvā bezmaksas cenas analīzi "
                    "ar PACIK vērtējumu un līdzīgiem darījumiem.")
    hot = [c for c in priority if c["priority"] == "HOT"]
    if hot:
        tips.append(f"{plural(len(hot), 'HOT klients', 'HOT klienti')} — zvani šodien, pirms sazvana citi aģenti.")
    if not tips:
        tips.append("Šodien nav karstu klientu. Veltī rītu jaunajiem sludinājumiem (īpaši “Īpašnieks”) un "
                    "atzīmē sarunu rezultātus — tie uzlabo prioritātes.")
    if len(new) > 30:
        tips.append("Daudz jaunu sludinājumu — filtrē panelī pēc tipa un sāc ar īpašnieku sludinājumiem.")
    return tips[:4]


def render(plan: dict) -> list[str]:
    """Telegram HTML messages (each under 4096 characters)."""
    d = plan["date"]
    days = ["pirmdiena", "otrdiena", "trešdiena", "ceturtdiena", "piektdiena", "sestdiena", "svētdiena"]
    blocks = [
        f"☀️ <b>Labrīt! Pārdošanas plāns — {d.strftime('%d.%m.%Y')}, {days[d.weekday()]}</b>\n"
        f"Jauni potenciālie klienti (24 h): <b>{len(plan['new'])}</b> · Prioritārie: <b>{len(plan['priority'])}</b> · "
        f"Cenu samazinājumi (7 d.): <b>{len(plan['drops'])}</b> · Atkārtotie zvani: <b>{len(plan['callbacks'])}</b> · "
        f"Neapstrādāti PACIK.LV: <b>{len(plan['pacik_new'])}</b>",
        "🎯 <b>Dienas stratēģija</b>\n" + "\n".join(f"• {_esc(t)}" for t in plan["strategy"]),
    ]
    if plan["pacik_new"]:
        labels = {"sell_soon": "grib pārdot drīz", "sell_3_6m": "3–6 mēnešos", "just_curious": "interesējas"}
        blocks.append("📝 <b>Neapstrādātie PACIK.LV pieteikumi</b>\n" + "\n".join(
            f"<b>{c['score']}</b> {_esc(c['address'])} · "
            f"{labels.get(c['declared_intent'], 'atbilde nav')}" for c in plan["pacik_new"][:15]))
    if plan.get("drafts"):
        blocks.append(f"🗂 <b>CRM melnraksti gaida apstiprinājumu: {len(plan['drafts'])}</b> — panelī sadaļā “CRM”.")
    if plan.get("stale"):
        blocks.append("⏰ <b>Prioritārie bez sarunas 3+ dienas</b>\n" + "\n".join(_line(c) for c in plan["stale"][:10]))
    if plan["callbacks"]:
        blocks.append("📞 <b>Atkārtotie zvani</b>\n" + "\n".join(_line(c) for c in plan["callbacks"][:15]))
    if plan["priority"]:
        head = f"🔥 <b>Prioritārie klienti ({len(plan['priority'])})</b>"
        if plan["commission_total"]:
            head += f" — potenciālā komisija kopā {_eur(plan['commission_total'])}"
        blocks.append(head + "\n" + "\n".join(_line(c) for c in plan["priority"]))
    if len(plan["priority"]) < MIN_GOOD:
        note = (f"ℹ️ Pietiekami augsta prioritāte (≥50) šobrīd: {len(plan['priority'])}. "
                "Vēsture vēl krājas — prioritātes pieaugs ar laiku tirgū un cenu izmaiņām.")
        if plan["watch"]:
            note += "\n<b>Vērts apskatīt:</b>\n" + "\n".join(_line(c) for c in plan["watch"])
        blocks.append(note)
    if plan["drops"]:
        blocks.append("📉 <b>Cenu samazinājumi (7 dienas)</b>\n" + "\n".join(_line(c) for c in plan["drops"][:20]))
    blocks.append("<i>Automātisks plāns no PACIK AI Agent datiem. Kontakti — vadības panelī. "
                  "Vērtējumi ir informatīvi, ne sertificēti.</i>")
    return _pack(blocks)


def _pack(blocks: list[str], limit: int = 3900) -> list[str]:
    messages, current = [], ""
    for block in blocks:
        for piece in _split(block, limit):
            if current and len(current) + len(piece) + 2 > limit:
                messages.append(current)
                current = ""
            current = f"{current}\n\n{piece}" if current else piece
    if current:
        messages.append(current)
    return messages


def _split(block: str, limit: int) -> list[str]:
    if len(block) <= limit:
        return [block]
    out, current = [], ""
    for line in block.split("\n"):
        if current and len(current) + len(line) + 1 > limit:
            out.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    return out + ([current] if current else [])

