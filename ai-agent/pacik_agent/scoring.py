"""Seller-motivation score, 0–100, where every point has a written reason.

Only observable facts are used: what the listing shows (time on market, price
changes, relisting, wording about the sale), how the asking price compares with the
PACIK estimate, what the owner said themselves (PACIK.LV sale question) and the
agent's own call outcomes. No guesses about the owner's personal life.

Weights are a first, hand-set version (v1). They are kept in one table so they can
be recalibrated once enough call outcomes exist (docs: ai-agent/README.md).
"""
import json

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
    "outcome_callback": 10, "outcome_interested": 25, "outcome_meeting": 30,
    "outcome_not_interested": -40, "outcome_has_agent": -50, "outcome_signed": -100, "outcome_ignored": -100,
    "removed": -25,
}

PRIORITY_BANDS = [(65, "HOT"), (50, "WARM"), (0, "COLD")]  # HOT = "augsta"/"ļoti augsta" in v2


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
    if outcome == "ignored":
        return "Ignorēts — netiek rādīts zvanu sarakstos."
    if scored.get("do_not_contact"):
        return "Pārdevējs sludinājumā lūdz aģentiem nezvanīt — pakalpojumus nepiedāvāt."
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



# ======================================================================== lead score v2
# The owner's table (2026-12-08). Each criterion gives a fraction 0..1 of its maximum,
# or None when the data is missing. Missing data is never counted against a lead: the
# score is earned / (sum of maxima of the criteria we could judge) * 100, and the share of
# judged criteria is reported separately as the score's confidence.
# PACIK.LV submissions (the owner's own sale answer, no advert) keep seller-motivation-v1.

MODEL_V2 = "lead-score-v2"
DEFAULT_WEIGHTS = {
    "owner": 20,          # confidence that the owner placed the advert
    "photos": 20,         # weak photos = room for a professional service
    "text": 10,           # weak advert text
    "freshness": 10,      # new advert: be the first to call
    "price_vs_market": 10,
    "price_drops": 10,
    "long_on_market": 10,
    "motivation": 10,     # the seller's own words: "cena runājama", "steidzami", ...
    "register": 5,        # advert differs from the VZD cadastre (area, land, year): a reason to talk
    "era": 20,            # flats: pre-war or Stalin-era building (owner's priority 2026-12-08, doubled 2026-12-09)
}
CRITERIA_LV = {
    "owner": "Īpašnieka sludinājums", "photos": "Vājas fotogrāfijas", "text": "Vājš apraksts",
    "freshness": "Jauns sludinājums", "price_vs_market": "Cena neatbilst tirgum", "price_drops": "Cenas samazinājumi",
    "long_on_market": "Ilgi tirgū", "motivation": "Pārdevēja norādīta motivācija",
    "register": "Sludinājums atšķiras no kadastra",
    "era": "Pirmskara / Staļina laika māja",
}
BANDS_V2 = [(80, "ļoti augsta"), (65, "augsta"), (50, "vidēja"), (0, "zema")]
# Call outcomes are applied after the table: they are facts about this lead, not advert traits.
OUTCOME_ADJUST = {"interested": ("add", 10), "meeting": ("add", 15), "callback": ("add", 5), "not_interested": ("cap", 15),
                  "has_agent": ("cap", 10), "signed": ("cap", 0), "ignored": ("cap", 5)}


def band_v2(score: int) -> str:
    return next(label for limit, label in BANDS_V2 if score >= limit)


def weights(store=None, tenant: str = "default") -> dict:
    if store is None:
        return dict(DEFAULT_WEIGHTS)
    row = store.one("SELECT value FROM settings WHERE tenant_id=? AND key='lead_score_weights'", (tenant,))
    custom = json.loads(row["value"]) if row else {}
    return {k: float(custom.get(k, v)) for k, v in DEFAULT_WEIGHTS.items()}


def criteria_v2(listing: dict, metrics: dict, valuation: dict | None, page: dict | None,
                analysis: dict | None, prop: dict | None = None) -> dict:
    """criterion -> (fraction 0..1 or None, reason)."""
    out = {}
    seller, conf = listing.get("seller_type"), listing.get("seller_confidence") or 0
    ai_seller = ((analysis or {}).get("seller") or {}).get("looks_like")
    if seller == "owner":
        out["owner"] = (conf, f"Pārdod īpašnieks (ticamība {conf:.0%})")
    elif seller == "agent":
        out["owner"] = (0.0, f"Aģenta sludinājums (ticamība {conf:.0%})")
    elif ai_seller == "owner":
        out["owner"] = (0.6, "Pēc teksta izskatās, ka pārdod īpašnieks (AI)")
    elif ai_seller in ("agent", "developer"):
        out["owner"] = (0.0, "Pēc teksta izskatās pēc aģenta/attīstītāja (AI)")
    else:
        out["owner"] = (None, "Nav zināms, vai pārdod īpašnieks")

    photo = (analysis or {}).get("photo_quality")
    if page and page.get("page_status") == "ok" and page.get("photo_count") == 0:
        out["photos"] = (1.0, "Sludinājumā nav fotogrāfiju")
    elif photo:
        out["photos"] = ((100 - photo["score"]) / 100, f"Foto kvalitāte {photo['score']}/100")
    else:
        out["photos"] = (None, "Foto vēl nav analizēti")

    text = (analysis or {}).get("text_quality")
    rules = json.loads(page["text_json"]) if page and page.get("text_json") else None
    if text:
        out["text"] = ((100 - text["score"]) / 100, f"Apraksta kvalitāte {text['score']}/100")
    elif rules:
        out["text"] = ((100 - rules["score"]) / 100, f"Apraksta kvalitāte {rules['score']}/100 (pēc noteikumiem)")
    else:
        out["text"] = (None, "Pilns apraksts vēl nav nolasīts")

    age = metrics["days_on_market"]
    fresh = 1.0 if age <= 1 else 0.7 if age <= 3 else 0.4 if age <= 7 else 0.2 if age <= 14 else 0.0
    out["freshness"] = (fresh, f"Sludinājums tirgū {age} d.")

    price = listing.get("price")
    if valuation and valuation.get("status") == "ok" and price:
        gap = price / valuation["estimated_value"] - 1
        frac = 1.0 if abs(gap) >= 0.25 else 0.7 if abs(gap) >= 0.15 else 0.4 if abs(gap) >= 0.08 else 0.0
        if (valuation.get("confidence") or "").lower().startswith("zem"):
            frac *= 0.6
        where = "virs" if gap > 0 else "zem"
        out["price_vs_market"] = (frac, f"Cena {gap:+.0%} {where} PACIK aprēķina")
    else:
        out["price_vs_market"] = (None, "Nav tirgus vērtības aprēķina")

    drop = metrics["price_drop_pct"]
    frac = 1.0 if drop >= 0.10 else 0.7 if drop >= 0.05 else 0.4 if drop > 0 else 0.0
    if metrics["price_reductions"] >= 2:
        frac = min(1.0, frac + 0.3)
    out["price_drops"] = (frac, f"Cena samazināta par {drop:.1%} ({metrics['price_reductions']}x)" if drop
                          else "Cena nav samazināta")

    long_frac = 1.0 if age >= 90 else 0.7 if age >= 60 else 0.4 if age >= 30 else 0.2 if age >= 14 else 0.0
    if metrics["times_relisted"]:
        long_frac = max(long_frac, 0.6)
    out["long_on_market"] = (long_frac, f"Tirgū {age} d." + (
        f", publicēts atkārtoti {metrics['times_relisted']}x" if metrics["times_relisted"] else ""))

    full_text = (page or {}).get("description") or f"{listing.get('title') or ''} {listing.get('description') or ''}"
    phrases = set(classify.urgency_signals(full_text))
    phrases |= {q.lower() for q in (analysis or {}).get("motivation_quotes") or []}
    n = len(phrases)
    out["motivation"] = (1.0 if n >= 2 else 0.6 if n == 1 else 0.0,
                         ("Pārdevējs raksta: " + ", ".join(f"“{p}”" for p in sorted(phrases)[:3])) if n
                         else "Nav norādīta pārdošanas motivācija")
    profile = json.loads(prop["cadastre_json"]) if prop and prop.get("cadastre_json") else None
    if profile and profile.get("status") == "ok":
        gaps = profile.get("mismatches") or []
        out["register"] = (1.0, "; ".join(gaps)) if gaps else (0.0, "Sludinājums atbilst kadastra datiem")
    else:
        out["register"] = (None, "Kadastra dati nav piesaistīti")
    if prop and prop.get("property_type") == "apartment":  # houses and land: criterion does not apply
        from . import segments
        options = json.loads(page["options_json"]) if page and page.get("options_json") else None
        series = segments.series_from(listing.get("description"), options)
        year = ((profile or {}).get("building") or {}).get("year") if (profile or {}).get("status") == "ok" else None
        building = segments.era(series, year)
        if building == "prewar":
            out["era"] = (1.0, "Pirmskara māja" + (f" ({year}. g.)" if year and not series else ""))
        elif building == "stalin":
            out["era"] = (1.0, "Staļina laika māja" + (f" ({year}. g.)" if year and not series else ""))
        elif building:
            out["era"] = (0.0, f"Ēka: {series}" if series else f"Ēka celta {year}. g.")
        else:
            out["era"] = (None, "Mājas sērija nav zināma")
    return out


def score_listing_v2(listing: dict, prop: dict, metrics: dict, valuation: dict | None, page: dict | None,
                     analysis: dict | None, weight: dict | None = None) -> dict:
    weight = weight or DEFAULT_WEIGHTS
    crit = criteria_v2(listing, metrics, valuation, page, analysis, prop)
    earned = available = 0.0
    reasons, missing = [], []
    for name, (frac, text) in crit.items():
        w = float(weight.get(name, 0))
        if frac is None:
            missing.append(CRITERIA_LV[name])
            continue
        available += w
        earned += w * frac
        if w * frac >= 0.5:
            reasons.append({"points": round(w * frac), "reason": text, "signal": name})
    total = sum(float(v) for v in weight.values()) or 100
    score = round(earned / available * 100) if available else 0
    if listing.get("seller_type") == "agent" and (listing.get("seller_confidence") or 0) >= 0.6:
        score = min(score, 20)
        reasons.append({"points": 0, "reason": "Aģenta sludinājums — nav potenciāls pārdevējs", "signal": "agent"})
    outcome = listing.get("contact_outcome")
    if outcome in OUTCOME_ADJUST:
        how, value = OUTCOME_ADJUST[outcome]
        score = min(100, score + value) if how == "add" else min(score, value)
        reasons.append({"points": value if how == "add" else 0,
                        "reason": f"Iepriekšējā saruna: {CONTACT_OUTCOMES[outcome].lower()}", "signal": "contact_outcome"})
    if listing.get("status") == "removed":
        score = min(score, 10)
        reasons.append({"points": 0, "reason": "Sludinājums vairs nav aktīvs", "signal": "removed"})
    if page and page.get("do_not_contact"):
        reasons.append({"points": 0, "reason": "Pārdevējs lūdz aģentiem nezvanīt — nepiedāvāt pakalpojumus",
                        "signal": "do_not_contact"})
    confidence = available / total
    return {
        "score": max(0, min(100, score)),
        "priority": priority(score),
        "band": band_v2(score),
        "reasons": sorted(reasons, key=lambda r: -abs(r["points"])),
        "criteria": {k: {"fraction": None if f is None else round(f, 2), "max": weight.get(k), "reason": t}
                     for k, (f, t) in crit.items()},
        "missing": missing,
        "confidence": round(confidence, 2),
        "confidence_label": "augsta" if confidence >= 0.8 else "vidēja" if confidence >= 0.5 else "zema",
        "data_completeness": round(confidence, 2),
        "do_not_contact": bool(page and page.get("do_not_contact")),
        "model": MODEL_V2,
        "requires_human_review": True,
    }
