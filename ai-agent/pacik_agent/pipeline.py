"""Ingest listing observations: deduplicate, keep price history, detect relisting.

Definitions (shown to the agent in the dashboard as well):
- *Listing*: one advert in one source (source + source_id).
- *Property*: one real object. Listings from different sources, or the same
  property re-posted under a new id, are linked to one property.
- *Removed*: a full-snapshot source no longer shows the listing. This does NOT
  mean sold.
- *Relisted*: a new listing for a property whose earlier listing in the same
  source was removed or went stale.
"""
import json
from datetime import date, datetime, timedelta, timezone

from . import classify
from .extsources import TIRGUSDATI, for_listing
from .models import ListingRecord
from .normalize import PROPERTY_TYPES, normalize_address, normalize_phone, normalize_type, street_and_number
from .store import Store, iso

AREA_TOLERANCE = 0.03
STALE_AFTER_DAYS = 14  # a listing not seen for this long counts as gone when a new copy appears


def address_key(address: str, city: str) -> str:
    norm = normalize_address(address)
    city_norm = normalize_address(city)
    base = street_and_number(norm)
    if city_norm and city_norm not in base:
        base = f"{base} | {city_norm}"
    return base


def _areas_match(a, b) -> bool:
    if a is None or b is None:
        return True
    if a <= 0 or b <= 0:
        return False
    return abs(a - b) / max(a, b) <= AREA_TOLERANCE


def _same_if_known(a, b) -> bool:
    return a is None or b is None or a == b


def safe_url(value: str | None) -> str | None:
    """Only plain web links are stored (blocks javascript: and data: links in the dashboard)."""
    value = (value or "").strip()
    return value if value.lower().startswith(("https://", "http://")) and len(value) <= 2000 else None


def find_property(store: Store, tenant_id: str, rec: ListingRecord, key: str) -> dict | None:
    if not key.strip(" |"):
        return None
    candidates = store.query(
        "SELECT * FROM properties WHERE tenant_id=? AND property_type=? AND address_key=?",
        (tenant_id, rec.property_type, key),
    )
    for prop in candidates:
        if rec.property_type == "land":
            if _areas_match(prop["land_area"] or prop["area"], rec.land_area or rec.area):
                return prop
            continue
        if (_areas_match(prop["area"], rec.area) and _same_if_known(prop["rooms"], rec.rooms)
                and _same_if_known(prop["floor"], rec.floor)):
            return prop
    return None


def validate(rec: ListingRecord) -> list[str]:
    problems = []
    rec.property_type = normalize_type(rec.property_type) or rec.property_type
    if rec.property_type not in PROPERTY_TYPES:
        problems.append(f"nezināms īpašuma tips: {rec.property_type!r}")
    if not rec.source or not rec.source_id:
        problems.append("trūkst avota vai sludinājuma ID")
    if rec.price is not None and not (100 <= rec.price <= 50_000_000):
        problems.append(f"neticama cena: {rec.price}")
    if rec.area is not None and not (1 <= rec.area <= 1_000_000):
        problems.append(f"neticama platība: {rec.area}")
    if not rec.address and not rec.city:
        problems.append("nav adreses")
    return problems


def ingest(store: Store, tenant_id: str, rec: ListingRecord, today: date | None = None) -> dict:
    """Store one observation. Returns {"action": created|updated|skipped, ...}."""
    problems = validate(rec)
    if problems:
        return {"action": "skipped", "source_id": rec.source_id, "problems": problems}

    observed = rec.observed_at or today or date.today()
    if not rec.contact_allowed:
        rec.contact_name = rec.contact_phone = rec.contact_email = None
    if not rec.photo_allowed:
        rec.photo_url = None
    rec.url, rec.photo_url = safe_url(rec.url), safe_url(rec.photo_url)
    phone = normalize_phone(rec.contact_phone)

    existing = store.one(
        "SELECT * FROM listings WHERE tenant_id=? AND source=? AND source_id=?",
        (tenant_id, rec.source, rec.source_id),
    )
    if existing:
        return _update_listing(store, tenant_id, existing, rec, observed, phone)

    key = address_key(rec.address, rec.city)
    prop = find_property(store, tenant_id, rec, key)
    with store.tx() as conn:
        if prop is None:
            cur = conn.execute(
                "INSERT INTO properties (tenant_id, property_type, address, address_norm, address_key, city, "
                "area, rooms, floor, land_area, land_type, condition, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tenant_id, rec.property_type, rec.address, normalize_address(rec.address), key, rec.city,
                 rec.area, rec.rooms, rec.floor, rec.land_area, rec.land_type, rec.condition, iso(observed)),
            )
            property_id = cur.lastrowid
            duplicate_of = []
        else:
            property_id = prop["id"]
            # Fill gaps in the property from the new observation.
            conn.execute(
                "UPDATE properties SET area=COALESCE(area,?), rooms=COALESCE(rooms,?), floor=COALESCE(floor,?), "
                "land_area=COALESCE(land_area,?), land_type=COALESCE(land_type,?), condition=COALESCE(condition,?) "
                "WHERE id=?",
                (rec.area, rec.rooms, rec.floor, rec.land_area, rec.land_type, rec.condition, property_id),
            )
            duplicate_of = [r["id"] for r in conn.execute(
                "SELECT id FROM listings WHERE property_id=? AND status='active'", (property_id,)).fetchall()]

        relisted_from = None
        if prop is not None:
            stale_before = iso(observed - timedelta(days=STALE_AFTER_DAYS))
            row = conn.execute(
                "SELECT id FROM listings WHERE property_id=? AND source=? AND (status='removed' OR last_seen < ?) "
                "ORDER BY last_seen DESC LIMIT 1",
                (property_id, rec.source, stale_before),
            ).fetchone()
            relisted_from = row["id"] if row else None

        first_seen = min(filter(None, [rec.published_at, observed]))
        cur = conn.execute(
            "INSERT INTO listings (tenant_id, property_id, source, source_id, url, title, description, price, "
            "photo_url, seller_type_declared, contact_name, contact_phone, contact_email, contact_allowed, "
            "declared_intent, published_at, first_seen, last_seen, relisted_from, is_demo, detected_at, "
            "published_ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tenant_id, property_id, rec.source, rec.source_id, rec.url, rec.title, rec.description, rec.price,
             rec.photo_url, rec.seller_type_declared, rec.contact_name, phone, rec.contact_email,
             int(rec.contact_allowed), rec.declared_intent, iso(rec.published_at), iso(first_seen),
             iso(observed), relisted_from, int(rec.is_demo),
             datetime.now(timezone.utc).isoformat(timespec="seconds"), rec.published_ts),
        )
        listing_id = cur.lastrowid
        if rec.price is not None:
            conn.execute("INSERT INTO price_history (listing_id, observed_at, price) VALUES (?,?,?)",
                         (listing_id, iso(observed), rec.price))
    reclassify_seller(store, tenant_id, listing_id)
    from . import segments
    segments.assign(store, tenant_id, [listing_id])
    return {"action": "created", "listing_id": listing_id, "property_id": property_id,
            "duplicate_of": duplicate_of, "relisted_from": relisted_from}


def _update_listing(store, tenant_id, existing, rec, observed, phone) -> dict:
    listing_id = existing["id"]
    price_changed = rec.price is not None and existing["price"] != rec.price
    reactivated = existing["status"] != "active"
    with store.tx() as conn:
        conn.execute(
            "UPDATE listings SET last_seen=MAX(last_seen, ?), status='active', price=COALESCE(?, price), "
            "title=COALESCE(NULLIF(?, ''), title), description=COALESCE(NULLIF(?, ''), description), "
            "url=COALESCE(?, url), photo_url=COALESCE(?, photo_url), "
            "contact_phone=COALESCE(?, contact_phone), contact_name=COALESCE(?, contact_name), "
            "contact_email=COALESCE(?, contact_email), contact_allowed=MAX(contact_allowed, ?), "
            "declared_intent=COALESCE(?, declared_intent) WHERE id=?",
            (iso(observed), rec.price, rec.title, rec.description, rec.url, rec.photo_url, phone,
             rec.contact_name, rec.contact_email, int(rec.contact_allowed), rec.declared_intent, listing_id),
        )
        if price_changed:
            conn.execute("INSERT INTO price_history (listing_id, observed_at, price) VALUES (?,?,?)",
                         (listing_id, iso(observed), rec.price))
        conn.execute(
            "UPDATE properties SET area=COALESCE(area,?), rooms=COALESCE(rooms,?), floor=COALESCE(floor,?), "
            "land_area=COALESCE(land_area,?), land_type=COALESCE(land_type,?), condition=COALESCE(condition,?) "
            "WHERE id=?",
            (rec.area, rec.rooms, rec.floor, rec.land_area, rec.land_type, rec.condition, existing["property_id"]))
    if rec.description or rec.title or phone:
        reclassify_seller(store, tenant_id, listing_id)
    return {"action": "updated", "listing_id": listing_id, "price_changed": price_changed,
            "reactivated": reactivated}


def mark_missing_as_removed(store: Store, tenant_id: str, source: str, seen_ids: set[str], observed: date) -> int:
    """For sources that deliver a full snapshot: listings absent from it are 'removed' (not sold)."""
    active = store.query("SELECT id, source_id FROM listings WHERE tenant_id=? AND source=? AND status='active'",
                         (tenant_id, source))
    gone = [row["id"] for row in active if row["source_id"] not in seen_ids]
    with store.tx() as conn:
        conn.executemany("UPDATE listings SET status='removed' WHERE id=?", [(i,) for i in gone])
    return len(gone)


def reclassify_seller(store: Store, tenant_id: str, listing_id: int):
    row = store.one("SELECT * FROM listings WHERE id=?", (listing_id,))
    phone_count = 0
    if row["contact_phone"]:
        phone_count = store.one(
            "SELECT COUNT(DISTINCT property_id) AS n FROM listings WHERE tenant_id=? AND contact_phone=? "
            "AND status='active'", (tenant_id, row["contact_phone"]))["n"]
    if row["source"] == "ss_com":  # page signals, agencies, text and AI together (sellers.py)
        from . import sellers
        sellers.apply(store, tenant_id, listing_id)
        return
    if row["source"] == "pacik_submissions":
        result = {"seller_type": "owner", "confidence": 0.9,
                  "evidence": ["Īpašnieks pats aizpildīja PACIK.LV vērtējumu"]}
    else:
        page = store.one("SELECT description FROM listing_pages WHERE listing_id=? AND page_status='ok'", (listing_id,))
        text = page["description"] if page and page["description"] else row["description"] or ""
        result = classify.classify_seller(f"{row['title'] or ''} {text}", row["seller_type_declared"], phone_count)
    with store.tx() as conn:
        conn.execute("UPDATE listings SET seller_type=?, seller_confidence=?, seller_evidence=? WHERE id=?",
                     (result["seller_type"], result["confidence"],
                      json.dumps(result["evidence"], ensure_ascii=False), listing_id))


# ------------------------------------------------------------------ metrics

def listing_chain(store: Store, listing_id: int) -> list[dict]:
    """The listing and the earlier listings it was relisted from (oldest first)."""
    chain, current, seen = [], listing_id, set()
    while current and current not in seen:
        seen.add(current)
        row = store.one("SELECT * FROM listings WHERE id=?", (current,))
        if not row:
            break
        chain.append(row)
        current = row["relisted_from"]
    return list(reversed(chain))


def listing_metrics(store: Store, listing_id: int, today: date | None = None) -> dict:
    today = today or date.today()
    chain = listing_chain(store, listing_id)
    current = chain[-1]
    ids = [row["id"] for row in chain]
    marks = ",".join("?" * len(ids))
    history = store.query(
        f"SELECT observed_at, price, listing_id FROM price_history WHERE listing_id IN ({marks}) "
        "ORDER BY observed_at, id", ids)
    first_seen = date.fromisoformat(min(row["first_seen"] for row in chain))
    last_seen = date.fromisoformat(current["last_seen"])
    end = today if current["status"] == "active" else last_seen
    prices = [row["price"] for row in history]
    reductions = sum(1 for a, b in zip(prices, prices[1:]) if b < a)
    peak = max(prices) if prices else None
    price = current["price"]
    drop_pct = (1 - price / peak) if (peak and price and price < peak) else 0.0
    others = store.query(
        "SELECT id, source, source_id, url, price, status FROM listings WHERE property_id=? AND id NOT IN "
        f"({marks})", [current["property_id"], *ids])
    # tirgusdati.lv saw the same advert before this agent did: use its earlier start and price path
    ext = for_listing(store, ids).get(TIRGUSDATI)
    history_source = "agent"
    if ext and ext.get("first_seen"):
        ext_first = date.fromisoformat(ext["first_seen"][:10])
        if ext_first < first_seen:
            first_seen, history_source = ext_first, "tirgusdati"
        if (ext.get("peak_price") or 0) > (peak or 0):
            peak, history_source = ext["peak_price"], "tirgusdati"
            drop_pct = (1 - price / peak) if (price and price < peak) else 0.0
        if (ext.get("price_reductions") or 0) > reductions:
            reductions, history_source = ext["price_reductions"], "tirgusdati"
    return {
        "days_on_market": max(0, (end - first_seen).days),
        "first_seen": first_seen.isoformat(),
        "price_history": history,
        "price_reductions": reductions,
        "peak_price": peak,
        "price_drop_pct": round(drop_pct, 4),
        "history_source": history_source,
        "external_history": ext,
        "times_relisted": len(chain) - 1,
        "earlier_agency": any(row["seller_type"] == "agent" for row in chain[:-1]),
        "other_listings": others,
    }
