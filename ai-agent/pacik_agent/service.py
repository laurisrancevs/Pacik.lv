"""Use cases on top of the store: run an import, score, and build dashboard views."""
import hashlib
import json
import logging
import os
from datetime import date

from . import cadastre, extsources, pipeline, scoring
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
        count, weight = 0, None
        for listing_id in listing_ids:
            listing = self.store.one("SELECT * FROM listings WHERE id=?", (listing_id,))
            prop = self.store.one("SELECT * FROM properties WHERE id=?", (listing["property_id"],))
            valuation = None
            if value and self.valuer is not None and listing["seller_type"] != "agent":
                valuation = ensure_valuation(self.store, prop["id"], self.valuer)
            elif prop["valuation_json"]:
                valuation = json.loads(prop["valuation_json"])
            metrics = pipeline.listing_metrics(self.store, listing_id, today)
            if listing["source"] == "pacik_submissions":
                result = scoring.score_listing(listing, prop, metrics, valuation)
            else:
                if weight is None:
                    weight = scoring.weights(self.store, self.tenant)
                page = self.store.one("SELECT * FROM listing_pages WHERE listing_id=?", (listing_id,))
                analysis = self._latest_ai(listing_id, "listing")
                result = scoring.score_listing_v2(listing, prop, metrics, valuation, page, analysis, weight)
            with self.store.tx() as conn:
                conn.execute("UPDATE listings SET score=?, score_json=?, scored_at=datetime('now') WHERE id=?",
                             (result["score"], json.dumps(result, ensure_ascii=False), listing_id))
            count += 1
        return count

    def _latest_ai(self, listing_id: int, kind: str) -> dict | None:
        row = self.store.one("SELECT result_json, model, created_at, cost_usd FROM ai_analyses WHERE listing_id=? "
                             "AND kind=? AND status='ok' ORDER BY id DESC LIMIT 1", (listing_id, kind))
        if not row:
            return None
        return {**json.loads(row["result_json"]),
                "_meta": {"model": row["model"], "at": row["created_at"], "cost_usd": row["cost_usd"]}}

    # ------------------------------------------------------------ views
    def card(self, listing_id: int, today: date | None = None) -> dict | None:
        listing = self.store.one("SELECT * FROM listings WHERE id=? AND tenant_id=?", (listing_id, self.tenant))
        if not listing:
            return None
        prop = self.store.one("SELECT * FROM properties WHERE id=?", (listing["property_id"],))
        valuation = json.loads(prop["valuation_json"]) if prop["valuation_json"] else None
        scored = json.loads(listing["score_json"]) if listing["score_json"] else None
        metrics = pipeline.listing_metrics(self.store, listing_id, today)
        page = self.store.one("SELECT * FROM listing_pages WHERE listing_id=?", (listing_id,))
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
            "segment": listing["segment"],
            "segment_label": listing["segment_label"],
            "detected_at": listing["detected_at"],
            "published_ts": listing["published_ts"],
            "relisted_from": listing["relisted_from"],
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
            "seller_class": listing["seller_class"],
            "seller_reasons": json.loads(listing["seller_reasons"] or "[]"),
            "seller_class_manual": bool(listing["seller_class_manual"]),
            "declared_intent": listing["declared_intent"],
            "contact": ({"name": listing["contact_name"], "phone": listing["contact_phone"],
                         "email": listing["contact_email"]} if show_contact else None),
            "contact_allowed": show_contact,
            "contact_outcome": listing["contact_outcome"],
            "notes": listing["notes"],
            "valuation": valuation,
            "cadastre": json.loads(prop["cadastre_json"]) if prop["cadastre_json"] else None,
            "links": cadastre.links(listing["url"], _cadastre_nr(prop), prop["address"]),
            "building_card": extsources.for_listing(self.store, [listing_id]).get(extsources.KADASTRAKARTE),
            "price_vs_value": gap,
            "commission_eur": commission(base_for_commission, COMMISSION_RATE, COMMISSION_MIN),
            "commission_rate": COMMISSION_RATE,
            "score": listing["score"],
            "priority": scored["priority"] if scored else None,
            "score_reasons": scored["reasons"] if scored else [],
            "data_completeness": scored["data_completeness"] if scored else None,
            "next_action": scoring.next_action(listing, scored, valuation) if scored else None,
            "score_model": scored.get("model") if scored else None,
            "score_band": scored.get("band") if scored else None,
            "score_confidence": scored.get("confidence_label") if scored else None,
            "score_criteria": scored.get("criteria") if scored else None,
            "score_missing": scored.get("missing") if scored else None,
            "do_not_contact": bool(page and page["do_not_contact"]),
            "do_not_contact_reason": page["do_not_contact_reason"] if page else None,
            "page": None if not page else {
                "status": page["page_status"], "fetched_at": page["fetched_at"], "checks": page["checks"],
                "description": page["description"], "options": json.loads(page["options_json"] or "{}"),
                "date": page["page_date"], "views": page["views"], "photo_count": page["photo_count"],
                "text_rules": json.loads(page["text_json"]) if page["text_json"] else None},
            "events": self.store.query("SELECT at, kind FROM listing_events WHERE listing_id=? ORDER BY id",
                                       (listing_id,)),
            "analysis": self._latest_ai(listing_id, "listing"),
            "strategy": self._latest_ai(listing_id, "strategy"),
            **metrics,
        }

    def leads(self, *, min_score: int = 0, limit: int = 50, property_type: str | None = None,
              include_agents: bool = False, only_price_drops: bool = False, source: str | None = None,
              since: str | None = None, status: str = "active", callable_only: bool = False,
              max_segment: int | None = None, detected_since: str | None = None, seller: str | None = None,
              order: str = "score", seller_class: str | None = None) -> list[dict]:
        """callable_only: leave out adverts whose seller asks agents not to call, and ignored leads.

        max_segment: owner's priority tiers 1..n (segments.py); detected_since: UTC ISO time;
        seller: owner|agent|unknown; order: score | newest.
        """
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
        if max_segment:
            sql.append("AND COALESCE(l.segment,6)<=?")
            params.append(max_segment)
        if detected_since:
            sql.append("AND l.detected_at>=?")
            params.append(detected_since)
        if seller:
            sql.append("AND COALESCE(l.seller_type,'unknown')=?")
            params.append(seller)
        if seller_class:
            sql.append("AND l.seller_class=?")
            params.append(seller_class)
        if callable_only:
            sql.append("AND COALESCE(l.contact_outcome,'') NOT IN ('ignored','signed','has_agent','not_interested') "
                       "AND l.id NOT IN (SELECT listing_id FROM listing_pages WHERE do_not_contact=1)")
        if min_score:
            sql.append("AND COALESCE(l.score,0)>=?")
            params.append(min_score)
        if only_price_drops:
            sql.append("AND l.id IN (SELECT listing_id FROM price_history GROUP BY listing_id "
                       "HAVING MAX(price) > (SELECT price FROM listings WHERE id=listing_id))")
        # One card per property: the best-scored listing represents the duplicates.
        sql.append("ORDER BY l.detected_at DESC, l.id DESC" if order == "newest"
                   else "ORDER BY COALESCE(l.score,0) DESC, CASE l.seller_class WHEN 'OWNER_CONFIRMED' THEN 0 "
                        "WHEN 'OWNER_LIKELY' THEN 1 ELSE 2 END, COALESCE(l.segment,6), l.last_seen DESC")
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
                   "SUM(seller_type='agent') AS agents, SUM(score>=65) AS hot, "
                   "SUM(score>=50 AND score<65) AS warm, SUM(is_demo) AS demo, "
                   "SUM(contact_outcome IS NULL AND score>=50 AND status='active') AS uncontacted "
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
        self._log_outcome(listing_id, outcome, actor)
        self.rescore([listing_id], value=False)
        return self.card(listing_id)

    def _log_outcome(self, listing_id: int, outcome: str, actor: str):
        """Snapshot of what the agent knew when the call happened: the material for learning."""
        listing = self.store.one("SELECT source, score, score_json, seller_type, seller_class FROM listings WHERE id=?",
                                 (listing_id,))
        scored = json.loads(listing["score_json"]) if listing["score_json"] else {}
        analysis = self._latest_ai(listing_id, "listing") or {}
        strategy = self._latest_ai(listing_id, "strategy") or {}
        features = {
            "source": listing["source"], "score": listing["score"], "model": scored.get("model"),
            "seller_type": listing["seller_type"], "seller_class": listing["seller_class"],
            "criteria": {k: v.get("fraction") for k, v in (scored.get("criteria") or {}).items()},
            "photo_issue_codes": (analysis.get("photo_quality") or {}).get("issue_codes") or [],
            "photo_score": (analysis.get("photo_quality") or {}).get("score"),
            "opening_id": hashlib.sha256((strategy.get("opening") or "").encode()).hexdigest()[:12]
            if strategy.get("opening") else None,
        }
        with self.store.tx() as conn:
            conn.execute("INSERT INTO outcome_log (tenant_id, listing_id, outcome, at, actor, features_json) "
                         "VALUES (?,?,?, datetime('now'), ?, ?)",
                         (self.tenant, listing_id, outcome, actor, json.dumps(features, ensure_ascii=False)))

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


def _cadastre_nr(prop) -> str | None:
    """Most specific cadastre number known for the property (flat, else building, else parcel)."""
    if not prop["cadastre_json"]:
        return None
    p = json.loads(prop["cadastre_json"])
    for key in ("flat", "building", "parcel"):
        if (p.get(key) or {}).get("nr"):
            return p[key]["nr"]
    return None
