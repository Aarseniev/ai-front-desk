"""HTTP layer: website chat, WhatsApp, Telegram, voice, the n8n API and the admin panel."""

import asyncio
import json
import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import (BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request,
                     WebSocket, WebSocketDisconnect)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import Assistant
from .business import load_business
from .calendars import GoogleCalendar
from .channels import (Retell, SendError, Telegram, WhatsApp, parse_telegram, parse_whatsapp, same,
                       whatsapp_signature_ok)
from .config import ROOT, Settings
from .knowledge import KnowledgeBase
from .outbox import Outbox
from .scheduling import Scheduler
from .store import Store, utc_day

log = logging.getLogger(__name__)
MEDIA_REPLY = "Thanks! I can only read text messages. Could you type your question, please?"


class ChatIn(BaseModel):
    session_id: str | None = Field(default=None, max_length=64)
    message: str = Field(min_length=1, max_length=1000)


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class ReminderResult(BaseModel):
    ref: str = Field(max_length=12)


class RateLimiter:
    def __init__(self, per_minute: int):
        self.per_minute, self.lock = per_minute, threading.Lock()
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 5000:                    # forget visitors who are gone
                self.hits = defaultdict(deque, {k: q for k, q in self.hits.items()
                                                if q and now - q[-1] < 60})
            q = self.hits[key]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= self.per_minute:
                return False
            q.append(now)
            return True


def _session(value: str | None) -> str:
    try:
        return str(uuid.UUID(value)) if value else str(uuid.uuid4())
    except ValueError:
        return str(uuid.uuid4())


def create_app(settings: Settings | None = None, *, claude=None, whatsapp=None, telegram=None,
               retell=None, calendar=None, clock=time.time, worker: bool = True) -> FastAPI:
    s = settings or Settings.from_env()
    business = load_business(s.business_config)
    store = Store(s.database_url, clock)
    if calendar is None and s.google_credentials_file:
        missing = business.providers.keys() - s.google_calendars.keys()
        if missing:
            raise ValueError(f"GOOGLE_CALENDARS has no calendar for: {', '.join(sorted(missing))}")
        calendar = GoogleCalendar(s.google_calendars, business.tz, s.google_credentials_file)
    scheduler = Scheduler(business, store, calendar)
    if claude is None and s.ai_enabled:
        import anthropic
        claude = anthropic.Anthropic(max_retries=2, timeout=40)
    assistant = Assistant(business, store, scheduler, KnowledgeBase.load(s.knowledge_dir), claude,
                          model=s.claude_model, effort=s.claude_effort,
                          daily_budget_usd=s.daily_budget_usd)
    if whatsapp is None and s.whatsapp_token and s.whatsapp_app_secret:
        whatsapp = WhatsApp(s.whatsapp_token, s.whatsapp_phone_number_id, s.whatsapp_api_version,
                            s.whatsapp_reminder_template)
    if telegram is None and s.telegram_bot_token and s.telegram_webhook_secret:
        telegram = Telegram(s.telegram_bot_token)
    if retell is None and s.retell_api_key and s.retell_agent_id:
        retell = Retell(s.retell_api_key, s.retell_agent_id)

    def housekeeping() -> None:
        if s.handoff_release_minutes:
            store.release_stale_handoffs(s.handoff_release_minutes)
        if s.retention_days:
            store.purge(s.retention_days)
        store.purge_counters()

    outbox = Outbox(store, scheduler, s.n8n_webhook_url, s.n8n_secret, housekeeping=housekeeping)

    @asynccontextmanager
    async def lifespan(_):
        if worker:
            outbox.start()
        yield
        outbox.stop()

    app = FastAPI(title=f"{business.name} front desk", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.assistant, app.state.outbox = store, assistant, outbox
    app.state.scheduler = scheduler
    if s.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins,
                           allow_methods=["GET", "POST"], allow_headers=["Content-Type"])
    per_minute = RateLimiter(s.chat_per_minute)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if request.url.path.startswith("/admin"):
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Cache-Control"] = "no-store"
        return response

    # uvicorn runs with --proxy-headers behind Caddy, so this is the visitor's address
    def ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    def send(conv: dict, text: str) -> None:
        """Delivers a message from staff or a reminder to the customer's own channel."""
        address = conv["id"].partition(":")[2]
        if conv["channel"] == "whatsapp" and whatsapp:
            whatsapp.send(address, text)
        elif conv["channel"] == "telegram" and telegram:
            telegram.send(address, text)
        elif conv["channel"] != "web":                   # the web widget polls /api/messages
            raise SendError(f"cannot send to {conv['channel']}")

    # --- website -----------------------------------------------------------------------------
    @app.get("/healthz")
    def healthz():
        return {"ok": store.ping(), "ai": claude is not None, "whatsapp": whatsapp is not None,
                "telegram": telegram is not None, "voice": retell is not None,
                "calendar": scheduler.calendar.enabled, "n8n": bool(s.n8n_webhook_url),
                "undelivered_events": store.dead_events()}

    @app.get("/api/config")
    def public_config():
        return {"name": business.name, "assistant": business.assistant_name,
                "phone": business.phone, "voice": retell is not None,
                "voice_seconds": s.voice_max_seconds}

    @app.post("/api/chat")
    def chat(body: ChatIn, request: Request):
        who = ip(request)
        if not per_minute.allow(who):
            raise HTTPException(429, "That was a lot of messages. Please wait a minute.")
        if not store.hit(f"chat:{who}:{utc_day(store.clock())}", s.chat_per_day):
            raise HTTPException(429, "You have reached today's limit for this demo. Please come "
                                     f"back tomorrow or call {business.phone}.")
        session = _session(body.session_id)
        reply = assistant.answer(f"web:{session}", "web", body.message)
        last = store.messages(f"web:{session}")
        return {"session_id": session, "reply": reply.text, "source": reply.source,
                "handoff": reply.handoff, "booking": reply.booking,
                "last_id": last[-1]["id"] if last else 0}

    @app.get("/api/messages")
    def new_messages(session_id: Annotated[str, Query(max_length=64)], after: int = 0):
        """The widget asks for staff replies while a person has the chat."""
        conv_id = f"web:{_session(session_id)}"
        conv = store.conversation(conv_id)
        return {"mode": conv["mode"] if conv else "ai",
                "messages": [{"id": m["id"], "text": m["text"]}
                             for m in store.messages(conv_id, after) if m["role"] == "staff"]}

    # --- WhatsApp ------------------------------------------------------------------------------
    @app.get("/webhook/whatsapp", response_class=PlainTextResponse)
    def whatsapp_verify(mode: Annotated[str, Query(alias="hub.mode")] = "",
                        token: Annotated[str, Query(alias="hub.verify_token")] = "",
                        challenge: Annotated[str, Query(alias="hub.challenge")] = ""):
        if mode == "subscribe" and same(token, s.whatsapp_verify_token):
            return challenge
        raise HTTPException(403, "verification failed")

    def answer_message(channel: str, prefix: str, client, msg) -> None:
        text = (assistant.answer(f"{prefix}:{msg.sender}", channel, msg.text, msg.name).text
                if msg.text else MEDIA_REPLY)
        for attempt in range(3):
            try:
                return client.send(msg.sender, text)
            except SendError as e:
                log.warning("%s reply failed (%s), attempt %s", channel, e, attempt + 1)
                time.sleep(2 ** attempt)
        store.enqueue("send.failed", {"conversation": f"{prefix}:{msg.sender}", "channel": channel})

    def flood(sender: str) -> bool:
        return not store.hit(f"chat:{sender}:{utc_day(store.clock())}", s.chat_per_day)

    @app.post("/webhook/whatsapp")
    async def whatsapp_in(request: Request, background: BackgroundTasks,
                          x_hub_signature_256: Annotated[str | None, Header()] = None):
        if whatsapp is None:
            raise HTTPException(404)
        raw = await request.body()
        if not whatsapp_signature_ok(s.whatsapp_app_secret, raw, x_hub_signature_256):
            raise HTTPException(401, "bad signature")
        try:
            incoming = parse_whatsapp(json.loads(raw))
        except (ValueError, AttributeError):
            raise HTTPException(400, "invalid JSON") from None
        for msg in incoming:
            if store.first_time_seen(msg.id) and not flood(f"wa:{msg.sender}"):   # Meta retries
                background.add_task(answer_message, "whatsapp", "wa", whatsapp, msg)
        return {"ok": True}                              # answer fast, reply in the background

    # --- Telegram --------------------------------------------------------------------------------
    @app.post("/webhook/telegram")
    def telegram_in(update: dict, background: BackgroundTasks,
                    x_telegram_bot_api_secret_token: Annotated[str | None, Header()] = None):
        if telegram is None:
            raise HTTPException(404)
        if not same(x_telegram_bot_api_secret_token or "", s.telegram_webhook_secret):
            raise HTTPException(401, "bad secret")
        msg = parse_telegram(update)
        if msg and store.first_time_seen(msg.id) and not flood(f"tg:{msg.sender}"):
            background.add_task(answer_message, "telegram", "tg", telegram, msg)
        return {"ok": True}

    # --- voice (Retell custom LLM) -----------------------------------------------------------------
    calls: dict[str, float] = {}                          # calls we started, with their start time

    @app.post("/api/voice/call")
    def voice_call(request: Request):
        if retell is None:
            raise HTTPException(404, "The voice demo is not connected.")
        day = utc_day(store.clock())
        if not store.hit(f"voice:{ip(request)}:{day}", s.voice_calls_per_ip_day) \
                or not store.hit(f"voice:all:{day}", s.voice_calls_per_day):
            raise HTTPException(429, "The voice demo has reached today's limit. "
                                     "Please try the chat or come back tomorrow.")
        try:
            call = retell.create_web_call()
        except SendError:
            raise HTTPException(503, "The voice service is not available right now.") from None
        now = time.monotonic()
        for old in [k for k, t in calls.items() if now - t > 900]:
            calls.pop(old, None)
        calls[call["call_id"]] = now
        return {**call, "max_seconds": s.voice_max_seconds}

    @app.websocket("/voice/llm/{call_id}")
    async def voice_socket(ws: WebSocket, call_id: str):
        """Retell sends what the caller said; we answer with the same assistant as the chat."""
        if call_id not in calls:                          # only calls created by /api/voice/call
            await ws.close(code=1008)
            return
        await ws.accept()
        conv_id, started, newest = f"call:{call_id}", time.monotonic(), 0
        tasks: set[asyncio.Task] = set()

        async def say(response_id: int, text: str, end: bool = False) -> None:
            await ws.send_json({"response_type": "response", "response_id": response_id,
                                "content": text, "content_complete": True, "end_call": end})

        async def respond(response_id: int, text: str) -> None:
            try:
                reply = await asyncio.to_thread(assistant.answer, conv_id, "voice", text)
                if response_id == newest:                 # the caller may have spoken again
                    await say(response_id, reply.text)
            except (WebSocketDisconnect, RuntimeError):
                pass                                      # the caller hung up
        try:
            await ws.send_json({"response_type": "config",
                                "config": {"auto_reconnect": True, "call_details": False}})
            await say(0, f"Thanks for calling {business.name}. This is {business.assistant_name}, "
                         "the virtual assistant. How can I help?")
            while True:
                event = await ws.receive_json()
                kind = event.get("interaction_type")
                if kind == "ping_pong":
                    await ws.send_json({"response_type": "ping_pong",
                                        "timestamp": event.get("timestamp")})
                elif kind in ("response_required", "reminder_required"):
                    newest = event["response_id"]
                    if time.monotonic() - started > s.voice_max_seconds:
                        await say(newest, "This demo call has reached its time limit. Thanks for "
                                          "trying it, goodbye!", end=True)
                        continue
                    if kind == "reminder_required":
                        await say(newest, "Are you still there?")
                        continue
                    said = [u["content"] for u in event.get("transcript", [])
                            if u.get("role") == "user"]
                    if not said:
                        await say(newest, "Sorry, I didn't catch that.")
                        continue
                    task = asyncio.create_task(respond(newest, said[-1]))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
        except (WebSocketDisconnect, RuntimeError):
            pass

    # --- API for n8n -----------------------------------------------------------------------------------
    def from_n8n(x_frontdesk_secret: Annotated[str | None, Header()] = None) -> None:
        if not s.n8n_secret:
            raise HTTPException(404)
        if not same(x_frontdesk_secret or "", s.n8n_secret):
            raise HTTPException(401)

    n8n = [Depends(from_n8n)]

    @app.post("/internal/reminders/claim", dependencies=n8n)
    def claim_reminders():
        return {"reminders": [scheduler.describe(a) for a in
                              store.claim_reminders(business.booking["reminder_hours"])]}

    @app.post("/internal/reminders/send", dependencies=n8n)
    def send_reminder(body: ReminderResult):
        """Sends one claimed reminder on the customer's channel and marks it as sent. Web and
        voice customers have no channel to write to: n8n emails them or tells the front desk."""
        a = store.appointment(body.ref)
        if not a or a["reminder"] != "claimed" or a["status"] != "booked":
            raise HTTPException(409, "not waiting for a reminder")
        d, sent = scheduler.describe(a), True
        address = a["conv_id"].partition(":")[2]
        try:
            if a["channel"] == "whatsapp" and whatsapp:
                whatsapp.send_reminder(address, a["name"], d["service"], d["when"])
            elif a["channel"] == "telegram" and telegram:
                telegram.send(address, f"Hi {a['name']}! A reminder about your visit to "
                              f"{business.name}: {d['service']}, {d['when']}. Reply here if you "
                              "need to move or cancel it.")
            else:
                sent = False
        except SendError as e:
            raise HTTPException(502, str(e)) from None   # n8n retries, the claim stays open
        store.reminder_sent(a["ref"])
        return {"sent": sent, "needs_email": not sent, **d}

    # --- admin panel --------------------------------------------------------------------------------------
    def staff(request: Request, authorization: Annotated[str | None, Header()] = None) -> None:
        if not s.admin_token:
            raise HTTPException(404, "set ADMIN_TOKEN to use the admin panel")
        if not same((authorization or "").removeprefix("Bearer ").strip(), s.admin_token):
            if not per_minute.allow(f"admin:{ip(request)}"):
                raise HTTPException(429, "Too many attempts. Please wait a minute.")
            raise HTTPException(401, "wrong admin password")

    admin = [Depends(staff)]

    def overview(demo: bool) -> dict:
        names = business.services, business.providers
        return {"business": business.name, "stats": store.dashboard(demo),
                "conversations": store.list_conversations(demo),
                "appointments": [{**scheduler.describe(a), "service": names[0][a["service"]].name}
                                 for a in store.list_appointments(demo)],
                "undelivered_events": 0 if demo else store.dead_events(),
                "ai_cost_today_usd": None if demo else round(store.spent_today(), 4),
                "daily_budget_usd": None if demo else s.daily_budget_usd}

    @app.get("/admin", include_in_schema=False)
    def admin_page():
        return FileResponse(ROOT / "static" / "admin.html")

    @app.get("/admin/api/overview", dependencies=admin)
    def admin_overview():
        return overview(False)

    @app.get("/admin/api/messages", dependencies=admin)
    def admin_messages(conversation: str):
        return store.messages(conversation)

    @app.post("/admin/api/reply", dependencies=admin)
    def admin_reply(conversation: str, body: ReplyIn):
        conv = store.conversation(conversation)
        if not conv:
            raise HTTPException(404)
        try:
            send(conv, body.text)
        except SendError as e:
            raise HTTPException(502, f"Not delivered: {e}") from None
        store.add_message(conversation, "staff", body.text)
        return {"ok": True}

    @app.post("/admin/api/release", dependencies=admin)
    def admin_release(conversation: str):
        """The team is done: the assistant answers this customer again."""
        store.update_conversation(conversation, mode="ai")
        return {"ok": True}

    # The public demo panel shows the seeded fictional data only, never what visitors typed.
    @app.get("/demo/api/overview")
    def demo_overview():
        return overview(True)

    @app.get("/demo/api/messages")
    def demo_messages(conversation: str):
        conv = store.conversation(conversation)
        if not conv or not conv["demo"]:
            raise HTTPException(404)
        return store.messages(conversation)

    app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
    return app


def serve() -> FastAPI:
    """Entry point for `uvicorn app.main:serve --factory`."""
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)     # it logs URLs, which hold bot tokens
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    return create_app()
