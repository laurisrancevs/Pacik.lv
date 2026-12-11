"""Push PACIK.LV leads from Firestore into Pipedrive.

Flow: the website saves the lead in Firestore (`submissions`, and later
`leadEvents` for the sale question / consultation request), then calls
POST /api/v1/leads/{submission_id}/sync. The server reads the stored documents
itself (the browser cannot inject CRM data), values the property server-side,
and creates or updates one Pipedrive lead per submission.

Duplicate control:
- `crmSync/{submission_id}` (server-only collection) records the Pipedrive lead,
  person, priority and which events were already sent. It is created in a
  transaction, so two parallel calls cannot create two leads.
- The person is looked up by phone before a new person is created.

The API token is read from Secret Manager (secret `pipedrive-api-token`) or the
PIPEDRIVE_API_TOKEN environment variable. Without a token the sync is a no-op
returning status "crm_disabled", so the site works before the CRM is connected.
"""
import html
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import notify

logger = logging.getLogger("pacik.crm")

PIPEDRIVE_BASE = "https://api.pipedrive.com"
SECRET_NAME = os.environ.get("PIPEDRIVE_SECRET", "pipedrive-api-token")
PROJECT_ID = os.environ.get("GOOGLE_CLOUD_PROJECT", "pacik-lv")
RIGA = ZoneInfo("Europe/Riga")

# Sale-intent answers (exact website texts) -> CRM priority.
PRIORITY_BY_ANSWER = {
    "Vēlos pārdot tuvākajā laikā": "HOT",
    "Apsveru pārdošanu tuvāko 3–6 mēnešu laikā": "WARM",
    "Tikai interesējos": "COLD",
}
PRIORITY_RANK = {None: 0, "COLD": 1, "WARM": 2, "HOT": 3}
# Only fresh submissions may be pushed (limits abuse of the public endpoint).
MAX_SUBMISSION_AGE = timedelta(hours=48)
CREATING_TIMEOUT_S = 120


class CrmError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


# --------------------------------------------------
# TOKEN
# --------------------------------------------------

_token_cache = {"value": None, "checked": 0.0}


def _read_secret():
    """Latest version of the Pipedrive secret, or None when it does not exist yet."""
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    session = AuthorizedSession(credentials)
    url = (f"https://secretmanager.googleapis.com/v1/projects/{PROJECT_ID}/secrets/"
           f"{SECRET_NAME}/versions/latest:access")
    response = session.get(url, timeout=10)
    if response.status_code in (403, 404):
        return None
    response.raise_for_status()
    import base64
    return base64.b64decode(response.json()["payload"]["data"]).decode("utf-8").strip() or None


def api_token():
    """Token from env (local tests) or Secret Manager, re-checked every 5 minutes."""
    env_token = os.environ.get("PIPEDRIVE_API_TOKEN")
    if env_token:
        return env_token
    now = time.time()
    if now - _token_cache["checked"] > 300:
        _token_cache["checked"] = now
        try:
            _token_cache["value"] = _read_secret()
        except Exception:
            logger.exception("Could not read the Pipedrive secret")
            _token_cache["value"] = None
    return _token_cache["value"]


# --------------------------------------------------
# PIPEDRIVE CLIENT
# --------------------------------------------------

class Pipedrive:
    def __init__(self, token, opener=None):
        self.token = token
        self.opener = opener or urllib.request.urlopen
        self._labels = None
        self._activity_type = None

    def call(self, method, path, body=None, params=None):
        url = PIPEDRIVE_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers={
            "x-api-token": self.token, "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with self.opener(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as error:
            # Never log the request headers (token); the path and status are enough.
            raise CrmError(f"Pipedrive {method} {path} -> HTTP {error.code}", status=error.code) from None
        except urllib.error.URLError as error:
            raise CrmError(f"Pipedrive {method} {path} unreachable: {error.reason}") from None
        if not payload.get("success", False):
            raise CrmError(f"Pipedrive {method} {path} failed: {payload.get('error')}")
        return payload.get("data")

    def find_person_by_phone(self, phone):
        data = self.call("GET", "/api/v2/persons/search",
                         params={"term": phone, "fields": "phone", "exact_match": "true", "limit": 1})
        items = (data or {}).get("items") or []
        return items[0]["item"]["id"] if items else None

    def create_person(self, name, phone, email):
        body = {"name": name, "phones": [{"value": phone, "primary": True, "label": "mobile"}]}
        if email:
            body["emails"] = [{"value": email, "primary": True, "label": "work"}]
        return self.call("POST", "/api/v2/persons", body)["id"]

    def label_id(self, priority):
        """Lead label whose name matches HOT / WARM / COLD (case-insensitive), if the account has it."""
        if self._labels is None:
            self._labels = {(label.get("name") or "").strip().upper(): label.get("id")
                            for label in (self.call("GET", "/v1/leadLabels") or [])}
        return self._labels.get(priority)

    def follow_up_type(self):
        """key_string of the 'Follow-up' activity type, else the built-in 'call'."""
        if self._activity_type is None:
            self._activity_type = "call"
            for item in self.call("GET", "/v1/activityTypes") or []:
                if (item.get("name") or "").strip().casefold() == "follow-up" and item.get("active_flag", True):
                    self._activity_type = item.get("key_string") or "call"
                    break
        return self._activity_type

    def create_lead(self, title, person_id, value, label_ids):
        body = {"title": title, "person_id": person_id, "label_ids": label_ids}
        if value:
            body["value"] = {"amount": value, "currency": "EUR"}
        return self.call("POST", "/v1/leads", body)["id"]

    def update_lead(self, lead_id, **fields):
        return self.call("PATCH", f"/v1/leads/{lead_id}", fields)

    def add_note(self, lead_id, content):
        return self.call("POST", "/v1/notes", {"lead_id": lead_id, "content": content})

    def add_activity(self, lead_id, person_id, subject, note):
        return self.call("POST", "/api/v2/activities", {
            "subject": subject, "type": self.follow_up_type(), "lead_id": lead_id,
            "due_date": datetime.now(RIGA).date().isoformat(),
            "participants": [{"person_id": person_id, "primary": True}], "note": note})


# --------------------------------------------------
# LEAD CONTENT
# --------------------------------------------------

def priority_of(events):
    """Latest sale answer decides; a consultation request makes a lead at least WARM."""
    answers = [e for e in events if e.get("type") == "sale_intent" and e.get("sellingTime")]
    answers.sort(key=lambda e: e.get("createdAt") or 0)
    priority = PRIORITY_BY_ANSWER.get(answers[-1]["sellingTime"]) if answers else None
    if any(e.get("type") == "consultation" for e in events) and PRIORITY_RANK[priority] < PRIORITY_RANK["WARM"]:
        priority = "WARM"
    return priority


def is_consultation(submission):
    """Short "Piesakies konsultācijai" form: contacts only, no property data."""
    return submission.get("kind") == "consultation"


def full_address(submission):
    """Building address with the flat number in VZD style: "Brīvības iela 40 - 12, Rīga, LV-1050"."""
    address = submission.get("address") or ""
    flat = str(submission.get("flatNumber") or "").strip()
    if not flat:
        return address
    street, sep, rest = address.partition(",")
    return f"{street} - {flat}{sep}{rest}"


def lead_title(submission, priority):
    # No sale answer yet (and no consultation request): marked unclassified, owner's request 2026-12-11.
    prefix = f"[{priority}] " if priority else "[NEKLASIFICĒTS] "
    if is_consultation(submission):
        who = submission.get("name") or submission.get("phone") or ""
        return f"{prefix}PACIK.LV — Konsultācija, {who}"[:250]
    return f"{prefix}PACIK.LV — {submission.get('propertyType', 'Īpašums')}, {full_address(submission)}"[:250]


def _eur(value):
    return f"{int(round(value)):,}".replace(",", " ") + " €" if isinstance(value, (int, float)) else "—"


def summary_note(submission, valuation, submitted_at):
    rows = [
        ("Avots", "PACIK.LV"),
        ("Iesniegts", submitted_at.astimezone(RIGA).strftime("%Y-%m-%d %H:%M") if submitted_at else "—"),
        ("Vārds", submission.get("name") or "—"),
        ("Tālrunis", submission.get("phone")),
        ("E-pasts", submission.get("email") or "—"),
    ]
    if is_consultation(submission):
        rows.append(("Pieprasījums", "bezmaksas speciālista konsultācija (īpašuma dati nav norādīti)"))
    else:
        rows += _property_rows(submission, valuation)
    rows += attribution_rows(submission)
    rows += [
        ("Piekrišana datu apstrādei", "jā" if submission.get("privacyConsent") else "nav norādīta"),
        ("Piekrišana mārketingam", "jā" if submission.get("marketingConsent") else "nē"),
        ("Piekrišanas versija", submission.get("consentVersion") or "—"),
    ]
    body = "".join(f"<li><b>{html.escape(str(k))}:</b> {html.escape(str(v))}</li>" for k, v in rows)
    return f"<p><b>PACIK.LV pieteikums</b></p><ul>{body}</ul>"


def lead_source(submission):
    """Short source label: "Google Ads", "Google (organiskais)", a UTM source or a referrer host; None if unknown."""
    a = submission.get("attribution") or {}
    if a.get("gclid") or a.get("gbraid") or a.get("wbraid") or (
            (a.get("utm_source") or "").lower() == "google" and (a.get("utm_medium") or "").lower() in ("cpc", "ppc", "paid")):
        return "Google Ads"
    if a.get("utm_source"):
        return " / ".join(x for x in (a.get("utm_source"), a.get("utm_medium")) if x)
    referrer = (a.get("referrer") or "").lower()
    if "google." in referrer:
        return "Google (organiskais)"
    return referrer or None


def attribution_rows(submission):
    a = submission.get("attribution") or {}
    rows = [("Piesaistes avots", lead_source(submission) or "nav zināms (tiešs apmeklējums vai bez sīkdatņu piekrišanas)")]
    for key, label in (("utm_campaign", "Kampaņa"), ("utm_term", "Atslēgvārds"), ("utm_content", "Reklāma"),
                       ("landing", "Ieejas lapa")):
        if a.get(key):
            rows.append((label, a[key]))
    for key in ("gclid", "gbraid", "wbraid"):
        if a.get(key):
            rows.append((f"Google klikšķa ID ({key})", a[key]))
    variant = submission.get("flowVariant")
    if variant in ("A", "B"):
        rows.append(("Vērtēšanas versija (A/B)", variant + (" — kontakti pirms cenas" if variant == "A" else " — cenas diapazons pirms kontaktiem")))
    return rows


def _property_rows(submission, valuation):
    rows = [
        ("Īpašuma tips", submission.get("propertyType")),
        ("Adrese", full_address(submission)),
        ("Pilsēta / pagasts", submission.get("city") or "—"),
        ("Platība", f"{submission.get('area')} m²"),
    ]
    if submission.get("landArea"):
        rows.append(("Zemes platība", f"{submission['landArea']} m²"))
    if submission.get("landType"):
        rows.append(("Zemes veids", submission["landType"]))
    rows.append(("Stāvoklis", submission.get("condition") or "—"))
    if valuation:
        rows += [
            ("Aprēķinātā vērtība", _eur(valuation.get("estimated_value"))),
            ("Diapazons", f"{_eur(valuation.get('estimated_min'))} – {_eur(valuation.get('estimated_max'))}"),
            ("Pārliecība / salīdzināmie", f"{valuation.get('confidence')} / {valuation.get('comparable_count')}"),
        ]
    else:
        rows.append(("Aprēķinātā vērtība", "nav aprēķināta (nepieciešama individuāla pārbaude)"))
    return rows


def event_note(event):
    if event.get("type") == "consultation":
        return "<p><b>Klients pieteica bezmaksas apskati / speciālista konsultāciju.</b></p>"
    answer = event.get("sellingTime") or "—"
    return (f"<p><b>Vai apsver pārdošanu:</b> {html.escape(answer)} "
            f"(prioritāte {PRIORITY_BY_ANSWER.get(answer, '—')})</p>")


# --------------------------------------------------
# SYNC
# --------------------------------------------------

def _as_datetime(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return None


def sync_submission(db, submission_id, value_fn, client=None, now=None):
    """Create or update the Pipedrive lead for one Firestore submission.

    db: google.cloud.firestore.Client; value_fn(submission) -> valuation dict or None.
    Returns a small status dict for the API response (no personal data).
    """
    token = api_token() if client is None else client.token
    if not token:
        return {"status": "crm_disabled"}
    client = client or Pipedrive(token)
    now = now or datetime.now(timezone.utc)

    snapshot = db.collection("submissions").document(submission_id).get()
    if not snapshot.exists:
        return {"status": "not_found"}
    submission = snapshot.to_dict()
    submitted_at = _as_datetime(submission.get("createdAt"))

    events = []
    for doc in db.collection("leadEvents").where("submissionId", "==", submission_id).stream():
        event = doc.to_dict()
        event["_id"] = doc.id
        events.append(event)
    priority = priority_of(events)
    if is_consultation(submission):
        # Value the request itself like a consultation event: at least WARM, with a call activity.
        priority = priority_of(events + [{"type": "consultation"}])
        value_fn = lambda _submission: None  # noqa: E731 - nothing to value without property data

    sync_ref = db.collection("crmSync").document(submission_id)
    state = _claim(db, sync_ref, now, submitted_at)
    if state is None:
        return {"status": "busy"}
    if state == "too_old":
        return {"status": "expired"}

    try:
        if not state.get("lead_id"):
            valuation = value_fn(submission)
            person_id = client.find_person_by_phone(submission["phone"]) or client.create_person(
                submission.get("name") or "PACIK.LV klients", submission["phone"], submission.get("email"))
            label = client.label_id(priority) if priority else None
            lead_id = client.create_lead(lead_title(submission, priority), person_id,
                                         (valuation or {}).get("estimated_value"), [label] if label else [])
            # Persist the lead id at once: a failure after this point must never create a second lead.
            state = {"lead_id": lead_id, "person_id": person_id, "priority": priority, "events": [],
                     "activity": False, "summary_note": False,
                     "estimated_value": (valuation or {}).get("estimated_value")}
            sync_ref.set({**state, "status": "syncing", "updated": now, "created": now})
            state["_valuation"] = valuation
        lead_id, person_id = state["lead_id"], state["person_id"]

        if not state.get("summary_note"):
            valuation = state.pop("_valuation") if "_valuation" in state else value_fn(submission)
            client.add_note(lead_id, summary_note(submission, valuation, submitted_at))
            state["summary_note"] = True
        state.pop("_valuation", None)

        if priority != state.get("priority"):
            label = client.label_id(priority) if priority else None
            client.update_lead(lead_id, title=lead_title(submission, priority), label_ids=[label] if label else [])
            state["priority"] = priority

        sent = set(state.get("events") or [])
        for event in sorted(events, key=lambda e: e.get("createdAt") or now):
            if event["_id"] in sent:
                continue
            client.add_note(lead_id, event_note(event))
            sent.add(event["_id"])
        state["events"] = sorted(sent)

        wants_call = priority in ("HOT", "WARM")
        if wants_call and not state.get("activity"):
            detail = ("Bezmaksas konsultācijas pieprasījums" if is_consultation(submission)
                      else f"{submission.get('propertyType')}, {full_address(submission)}")
            client.add_activity(lead_id, person_id, f"PACIK.LV: sazvanīt klientu ({priority})", detail)
            state["activity"] = True

        if wants_call and state.get("telegram") != priority and PRIORITY_RANK[priority] > PRIORITY_RANK[
                state.get("telegram")]:
            # One alert per step up (WARM, then HOT). A Telegram failure must never break the CRM sync.
            answers = [e.get("sellingTime") for e in events if e.get("type") == "sale_intent" and e.get("sellingTime")]
            try:
                answer = answers[-1] if answers else None
                if any(e.get("type") == "consultation" for e in events):
                    answer = (answer + "; " if answer else "") + "pieteica bezmaksas apskati"
                text = notify.lead_message(submission, priority, state.get("estimated_value"), lead_id, answer)
                if notify.send(text):
                    state["telegram"] = priority
            except Exception:
                logger.exception("Telegram lead alert failed")

        # Every new form gets an instant alert (owner's request 2026-12-11), unless the HOT/WARM alert above
        # already went out. Only for fresh submissions, so re-syncing an old lead never alerts.
        fresh = submitted_at is None or now - submitted_at < timedelta(hours=2)
        if fresh and not state.get("telegram") and not state.get("telegram_new"):
            try:
                text = notify.lead_message(submission, priority, state.get("estimated_value"), lead_id, None)
                if notify.send(text):
                    state["telegram_new"] = True
            except Exception:
                logger.exception("Telegram new-lead alert failed")

        sync_ref.set({**state, "status": "synced", "updated": now}, merge=True)
        return {"status": "synced", "priority": priority}
    except Exception:
        # Release the claim so a later call retries; keep what was already created.
        sync_ref.set({"status": "error", "updated": now}, merge=True)
        raise


def _claim(db, sync_ref, now, submitted_at):
    """Mark the submission as being synced. Returns the stored state, None when another
    call holds it, or "too_old" for a stale submission that was never synced."""
    from google.cloud import firestore

    @firestore.transactional
    def claim(transaction):
        snap = sync_ref.get(transaction=transaction)
        data = snap.to_dict() if snap.exists else None
        if data is None:
            if submitted_at is None or now - submitted_at > MAX_SUBMISSION_AGE:
                return "too_old"
            transaction.set(sync_ref, {"status": "syncing", "updated": now})
            return {}
        updated = _as_datetime(data.get("updated"))
        if data.get("status") == "syncing" and updated and (now - updated).total_seconds() < CREATING_TIMEOUT_S:
            return None
        transaction.set(sync_ref, {"status": "syncing", "updated": now}, merge=True)
        return data

    return claim(db.transaction())
