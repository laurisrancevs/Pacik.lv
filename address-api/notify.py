"""Telegram alert to the owner for every new website lead and again when it becomes HOT or WARM (2026-12-11).

Uses the PACIK AI Agent's bot (secret `telegram-bot-token`) and the owner's chat id (secret
`telegram-lead-chat-id`). Sending only: the agent keeps reading the bot's updates, so there is no conflict.

Privacy: property facts, priority and a Pipedrive link only. Never names, phones or e-mails
(Telegram stores messages). Without both secrets this is a silent no-op.
"""
import base64
import html
import json
import logging
import os
import time
import urllib.request

logger = logging.getLogger("pacik.notify")

PROJECT_ID = os.environ.get("GOOGLE_CLOUD_PROJECT", "pacik-lv")
TOKEN_SECRET = os.environ.get("TELEGRAM_TOKEN_SECRET", "telegram-bot-token")
CHAT_SECRET = os.environ.get("TELEGRAM_CHAT_SECRET", "telegram-lead-chat-id")
PIPEDRIVE_LEAD_URL = "https://app.pipedrive.com/leads/inbox/{}"

HEADLINE = {"HOT": "🔥 KARSTS pieteikums — PACIK.LV", "WARM": "🟠 SILTS pieteikums — PACIK.LV",
            "COLD": "🆕 Jauns pieteikums (tikai interesējas) — PACIK.LV"}
NEW_HEADLINE = "🆕 Jauns pieteikums — PACIK.LV"

_cache = {"value": None, "checked": 0.0}


def _secret(name):
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    response = AuthorizedSession(credentials).get(
        f"https://secretmanager.googleapis.com/v1/projects/{PROJECT_ID}/secrets/{name}/versions/latest:access",
        timeout=10)
    if response.status_code in (403, 404):
        return None
    response.raise_for_status()
    return base64.b64decode(response.json()["payload"]["data"]).decode("utf-8").strip() or None


def credentials():
    """(token, chat_id) from env (tests) or Secret Manager, re-checked every 5 minutes; None if not set up."""
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_LEAD_CHAT_ID"):
        return os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_LEAD_CHAT_ID"]
    now = time.time()
    if now - _cache["checked"] > 300:
        _cache["checked"] = now
        try:
            token, chat = _secret(TOKEN_SECRET), _secret(CHAT_SECRET)
            _cache["value"] = (token, chat) if token and chat else None
        except Exception:
            logger.exception("Could not read the Telegram secrets")
            _cache["value"] = None
    return _cache["value"]


def _eur(value):
    return f"{round(value):,}".replace(",", " ") + " €" if isinstance(value, (int, float)) and value else None


def lead_message(submission, priority, estimated_value, lead_id, answer=None):
    """Telegram HTML text. Property facts only."""
    esc = lambda v: html.escape(str(v))  # noqa: E731
    if submission.get("kind") == "consultation":
        facts = ["Bezmaksas konsultācijas pieprasījums (bez īpašuma datiem)"]
    else:
        place = submission.get("address") or submission.get("city")  # VZD address already ends with the town
        size = []
        if submission.get("area"):
            size.append(f"{submission['area']} m²")
        if submission.get("rooms"):
            size.append(f"{submission['rooms']} ist.")
        if submission.get("landArea"):
            size.append(f"zeme {submission['landArea']} m²")
        facts = [" · ".join(p for p in (submission.get("propertyType"), place) if p)]
        if size:
            facts.append(", ".join(size))
        if submission.get("condition"):
            facts.append(f"Stāvoklis: {submission['condition']}")
        if _eur(estimated_value):
            facts.append(f"PACIK vērtējums: {_eur(estimated_value)}")
    lines = [f"<b>{esc(HEADLINE.get(priority, NEW_HEADLINE))}</b>"]
    lines += [esc(f) for f in facts if f]
    if answer:
        lines.append(f"Atbilde: <i>{esc(answer)}</i>")
    source = _source(submission)
    if source:
        lines.append(f"Avots: {esc(source)}")
    lines.append("Zvani šodien. Kontakti — Pipedrive." if priority in ("HOT", "WARM")
                 else "Uz pārdošanas jautājumu vēl nav atbildējis. Kontakti — Pipedrive." if priority is None
                 else "Kontakti — Pipedrive.")
    if lead_id:
        lines.append(f'<a href="{PIPEDRIVE_LEAD_URL.format(esc(lead_id))}">Atvērt Pipedrive</a>')
    return "\n".join(lines)


def _source(submission):
    from crm import lead_source  # late import: crm imports this module
    a = submission.get("attribution") or {}
    label = lead_source(submission)
    if label and a.get("utm_campaign"):
        label += f" ({a['utm_campaign']}" + (f", „{a['utm_term']}”" if a.get("utm_term") else "") + ")"
    return label


def send(text, opener=None):
    """True when Telegram accepted the message, False when not set up. Raises on a Telegram error."""
    creds = credentials()
    if not creds:
        return False
    token, chat_id = creds
    body = json.dumps({"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": True}).encode("utf-8")
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                                     headers={"Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(request, timeout=10) as response:
        return bool(json.loads(response.read().decode("utf-8")).get("ok"))
