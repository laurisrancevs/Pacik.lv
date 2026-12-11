"""CRM sync tests with in-memory Firestore and Pipedrive fakes (no network, no real CRM)."""
from datetime import datetime, timedelta, timezone

import pytest

import crm
import notify

REAL_SEND = notify.send

NOW = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)


# --------------------------------------------------
# FAKES
# --------------------------------------------------

class Snap:
    def __init__(self, doc_id, data):
        self.id, self._data = doc_id, data

    @property
    def exists(self):
        return self._data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class DocRef:
    def __init__(self, store, doc_id):
        self.store, self.id = store, doc_id

    def get(self, transaction=None):
        return Snap(self.id, self.store.get(self.id))

    def set(self, data, merge=False):
        self.store[self.id] = {**(self.store.get(self.id) or {}), **data} if merge else dict(data)


class Query:
    def __init__(self, store, field, value):
        self.store, self.field, self.value = store, field, value

    def stream(self):
        return [Snap(k, v) for k, v in self.store.items() if v.get(self.field) == self.value]


class Collection:
    def __init__(self, store):
        self.store = store

    def document(self, doc_id):
        return DocRef(self.store, doc_id)

    def where(self, field, op, value):
        return Query(self.store, field, value)


class FakeDB:
    def __init__(self):
        self.data = {"submissions": {}, "leadEvents": {}, "crmSync": {}}

    def collection(self, name):
        return Collection(self.data.setdefault(name, {}))


class FakePipedrive(crm.Pipedrive):
    def __init__(self, labels=("HOT", "WARM", "COLD"), existing_person=None, fail_on=None):
        super().__init__("test-token", opener=self._forbidden)
        self.calls = []
        self.labels = {name: f"label-{name.lower()}" for name in labels}
        self.existing_person = existing_person
        self.fail_on = fail_on

    @staticmethod
    def _forbidden(*args, **kwargs):
        raise AssertionError("network access in tests")

    def call(self, method, path, body=None, params=None):
        self.calls.append((method, path, body))
        if self.fail_on and self.fail_on in path:
            raise crm.CrmError(f"Pipedrive {method} {path} -> HTTP 500")
        if path == "/api/v2/persons/search":
            return {"items": [{"item": {"id": self.existing_person}}] if self.existing_person else []}
        if path == "/api/v2/persons":
            return {"id": 501}
        if path == "/v1/leadLabels":
            return [{"id": v, "name": k.title()} for k, v in self.labels.items()]
        if path == "/v1/activityTypes":
            return [{"name": "Aukstais zvans", "key_string": "aukstais_zvans"},
                    {"name": "Follow-up", "key_string": "follow_up", "active_flag": True}]
        if path == "/v1/leads" and method == "POST":
            return {"id": "lead-uuid-1"}
        return {}

    def paths(self, method=None):
        return [p for m, p, _ in self.calls if method in (None, m)]


SUBMISSION = {"address": "Liepu iela 3, Valmiera, LV-4201", "propertyType": "Privātmāja", "area": 120,
              "landArea": 1500, "condition": "Labs", "phone": "+37120000000", "name": "Testa Klients",
              "email": None, "city": "Valmiera", "privacyConsent": True, "marketingConsent": False,
              "consentVersion": "2026-12-05", "createdAt": NOW - timedelta(minutes=5), "source": "PACIK.LV"}
VALUATION = {"estimated_value": 128000, "estimated_min": 101000, "estimated_max": 155000,
             "confidence": "high", "comparable_count": 25}


@pytest.fixture(autouse=True)
def telegram(monkeypatch):
    """Capture Telegram alerts instead of sending them (no secrets, no network)."""
    sent = []
    monkeypatch.setattr(notify, "send", lambda text: sent.append(text) or True)
    return sent


@pytest.fixture()
def db(monkeypatch):
    def claim(db_, sync_ref, now, submitted_at):  # same logic as crm._claim, without a transaction
        data = sync_ref.get().to_dict()
        if data is None:
            if submitted_at is None or now - submitted_at > crm.MAX_SUBMISSION_AGE:
                return "too_old"
            sync_ref.set({"status": "syncing", "updated": now})
            return {}
        if data.get("status") == "syncing" and (now - data["updated"]).total_seconds() < crm.CREATING_TIMEOUT_S:
            return None
        sync_ref.set({"status": "syncing", "updated": now}, merge=True)
        return data

    monkeypatch.setattr(crm, "_claim", claim)
    fake = FakeDB()
    fake.data["submissions"]["sub1234567890"] = dict(SUBMISSION)
    return fake


def sync(db, client, now=NOW, valuation=VALUATION):
    return crm.sync_submission(db, "sub1234567890", lambda s: valuation, client=client, now=now)


def add_event(db, event_id, **event):
    db.data["leadEvents"][event_id] = {"submissionId": "sub1234567890", **event}


# --------------------------------------------------
# TESTS
# --------------------------------------------------

def test_disabled_without_token(db, monkeypatch):
    monkeypatch.delenv("PIPEDRIVE_API_TOKEN", raising=False)
    monkeypatch.setattr(crm, "_read_secret", lambda: None)
    crm._token_cache.update(value=None, checked=0.0)
    assert crm.sync_submission(db, "sub1234567890", lambda s: VALUATION) == {"status": "crm_disabled"}


def test_first_sync_creates_person_lead_and_note(db):
    pd = FakePipedrive()
    assert sync(db, pd) == {"status": "synced", "priority": None}
    lead = next(body for m, p, body in pd.calls if p == "/v1/leads")
    assert lead["title"] == "[NEKLASIFICĒTS] PACIK.LV — Privātmāja, Liepu iela 3, Valmiera, LV-4201"
    assert lead["person_id"] == 501 and lead["value"] == {"amount": 128000, "currency": "EUR"}
    note = next(body for m, p, body in pd.calls if p == "/v1/notes")
    assert note["lead_id"] == "lead-uuid-1"
    assert "+37120000000" in note["content"] and "128 000 €" in note["content"] and "1500 m²" in note["content"]
    assert "/api/v2/activities" not in pd.paths()  # no sale answer yet: no call task
    assert db.data["crmSync"]["sub1234567890"]["lead_id"] == "lead-uuid-1"


def test_repeat_sync_does_not_duplicate(db):
    sync(db, FakePipedrive())
    pd = FakePipedrive()
    assert sync(db, pd, now=NOW + timedelta(minutes=5))["status"] == "synced"
    assert pd.paths("POST") == []  # nothing new to send


def test_existing_person_is_reused(db):
    pd = FakePipedrive(existing_person=77)
    sync(db, pd)
    assert "/api/v2/persons" not in pd.paths("POST")
    assert next(body for m, p, body in pd.calls if p == "/v1/leads")["person_id"] == 77


def test_sale_answer_sets_priority_label_note_and_activity(db):
    sync(db, FakePipedrive())
    add_event(db, "ev1", type="sale_intent", sellingTime="Vēlos pārdot tuvākajā laikā", createdAt=NOW)
    pd = FakePipedrive()
    assert sync(db, pd, now=NOW + timedelta(minutes=5)) == {"status": "synced", "priority": "HOT"}
    patch = next(body for m, p, body in pd.calls if m == "PATCH")
    assert patch["title"].startswith("[HOT] ") and patch["label_ids"] == ["label-hot"]
    note = next(body for m, p, body in pd.calls if p == "/v1/notes")
    assert "Vēlos pārdot tuvākajā laikā" in note["content"]
    activity = next(body for m, p, body in pd.calls if p == "/api/v2/activities")
    assert activity["type"] == "follow_up" and activity["lead_id"] == "lead-uuid-1"
    assert activity["participants"] == [{"person_id": 501, "primary": True}]
    # A later identical call adds nothing.
    again = FakePipedrive()
    sync(db, again, now=NOW + timedelta(minutes=10))
    assert again.paths("POST") == [] and again.paths("PATCH") == []


def test_cold_answer_has_no_activity_and_consultation_upgrades_to_warm(db):
    add_event(db, "ev1", type="sale_intent", sellingTime="Tikai interesējos", createdAt=NOW)
    pd = FakePipedrive()
    assert sync(db, pd)["priority"] == "COLD"
    assert "/api/v2/activities" not in pd.paths()
    add_event(db, "ev2", type="consultation", createdAt=NOW + timedelta(minutes=1))
    pd2 = FakePipedrive()
    assert sync(db, pd2, now=NOW + timedelta(minutes=5))["priority"] == "WARM"
    assert "/api/v2/activities" in pd2.paths("POST")


def test_missing_labels_fall_back_to_title(db):
    add_event(db, "ev1", type="sale_intent", sellingTime="Apsveru pārdošanu tuvāko 3–6 mēnešu laikā", createdAt=NOW)
    pd = FakePipedrive(labels=())
    sync(db, pd)
    lead = next(body for m, p, body in pd.calls if p == "/v1/leads")
    assert lead["title"].startswith("[WARM] ") and lead["label_ids"] == []


def test_no_valuation_still_creates_lead(db):
    pd = FakePipedrive()
    sync(db, pd, valuation=None)
    lead = next(body for m, p, body in pd.calls if p == "/v1/leads")
    assert "value" not in lead
    assert "nav aprēķināta" in next(body for m, p, body in pd.calls if p == "/v1/notes")["content"]


def test_note_failure_after_lead_never_duplicates_lead(db):
    with pytest.raises(crm.CrmError):
        sync(db, FakePipedrive(fail_on="/v1/notes"))
    assert db.data["crmSync"]["sub1234567890"]["status"] == "error"
    pd = FakePipedrive()
    sync(db, pd, now=NOW + timedelta(minutes=1))
    assert "/v1/leads" not in pd.paths("POST")
    assert "/v1/notes" in pd.paths("POST")


def test_old_or_missing_submission(db):
    db.data["submissions"]["sub1234567890"]["createdAt"] = NOW - timedelta(days=3)
    assert sync(db, FakePipedrive())["status"] == "expired"
    assert crm.sync_submission(db, "missing0000000", lambda s: None, client=FakePipedrive(), now=NOW) == {"status": "not_found"}


def test_parallel_call_is_busy(db):
    db.data["crmSync"]["sub1234567890"] = {"status": "syncing", "updated": NOW - timedelta(seconds=10)}
    assert sync(db, FakePipedrive())["status"] == "busy"


def test_note_escapes_html(db):
    db.data["submissions"]["sub1234567890"]["name"] = "<script>alert(1)</script>"
    pd = FakePipedrive()
    sync(db, pd)
    content = next(body for m, p, body in pd.calls if p == "/v1/notes")["content"]
    assert "<script>" not in content and "&lt;script&gt;" in content


def test_split_address_and_endpoint_validation():
    import app as pacik
    from fastapi.testclient import TestClient
    assert pacik.split_address("Brīvības iela 100, Rīga, LV-1050") == ("Brīvības iela 100", "Rīga")
    assert pacik.split_address('"Riņņi", Vecates pag., Valmieras nov., LV-4211') == ('"Riņņi"', "Vecates pag.")
    pacik._rate_buckets.clear()
    assert TestClient(pacik.app).post("/api/v1/leads/bad!id/sync").status_code == 422


def test_short_consultation_form_creates_warm_lead_with_call(db):
    db.data["submissions"]["sub1234567890"] = {
        "kind": "consultation", "name": "Anna", "phone": "+37129999999", "email": "anna@example.lv",
        "privacyConsent": True, "marketingConsent": False, "consentVersion": "2026-12-06",
        "createdAt": NOW - timedelta(minutes=1), "source": "PACIK.LV"}
    pd = FakePipedrive()
    valued = []
    result = crm.sync_submission(db, "sub1234567890", lambda s: valued.append(s) or VALUATION, client=pd, now=NOW)
    assert result == {"status": "synced", "priority": "WARM"}
    assert valued == []  # no property data: never valued
    lead = next(body for m, p, body in pd.calls if p == "/v1/leads")
    assert lead["title"] == "[WARM] PACIK.LV — Konsultācija, Anna" and "value" not in lead
    note = next(body for m, p, body in pd.calls if p == "/v1/notes")["content"]
    assert "bezmaksas speciālista konsultācija" in note and "anna@example.lv" in note
    assert "Platība" not in note and "Aprēķinātā vērtība" not in note
    activity = next(body for m, p, body in pd.calls if p == "/api/v2/activities")
    assert "konsultācijas" in str(activity)
    again = FakePipedrive()
    crm.sync_submission(db, "sub1234567890", lambda s: None, client=again, now=NOW + timedelta(minutes=5))
    assert again.paths("POST") == [] and again.paths("PATCH") == []


def test_full_address_adds_flat_number():
    assert crm.full_address({"address": "Brīvības iela 40, Rīga, LV-1050", "flatNumber": "12"}) == \
        "Brīvības iela 40 - 12, Rīga, LV-1050"
    assert crm.full_address({"address": "Brīvības iela 40, Rīga, LV-1050", "flatNumber": None}) == \
        "Brīvības iela 40, Rīga, LV-1050"
    assert crm.full_address({"address": "Meža iela 5", "flatNumber": "3A"}) == "Meža iela 5 - 3A"


def test_telegram_alert_once_per_step_without_contact_data(db, telegram):
    sync(db, FakePipedrive())
    assert len(telegram) == 1 and "Jauns pieteikums" in telegram[0]  # every new form alerts at once
    assert "vēl nav atbildējis" in telegram[0]
    sync(db, FakePipedrive(), now=NOW + timedelta(minutes=2))
    assert len(telegram) == 1  # repeat call: no second new-lead alert
    add_event(db, "ev1", type="sale_intent", sellingTime="Apsveru pārdošanu tuvāko 3–6 mēnešu laikā", createdAt=NOW)
    sync(db, FakePipedrive(), now=NOW + timedelta(minutes=5))
    assert len(telegram) == 2 and "SILTS" in telegram[1]
    sync(db, FakePipedrive(), now=NOW + timedelta(minutes=10))
    assert len(telegram) == 2  # repeat call: no second alert
    add_event(db, "ev2", type="sale_intent", sellingTime="Vēlos pārdot tuvākajā laikā",
              createdAt=NOW + timedelta(minutes=11))
    sync(db, FakePipedrive(), now=NOW + timedelta(minutes=15))
    assert len(telegram) == 3 and "KARSTS" in telegram[2]
    text = telegram[2]
    assert "Liepu iela 3, Valmiera" in text and "128 000 €" in text and "lead-uuid-1" in text
    assert "Vēlos pārdot tuvākajā laikā" in text
    for alert in telegram:
        for private in ("Testa Klients", "+37120000000", "20000000"):
            assert private not in alert


def test_new_lead_alert_skipped_when_hot_alert_sent_and_for_old_leads(db, telegram):
    add_event(db, "ev1", type="sale_intent", sellingTime="Vēlos pārdot tuvākajā laikā", createdAt=NOW)
    sync(db, FakePipedrive())
    assert len(telegram) == 1 and "KARSTS" in telegram[0]  # one alert, not two


def test_no_new_lead_alert_for_old_submission(db, telegram):
    sync(db, FakePipedrive(), now=NOW + timedelta(hours=3))
    assert telegram == []


def test_telegram_failure_does_not_break_sync(db, monkeypatch):
    def boom(text):
        raise OSError("telegram down")
    monkeypatch.setattr(notify, "send", boom)
    add_event(db, "ev1", type="sale_intent", sellingTime="Vēlos pārdot tuvākajā laikā", createdAt=NOW)
    assert sync(db, FakePipedrive())["status"] == "synced"
    assert not db.data["crmSync"]["sub1234567890"].get("telegram")  # retried on the next sync


def test_notify_is_noop_without_secrets(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr(notify, "_cache", {"value": None, "checked": 0.0})
    monkeypatch.setattr(notify, "_secret", lambda name: None)
    assert REAL_SEND("x", opener=lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))) is False


def test_attribution_goes_to_note_and_alert(db, telegram):
    db.data["submissions"]["sub1234567890"]["attribution"] = {
        "utm_source": "google", "utm_medium": "cpc", "utm_campaign": "riga-dzivokli", "utm_term": "pārdot dzīvokli",
        "gclid": "Cj0KCQiA1234567890abc", "landing": "/"}
    add_event(db, "ev1", type="sale_intent", sellingTime="Vēlos pārdot tuvākajā laikā", createdAt=NOW)
    pd = FakePipedrive()
    sync(db, pd)
    note = next(body for m, p, body in pd.calls if p == "/v1/notes")["content"]
    assert "Google Ads" in note and "riga-dzivokli" in note and "Cj0KCQiA1234567890abc" in note
    assert "Avots: Google Ads (riga-dzivokli" in telegram[0]
    assert "Cj0KCQiA" not in telegram[0]  # click id stays in the CRM


def test_lead_source_labels():
    assert crm.lead_source({}) is None
    assert crm.lead_source({"attribution": {"referrer": "www.google.com"}}) == "Google (organiskais)"
    assert crm.lead_source({"attribution": {"utm_source": "facebook", "utm_medium": "social"}}) == "facebook / social"
