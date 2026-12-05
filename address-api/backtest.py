"""Time-based accuracy backtest for the production apartment valuation.

Runs the real `/valuation` function from app.py against historical VZD apartment
sales. For each test sale only deals registered strictly before its date are
visible, and "today" is set to the sale date, so there is no look-ahead leakage.

Usage (data files downloaded from gs://pacik-lv-address-data):
    python backtest.py --data DIR [--start 2025-11-01] [--end 2026-10-31]
                       [--sample 2000] [--seed 42] [--out results.csv]

DIR must contain aw_eka.csv, buildings.db and tg_darijumi_01012016-31102026.csv.
Not part of the deployed service (the Dockerfile copies files explicitly).
"""
import argparse
import bisect
import csv
import json
import random
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

from fastapi import HTTPException

import app as pacik

HISTORICAL_FILE = "tg_darijumi_01012016-31102026.csv"


def load_addresses(path):
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    coords, coords_no_post = {}, {}
    by_prefix = defaultdict(list)
    for row in rows:
        std = (row.get("STD", "") or "").casefold().strip()
        if not std:
            continue
        by_prefix[std.split(",")[0]].append(row)
        try:
            x = float(str(row.get("KOORD_X", "")).strip().replace(" ", "").replace(",", "."))
            y = float(str(row.get("KOORD_Y", "")).strip().replace(" ", "").replace(",", "."))
        except ValueError:
            continue
        coords[std] = (x, y)
        coords_no_post[std.split(", lv-")[0]] = (x, y)
    return rows, by_prefix, coords, coords_no_post


def load_deals(path):
    """Same eligibility filter as app.py lifespan(); keeps extra fields for evaluation."""
    with open(path, encoding="utf-8-sig", newline="") as fh:
        counts = Counter(row["DeaId"] for row in csv.DictReader(fh))
    deals = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row["ObjType"] != "Dz" or not row["DeaId"] or counts[row["DeaId"]] != 1
                    or row["FlatCount"] != "1" or row["PregShareParts"] != "1"
                    or row["PregNrOfShares"] != "1"):
                continue
            try:
                deal_date = datetime.strptime(row["DeaDate"][:10], "%Y-%m-%d").date()
            except ValueError:
                continue
            deals.append((deal_date, row, {
                "Adreses standartpieraksts_DTG": row["Std"],
                "Darījuma summa_DTG": row["DeaAmount"],
                "Dzīvokļa platība_DTG": row["FlatTotalArea"],
                "Darījuma datums_DTG": row.get("DeaDate", ""),
                "Dzīvojamo telpu skaits_DTG": "",
                "Zemākais stāvs_DTG": row.get("PregFloorMin", ""),
                "(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E": row.get("BuiExploitYear", ""),
                "(B) Ārsienu un karkasu materiāls(saraksts)_DTG_Z_E": row.get("MaterialKind", ""),
            }))
    deals.sort(key=lambda d: d[0])
    return deals


def num(value):
    try:
        return float(str(value).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None


def price_band(price):
    if price < 50_000:
        return "<50k"
    if price < 100_000:
        return "50-100k"
    if price < 200_000:
        return "100-200k"
    return ">=200k"


def summarize(rows):
    answered = [r for r in rows if r["estimate"] is not None]
    out = {"test_deals": len(rows), "answered": len(answered),
           "coverage_pct": round(100 * len(answered) / len(rows), 1) if rows else 0.0}
    if answered:
        ape = [abs(r["estimate"] - r["price"]) / r["price"] for r in answered]
        signed = [(r["estimate"] - r["price"]) / r["price"] for r in answered]
        out.update({
            "MdAPE_pct": round(100 * statistics.median(ape), 1),
            "mean_APE_pct": round(100 * statistics.mean(ape), 1),
            "MAE_eur": round(statistics.mean(abs(r["estimate"] - r["price"]) for r in answered)),
            "median_bias_pct": round(100 * statistics.median(signed), 1),
            "within_10pct": round(100 * sum(a <= 0.10 for a in ape) / len(ape), 1),
            "within_20pct": round(100 * sum(a <= 0.20 for a in ape) / len(ape), 1),
            "actual_in_range_pct": round(100 * sum(r["min"] <= r["price"] <= r["max"] for r in answered) / len(answered), 1),
        })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--start", default="2025-11-01")
    ap.add_argument("--end", default="2026-10-31")
    ap.add_argument("--sample", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    data = Path(args.data)
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)

    t0 = time.time()
    addresses, by_prefix, coords, coords_no_post = load_addresses(data / "aw_eka.csv")
    deals = load_deals(data / HISTORICAL_FILE)
    print(f"loaded {len(addresses)} addresses, {len(deals)} eligible deals in {time.time()-t0:.0f}s", flush=True)

    pacik.BUILDINGS_DB_PATH = str(data / "buildings.db")
    pacik.CADASTRE_DB_PATH = str(data / "missing-cadastre.db")  # metadata only; not used in the price
    pacik.address_coordinates = coords
    pacik.address_coordinates_without_postcode = coords_no_post
    pacik.ss_listings = []
    pacik.cadastre_features = {}

    dates = [d[0] for d in deals]
    train_rows = [d[2] for d in deals]
    # Leak-free: valuation() only reads index quarters that ended before the as-of quarter.
    if hasattr(pacik, "build_price_index"):
        pacik.price_index = pacik.build_price_index(train_rows)
    window = [d for d in deals if start <= d[0] <= end]
    excluded = Counter()
    candidates = []
    for deal_date, raw, _ in window:
        price, area = num(raw["DeaAmount"]), num(raw["FlatTotalArea"])
        if not price or not area or price <= 0 or area <= 0:
            excluded["missing_price_or_area"] += 1
            continue
        if not 300 <= price / area <= 10000:
            excluded["price_per_m2_outside_300_10000"] += 1
            continue
        candidates.append((deal_date, raw, price, area))
    random.Random(args.seed).shuffle(candidates)
    test = candidates[: args.sample]
    print(f"test window {start}..{end}: {len(window)} deals, {len(candidates)} usable, sampled {len(test)}; excluded {dict(excluded)}", flush=True)

    results = []
    for i, (deal_date, raw, price, area) in enumerate(test, 1):
        std = raw["Std"]
        q = std.split(" - ")[0].split(",")[0].strip()
        city = (raw.get("ArCity") or "").strip() or std.split(",")[1].strip()

        class AsOf(date):
            @classmethod
            def today(cls):
                return deal_date

        pacik.date = AsOf
        pacik.transactions = train_rows[: bisect.bisect_left(dates, deal_date)]
        pacik.addresses = by_prefix.get(q.casefold(), [])
        rec = {"date": deal_date.isoformat(), "address": std, "city": city, "area": area,
               "price": price, "band": price_band(price), "riga": city == "Rīga",
               "estimate": None, "min": None, "max": None, "confidence": None,
               "comparables": None, "error_code": None}
        try:
            res = pacik.valuation(q=q, area=area, city=city, property_type="Dzīvoklis")
            rec.update(estimate=res["estimated_value"], min=res["estimated_min"], max=res["estimated_max"],
                       confidence=res["confidence"], comparables=res["comparable_count"])
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": str(exc.detail)}
            rec["error_code"] = detail.get("code", str(exc.status_code))
        results.append(rec)
        if i % 100 == 0:
            print(f"{i}/{len(test)} done, {time.time()-t0:.0f}s", flush=True)

    report = {
        "method": "production valuation() from app.py, as-of each sale date, comparables strictly earlier",
        "window": [args.start, args.end], "seed": args.seed,
        "excluded_from_test": dict(excluded),
        "no_estimate_reasons": dict(Counter(r["error_code"] for r in results if r["estimate"] is None)),
        "overall": summarize(results),
        "by_region": {k: summarize([r for r in results if ("Rīga" if r["riga"] else "outside Rīga") == k])
                      for k in ("Rīga", "outside Rīga")},
        "by_price_band": {b: summarize([r for r in results if r["band"] == b])
                          for b in ("<50k", "50-100k", "100-200k", ">=200k")},
        "by_confidence": {c: summarize([r for r in results if r["confidence"] == c])
                          for c in ("high", "medium", "low")},
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(results[0].keys()))
            writer.writeheader()
            writer.writerows(results)
        with open(Path(args.out).with_suffix(".json"), "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    sys.exit(main())
