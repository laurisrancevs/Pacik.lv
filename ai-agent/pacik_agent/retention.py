"""Delete personal data the agent no longer may keep (privacy policy /privatums, 24 months).

Two rules, run monthly by Cloud Scheduler (POST /internal/retention):

1. A listing whose last activity (last time seen in a source, or the agent's last
   recorded call outcome) is older than 24 months is deleted with its price history.
   Exception: outcome "signed" (a client relationship), as on the website.
2. A PACIK.LV lead whose Firestore submission no longer exists is deleted at once:
   the website removed it (its own 24-month job, or an erasure request), so the
   agent's copy must go too. If Firestore cannot be read, rule 2 is skipped and
   reported, never guessed.

Properties left without listings are deleted. The audit log keeps listing ids and
actions only (no contact data). The DB is vacuumed so deleted rows do not linger
in free pages. Reports contain counts only.
"""
import logging
from datetime import datetime, timedelta, timezone

from .store import Store

logger = logging.getLogger("pacik_agent.retention")

RETENTION = timedelta(days=730)  # 24 months, same as the website


def _delete_listings(store: Store, ids: list[int]):
    with store.tx() as conn:
        for listing_id in ids:
            conn.execute("UPDATE listings SET relisted_from=NULL WHERE relisted_from=?", (listing_id,))
            conn.execute("DELETE FROM price_history WHERE listing_id=?", (listing_id,))
            conn.execute("DELETE FROM crm_actions WHERE listing_id=?", (listing_id,))  # drafts hold contacts
            conn.execute("DELETE FROM crm_links WHERE listing_id=?", (listing_id,))
            conn.execute("DELETE FROM alerts_sent WHERE listing_id=?", (listing_id,))
            conn.execute("DELETE FROM listing_pages WHERE listing_id=?", (listing_id,))
            conn.execute("DELETE FROM listing_events WHERE listing_id=?", (listing_id,))
            conn.execute("DELETE FROM ai_analyses WHERE listing_id=?", (listing_id,))
            conn.execute("DELETE FROM outcome_log WHERE listing_id=?", (listing_id,))
            conn.execute("DELETE FROM listings WHERE id=?", (listing_id,))
        conn.execute("DELETE FROM properties WHERE id NOT IN (SELECT property_id FROM listings)")


def run(store: Store, firestore_db=None, now: datetime | None = None, dry_run: bool = False) -> dict:
    now = now or datetime.now(timezone.utc)
    cutoff = (now - RETENTION).date().isoformat()
    report = {"cutoff": cutoff, "dry_run": dry_run, "expired": 0, "kept_clients": 0,
              "removed_at_source": 0, "firestore_checked": False}

    expired = store.query(
        "SELECT id, contact_outcome FROM listings WHERE MAX(last_seen, COALESCE(substr(contact_outcome_at,1,10),'')) < ?",
        (cutoff,))
    report["kept_clients"] = sum(1 for r in expired if r["contact_outcome"] == "signed")
    to_delete = {r["id"] for r in expired if r["contact_outcome"] != "signed"}
    report["expired"] = len(to_delete)

    pacik = store.query("SELECT id, source_id, contact_outcome FROM listings WHERE source='pacik_submissions'")
    if pacik:
        try:
            db = firestore_db if firestore_db is not None else _firestore()
            gone = [r for r in pacik if r["id"] not in to_delete
                    and not db.collection("submissions").document(r["source_id"]).get().exists]
            report["removed_at_source"] = len(gone)
            to_delete |= {r["id"] for r in gone}
            report["firestore_checked"] = True
        except Exception as err:  # keep data, report; the next run retries
            logger.warning("retention: Firestore check failed: %s", type(err).__name__)
            report["firestore_error"] = type(err).__name__

    if to_delete and not dry_run:
        _delete_listings(store, sorted(to_delete))
        store.audit("default", "retention", "retention_delete", None, {"listings": len(to_delete)})
        with store._lock:
            store.conn.execute("VACUUM")
    report["deleted"] = 0 if dry_run else len(to_delete)
    logger.info("retention report: %s", report)
    return report


def _firestore():
    import os
    from google.cloud import firestore
    return firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "pacik-lv"),
                            database=os.environ.get("FIRESTORE_DATABASE", "pacik-eu"))
