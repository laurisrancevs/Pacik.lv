import csv
import io
import os
from datetime import date
from fastapi import FastAPI, HTTPException
from google.cloud import storage

app = FastAPI(title="PACIK AI Agent")
BUCKET = os.getenv("DATA_BUCKET", "pacik-lv-address-data")
OBJECT = os.getenv("LISTINGS_OBJECT", "agent/authorized_listings.csv")

def rank(row):
    score, reasons = 0, []
    def add(points, reason):
        nonlocal score
        score += points
        reasons.append(reason)
    if row.get("seller_type") == "owner":
        add(25, "Owner declared")
    if row.get("intent") == "sell_soon":
        add(40, "Declared selling intent")
    try:
        days = (date.today() - date.fromisoformat(row.get("first_seen", ""))).days
        if days >= 90:
            add(20, "Listed at least 90 days")
    except ValueError:
        pass
    try:
        old, new = float(row.get("previous_price", "")), float(row.get("price", ""))
        if old > 0 and 0 < new <= old * .9:
            add(25, "Price reduced at least 10%")
    except ValueError:
        pass
    return {"id": row.get("id"), "property_type": row.get("property_type"),
            "area": row.get("area"), "price": row.get("price"),
            "score": min(score, 100), "reasons": reasons}

@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/leads")
def leads():
    try:
        raw = storage.Client().bucket(BUCKET).blob(OBJECT).download_as_bytes()
        rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if not rows.fieldnames or not {"id", "price", "source_authorized"}.issubset(rows.fieldnames):
            raise ValueError("Invalid schema")
        unique = {}
        for row in rows:
            if row.get("source_authorized") == "true" and row.get("id"):
                unique[row["id"]] = rank(row)
        return sorted(unique.values(), key=lambda r: r["score"], reverse=True)[:100]
    except Exception:
        raise HTTPException(503, "Authorized listing feed unavailable")
