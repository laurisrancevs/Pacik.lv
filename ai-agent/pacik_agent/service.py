"""Use cases on top of the store: run an import, score, and build dashboard views."""
import json
import logging
import os
from datetime import date

from . import pipeline, scoring
from .models import CONTACT_OUTCOMES
from .sources import Source
from .store import Store
from .valuation import commission, ensure_valuation

logger = logging.getLogger("pacik_agent")

# The owner has not set his commission yet (docs/PROJECT_STATUS.md); 3% is a stated
# assumption, shown as such in the dashboard and changeable via env.
COMMISSION_RATE = float(os.environ.get("AGENT_COMMISSION_RATE", "0.03"))
COMMISSION_MIN = float(os.environ.get("AGENT_COMMISSION_MIN_EUR", "0"))


class AgentService:
    def __init__(self, store: Store, valuation_client=None, tenant_id: str = "default"):
        self.store = store
        self.valuer = valuation_client
        self.tenant = tenant_id

    # ------------------------------------------------------------ imports
    def run_import(self, source: Source, value: bool = True, today: date | None = None) -> dict:
        today = today or date.today()
        with self.store.tx() as conn:
            run_id = conn.execute(
                "INSERT INTO import_runs (tenant_id, source, started_at) VALUES (?, ?, datetime('now'))",
                (self.tenant, source.info.key)).lastrowid
        stats = {"created": 0, "updated": 0, "skipped": 0, "price_changes": 0, "duplicates": 0,
                 "relisted": 0, "removed": 0, "problems": []}
        touched, seen = set(), {}
        try:
            for rec in source.fetch():
                result = pipeline.ingest(self.store, self.tenant, rec, today)
                stats[result["action"]] += 1
                if result["action"] == "skipped":
                    stats["problems"].append({"source_id": result["source_id"], "problems": result["problems"]})
                    continue
                seen.setdefault(rec.source, set()).add(rec.source_id)
                touched.add(result["listing_id"])
                stats["price_changes"] += int(result.get("price_changed", False))
                stats["duplicates"] += int(bool(result.get("duplicate_of")))
                stats["relisted"] += int(bool(result.get("relisted_from")))
            if source.info.full_snapshot:
                for name, ids in seen.items():
                    stats["removed"] += pipeline.mark_missing_as_removed(self.store, self.tenant, name, ids, today)
            stats["rejected"] = getattr(source, "rejected", [])
            self.rescore(touched, value=value, today=today)
            error = None
        except Exception as err:
            logger.exception("import failed")
            error = str(err)[:500]
            raise
        finally:
            with self.store.tx() as conn:
                conn.execute("UPDATE import_runs SET finished_at=datetime('now'), stats_json=?, error=? WHERE id=?",
                             (json.dumps(stats, ensure_ascii=False, default=str), error, run_id))
        return stats

    # ------------------------------------------------------------ scoring
    def rescore(self, listing_ids=None, value: bool = True, today: date | None = None) -> int:
        if listing_ids is None:
            listing_ids = [r["id"] for r in self.store.query(
                "SELECT id FROM listings WHERE tenant_id=?", (self.tenant,))]
        count = 0
        for listing_id in listing_ids:
            listing = self.store.one("SELECT * FROM listings WHERE id=?", (listing_id,))
            prop = self.store.one("SELECT * FROM properties WHERE id=?", (listing["property_id"],))
            valuation = None
            if value and self.valuer is not None and listing["seller_type"] != "agent":
                valuation = ensure_valuation(self.store, prop["id"], self.valuer)
            elif prop["valuation_json"]:
                valuation = json.loads(prop["valuation_json"])
            metrics = pipeline.listing_metrics(self.store, listing_id, today)
            result = scoring.score_listing(listing, prop, metrics, valuation)
            with self.store.tx() as conn:
                conn.execute("UPDATE listings SET score=?, score_json=?, scored_at=datetime('now') WHERE id=?",
                             (result["score"], json.dumps(result, ensure_ascii=False), listing_id))
            count += 1
        return count

    # ------------------------------------------------------------ views
    def card(self, listing_id: int, today: date | None = None) -> dict | None:
        listing = self.store.one("SELECT * FROM listings WHERE id=? AND tenant_id=?", (listing_id, self.tenant))
        if not listing:
            return None
        prop = self.store.one("SELECT * FROM properties WHERE id=?", (listing["property_id"],))
        valuation = json.loads(prop["valuation_json"]) if prop["valuation_json"] else None
        scored = json.loads(listing["score_json"]) if listing["score_json"] else None
        metrics = pipeline.listing_metrics(self.store, listing_id, today)
        price = listing["price"]
        base_for_commission = price or (valuation or {}).get("estimated_value")
        gap = None
        if valuation and valuation.get("status") == "ok" and price:
            gap = round(price / valuation["estimated_value"] - 1, 4)
        show_contact = bool(listing["contact_allowed"])
        return {
            "id": listing["id"],
            "property_id": prop["id"],
            "source": listing["source"],
            "source_id": listing["source_id"],
            "url": listing["url"],
            "is_demo": bool(listing["is_demo"]),
            "status": listing["status"],
            "title": listing["title"],
            "description": listing["description"],
            "photo_url": listing["photo_url"],
            "property_type": prop["property_type"],
            "address": prop["address"],
            "city": prop["city"],
            "area": prop["area"],
            "land_area": prop["land_area"],
            "rooms": prop["rooms"],
            "floor": prop["floor"],
            "price": price,
            "price_per_m2": round(price / prop["area"]) if price and prop["area"] else None,
            "seller_type": listing["seller_type"],
            "seller_confidence": listing["seller_confidence"],
            "seller_evidence": json.loads(listing["seller_evidence"] or "[]"),
            "declared_intent": listing["declared_intent"],
            "contact": ({"name": listing["contact_name"], "phone": listing["contact_phone"],
                         "email": listing["contact_email"]} if show_contact else None),
            "contact_allowed": show_contact,
            "contact_outcome": listing["contact_outcome"],
            "notes": listing["notes"],
            "valuation": valuation,
            "price_vs_value": gap,
            "commission_eur": commission(base_for_commission, COMMISSION_RATE, COMMISSION_MIN),
            "commission_rate": COMMISSION_RATE,
            "score": listing["score"],
            "priority": scored["priority"] if scored else None,
            "score_reasons": scored["reasons"] if scored else [],
            "data_completeness": scored["data_completeness"] if scored else None,
            "next_action": scoring.next_action(listing, scored, valuation) if scored else None,
            **metrics,
        }

    def leads(self, *, min_score: int = 0, limit: int = 50, property_type: str | None = None,
              include_agents: bool = False, only_price_drops: bool = False, source: str | None = None,
              since: str | None = None, status: str = "active") -> list[dict]:
        sql = ["SELECT l.id FROM listings l JOIN properties p ON p.id=l.property_id WHERE l.tenant_id=?"]
        params: list = [self.tenant]
        if status:
            sql.append("AND l.status=?")
            params.append(status)
        if not include_agents:
            sql.append("AND COALESCE(l.seller_type,'unknown')!='agent'")
        if property_type:
            sql.append("AND p.property_type=?")
            params.append(property_type)
        if source:
            sql.append("AND l.source=?")
            params.append(source)
        if since:
            sql.append("AND l.first_seen>=?")
            params.append(since)
        if min_score:
            sql.append("AND COALESCE(l.score,0)>=?")
            params.append(min_score)
        if only_price_drops:
            sql.append("AND l.id IN (SELECT listing_id FROM price_history GROUP BY listing_id "
                       "HAVING MAX(price) > (SELECT price FROM listings WHERE id=listing_id))")
        # One card per property: the best-scored listing represents the duplicates.
        sql.append("ORDER BY COALESCE(l.score,0) DESC, l.last_seen DESC")
        cards, seen_props = [], set()
        for row in self.store.query(" ".join(sql), params):
            card = self.card(row["id"])
            if card["property_id"] in seen_props:
                continue
            seen_props.add(card["property_id"])
            cards.append(card)
            if len(cards) >= limit:
                break
        return cards

    def dashboard(self) -> dict:
        q = self.store.one
        t = self.tenant
        totals = q("SELECT COUNT(*) AS listings, COUNT(DISTINCT property_id) AS properties, "
                   "SUM(status='active') AS active, SUM(seller_type='owner') AS owners, "
                   "SUM(seller_type='agent') AS agents, SUM(score>=70) AS hot, "
                   "SUM(score>=45 AND score<70) AS warm, SUM(is_demo) AS demo, "
                   "SUM(contact_outcome IS NULL AND score>=45 AND status='active') AS uncontacted "
                   "FROM listings WHERE tenant_id=?", (t,))
        drop_count = len(self.leads(only_price_drops=True, limit=10_000))
        last_runs = self.store.query("SELECT source, started_at, finished_at, stats_json, error FROM import_runs "
                                     "WHERE tenant_id=? ORDER BY id DESC LIMIT 5", (t,))
        for run in last_runs:
            stats = json.loads(run.pop("stats_json") or "{}")
            run["stats"] = {k: v for k, v in stats.items() if not isinstance(v, list)}
        return {"totals": {k: v or 0 for k, v in totals.items()}, "price_drops": drop_count,
                "imports": last_runs, "commission_rate": COMMISSION_RATE}

    def record_outcome(self, listing_id: int, outcome: str, notes: str | None, actor: str) -> dict:
        if outcome not in CONTACT_OUTCOMES:
            raise ValueError("unknown outcome")
        with self.store.tx() as conn:
            updated = conn.execute(
                "UPDATE listings SET contact_outcome=?, contact_outcome_at=datetime('now'), "
                "notes=COALESCE(?, notes) WHERE id=? AND tenant_id=?",
                (outcome, notes, listing_id, self.tenant)).rowcount
        if not updated:
            raise KeyError(listing_id)
        self.store.audit(self.tenant, actor, "contact_outcome", listing_id, {"outcome": outcome})
        self.rescore([listing_id], value=False)
        return self.card(listing_id)

    def set_contact(self, listing_id: int, name: str | None, phone: str, actor: str) -> dict:
        """The agent enters a contact he obtained himself (e.g. from the ss.com listing page)."""
        from .normalize import normalize_phone
        normalized = normalize_phone(phone)
        if not normalized:
            raise ValueError("Nederīgs tālruņa numurs.")
        with self.store.tx() as conn:
            n = conn.execute("UPDATE listings SET contact_name=?, contact_phone=?, contact_allowed=1 "
                             "WHERE id=? AND tenant_id=?", (name or None, normalized, listing_id, self.tenant)).rowcount
        if not n:
            raise KeyError(listing_id)
        self.store.audit(self.tenant, actor, "contact_entered", listing_id, {})
        return self.card(listing_id)
