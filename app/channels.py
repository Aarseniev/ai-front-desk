"""WhatsApp Cloud API, Telegram and Retell (voice): checking webhooks and sending messages."""

import hashlib
import hmac
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)


class SendError(Exception):
    """The message was not accepted by the channel. Callers retry or tell staff."""


def same(a: str, b: str) -> bool:
    return bool(a and b) and hmac.compare_digest(a.encode(), b.encode())


@dataclass(frozen=True)
class Incoming:
    id: str
    sender: str
    name: str
    text: str                # empty for photos, voice notes and other media


# --- WhatsApp -----------------------------------------------------------------------------
def whatsapp_signature_ok(app_secret: str, body: bytes, header: str | None) -> bool:
    if not app_secret or not header:
        return False
    return same("sha256=" + hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest(), header)


def parse_whatsapp(payload: dict) -> list[Incoming]:
    """Customer messages only; delivery and read receipts are ignored."""
    out = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name", "")
                     for c in value.get("contacts") or []}
            for m in value.get("messages") or []:
                if not (m.get("id") and m.get("from")):
                    continue
                inter = m.get("interactive") or {}
                text = ((m.get("text") or {}).get("body") or (m.get("button") or {}).get("text")
                        or (inter.get("button_reply") or inter.get("list_reply") or {}).get("title")
                        or "")
                out.append(Incoming(m["id"], m["from"], names.get(m["from"], ""), text))
    return out


class WhatsApp:
    def __init__(self, token: str, phone_number_id: str, version: str, reminder_template: str,
                 http: httpx.Client | None = None):
        self.url = f"https://graph.facebook.com/{version}/{phone_number_id}/messages"
        self.headers = {"Authorization": f"Bearer {token}"}
        self.template = reminder_template
        self.http = http or httpx.Client(timeout=15)

    def _post(self, body: dict) -> None:
        try:
            r = self.http.post(self.url, headers=self.headers,
                               json={"messaging_product": "whatsapp", **body})
        except httpx.HTTPError as e:
            raise SendError(type(e).__name__) from None
        if r.status_code >= 400:
            raise SendError(f"WhatsApp HTTP {r.status_code}: {r.text[:200]}")

    def send(self, to: str, text: str) -> None:
        self._post({"to": to, "type": "text", "text": {"body": text[:4096]}})

    def send_reminder(self, to: str, name: str, service: str, when: str) -> None:
        """More than 24 hours after the customer's last message only approved templates work."""
        self._post({"to": to, "type": "template", "template": {
            "name": self.template, "language": {"code": "en_US"},
            "components": [{"type": "body", "parameters": [
                {"type": "text", "text": v} for v in (name, service, when)]}]}})


# --- Telegram --------------------------------------------------------------------------------
def parse_telegram(update: dict) -> Incoming | None:
    m = update.get("message") or {}
    chat, user = m.get("chat") or {}, m.get("from") or {}
    if chat.get("type") != "private" or user.get("is_bot") or "update_id" not in update:
        return None
    name = " ".join(filter(None, (user.get("first_name"), user.get("last_name"))))
    return Incoming(f"tg:{update['update_id']}", str(chat["id"]), name, m.get("text") or "")


class Telegram:
    def __init__(self, token: str, http: httpx.Client | None = None):
        self.url = f"https://api.telegram.org/bot{token}/"
        self.http = http or httpx.Client(timeout=15)

    def send(self, to: str, text: str) -> None:
        try:
            r = self.http.post(self.url + "sendMessage", json={"chat_id": to, "text": text[:4096]})
        except httpx.HTTPError as e:                     # the URL holds the token: never log it
            raise SendError(type(e).__name__) from None
        if r.status_code >= 400:
            raise SendError(f"Telegram HTTP {r.status_code}")


# --- Voice --------------------------------------------------------------------------------------
class Retell:
    def __init__(self, api_key: str, agent_id: str, http: httpx.Client | None = None):
        self.headers, self.agent_id = {"Authorization": f"Bearer {api_key}"}, agent_id
        self.http = http or httpx.Client(timeout=15)

    def create_web_call(self) -> dict:
        try:
            r = self.http.post("https://api.retellai.com/v3/create-web-call", headers=self.headers,
                               json={"agent_id": self.agent_id})
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise SendError(type(e).__name__) from None
        data = r.json()
        return {k: data.get(k) for k in ("call_id", "access_token", "transport", "ice_servers")}
