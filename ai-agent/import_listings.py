"""Import listings from an authorized export; no scraping or outreach."""
import argparse
import csv
import json
from scoring import Listing, rank

def load(path):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("authorized_source", "").lower() != "true":
                continue
            if row.get("property_type") not in {"apartment", "house"}:
                continue
            yield Listing(
                source=row["source"], listing_id=row["listing_id"],
                property_type=row["property_type"], price=float(row["price"]),
                days_active=int(row.get("days_active") or 0),
                previous_price=float(row["previous_price"]) if row.get("previous_price") else None,
                estimated_value=float(row["estimated_value"]) if row.get("estimated_value") else None,
                seller_type=row.get("seller_type") or "unknown",
                contact_allowed=row.get("contact_allowed", "").lower() == "true",
            )

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()
    items = [i for i in load(args.input) if i.seller_type != "agent"]
    print(json.dumps(rank(items)[:max(0,args.limit)], ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
