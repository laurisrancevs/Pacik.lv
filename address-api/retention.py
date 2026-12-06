"""Delete website leads after the retention period promised in the privacy policy (/privatums).

Policy: a lead that did not become a client is deleted 24 months after the last contact.
"Last contact" is the newest of the submission and its events (sale answer, consultation request).

What is deleted, per expired submission:
- Firestore (database pacik-eu): the submission, its leadEvents and its crmSync record;
- Pipedrive: the lead, only while it is still an unconverted lead not updated within the period.
  A lead converted to a deal is a client relationship and is not touched. Persons are kept,
  because a person may also be linked to deals or newer leads.

Submissions without createdAt (a few early test documents) are counted, never deleted.
Logs carry document ids and counts only, no personal data.
"""
import logging
from datetime import datetime, timedelta, timezone

from crm import CrmError

logger = logging.getLogger("pacik.retention")

RETENTION = timedelta(days=730)  # 24 months
MAX_PER_RUN = 400


def _as_datetime(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        text = str(value).replace("Z", "+00:00").replace(" ", "T", 1)
        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _lead_expired(client, lead_id, cutoff):
    """True when the Pipedrive lead still exists, is unconverted and was last updated before cutoff."""
    try:
        lead = client.call("GET", f"/v1/leads/{lead_id}")
    except CrmError as error:
        if error.status in (404, 410):
            return False  # converted to a deal or already deleted
        raise
    updated = _as_datetime((lead or {}).get("update_time")) or _as_datetime((lead or {}).get("add_time"))
    return bool(lead) and updated is not None and updated < cutoff


def run(db, now=None, client=None, dry_run=False):
    now = now or datetime.now(timezone.utc)
    cutoff = now - RETENTION
    report = {"cutoff": cutoff.isoformat(), "dry_run": dry_run, "checked": 0, "deleted_submissions": 0,
              "deleted_events": 0, "deleted_crm_leads": 0, "kept_recent_activity": 0, "crm_errors": 0}

    expired = list(db.collection("submissions").where("createdAt", "<", cutoff).limit(MAX_PER_RUN).stream())
    for snap in expired:
        report["checked"] += 1
        events = list(db.collection("leadEvents").where("submissionId", "==", snap.id).stream())
        if any((_as_datetime(e.to_dict().get("createdAt")) or now) >= cutoff for e in events):
            report["kept_recent_activity"] += 1
            continue

        sync_ref = db.collection("crmSync").document(snap.id)
        sync = sync_ref.get().to_dict() or {}
        lead_id = sync.get("lead_id")
        if lead_id and client is None:
            report["crm_errors"] += 1  # no Pipedrive token: keep everything, retry next run
            continue
        if lead_id:
            try:
                if _lead_expired(client, lead_id, cutoff):
                    if not dry_run:
                        client.call("DELETE", f"/v1/leads/{lead_id}")
                    report["deleted_crm_leads"] += 1
            except CrmError as error:
                # Keep the Firestore copy so the next run can retry the CRM side.
                logger.warning("Retention: CRM step failed for %s: %s", snap.id, error)
                report["crm_errors"] += 1
                continue

        if not dry_run:
            for event in events:
                db.collection("leadEvents").document(event.id).delete()
            sync_ref.delete()
            db.collection("submissions").document(snap.id).delete()
        report["deleted_events"] += len(events)
        report["deleted_submissions"] += 1
        logger.info("Retention: %s submission %s", "would delete" if dry_run else "deleted", snap.id)

    report["without_created_at"] = sum(
        1 for s in db.collection("submissions").stream() if not s.to_dict().get("createdAt"))
    return report
