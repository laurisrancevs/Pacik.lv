"""Measure coverage, price error and interval coverage using only prior sales."""
import argparse
import json
import sqlite3
from contextlib import closing
from datetime import date
from statistics import median

from property_sales import estimate


def backtest(db, kind, start):
    rows = db.execute(
        "SELECT deal, town, district, purpose, sold, price, area, plot, lat, lon "
        "FROM sales WHERE kind = ? AND sold >= ?", (kind, start),
    ).fetchall()
    errors = []
    within_range = 0
    for deal, town, district, purpose, sold, price, area, plot, lat, lon in rows:
        result = estimate(
            db, kind, town, district, area, plot, purpose, date.fromisoformat(sold),
            exclude=deal, coordinates=(lat, lon) if lat is not None else None,
        )
        if result is None:
            continue
        errors.append(abs(result["estimated_value"] - price) / price)
        within_range += result["estimated_min"] <= price <= result["estimated_max"]

    return {
        "eligible_sales": len(rows),
        "estimated_sales": len(errors),
        "median_absolute_percentage_error": round(100 * median(errors), 2) if errors else None,
        "interval_coverage_percent": round(100 * within_range / len(errors), 2) if errors else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index")
    parser.add_argument("start", type=date.fromisoformat)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.index)) as db:
        print(json.dumps({kind: backtest(db, kind, args.start.isoformat()) for kind in ("house", "land")}))
