"""Retention job tests with an in-memory Firestore and Pipedrive (no network)."""
import operator
from datetime import datetime, timedelta, timezone

import crm
import retention

NOW = datetime(2029, 1, 10, 3, 0, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=800)
RECENT = NOW - timedelta(days=30)
OPS = {"<": operator.lt, "==": operator.eq}


class Snap:
    def __init__(self, doc_id, data):
        self.id, self._data = doc_id, data

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class Doc:
    def __init__(self, store, doc_id):
        self.store, self.id = store, doc_id

    def get(self):
        return Snap(self.id, self.store.get(self.id))

    def delete(self):
        self.store.pop(self.id, None)


class Query:
    def __init__(self, store, filters=(), cap=None):
        self.store, self.filters, self.cap = store, list(filters), cap

    def where(self, field, op, value):
        return Query(self.store, self.filters + [(field, OPS[op], value)], self.cap)

    def limit(self, n):
        return Query(self.store, self.filters, n)

    def stream(self):
        out = [Snap(k, v) for k, v in self.store.items()
               if all(f in v and v[f] is not None and fn(v[f], val) for f, fn, val in self.filters)]
        return out[: self.cap] if self.cap else out

    def document(self, doc_id):
        return Doc(self.store, doc_id)


class FakeDB:
    def __init__(self):
        self.data = {"submissions": {}, "leadEvents": {}, "crmSync": {}}

    def collection(self, name):
        return Query(self.data.setdefault(name, {}))


class FakePipedrive:
    def __init__(self, leads):
        self.leads, self.calls = leads, []

    def call(self, method, path, body=None, params=None):
        self.calls.append((method, path))
        lead_id = path.rsplit("/", 1)[-1]
        if lead_id not in self.leads:
            raise crm.CrmError("not found", status=404)
        if method == "DELETE":
            del self.leads[lead_id]
            return {"id": lead_id}
        return self.leads[lead_id]


def make_db():
    db = FakeDB()
    db.data["submissions"] = {
        "oldNoCrm": {"createdAt": OLD},
        "oldWithLead": {"createdAt": OLD},
        "oldConverted": {"createdAt": OLD},
        "oldButActive": {"createdAt": OLD},
        "recent": {"createdAt": RECENT},
        "legacy": {"address": "x"},
    }
    db.data["leadEvents"] = {
        "e1": {"submissionId": "oldWithLead", "createdAt": OLD},
        "e2": {"submissionId": "oldButActive", "createdAt": RECENT},
    }
    db.data["crmSync"] = {"oldWithLead": {"lead_id": "L1"}, "oldConverted": {"lead_id": "L2"},
                          "oldButActive": {"lead_id": "L3"}}
    return db


def test_deletes_only_expired_leads_and_unconverted_crm_leads():
    db = make_db()
    pipedrive = FakePipedrive({"L1": {"update_time": "2026-11-01T10:00:00.000Z"},
                               "L3": {"update_time": "2026-11-01 10:00:00"}})
    report = retention.run(db, now=NOW, client=pipedrive)
    assert set(db.data["submissions"]) == {"oldButActive", "recent", "legacy"}
    assert set(db.data["leadEvents"]) == {"e2"}
    assert set(db.data["crmSync"]) == {"oldButActive"}
    assert set(pipedrive.leads) == {"L3"}  # L1 deleted; L2 was converted (404) and is untouched
    assert report["deleted_submissions"] == 3 and report["deleted_crm_leads"] == 1
    assert report["kept_recent_activity"] == 1 and report["without_created_at"] == 1


def test_recently_updated_crm_lead_is_kept_in_crm():
    db = make_db()
    pipedrive = FakePipedrive({"L1": {"update_time": RECENT.isoformat()}})
    retention.run(db, now=NOW, client=pipedrive)
    assert "L1" in pipedrive.leads and "oldWithLead" not in db.data["submissions"]


def test_dry_run_changes_nothing():
    db = make_db()
    pipedrive = FakePipedrive({"L1": {"update_time": "2026-11-01T10:00:00Z"}})
    report = retention.run(db, now=NOW, client=pipedrive, dry_run=True)
    assert len(db.data["submissions"]) == 6 and "L1" in pipedrive.leads
    assert report["deleted_submissions"] == 3 and ("DELETE", "/v1/leads/L1") not in pipedrive.calls


def test_crm_failure_or_missing_token_keeps_firestore_copy():
    db = make_db()

    class Down(FakePipedrive):
        def call(self, method, path, body=None, params=None):
            raise crm.CrmError("down", status=500)

    report = retention.run(db, now=NOW, client=Down({}))
    assert "oldWithLead" in db.data["submissions"] and report["crm_errors"] == 2
    report = retention.run(make_db(), now=NOW, client=None)
    assert report["crm_errors"] == 2 and report["deleted_submissions"] == 1
