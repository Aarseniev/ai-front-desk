"""The HTTP layer: limits, webhooks, voice, reminders, the admin panel and the public demo panel."""

import hashlib
import hmac
import json
import time
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.channels import Retell, SendError, Telegram, WhatsApp
from app.config import Settings
from app.main import create_app
from app.seed import seed

from .test_core import BUSINESS, NOW, Clock, FakeClaude, book, store, text  # noqa: F401  (fixture)

SID = "0b0e7f5e-3f0e-4c39-9d25-0c1b2a3d4e5f"


class Sent:
    def __init__(self):
        self.out, self.fail = [], False

    def send(self, to, body):
        if self.fail:
            raise SendError("down")
        self.out.append((to, body))

    def send_reminder(self, to, name, service, when):
        self.send(to, f"reminder {name} {service} {when}")


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda _: None)

    def _make(*script, **over):
        clock = Clock()
        s = Settings(**{"database_url": f"sqlite:///{(tmp_path / 'api.db').as_posix()}",
                        "admin_token": "staff-pw", "n8n_secret": "n8n-pw", "ai_enabled": False,
                        "whatsapp_app_secret": "app", "whatsapp_verify_token": "verify",
                        "telegram_webhook_secret": "tg", **over})
        wa, tg = Sent(), Sent()
        rt = Retell("k", "agent", httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(201, json={"call_id": "call_1", "access_token": "t",
                                                "transport": "gateway", "ice_servers": []}))))
        app = create_app(s, claude=FakeClaude(*script) if script else None, whatsapp=wa,
                         telegram=tg, retell=rt, clock=clock, worker=False)
        c = TestClient(app)
        c.wa, c.tg, c.clock, c.store = wa, tg, clock, app.state.store
        c.sched = app.state.scheduler
        return c
    return _make


def test_chat_keeps_the_session(make):
    c = make([text("Hi!")], [text("Yes!")])
    r = c.post("/api/chat", json={"message": "hello"}).json()
    assert r["reply"] == "Hi!" and r["source"] == "ai"
    r2 = c.post("/api/chat", json={"message": "open?", "session_id": r["session_id"]}).json()
    assert r2["session_id"] == r["session_id"]
    assert len(c.store.messages("web:" + r["session_id"])) == 4


@pytest.mark.parametrize("body", [{}, {"message": ""}, {"message": "x" * 1001}, {"message": 5}])
def test_chat_rejects_bad_input(make, body):
    assert make().post("/api/chat", json=body).status_code == 422


def test_chat_limits(make):
    c = make(chat_per_minute=2)
    codes = [c.post("/api/chat", json={"message": "hi"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    c = make(chat_per_day=3)                        # two of them are used above
    for _ in range(2):
        last = c.post("/api/chat", json={"message": "hi"})
    assert last.status_code == 429 and "today's limit" in last.json()["detail"]


def wa_post(c, payload, secret="app"):
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return c.post("/webhook/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig})


def wa_message(id_="m1", **m):
    m = m or {"type": "text", "text": {"body": "hello"}}
    return {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "15125550101", "profile": {"name": "Jo"}}],
        "messages": [{"id": id_, "from": "15125550101", **m}]}}]}]}


def test_whatsapp(make):
    c = make([text("Hi Jo")])
    assert c.get("/webhook/whatsapp", params={"hub.mode": "subscribe", "hub.challenge": "42",
                                              "hub.verify_token": "verify"}).text == "42"
    assert c.get("/webhook/whatsapp", params={"hub.mode": "subscribe",
                                              "hub.verify_token": "x"}).status_code == 403
    assert wa_post(c, wa_message(), secret="wrong").status_code == 401
    assert wa_post(c, wa_message()).status_code == 200
    assert wa_post(c, wa_message()).status_code == 200                   # Meta repeats deliveries
    assert c.wa.out == [("15125550101", "Hi Jo")]
    wa_post(c, wa_message("m2", type="image", image={"id": "1"}))
    assert "only read text" in c.wa.out[-1][1]
    assert c.store.conversation("wa:15125550101")["name"] == "Jo"


def test_failed_send_is_reported(make):
    c = make([text("Hi")])
    c.wa.fail = True
    wa_post(c, wa_message())
    assert [e["kind"] for e in c.store.due_events()] == ["send.failed"]


def test_telegram(make):
    c = make([text("Hi")])
    update = {"update_id": 7, "message": {"chat": {"id": 5, "type": "private"},
                                          "from": {"first_name": "Jo"}, "text": "hello"}}
    good = {"X-Telegram-Bot-Api-Secret-Token": "tg"}
    assert c.post("/webhook/telegram", json=update).status_code == 401
    for _ in range(2):
        assert c.post("/webhook/telegram", json=update, headers=good).status_code == 200
    assert c.tg.out == [("5", "Hi")]
    group = {"update_id": 8, "message": {"chat": {"id": -1, "type": "group"}, "text": "x"}}
    assert c.post("/webhook/telegram", json=group, headers=good).status_code == 200
    assert len(c.tg.out) == 1


def test_telegram_errors_never_show_the_token():
    t = Telegram("SECRET", httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(403))))
    with pytest.raises(SendError) as e:
        t.send("1", "x")
    assert "SECRET" not in str(e.value)


def test_whatsapp_reminder_uses_a_template():
    seen = []
    w = WhatsApp("t", "1", "v23.0", "appointment_reminder", httpx.Client(
        transport=httpx.MockTransport(lambda r: seen.append(json.loads(r.content))
                                      or httpx.Response(200))))
    w.send_reminder("1", "Jo", "Cleaning", "Monday")
    assert seen[0]["type"] == "template" and len(
        seen[0]["template"]["components"][0]["parameters"]) == 3


def test_voice_call(make):
    c = make([text("We open at eight.")], voice_calls_per_ip_day=1)
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/voice/llm/unknown") as ws:
            ws.receive_json()
    call = c.post("/api/voice/call").json()
    assert call["access_token"] == "t" and call["max_seconds"] == 150
    assert c.post("/api/voice/call").status_code == 429
    with c.websocket_connect("/voice/llm/call_1") as ws:
        assert ws.receive_json()["response_type"] == "config"
        assert "Larkmoor" in ws.receive_json()["content"]
        ws.send_json({"interaction_type": "ping_pong", "timestamp": 9})
        assert ws.receive_json() == {"response_type": "ping_pong", "timestamp": 9}
        ws.send_json({"interaction_type": "response_required", "response_id": 1,
                      "transcript": [{"role": "agent", "content": "Hi"},
                                     {"role": "user", "content": "When do you open?"}]})
        r = ws.receive_json()
        assert r["response_id"] == 1 and r["content"] == "We open at eight."


def test_voice_call_has_a_time_limit(make):
    c = make(voice_max_seconds=-1)
    c.post("/api/voice/call")
    with c.websocket_connect("/voice/llm/call_1") as ws:
        ws.receive_json(), ws.receive_json()
        ws.send_json({"interaction_type": "response_required", "response_id": 1, "transcript": []})
        assert ws.receive_json()["end_call"] is True


def test_reminders_through_n8n(make):
    c = make()
    key = {"X-Frontdesk-Secret": "n8n-pw"}
    assert c.post("/internal/reminders/claim").status_code == 401
    tg = book(c.sched, "2027-01-12T09:00", conv="tg:5", channel="telegram")
    web = book(c.sched, "2027-01-12T09:30", conv="web:x")
    c.clock.t = NOW + 3 * 3600
    refs = [r["ref"] for r in c.post("/internal/reminders/claim", headers=key).json()["reminders"]]
    assert refs == [tg["ref"], web["ref"]]
    c.tg.fail = True
    assert c.post("/internal/reminders/send", json={"ref": tg["ref"]}, headers=key).status_code == 502
    c.tg.fail = False
    assert c.post("/internal/reminders/send", json={"ref": tg["ref"]}, headers=key).json()["sent"]
    assert "reminder about your visit" in c.tg.out[0][1]
    assert c.post("/internal/reminders/send", json={"ref": web["ref"]},
                  headers=key).json()["needs_email"]
    assert c.post("/internal/reminders/send", json={"ref": tg["ref"]}, headers=key).status_code == 409


def test_staff_take_over_and_hand_back(make):
    c = make([text("I'm back!")])
    auth = {"Authorization": "Bearer staff-pw"}
    c.post("/api/chat", json={"message": "talk to a human", "session_id": SID})
    conv = {"conversation": f"web:{SID}"}
    assert c.post("/admin/api/reply", params=conv, json={"text": "Hi"}).status_code == 401
    assert c.post("/admin/api/reply", params=conv, json={"text": "Hi, Sam here"},
                  headers=auth).status_code == 200
    r = c.get("/api/messages", params={"session_id": SID}).json()
    assert r["mode"] == "human" and [m["text"] for m in r["messages"]] == ["Hi, Sam here"]
    c.post("/admin/api/release", params=conv, headers=auth)
    assert c.post("/api/chat", json={"message": "thanks", "session_id": SID}).json()["reply"] == "I'm back!"


def test_admin_is_closed_without_a_password(make):
    c = make(admin_token="")
    assert c.get("/admin/api/overview", headers={"Authorization": "Bearer "}).status_code == 404


def test_public_demo_panel_never_shows_visitors(make):
    c = make([text("ok")])
    c.post("/api/chat", json={"message": "my secret", "session_id": SID})
    seed(c.store, c.sched)
    demo = c.get("/demo/api/overview").json()
    assert demo["stats"]["conversations"] == 64 and demo["stats"]["booked"] > 5
    assert all(x["id"].startswith("demo:") for x in demo["conversations"])
    assert c.get("/demo/api/messages", params={"conversation": f"web:{SID}"}).status_code == 404
    assert c.get("/demo/api/messages", params={"conversation": "demo:001"}).json()
    real = c.get("/admin/api/overview", headers={"Authorization": "Bearer staff-pw"}).json()
    assert [x["id"] for x in real["conversations"]] == [f"web:{SID}"]
    assert c.store.due_events() == []                       # sample data never leaves the server
    seed(c.store, c.sched)                                  # safe to run again
    assert c.get("/demo/api/overview").json()["stats"]["conversations"] == 64


def test_health(make):
    r = make().get("/healthz").json()
    assert r["ok"] and r["undelivered_events"] == 0 and r["ai"] is False


def test_demo_clock_is_a_monday():
    assert datetime.fromtimestamp(NOW, BUSINESS.tz).strftime("%A %H") == "Monday 09"
