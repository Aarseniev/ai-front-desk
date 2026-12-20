"""Booking rules, knowledge search, the assistant loop and the outbox. Claude is replaced by a
scripted fake, so the tests are free and need no network.

Set TEST_DATABASE_URL to run the same tests against PostgreSQL (CI does both).
"""

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.agent import WANTS_PERSON, Assistant
from app.business import load_business
from app.calendars import GoogleCalendar
from app.knowledge import KnowledgeBase
from app.outbox import MAX_ATTEMPTS, Outbox
from app.scheduling import BookingError, Scheduler
from app.store import SlotTaken, Store, meta

ROOT = Path(__file__).resolve().parent.parent
BUSINESS = load_business(ROOT / "config" / "business.toml")
KB = KnowledgeBase.load(ROOT / "knowledge")
NOW = int(datetime(2027, 1, 11, 9, 0, tzinfo=BUSINESS.tz).timestamp())      # a Monday, 9 am


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    url = os.environ.get("TEST_DATABASE_URL")
    s = Store(url or f"sqlite:///{(tmp_path / 't.db').as_posix()}", clock)
    if url:
        meta.drop_all(s.db)
        meta.create_all(s.db)
    yield s
    s.db.dispose()


@pytest.fixture
def sched(store):
    return Scheduler(BUSINESS, store)


def book(sched, start="2027-01-12T09:00", conv="web:a", service="checkup", provider="dr-hale",
         **kw):
    return sched.book(**{"conv_id": conv, "channel": "web", "service_id": service,
                         "provider_id": provider, "start": start, "name": "Jamie Fox",
                         "phone": "512-555-0199", **kw})


def times(sched, *a, **kw):
    return [f"{BUSINESS.local(s['start']):%H:%M}" for s in sched.open_slots(*a, **kw)]


# --- free times -------------------------------------------------------------------------
def test_slots_respect_hours_lunch_and_length(sched):
    t = times(sched, "new-patient", "2027-01-12", "dr-hale")
    assert t[0] == "08:00" and t[-1] == "16:00"
    assert "11:00" in t and "13:00" in t
    assert not {"11:30", "12:00", "12:30"} & set(t)         # would run into lunch


@pytest.mark.parametrize("day", ["2027-01-16", "2027-01-01", "2027-01-10", "2027-06-01"])
def test_no_slots_when_closed_past_or_too_far(sched, day):
    assert sched.open_slots("checkup", day) == []
    assert sched.why_empty(day)


def test_minimum_notice_today(sched):
    assert times(sched, "checkup", "2027-01-11", "dr-hale")[0] == "11:00"


def test_day_off_and_wrong_provider(sched):
    assert sched.open_slots("checkup", "2027-01-11", "dr-okada") == []
    with pytest.raises(BookingError):
        sched.open_slots("whitening", "2027-01-12", "dr-hale")


def test_daylight_saving_change(store, clock):
    clock.t = int(datetime(2027, 3, 12, 9, tzinfo=BUSINESS.tz).timestamp())
    t = times(Scheduler(BUSINESS, store), "checkup", "2027-03-15", "dr-hale")
    assert t[0] == "08:00"                                  # clocks changed on March 14


# --- booking ---------------------------------------------------------------------------------
def test_book_blocks_the_time(sched):
    a = book(sched)
    assert len(a["ref"]) == 6
    assert "09:00" not in times(sched, "checkup", "2027-01-12", "dr-hale")
    assert "08:30" not in times(sched, "new-patient", "2027-01-12", "dr-hale")
    with pytest.raises(BookingError):
        book(sched, conv="web:b")


def test_same_request_twice_is_one_booking(sched):
    assert book(sched)["ref"] == book(sched)["ref"]


def test_simultaneous_bookings_only_one_wins(store):
    results = []

    def attempt(i):
        try:
            store.create_appointment(ref=f"R{i}", conv_id=f"c{i}", channel="web",
                                     service="checkup", provider="dr-hale", start=NOW + 90000,
                                     end=NOW + 91800, name="N", phone="5551234")
            results.append("ok")
        except SlotTaken:
            results.append("taken")
    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(8)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(results) == ["ok"] + ["taken"] * 7


@pytest.mark.parametrize("bad", [{"name": " "}, {"phone": "12"}, {"email": "nope"},
                                 {"start": "tomorrow"}, {"start": "2027-01-12T09:10"},
                                 {"service_id": "surgery"}])
def test_bad_booking_data(sched, bad):
    args = {"service_id": "checkup", "start": "2027-01-12T09:00", **bad}
    with pytest.raises(BookingError):
        sched.book(**{"conv_id": "c", "channel": "web", "provider_id": "dr-hale",
                      "name": "Jamie Fox", "phone": "5125550199", **args})


def test_move_and_cancel_free_the_time(sched, store):
    a = book(sched)
    moved = sched.reschedule("web:a", a["ref"], "2027-01-13T10:30")
    assert BUSINESS.local(moved["start"]).day == 13
    assert "09:00" in times(sched, "checkup", "2027-01-12", "dr-hale")
    sched.cancel("web:a", a["ref"])
    assert "10:30" in times(sched, "checkup", "2027-01-13", "dr-hale")
    assert store.appointment(a["ref"])["status"] == "cancelled"


def test_failed_move_keeps_the_old_time(sched, store):
    a = book(sched)
    other = book(sched, "2027-01-12T10:00", conv="web:b")
    with pytest.raises(SlotTaken):
        store.move_appointment(a["ref"], "dr-hale", other["start"], other["end"])
    assert store.appointment(a["ref"])["start"] == a["start"]
    assert "09:00" not in times(sched, "checkup", "2027-01-12", "dr-hale")


def test_strangers_cannot_change_a_visit(sched):
    a = book(sched)
    for phone in ("", "512-555-0000", "99"):
        with pytest.raises(BookingError):
            sched.cancel("web:stranger", a["ref"], phone)
    assert sched.find("web:other", a["ref"].lower(), "+1 512 555 0199")["ref"] == a["ref"]


def test_online_changes_close_before_the_visit(sched, clock):
    a = book(sched)
    clock.t = a["start"] - 3600
    with pytest.raises(BookingError, match="call"):
        sched.cancel("web:a", a["ref"])


# --- reminders --------------------------------------------------------------------------------
def test_reminder_is_sent_once(sched, store, clock):
    a = book(sched, "2027-01-13T10:30")
    assert store.claim_reminders(24) == []                  # more than 24 hours away
    clock.t = a["start"] - 23 * 3600
    assert [r["ref"] for r in store.claim_reminders(24)] == [a["ref"]]
    assert store.claim_reminders(24) == []
    clock.t += 1900                                         # n8n never confirmed: offer again
    assert len(store.claim_reminders(24)) == 1
    assert store.reminder_sent(a["ref"])
    clock.t += 1900
    assert store.claim_reminders(24) == []


# --- knowledge base ------------------------------------------------------------------------------
@pytest.mark.parametrize("question,title", [
    ("Do you take Cigna insurance?", "Insurance plans"),
    ("where can I park my car", "Parking and how to find us"),
    ("I'm scared of the dentist", "Nervous patients and sedation"),
    ("my kid is 5, do you see children", "Children and minimum age"),
    ("is there a cancellation fee", "Cancellation and late changes"),
    ("do you do invisalign", "Crowns, implants and braces"),
    ("can I pay monthly", "Payment plans"),
])
def test_search_finds_the_right_passage(question, title):
    assert title in [p.title for _, p in KB.search(question)]


def test_search_admits_it_does_not_know():
    assert KB.search("do you sell gift vouchers for helicopter rides") == []


# --- assistant ------------------------------------------------------------------------------------
class Block(SimpleNamespace):
    def model_dump(self, **_):
        return dict(self.__dict__)


def text(t):
    return Block(type="text", text=t)


def use(tool, /, **args):
    return Block(type="tool_use", id=f"tu_{tool}", name=tool, input=args)


class FakeClaude:
    """Plays back a script; each item is a list of content blocks, or an exception."""

    def __init__(self, *script, stop=None):
        self.script, self.stop, self.requests = list(script), stop, []
        self.messages = self

    def create(self, **kw):
        self.requests.append(json.loads(json.dumps(kw)))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        tool = any(b.type == "tool_use" for b in step)
        return SimpleNamespace(
            content=step, stop_reason=self.stop or ("tool_use" if tool else "end_turn"),
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100,
                                  cache_creation_input_tokens=0, cache_read_input_tokens=0))


def assistant(store, sched, client, **kw):
    return Assistant(BUSINESS, store, sched, KB, client, **kw)


def last_result(client):
    r = client.requests[-1]["messages"][-1]["content"][0]
    return json.loads(r["content"]), r["is_error"]


def test_full_booking_conversation(store, sched):
    c = FakeClaude(
        [use("find_free_times", service_id="cleaning", date="2027-01-12")],
        [text("I have 8:00 or 9:30. Which is better?")],
        [use("book_visit", service_id="cleaning", provider_id="lena", start="2027-01-12T09:30",
             name="Jamie Fox", phone="5125550199")],
        [text("You're booked.")])
    a = assistant(store, sched, c)
    assert "9:30" in a.answer("web:a", "web", "Cleaning on Tuesday?").text
    assert "09:30" in json.loads(c.requests[1]["messages"][-1]["content"][0]["content"])["free"]["lena"]
    r = a.answer("web:a", "web", "9:30, Jamie Fox, 5125550199, yes")
    assert r.booking["provider"] == "Lena Ortiz" and r.source == "ai"
    assert store.upcoming("web:a")[0]["ref"] == r.booking["ref"]
    assert store.conversation("web:a")["name"] == "Jamie Fox"
    assert [e["kind"] for e in store.due_events()] == ["appointment.booked"]
    assert store.spent_today() == pytest.approx(4 * 0.00015)


def test_earlier_turns_are_never_rewritten(store, sched):
    """Changing earlier turns would break the prompt cache and Claude's thinking blocks."""
    c = FakeClaude([text("Hi!")], [text("Yes.")])
    a = assistant(store, sched, c)
    a.answer("web:a", "web", "hello")
    a.answer("web:a", "web", "are you open today?")
    first, second = c.requests
    assert second["messages"][:1] == first["messages"]
    assert second["system"] == first["system"]


def test_invented_time_is_refused_by_code(store, sched):
    c = FakeClaude([use("book_visit", service_id="cleaning", provider_id="lena",
                        start="2027-01-16T09:30", name="Jamie Fox", phone="5125550199")],
                   [text("Sorry, we are closed on Saturday.")])
    r = assistant(store, sched, c).answer("web:a", "web", "Saturday 9:30")
    out, failed = last_result(c)
    assert failed and "not available" in out["error"] and r.booking is None


@pytest.mark.parametrize("msg", ["I want to speak to a human", "Can I talk to someone please?",
                                 "agent", "get me a real person"])
def test_keywords_bring_in_a_person_without_ai(store, sched, msg):
    c = FakeClaude()
    a = assistant(store, sched, c)
    assert a.answer("web:a", "web", msg).handoff
    assert store.conversation("web:a")["mode"] == "human"
    assert a.answer("web:a", "web", "hello?").source == "person"        # the AI stays quiet
    assert c.requests == []
    assert [e["kind"] for e in store.due_events()] == ["handoff.requested", "handoff.message"]


def test_normal_messages_do_not_trigger_handoff(store, sched):
    c = FakeClaude([text("ok")], [text("ok")])
    a = assistant(store, sched, c)
    for m in ("My insurance agent said I'm covered", "Is the hygienist a nice person?"):
        assert not a.answer("web:a", "web", m).handoff


def test_unknown_answer_is_logged_for_the_owner(store, sched):
    c = FakeClaude([use("search_knowledge", query="gift vouchers")], [text("I'm not sure.")])
    assistant(store, sched, c).answer("web:a", "web", "Do you sell gift vouchers?")
    assert last_result(c)[0]["found"] is False
    assert store.dashboard(False)["topics"] == [
        {"topic": "Not in the knowledge base", "n": 1, "answered": 0}]


def test_api_outage_and_spent_budget_fall_back(store, sched):
    a = assistant(store, sched, FakeClaude(RuntimeError("down")))
    r = a.answer("web:a", "web", "Do you take Cigna insurance?")
    assert r.source == "fallback" and "Cigna" in r.text and BUSINESS.phone in r.text
    c = FakeClaude()
    r = assistant(store, sched, c, daily_budget_usd=0.0).answer("web:b", "web", "zzz")
    assert r.source == "fallback" and BUSINESS.phone in r.text and not c.requests


def test_endless_tool_loop_goes_to_a_person(store, sched):
    c = FakeClaude(*[[use("my_visits")] for _ in range(20)])
    assert assistant(store, sched, c).answer("web:a", "web", "hm").handoff
    assert len(c.requests) == Assistant.MAX_ROUNDS
    assert store.history("web:a") == []


def test_refusal_is_not_kept_in_history(store, sched):
    c = FakeClaude([text("")], stop="refusal")
    r = assistant(store, sched, c).answer("web:a", "web", "something odd")
    assert BUSINESS.phone in r.text and store.history("web:a") == []


def test_unknown_model_has_no_price(store, sched):
    with pytest.raises(ValueError):
        assistant(store, sched, None, model="something-new")


# --- Google Calendar ----------------------------------------------------------------------------
class FakeGoogle:
    def __init__(self):
        self.events, self.down = {}, False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(503)
        id_ = req.url.path.rsplit("/", 1)[1]
        if req.method == "GET":
            return httpx.Response(200, json={"items": list(self.events.values())})
        if req.method == "DELETE":
            return httpx.Response(204 if self.events.pop(id_, None) else 410)
        body = json.loads(req.content)
        if req.method == "PUT" and id_ not in self.events:
            return httpx.Response(404)
        self.events[body["id"]] = body
        return httpx.Response(200, json=body)


@pytest.fixture
def google(store):
    fake = FakeGoogle()
    cal = GoogleCalendar({p: f"{p}@group.calendar.google.com" for p in BUSINESS.providers},
                         BUSINESS.tz, token=lambda: "t",
                         http=httpx.Client(transport=httpx.MockTransport(fake)))
    return fake, Scheduler(BUSINESS, store, cal)


def test_busy_time_in_google_is_not_offered(google):
    fake, s = google
    fake.events["x"] = {"id": "x", "start": {"dateTime": "2027-01-12T09:00:00-06:00"},
                        "end": {"dateTime": "2027-01-12T11:00:00-06:00"}}
    t = times(s, "checkup", "2027-01-12", "dr-hale")
    assert "08:30" in t and "11:00" in t and not {"09:00", "10:30"} & set(t)
    fake.events["x"] = {"id": "x", "start": {"date": "2027-01-12"}, "end": {"date": "2027-01-13"}}
    assert times(s, "checkup", "2027-01-12", "dr-hale") == []          # all-day event


def test_visit_reaches_google_after_an_outage(google, store, clock):
    fake, s = google
    out = Outbox(store, s)
    a = book(s)
    fake.down = True
    out.run_once()
    assert not fake.events
    fake.down = False
    clock.t += 10
    out.run_once()
    out.run_once()
    assert len(fake.events) == 1 and store.appointment(a["ref"])["event_id"]
    s.reschedule("web:a", a["ref"], "2027-01-12T09:30")                # its own event is ignored
    s.cancel("web:a", a["ref"])
    out.run_once()
    assert not fake.events


def test_assistant_does_not_promise_times_when_google_is_down(google, store):
    fake, s = google
    fake.down = True
    c = FakeClaude([use("find_free_times", service_id="cleaning", date="2027-01-12")],
                   [text("We'll call you back.")])
    assistant(store, s, c).answer("web:a", "web", "Cleaning on Tuesday?")
    out, failed = last_result(c)
    assert failed and "cannot be reached" in out["error"]


# --- outbox -----------------------------------------------------------------------------------------
def test_events_are_retried_then_marked_dead(store, sched, clock):
    calls = []

    def n8n(req):
        calls.append(req.headers["x-frontdesk-secret"])
        return httpx.Response(500 if len(calls) < 3 else 200)
    out = Outbox(store, sched, "http://n8n/webhook", "s3cret",
                 httpx.Client(transport=httpx.MockTransport(n8n)))
    store.enqueue("lead.saved", {"name": "J"})
    assert out.run_once() == 0 and out.run_once() == 0 and len(calls) == 1      # waits first
    clock.t += 5
    assert out.run_once() == 0
    clock.t += 15
    assert out.run_once() == 1 and set(calls) == {"s3cret"}

    out.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    store.enqueue("lead.saved", {"name": "K"})
    for _ in range(MAX_ATTEMPTS + 2):
        out.run_once()
        clock.t += 3600
    assert store.dead_events() == 1


def test_old_conversations_are_deleted(store, sched, clock):
    store.ensure_conversation("web:a", "web")
    store.add_message("web:a", "customer", "hi")
    a = book(sched)
    clock.t += 8 * 86400
    store.purge(7)
    assert store.conversation("web:a") is None and store.messages("web:a") == []
    assert store.appointment(a["ref"]) is None


@pytest.mark.parametrize("message, person", [
    ("human please, my order is late", True), ("Agent pls", True), ("a person please", True),
    ("person of contact for billing?", False), ("is the human body model free?", False),
])
def test_short_requests_for_a_person(message, person):
    assert bool(WANTS_PERSON.search(message)) is person


@pytest.mark.parametrize("message, person", [
    ("I want to talk to a human", True), ("Agent", True), ("hi!\ncan i speak with someone please", True),
    ("am i talking to a real person or a bot?", False), ("Are you a real person?", False),
    ("Do you treat nervous people?", False), ("Is this a live agent?", False)])
def test_who_asks_for_a_person(message, person):
    assert bool(WANTS_PERSON.search(message)) is person
