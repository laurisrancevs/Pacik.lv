"""Learning from the agent's own call results (outcome_log).

What it answers: how often sellers answer, agree to a meeting, sign; which advert
traits (score criteria, photo issues) and which call openings go with better results.
Weight changes are only *suggested*: the agent applies them himself (PUT
/api/v1/scoring/weights), and only once there is enough data (MIN_TOTAL calls with a
result, MIN_BUCKET per group). Rates are smoothed ((k+1)/(n+2)) so a handful of calls
cannot swing a weight.
"""
import json
from collections import defaultdict

from .scoring import CRITERIA_LV

MIN_TOTAL = 30
MIN_BUCKET = 8
ANSWERED = {"callback", "interested", "meeting", "not_interested", "has_agent", "signed"}
MEETING = {"meeting", "signed"}
POSITIVE = {"interested", "meeting", "signed"}


def _rate(k: int, n: int) -> float:
    return (k + 1) / (n + 2)


def _stats(items: list[dict]) -> dict:
    n = len(items)
    return {"n": n,
            "answered": round(sum(i["answered"] for i in items) / n, 3) if n else None,
            "positive": round(sum(i["positive"] for i in items) / n, 3) if n else None,
            "meeting": round(sum(i["meeting"] for i in items) / n, 3) if n else None,
            "signed": round(sum(i["signed"] for i in items) / n, 3) if n else None}


def leads_with_results(store, tenant: str) -> list[dict]:
    """One entry per lead: features from its first call, best result reached so far."""
    per: dict[int, dict] = {}
    for row in store.query("SELECT listing_id, outcome, features_json FROM outcome_log WHERE tenant_id=? ORDER BY id",
                           (tenant,)):
        entry = per.setdefault(row["listing_id"], {
            "features": json.loads(row["features_json"] or "{}"), "outcomes": []})
        entry["outcomes"].append(row["outcome"])
    out = []
    for listing_id, entry in per.items():
        results = set(entry["outcomes"]) - {"called", "ignored"}
        if not results:
            continue
        out.append({"listing_id": listing_id, "features": entry["features"],
                    "answered": bool(results & ANSWERED), "positive": bool(results & POSITIVE),
                    "meeting": bool(results & MEETING), "signed": "signed" in results})
    return out


def report(store, tenant: str, weights: dict) -> dict:
    leads = leads_with_results(store, tenant)
    result = {"total": _stats(leads), "min_total": MIN_TOTAL, "by_criterion": {}, "by_photo_issue": {},
              "by_source": {}, "openings": [], "suggestions": [], "status": ""}
    for name, label in CRITERIA_LV.items():
        high = [l for l in leads if ((l["features"].get("criteria") or {}).get(name) or 0) >= 0.5]
        low = [l for l in leads if (l["features"].get("criteria") or {}).get(name) is not None
               and (l["features"]["criteria"][name] or 0) < 0.5]
        result["by_criterion"][name] = {"label": label, "high": _stats(high), "low": _stats(low)}
    codes = defaultdict(list)
    for lead in leads:
        for code in lead["features"].get("photo_issue_codes") or []:
            codes[code].append(lead)
    result["by_photo_issue"] = {code: _stats(items) for code, items in sorted(codes.items())}
    sources = defaultdict(list)
    for lead in leads:
        sources[lead["features"].get("source") or "?"].append(lead)
    result["by_source"] = {k: _stats(v) for k, v in sources.items()}
    openings = defaultdict(list)
    for lead in leads:
        if lead["features"].get("opening_id"):
            openings[lead["features"]["opening_id"]].append(lead)
    result["openings"] = sorted(({"opening_id": k, **_stats(v)} for k, v in openings.items()),
                                key=lambda o: -(o["positive"] or 0))[:20]

    if len(leads) < MIN_TOTAL:
        result["status"] = (f"Nepietiek datu ieteikumiem: {len(leads)} no {MIN_TOTAL} sarunām ar rezultātu. "
                            "Turpini atzīmēt zvanu rezultātus.")
        return result
    for name, block in result["by_criterion"].items():
        high = [l for l in leads if ((l["features"].get("criteria") or {}).get(name) or 0) >= 0.5]
        low = [l for l in leads if (l["features"].get("criteria") or {}).get(name) is not None
               and (l["features"]["criteria"][name] or 0) < 0.5]
        if len(high) < MIN_BUCKET or len(low) < MIN_BUCKET:
            continue
        lift = _rate(sum(l["positive"] for l in high), len(high)) / _rate(sum(l["positive"] for l in low), len(low))
        current = float(weights.get(name, 0))
        suggested = round(max(current * 0.5, min(current * 1.5, current * lift ** 0.5)))
        if abs(suggested - current) >= 2:
            result["suggestions"].append({
                "criterion": name, "label": block["label"], "current": current, "suggested": suggested,
                "why": f"Ja “{block['label']}” izteikts, pozitīvs rezultāts {lift:.1f}x "
                       f"{'biežāk' if lift > 1 else 'retāk'} ({len(high)} pret {len(low)} sarunām)."})
    result["status"] = ("Ir ieteikumi svaru maiņai — apstiprini tos panelī." if result["suggestions"]
                        else "Pašreizējie svari atbilst rezultātiem; izmaiņas nav ieteicamas.")
    return result
