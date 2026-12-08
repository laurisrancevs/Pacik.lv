"""Seller-motivation score, 0–100, where every point has a written reason.

Only observable facts are used: what the listing shows (time on market, price
changes, relisting, wording about the sale), how the asking price compares with the
PACIK estimate, what the owner said themselves (PACIK.LV sale question) and the
agent's own call outcomes. No guesses about the owner's personal life.

Weights are a first, hand-set version (v1). They are kept in one table so they can
be recalibrated once enough call outcomes exist (docs: ai-agent/README.md).
"""
from . import classify
from .models import CONTACT_OUTCOMES

MODEL_VERSION = "seller-motivation-v1"

W = {
    "base": 10,
    "owner": 20,               # x seller-type confidence
    "agent": -30,
    "dom_30": 6, "dom_60": 12, "dom_120": 18,
    "drop_per_pct": 2, "drop_max": 20,
    "multi_reduction": 5,
    "relisted": 10,
    "overpriced": 8,          # asking > estimate x 1.15: will sit, owner may need help
    "underpriced": 6,         # asking < estimate x 0.90: may want a fast sale
    "urgency": 12,
    "intent_sell_soon": 45, "intent_sell_3_6m": 30, "intent_just_curious": 5,
    "outcome_callback": 10, "outcome_interested": 25,
    "outcome_not_interested": -40, "outcome_has_agent": -50, "outcome_signed": -100,
    "removed": -25,
}

PRIORITY_BANDS = [(70, "HOT"), (45, "WARM"), (0, "COLD")]


def priority(score: int) -> str:
    return next(label for limit, label in PRIORITY_BANDS if score >= limit)


def score_listing(listing: dict, prop: dict, metrics: dict, valuation: dict | None) -> dict:
    """listing/prop are store rows; metrics from pipeline.listing_metrics."""
    reasons: list[dict] = []

    def add(points, text, signal):
        points = round(points)
        if points:
            reasons.append({"points": points, "reason": text, "signal": signal})

    add(W["base"], "Bāzes punkti", "base")

    seller, confidence = listing.get("seller_type"), listing.get("seller_confidence") or 0
    if seller == "owner":
        add(W["owner"] * confidence, f"Pārdod īpašnieks (ticamība {confidence:.0%})", "owner")
    elif seller == "agent":
        add(W["agent"] * confidence, f"Sludinājumu ievietojis aģents (ticamība {confidence:.0%})", "agent")

    dom = metrics["days_on_market"]
    if listing["source"] != "pacik_submissions":
        if dom >= 120:
            add(W["dom_120"], f"Tirgū vismaz {dom} dienas", "days_on_market")
        elif dom >= 60:
            add(W["dom_60"], f"Tirgū {dom} dienas", "days_on_market")
        elif dom >= 30:
            add(W["dom_30"], f"Tirgū {dom} dienas", "days_on_market")

    drop = metrics["price_drop_pct"]
    if drop > 0:
        add(min(W["drop_max"], drop * 100 * W["drop_per_pct"]),
            f"Cena samazināta par {drop:.1%} (no {metrics['peak_price']:,.0f} EUR)".replace(",", " "),
            "price_drop")
        if metrics["price_reductions"] >= 2:
            add(W["multi_reduction"], f"Cena samazināta {metrics['price_reductions']} reizes", "price_drop")

    if metrics["times_relisted"]:
        add(W["relisted"], f"Sludinājums publicēts atkārtoti ({metrics['times_relisted']}x)", "relisted")

    price = listing.get("price")
    if valuation and valuation.get("status") == "ok" and price:
        estimate = valuation["estimated_value"]
        gap = price / estimate - 1
        if gap > 0.15:
            add(W["overpriced"], f"Prasītā cena {gap:+.0%} virs PACIK vērtējuma — var ilgi nepārdoties",
                "price_vs_value")
        elif gap < -0.10:
            add(W["underpriced"], f"Prasītā cena {gap:+.0%} zem PACIK vērtējuma — iespējama steiga",
                "price_vs_value")

    urgency = classify.urgency_signals(f"{listing.get('title') or ''} {listing.get('description') or ''}")
    if urgency:
        add(W["urgency"], "Tekstā norādīta steidzamība: " + ", ".join(f"“{u}”" for u in urgency[:3]), "urgency")

    intent = listing.get("declared_intent")
    if intent in {"sell_soon", "sell_3_6m", "just_curious"}:
        labels = {"sell_soon": "vēlas pārdot tuvākajā laikā", "sell_3_6m": "apsver pārdošanu 3–6 mēnešos",
                  "just_curious": "tikai interesējas"}
        add(W[f"intent_{intent}"], f"Īpašnieks pats norādīja: {labels[intent]}", "declared_intent")

    outcome = listing.get("contact_outcome")
    if outcome and f"outcome_{outcome}" in W:
        add(W[f"outcome_{outcome}"], f"Iepriekšējā saruna: {CONTACT_OUTCOMES[outcome].lower()}", "contact_outcome")

    if listing.get("status") == "removed":
        add(W["removed"], "Sludinājums vairs nav redzams (nav zināms, vai pārdots)", "removed")

    total = max(0, min(100, sum(r["points"] for r in reasons)))
    known = sum(1 for v in (seller not in (None, "unknown"), price, valuation and valuation.get("status") == "ok",
                            prop.get("area") or prop.get("land_area"), dom or intent) if v)
    return {
        "score": total,
        "priority": priority(total),
        "reasons": sorted(reasons, key=lambda r: -abs(r["points"])),
        "data_completeness": round(known / 5, 2),
        "model": MODEL_VERSION,
        "requires_human_review": True,
    }


def next_action(listing: dict, scored: dict, valuation: dict | None) -> str:
    """One concrete suggestion for the agent (Latvian)."""
    outcome = listing.get("contact_outcome")
    if outcome == "signed":
        return "Līgums noslēgts — nekas nav jādara."
    if outcome in {"not_interested", "has_agent"}:
        return "Neuzbāzties; atgādinājums pēc 3 mēnešiem, ja sludinājums vēl aktīvs."
    if listing.get("seller_type") == "agent":
        return "Aģenta sludinājums — nav potenciāls pārdevējs, izlaist."
    if listing.get("source") == "ss_com" and not listing.get("contact_allowed"):
        prefix = {"HOT": "Zvanīt šodien", "WARM": "Zvanīt šonedēļ"}.get(scored["priority"])
        if prefix:
            return f"{prefix}: tālruni skaties sludinājumā ss.com (saite kartītē)."
        return "Novērot: pārbaudīt vēlreiz, ja cena samazinās."
    if not listing.get("contact_allowed"):
        return ("Kontaktu apstrāde nav atļauta — sazināties tikai caur avota platformas oficiālo saziņas "
                "kanālu, pēc Tava apstiprinājuma.")
    if outcome == "callback":
        return "Atkārtots zvans, kā norunāts."
    if scored["priority"] == "HOT":
        return "Zvanīt šodien: piedāvāt bezmaksas tirgus vērtējuma konsultāciju."
    if scored["priority"] == "WARM":
        if valuation and valuation.get("status") == "ok":
            return "Zvanīt šonedēļ: pārrunāt cenu salīdzinājumā ar PACIK vērtējumu un līdzīgiem darījumiem."
        return "Zvanīt šonedēļ: noskaidrot pārdošanas termiņu."
    return "Novērot: pārbaudīt vēlreiz, ja cena samazinās."

