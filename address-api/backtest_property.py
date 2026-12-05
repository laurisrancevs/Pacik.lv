"""Time-based backtest for the house and land models (property_models.py).

For each sampled test sale the model sees only sales registered strictly before
its date (and "today" = sale date). The target location is the sale's own VZD
coordinate, as the API uses the coordinate of the selected address.

Usage:
    python backtest_property.py --data DIR [--start 2025-11-01] [--end 2026-10-31] [--sample 1500]
"""
import argparse
import json
import random
import statistics
import time
from datetime import date
from pathlib import Path

import property_models as pm

FILES = {
    "zvb": "zvb_darijumi_01012016-31102026.csv",
    "zvb_coords": "zvb_koordinatas_01012016-31102026.csv",
    "zv": "zv_darijumi_01012016-31102016 (1).csv",
    "zv_coords": "zv_vertibu_zonas_un_koordinatas_01012016-31102026.csv",
}


def summarize(rows):
    answered = [r for r in rows if r["estimate"] is not None]
    out = {"test_sales": len(rows), "answered": len(answered),
           "coverage_pct": round(100 * len(answered) / len(rows), 1) if rows else 0.0}
    if answered:
        ape = [abs(r["estimate"] - r["price"]) / r["price"] for r in answered]
        signed = [(r["estimate"] - r["price"]) / r["price"] for r in answered]
        out.update({
            "MdAPE_pct": round(100 * statistics.median(ape), 1),
            "median_bias_pct": round(100 * statistics.median(signed), 1),
            "MAE_eur": round(statistics.mean(abs(r["estimate"] - r["price"]) for r in answered)),
            "within_20pct": round(100 * sum(a <= 0.20 for a in ape) / len(ape), 1),
            "actual_in_range_pct": round(100 * sum(r["low"] <= r["price"] <= r["high"] for r in answered) / len(answered), 1),
        })
    return out


def run(name, sales, value_fn, start, end, sample, seed):
    test = [s for s in sales if start <= s["date"] <= end]
    random.Random(seed).shuffle(test)
    test = test[:sample]
    rows = []
    for s in test:
        res = value_fn(s)
        est = res["estimated_value"] if res else None
        rng = res["range_percent"] if res else 0
        rows.append({"price": s["price"], "estimate": est, "low": est * (1 - rng) if est else None,
                     "high": est * (1 + rng) if est else None, "confidence": res["confidence"] if res else None,
                     "region": s["region"], "segment": s["segment"]})
    report = {"overall": summarize(rows),
              "by_region": {r: summarize([x for x in rows if x["region"] == r]) for r in ("riga", "other")},
              "by_confidence": {c: summarize([x for x in rows if x["confidence"] == c]) for c in ("high", "medium", "low")}}
    if name == "land":
        report["by_land_group"] = {g: summarize([x for x in rows if x["segment"] == g]) for g in pm.LAND_GROUPS}
    return report, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--start", default="2025-11-01")
    ap.add_argument("--end", default="2026-10-31")
    ap.add_argument("--sample", type=int, default=1500)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-building-attrs", action="store_true", help="ignore target year/wear (houses)")
    args = ap.parse_args()
    data = Path(args.data)
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)

    t0 = time.time()
    with open(data / "aw_eka.csv", encoding="utf-8-sig", newline="") as a:
        address_latlon = pm.load_address_latlon(a)
    with open(data / FILES["zvb"], encoding="utf-8-sig", newline="") as d, open(data / FILES["zvb_coords"], encoding="utf-8-sig", newline="") as c:
        houses = pm.load_house_sales(d, c, address_latlon)
    with open(data / FILES["zv"], encoding="utf-8-sig", newline="") as d, open(data / FILES["zv_coords"], encoding="utf-8-sig", newline="") as c:
        land = pm.load_land_sales(d, c)
    print(f"loaded {len(houses)} house sales, {len(land)} land sales in {time.time()-t0:.0f}s", flush=True)

    house_model, land_model = pm.HouseModel(houses), pm.LandModel(land)
    report = {}
    use_attrs = not args.no_building_attrs
    report["houses"], _ = run("houses", houses, lambda s: house_model.value(
        s["lat"], s["lon"], s["area"], s["land_area"], s["date"],
        year=s["year"] if use_attrs else None, wear=s["wear"] if use_attrs else None),
        start, end, args.sample, args.seed)
    print("houses done", round(time.time() - t0), "s", flush=True)
    report["land"], _ = run("land", land, lambda s: land_model.value(s["lat"], s["lon"], s["segment"], s["area"], s["date"]),
                            start, end, args.sample, args.seed)
    report["meta"] = {"window": [args.start, args.end], "sample_per_type": args.sample, "seed": args.seed,
                      "house_sales": len(houses), "land_sales": len(land)}
    print(json.dumps(report, ensure_ascii=False, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
