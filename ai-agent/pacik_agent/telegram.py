"""Telegram Bot API: send the morning plan, link the agent's chat safely.

The bot token lives in Secret Manager (`telegram-bot-token`, or env
TELEGRAM_BOT_TOKEN for tests). Linking: the dashboard creates a one-time code
valid for 30 minutes and a t.me link; the agent presses Start in Telegram; the
dashboard's "confirm" call reads the bot's updates, finds "/start <code>" from a
private chat and stores that chat id. Nobody without the code can link a chat.
The bot only sends; it never contacts property owners.
"""
import base64
import json
import re
import logging
import os
import secrets
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from .store import Store

logger = logging.getLogger("pacik_agent.telegram")
SECRET = os.environ.get("TELEGRAM_SECRET", "telegram-bot-token")
PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "pacik-lv")
API = "https://api.telegram.org"
_cache = {"token": None, "checked": 0.0}


class TelegramError(Exception):
    pass


def bot_token() -> str | None:
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        return os.environ["TELEGRAM_BOT_TOKEN"].strip()
    if time.time() - _cache["checked"] > 300:
        _cache["checked"] = time.time()
        try:
            _cache["token"] = _read_secret()
        except Exception as err:
            logger.warning("telegram secret unreadable: %s", type(err).__name__)
            _cache["token"] = None
    return _cache["token"]


def _read_secret() -> str | None:
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    response = AuthorizedSession(credentials).get(
        f"https://secretmanager.googleapis.com/v1/projects/{PROJECT}/secrets/{SECRET}/versions/latest:access",
        timeout=10)
    if response.status_code in (403, 404):
        return None
    response.raise_for_status()
    return base64.b64decode(response.json()["payload"]["data"]).decode().strip() or None


class Telegram:
    def __init__(self, token: str, transport=None):
        self.token = token
        self._transport = transport or self._http

    def _http(self, method: str, payload: dict) -> dict:
        request = urllib.request.Request(
            f"{API}/bot{self.token}/{method}", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as err:
            try:
                body = json.load(err)
            except ValueError:
                body = {}
            # Never log the URL: it contains the token.
            raise TelegramError(f"{method}: HTTP {err.code} {body.get('description', '')}"[:200]) from None

    def call(self, method: str, **payload) -> dict | list:
        result = self._transport(method, payload)
        if not result.get("ok"):
            raise TelegramError(f"{method}: {result.get('description', 'error')}"[:200])
        return result["result"]

    def username(self) -> str:
        return self.call("getMe")["username"]

    def send(self, chat_id: int, text: str, buttons: list[list[tuple[str, str]]] | None = None,
             silent: bool = False, reply_to: int | None = None):
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        if buttons:
            payload["reply_markup"] = keyboard(buttons)
        if silent:
            payload["disable_notification"] = True
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        return self.call("sendMessage", **payload)

    def send_photo(self, chat_id: int, photo_url: str, caption: str, silent: bool = False):
        """Telegram fetches the picture from the URL itself; nothing is stored by the agent."""
        payload = {"chat_id": chat_id, "photo": photo_url, "caption": caption[:1024], "parse_mode": "HTML"}
        if silent:
            payload["disable_notification"] = True
        return self.call("sendPhoto", **payload)


def keyboard(rows: list[list[tuple[str, str]]]) -> dict:
    return {"inline_keyboard": [[{"text": text, "callback_data": data} for text, data in row] for row in rows]}


# ------------------------------------------------------------ settings

def get_setting(store: Store, tenant: str, key: str):
    row = store.one("SELECT value FROM settings WHERE tenant_id=? AND key=?", (tenant, key))
    return json.loads(row["value"]) if row else None


def set_setting(store: Store, tenant: str, key: str, value):
    with store.tx() as conn:
        if value is None:
            conn.execute("DELETE FROM settings WHERE tenant_id=? AND key=?", (tenant, key))
        else:
            conn.execute("INSERT INTO settings (tenant_id, key, value) VALUES (?,?,?) "
                         "ON CONFLICT(tenant_id, key) DO UPDATE SET value=excluded.value",
                         (tenant, key, json.dumps(value)))


def start_link(store: Store, tenant: str, bot: Telegram) -> dict:
    code = secrets.token_urlsafe(16).replace("-", "").replace("_", "")[:20]
    expires = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    set_setting(store, tenant, "telegram_link", {"code": code, "expires": expires})
    return {"url": f"https://t.me/{bot.username()}?start={code}", "expires": expires}


def confirm_link(store: Store, tenant: str, bot: Telegram) -> dict:
    pending = get_setting(store, tenant, "telegram_link")
    if not pending and get_setting(store, tenant, "telegram_chat_id") is not None:
        return {"linked": True}  # the minute poller already took the /start message
    if not pending or datetime.fromisoformat(pending["expires"]) < datetime.now(timezone.utc):
        return {"linked": False, "message": "Savienošanas kods nav aktīvs — sāc no jauna."}
    updates = bot.call("getUpdates", timeout=0, allowed_updates=["message"])
    for update in reversed(updates):
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") == "private" and (message.get("text") or "").strip() == f"/start {pending['code']}":
            set_setting(store, tenant, "telegram_chat_id", chat["id"])
            set_setting(store, tenant, "telegram_link", None)
            if updates:
                bot.call("getUpdates", offset=updates[-1]["update_id"] + 1, timeout=0)
            bot.send(chat["id"], "✅ PACIK AI Agent savienots. Rīta plānu saņemsi katru dienu plkst. 08:00.")
            return {"linked": True}
    return {"linked": False, "message": "Vēl nav saņemts “Start” no Telegram. Nospied Start un mēģini vēlreiz."}


# ------------------------------------------------------------ buttons (polled every minute)

BUTTONS = {  # callback code -> (outcome or action, label)
    "c": ("called", "Zvanīju"), "i": ("interested", "Ieinteresēts"), "n": ("not_interested", "Nav ieinteresēts"),
    "b": ("callback", "Atzvanīt vēlāk"), "r": ("crm", "Pievienot CRM"), "x": ("ignored", "Ignorēt"),
}
LAYOUT = [["c", "i", "n"], ["b", "r", "x"]]


def lead_buttons(listing_id: int, chosen: str | None = None) -> list[list[tuple[str, str]]]:
    return [[(("✅ " if code == chosen else "") + BUTTONS[code][1], f"o:{listing_id}:{code}") for code in row]
            for row in LAYOUT]


def poll(store: Store, tenant: str, bot: Telegram, on_button, on_command=None) -> dict:
    """Read new updates once: button presses, commands and the /start link message.

    on_button(listing_id, action) -> short reply text; on_command(text) -> reply messages.
    Only the linked private chat is obeyed.
    """
    offset = get_setting(store, tenant, "telegram_offset")
    payload = {"timeout": 0, "allowed_updates": ["message", "callback_query"]}
    if offset is not None:
        payload["offset"] = offset
    updates = bot.call("getUpdates", **payload)
    chat_id = get_setting(store, tenant, "telegram_chat_id")
    handled = 0
    for update in updates:
        set_setting(store, tenant, "telegram_offset", update["update_id"] + 1)
        query = update.get("callback_query")
        if query:
            message = query.get("message") or {}
            reply = "Nav atļauts."
            match = re.fullmatch(r"o:(\d+):([a-z])", query.get("data") or "")
            from_owner = chat_id is not None and (message.get("chat") or {}).get("id") == chat_id
            if from_owner and match and match.group(2) in BUTTONS:
                listing_id, code = int(match.group(1)), match.group(2)
                try:
                    reply = on_button(listing_id, BUTTONS[code][0])
                    bot.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message.get("message_id"),
                             reply_markup=keyboard(lead_buttons(listing_id, code)))
                except Exception as err:  # one bad press must not stop the rest
                    logger.warning("button %s failed: %s", query.get("data"), type(err).__name__)
                    reply = "Neizdevās — mēģini panelī."
                handled += 1
            bot.call("answerCallbackQuery", callback_query_id=query["id"], text=reply[:190])
            continue
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        pending = get_setting(store, tenant, "telegram_link")
        is_start = pending and (message.get("text") or "").strip() == f"/start {pending['code']}"
        if is_start and chat.get("type") == "private" \
                and datetime.fromisoformat(pending["expires"]) >= datetime.now(timezone.utc):
            set_setting(store, tenant, "telegram_chat_id", chat["id"])
            set_setting(store, tenant, "telegram_link", None)
            bot.send(chat["id"], "✅ PACIK AI Agent savienots. Rīta plānu saņemsi katru dienu plkst. 08:00.")
            continue
        text = (message.get("text") or "").strip()
        if on_command and chat_id is not None and chat.get("id") == chat_id and text.startswith("/"):
            try:
                replies = on_command(text)
            except Exception as err:  # a failing command must not stop the poller
                logger.warning("command failed: %s", type(err).__name__)
                replies = ["Neizdevās — mēģini vēlreiz vai skaties panelī."]
            for reply in replies:
                bot.send(chat_id, reply)
            handled += 1
    return {"updates": len(updates), "handled": handled, "buttons": handled}
