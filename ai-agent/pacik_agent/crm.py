"""Pipedrive for the agent: duplicate check, drafts, approval, follow-up activities.

Rules (owner, CLAUDE.md §7):
- Nothing is written to Pipedrive without the agent's approval of that exact draft.
- AGENT_CRM_MODE=test (default): reads are real (duplicate checks), writes are
  simulated: the approved draft is stored with the exact payload that *would* be
  sent. AGENT_CRM_MODE=live sends it.
- Duplicate control, in order: this agent's own links (crm_links) → the website's
  sync record in Firestore (crmSync/{submission id}) → person by exact phone →
  open lead whose title contains the address. A draft is refused when a lead exists.
- Token: Secret Manager `pipedrive-api-token` (shared with the website), never logged.

Same Pipedrive conventions as the website sync (address-api/crm.py): title prefix
[HOT]/[WARM]/[COLD], lead label of that name if present, value in EUR.
"""
import base64
import html
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

from .store import Store

logger = logging.getLogger("pacik_agent.crm")
BASE = "https://api.pipedrive.com"
SECRET = os.environ.get("PIPEDRIVE_SECRET", "pipedrive-api-token")
PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "pacik-lv")
_cache = {"token": None, "checked": 0.0}

# Activity types the owner has in Pipedrive (CLAUDE.md §7); fall back to "call".
ACTIVITY_FOR = {"cold": "Aukstais zvans", "callback": "Atkārtots zvans", "follow_up": "Follow-up"}


class CrmError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def mode() -> str:
    return "live" if os.environ.get("AGENT_CRM_MODE", "test").strip().lower() == "live" else "test"


def api_token() -> str | None:
    if os.environ.get("PIPEDRIVE_API_TOKEN"):
        return os.environ["PIPEDRIVE_API_TOKEN"].strip()
    if time.time() - _cache["checked"] > 300:
        _cache["checked"] = time.time()
        try:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession
            credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            resp = AuthorizedSession(credentials).get(
                f"https://secretmanager.googleapis.com/v1/projects/{PROJECT}/secrets/{SECRET}/versions/latest:access",
                timeout=10)
            _cache["token"] = None if resp.status_code in (403, 404) else (
                base64.b64decode(resp.json()["payload"]["data"]).decode().strip() or None)
        except Exception as err:
            logger.warning("pipedrive secret unreadable: %s", type(err).__name__)
            _cache["token"] = None
    return _cache["token"]


class Pipedrive:
    def __init__(self, token: str, opener=None):
        self.token = token
        self.opener = opener or urllib.request.urlopen
        self._labels = None
        self._types = None

    def call(self, method, path, body=None, params=None):
        url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
        request = urllib.request.Request(
            url, data=json.dumps(body).encode() if body is not None else None, method=method,
            headers={"x-api-token": self.token, "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with self.opener(request, timeout=20) as resp:
                payload = json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as err:
            raise CrmError(f"Pipedrive {method} {path} -> HTTP {err.code}", err.code) from None
        except urllib.error.URLError as err:
            raise CrmError(f"Pipedrive {method} {path} unreachable: {err.reason}") from None
        if not payload.get("success", False):
            raise CrmError(f"Pipedrive {method} {path} failed: {payload.get('error')}")
        return payload.get("data")

    # ---- reads
    def find_person_by_phone(self, phone):
        data = self.call("GET", "/api/v2/persons/search",
                         params={"term": phone, "fields": "phone", "exact_match": "true", "limit": 1})
        items = (data or {}).get("items") or []
        return items[0]["item"] if items else None

    def find_leads(self, term):
        if len(term or "") < 3:
            return []
        data = self.call("GET", "/api/v2/leads/search", params={"term": term, "fields": "title", "limit": 5})
        return [i["item"] for i in (data or {}).get("items") or []]

    def label_id(self, name):
        if self._labels is None:
            self._labels = {(l.get("name") or "").strip().upper(): l.get("id")
                            for l in (self.call("GET", "/v1/leadLabels") or [])}
        return self._labels.get((name or "").upper())

    def activity_type(self, wanted: str) -> str:
        if self._types is None:
            self._types = {(t.get("name") or "").strip().casefold(): t.get("key_string")
                           for t in (self.call("GET", "/v1/activityTypes") or []) if t.get("active_flag", True)}
        return self._types.get(wanted.casefold()) or self._types.get("follow-up") or "call"

    # ---- writes (only from execute())
    def create_person(self, name, phone, email=None):
        body = {"name": name, "phones": [{"value": phone, "primary": True, "label": "mobile"}]}
        if email:
            body["emails"] = [{"value": email, "primary": True, "label": "work"}]
        return self.call("POST", "/api/v2/persons", body)["id"]

    def create_lead(self, title, person_id, value, label_ids):
        body = {"title": title, "person_id": person_id, "label_ids": label_ids}
        if value:
            body["value"] = {"amount": round(value), "currency": "EUR"}
        return self.call("POST", "/v1/leads", body)["id"]

    def add_note(self, lead_id, content):
        return self.call("POST", "/v1/notes", {"lead_id": lead_id, "content": content})

    def add_activity(self, lead_id, person_id, subject, type_key, due, note):
        body = {"subject": subject, "type": type_key, "lead_id": lead_id, "due_date": due, "note": note}
        if person_id:
            body["participants"] = [{"person_id": person_id, "primary": True}]
        return self.call("POST", "/api/v2/activities", body)


# ------------------------------------------------------------ duplicate check

def _firestore_sync(source_id: str, db=None) -> dict | None:
    try:
        if db is None:
            from google.cloud import firestore
            db = firestore.Client(project=PROJECT, database=os.environ.get("FIRESTORE_DATABASE", "pacik-eu"))
        snap = db.collection("crmSync").document(source_id).get()
        return snap.to_dict() if snap.exists else None
    except Exception as err:
        logger.warning("crmSync read failed: %s", type(err).__name__)
        return None


def street_part(address: str) -> str:
    return (address or "").split(",")[0].strip()


def lookup(store: Store, card: dict, client: Pipedrive | None, firestore_db=None) -> dict:
    """Where (if anywhere) this lead already is in the CRM. Reads only."""
    link = store.one("SELECT * FROM crm_links WHERE listing_id=?", (card["id"],))
    if link and not (link["simulated"] and mode() == "live"):  # test-mode links do not block live mode
        return {"in_crm": True, "via": "agent", "lead_id": link["lead_id"], "person_id": link["person_id"],
                "simulated": bool(link["simulated"])}
    if card["source"] == "pacik_submissions":
        sync = _firestore_sync(card["source_id"], firestore_db)
        if sync and sync.get("lead_id"):
            return {"in_crm": True, "via": "website_sync", "lead_id": sync["lead_id"],
                    "person_id": sync.get("person_id")}
    if client is None:
        return {"in_crm": None, "via": None, "message": "Pipedrive nav pieslēgts — dublikātus nevar pārbaudīt."}
    person = None
    phone = (card.get("contact") or {}).get("phone")
    if phone:
        person = client.find_person_by_phone(phone)
    street = street_part(card.get("address"))
    leads = [l for l in client.find_leads(street) if street.casefold() in (l.get("title") or "").casefold()]
    if leads:
        return {"in_crm": True, "via": "lead_by_address", "lead_id": leads[0]["id"],
                "person_id": (person or {}).get("id"), "lead_title": leads[0].get("title")}
    return {"in_crm": False, "via": None, "person_id": (person or {}).get("id"),
            "person_name": (person or {}).get("name")}


# ------------------------------------------------------------ drafts

def build_draft(card: dict, existing_person_id=None, due: date | None = None, note: str | None = None) -> dict:
    priority = card.get("priority") or "COLD"
    contact = card.get("contact") or {}
    kind = {"apartment": "Dzīvoklis", "house": "Māja", "land": "Zeme"}.get(card["property_type"], "")
    source = {"ss_com": "ss.com", "pacik_submissions": "PACIK.LV"}.get(card["source"], card["source"])
    valuation = card.get("valuation") or {}
    value = valuation.get("estimated_value") if valuation.get("status") == "ok" else card.get("price")
    if card.get("contact_outcome") == "callback":
        activity, subject = ACTIVITY_FOR["callback"], "Atkārtots zvans"
    elif card["source"] == "pacik_submissions":
        activity, subject = ACTIVITY_FOR["follow_up"], "Sazvanīt PACIK.LV klientu"
    else:
        activity, subject = ACTIVITY_FOR["cold"], "Aukstais zvans īpašniekam"
    rows = [
        ("Avots", f"{source} (PACIK AI Agent)"), ("Saite", card.get("url") or "—"),
        ("Īpašums", f"{kind}, {card.get('address') or card.get('city')}"),
        ("Platība", f"{card.get('area') or '—'} m²" + (f", zeme {card['land_area']} m²" if card.get("land_area") else "")),
        ("Istabas / stāvs", f"{card.get('rooms') or '—'} / {card.get('floor') or '—'}"),
        ("Sludinājuma cena", f"{card['price']:,.0f} EUR".replace(",", " ") if card.get("price") else "—"),
        ("PACIK vērtējums", (f"{valuation['estimated_value']:,.0f} EUR ({valuation.get('estimated_min', 0):,.0f}–"
                             f"{valuation.get('estimated_max', 0):,.0f})").replace(",", " ")
         if valuation.get("status") == "ok" else valuation.get("message") or "—"),
        ("Tirgū", f"{card.get('days_on_market', 0)} dienas"),
        ("Prioritāte", f"{priority} ({card.get('score')}/100)"),
        ("Pamatojums", "; ".join(r["reason"] for r in (card.get("score_reasons") or [])[:5])),
        ("Pot. komisija", f"{card['commission_eur']:,.0f} EUR".replace(",", " ") if card.get("commission_eur") else "—"),
    ]
    if note:
        rows.append(("Aģenta piezīme", note))
    note_html = "<b>PACIK AI Agent</b><br>" + "<br>".join(
        f"<b>{html.escape(k)}:</b> {html.escape(str(v))}" for k, v in rows)
    return {
        "title": f"[{priority}] {kind}, {street_part(card.get('address')) or card.get('city')} ({source})",
        "value": value,
        "label": priority,
        "person": None if existing_person_id else (
            {"name": contact.get("name") or "Īpašnieks", "phone": contact.get("phone"),
             "email": contact.get("email")} if contact.get("phone") else None),
        "person_id": existing_person_id,
        "note_html": note_html,
        "activity": {"type_name": activity, "subject": f"{subject} ({priority})",
                     "due": (due or date.today()).isoformat()},
    }


def create_draft(store: Store, tenant: str, card: dict, check: dict, actor: str, due=None, note=None) -> dict:
    if check.get("in_crm"):
        raise ValueError("Šis klients jau ir Pipedrive — jaunu ierakstu neveido.")
    if not (card.get("contact") or {}).get("phone") and not check.get("person_id"):
        raise ValueError("Nav tālruņa: ievadi kontaktu kartītē (no ss.com sludinājuma) un mēģini vēlreiz.")
    open_draft = store.one("SELECT id FROM crm_actions WHERE listing_id=? AND status='draft'", (card["id"],))
    if open_draft:
        raise ValueError("Šim klientam jau ir neapstiprināts melnraksts.")
    payload = build_draft(card, check.get("person_id"), due, note)
    with store.tx() as conn:
        action_id = conn.execute(
            "INSERT INTO crm_actions (tenant_id, listing_id, status, payload_json, created_at, created_by) "
            "VALUES (?,?, 'draft', ?, datetime('now'), ?)",
            (tenant, card["id"], json.dumps(payload, ensure_ascii=False), actor)).lastrowid
    store.audit(tenant, actor, "crm_draft", card["id"], {"action": action_id})
    return {"id": action_id, "status": "draft", "payload": payload}


def execute(store: Store, tenant: str, action_id: int, client: Pipedrive | None, actor: str) -> dict:
    row = store.one("SELECT * FROM crm_actions WHERE id=? AND tenant_id=?", (action_id, tenant))
    if not row:
        raise KeyError(action_id)
    if row["status"] != "draft":
        raise ValueError(f"Melnraksts jau ir “{row['status']}”.")
    if store.one("SELECT 1 FROM crm_links WHERE listing_id=? AND simulated=0", (row["listing_id"],)):
        raise ValueError("Šis klients jau ir Pipedrive.")
    payload = json.loads(row["payload_json"])
    current = mode()
    result = {"mode": current}
    if current == "test":
        result.update({"simulated": True, "would_send": payload})
        status, lead_id, person_id = "simulated", None, payload.get("person_id")
    else:
        if client is None:
            raise CrmError("Pipedrive nav pieslēgts.")
        person_id = payload.get("person_id")
        if not person_id and payload.get("person"):
            found = client.find_person_by_phone(payload["person"]["phone"])  # re-check right before writing
            person_id = found["id"] if found else client.create_person(**payload["person"])
        label = client.label_id(payload["label"])
        lead_id = client.create_lead(payload["title"], person_id, payload["value"], [label] if label else [])
        with store.tx() as conn:  # store the link at once: a later failure must never create a second lead
            conn.execute("INSERT OR REPLACE INTO crm_links (listing_id, lead_id, person_id, simulated, created_at) "
                         "VALUES (?,?,?,0, datetime('now'))", (row["listing_id"], lead_id, person_id))
        client.add_note(lead_id, payload["note_html"])
        act = payload["activity"]
        client.add_activity(lead_id, person_id, act["subject"], client.activity_type(act["type_name"]),
                            act["due"], "Izveidots no PACIK AI Agent pēc aģenta apstiprinājuma.")
        result.update({"lead_id": lead_id, "person_id": person_id})
        status = "sent"
    with store.tx() as conn:
        conn.execute("UPDATE crm_actions SET status=?, result_json=?, decided_at=datetime('now'), decided_by=? "
                     "WHERE id=?", (status, json.dumps(result, ensure_ascii=False), actor, action_id))
        if status == "simulated":
            conn.execute("INSERT OR IGNORE INTO crm_links (listing_id, lead_id, person_id, simulated, created_at) "
                         "VALUES (?, NULL, ?, 1, datetime('now'))", (row["listing_id"], person_id))
    store.audit(tenant, actor, f"crm_{status}", row["listing_id"], {"action": action_id})
    return {"id": action_id, "status": status, **result}


def reject(store: Store, tenant: str, action_id: int, actor: str) -> dict:
    with store.tx() as conn:
        n = conn.execute("UPDATE crm_actions SET status='rejected', decided_at=datetime('now'), decided_by=? "
                         "WHERE id=? AND tenant_id=? AND status='draft'", (actor, action_id, tenant)).rowcount
    if not n:
        raise KeyError(action_id)
    store.audit(tenant, actor, "crm_rejected", None, {"action": action_id})
    return {"id": action_id, "status": "rejected"}


def actions(store: Store, tenant: str, status: str | None = None) -> list[dict]:
    sql = "SELECT * FROM crm_actions WHERE tenant_id=?" + (" AND status=?" if status else "") + " ORDER BY id DESC LIMIT 200"
    rows = store.query(sql, (tenant, status) if status else (tenant,))
    for r in rows:
        r["payload"] = json.loads(r.pop("payload_json"))
        r["result"] = json.loads(r.pop("result_json")) if r.get("result_json") else None
    return rows


def stale_leads(cards: list[dict], days: int = 3, today: date | None = None) -> list[dict]:
    """Priority leads seen for `days`+ days with no call outcome recorded: the reminder list."""
    cutoff = ((today or date.today()) - timedelta(days=days)).isoformat()
    return [c for c in cards if not c.get("contact_outcome") and (c.get("first_seen") or "9999") <= cutoff]

