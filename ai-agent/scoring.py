"""Prototype: rank permitted listing records, without inferring private motivation."""
from dataclasses import dataclass
from math import isfinite

@dataclass(frozen=True)
class Listing:
    source: str
    listing_id: str
    property_type: str
    price: float
    days_active: int = 0
    previous_price: float | None = None
    estimated_value: float | None = None
    seller_type: str = "unknown"
    contact_allowed: bool = False

def score(item: Listing) -> dict:
    if item.property_type not in {"apartment", "house"}:
        raise ValueError("Unsupported property type")
    if not isfinite(item.price) or item.price <= 0 or item.days_active < 0:
        raise ValueError("Invalid listing")
    points = 20
    reasons = []
    if item.seller_type == "owner":
        points += 25
        reasons.append("Declared private seller")
    elif item.seller_type == "agent":
        points -= 20
    if item.days_active >= 60:
        points += 20
        reasons.append("Listed for at least 60 days")
    elif item.days_active >= 30:
        points += 10
        reasons.append("Listed for at least 30 days")
    if item.previous_price and isfinite(item.previous_price) and item.previous_price > item.price:
        reduction = 1 - item.price / item.previous_price
        points += min(25, round(reduction * 250))
        reasons.append("Observed price reduction")
    if item.estimated_value and isfinite(item.estimated_value) and item.estimated_value > 0:
        if item.price > item.estimated_value * 1.15:
            points += 10
            reasons.append("Asking price exceeds estimated value by over 15%")
    return {"source": item.source, "listing_id": item.listing_id,
            "score": max(0, min(100, points)), "reasons": reasons,
            "contact_allowed": item.contact_allowed,
            "requires_human_review": True}

def rank(items: list[Listing]) -> list[dict]:
    unique = {(i.source, i.listing_id): i for i in items}
    return sorted((score(i) for i in unique.values()), key=lambda x: -x["score"])
