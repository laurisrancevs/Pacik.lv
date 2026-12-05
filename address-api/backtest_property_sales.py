"""Measure coverage, price error and interval coverage using only prior sales."""
import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from statistics import mean, median

from property_sales import estimate


def summarize(outcomes):
    eligible = len(outcomes)
    estimates = [outcome for outcome in outcomes if outcome is not None]
    count = len(estimates)
    return {
        "eligible_sales": eligible,
        "estimated_sales": count,
        "coverage_percent": round(100 * count / eligible, 2) if eligible else None,
        "median_absolute_percentage_error": (
            round(100 * median(abs(relative) for _, relative, _ in estimates), 2)
            if count else None
        ),
        "mean_absolute_error_eur": (
            round(mean(abs(error) for error, _, _ in estimates), 2) if count else None
        ),
        "median_signed_percentage_error": (
            round(100 * median(relative for _, relative, _ in estimates), 2) if count else None
        ),
        "interval_coverage_percent": (
            round(100 * mean(covered for _, _, covered in estimates), 2) if count else None
        ),
    }


def price_segment(price):
    if price < 25000:
        return "under_25000"
    if price < 75000:
        return "25000_to_74999"
    if price < 150000:
        return "75000_to_149999"
    return "150000_and_above"


def backtest(db, kind, start, end=None):
    rows = db.execute(
        "SELECT deal, town, district, purpose, sold, price, area, plot, lat, lon "
        "FROM sales WHERE kind = ? AND sold >= ? AND (? IS NULL OR sold < ?) "
        "ORDER BY sold, deal", (kind, start, end, end),
    )
    outcomes = []
    by_district = defaultdict(list)
    by_price = defaultdict(list)
    by_purpose = defaultdict(list)
    for deal, town, district, purpose, sold, price, area, plot, lat, lon in rows:
        result = estimate(
            db, kind, town, district, area, plot, purpose, date.fromisoformat(sold),
            exclude=deal, coordinates=(lat, lon) if lat is not None and lon is not None else None,
        )
        outcome = None
        if result is not None:
            error = result["estimated_value"] - price
            covered = result["estimated_min"] <= price <= result["estimated_max"]
            outcome = (error, error / price, covered)

        outcomes.append(outcome)
        by_district[district or "(nav norādīts)"].append(outcome)
        by_price[price_segment(price)].append(outcome)
        by_purpose[purpose].append(outcome)

    return {
        **summarize(outcomes),
        "by_district": {name: summarize(group) for name, group in sorted(by_district.items())},
        "by_price_segment": {name: summarize(group) for name, group in sorted(by_price.items())},
        "by_land_use_code": {name: summarize(group) for name, group in sorted(by_purpose.items())},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index")
    parser.add_argument("start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat, help="Exclusive test window end")
    args = parser.parse_args()
    if args.end is not None and args.end <= args.start:
        parser.error("--end must be after start")
    with closing(sqlite3.connect(args.index)) as db:
        end = args.end.isoformat() if args.end is not None else None
        print(json.dumps({
            kind: backtest(db, kind, args.start.isoformat(), end) for kind in ("house", "land")
        }, ensure_ascii=False))
