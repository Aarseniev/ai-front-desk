"""Database access. SQLite for a laptop or tests, PostgreSQL in production (DATABASE_URL)."""

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (BigInteger, Column, Float, Index, Integer, MetaData, String, Table, Text,
                        and_, create_engine, delete, event, func, insert, or_, select, update)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

meta = MetaData()

conversations = Table(
    "conversations", meta,
    Column("id", String(120), primary_key=True),
    Column("channel", String(20), nullable=False),
    Column("mode", String(10), nullable=False, default="ai"),     # ai | human
    Column("handoff_reason", Text, default=""),
    Column("handoff_at", BigInteger),
    Column("name", String(120), default=""),
    Column("phone", String(60), default=""),
    Column("email", String(160), default=""),
    Column("interest", String(200), default=""),
    Column("history", Text, default="[]"),                        # Claude messages, as JSON
    Column("demo", Integer, nullable=False, default=0),           # 1 = seeded fictional data
    Column("created_at", BigInteger, nullable=False),
    Column("last_at", BigInteger, nullable=False))

messages = Table(
    "messages", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("conv_id", String(120), nullable=False, index=True),
    Column("role", String(10), nullable=False),                   # customer | assistant | staff
    Column("text", Text, nullable=False),
    Column("ms", Integer),                                        # time to answer
    Column("at", BigInteger, nullable=False))

appointments = Table(
    "appointments", meta,
    Column("ref", String(12), primary_key=True),
    Column("conv_id", String(120), nullable=False, index=True),
    Column("channel", String(20), nullable=False),
    Column("service", String(60), nullable=False),
    Column("provider", String(60), nullable=False),
    Column("start", BigInteger, nullable=False, index=True),
    Column("end", BigInteger, nullable=False),
    Column("name", String(120), nullable=False),
    Column("phone", String(60), nullable=False),
    Column("email", String(160), default=""),
    Column("status", String(12), nullable=False, default="booked"),     # booked | cancelled
    Column("reminder", String(12), nullable=False, default="pending"),  # pending | claimed | sent
    Column("reminder_at", BigInteger),
    Column("event_id", String(200), default=""),
    Column("demo", Integer, nullable=False, default=0),
    Column("created_at", BigInteger, nullable=False))

# One row per provider and 15-minute cell. The primary key makes double booking impossible,
# whatever the number of servers or simultaneous customers.
cells = Table(
    "cells", meta,
    Column("provider", String(60), primary_key=True),
    Column("cell", BigInteger, primary_key=True),
    Column("ref", String(12), nullable=False, index=True))

questions = Table(
    "questions", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("conv_id", String(120), nullable=False, index=True),
    Column("topic", String(200), nullable=False),
    Column("question", Text, nullable=False),
    Column("answered", Integer, nullable=False),
    Column("at", BigInteger, nullable=False))

outbox = Table(
    "outbox", meta,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("id", String(36), nullable=False, unique=True),
    Column("kind", String(40), nullable=False),
    Column("payload", Text, nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("next_at", BigInteger, nullable=False),
    Column("state", String(10), nullable=False, default="pending"),     # pending | done | dead
    Column("error", Text, default=""),
    Column("created_at", BigInteger, nullable=False))
Index("ix_outbox_due", outbox.c.state, outbox.c.next_at)

usage = Table(
    "usage", meta,
    Column("day", String(10), primary_key=True),
    Column("calls", Integer, nullable=False, default=0),
    Column("cost_usd", Float, nullable=False, default=0.0))

seen = Table(
    "seen", meta,
    Column("id", String(200), primary_key=True),
    Column("at", BigInteger, nullable=False))

counters = Table(
    "counters", meta,
    Column("key", String(120), primary_key=True),
    Column("n", Integer, nullable=False),
    Column("at", BigInteger, nullable=False))


class SlotTaken(Exception):
    pass


def utc_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


class Store:
    CELL = 15 * 60

    def __init__(self, url: str, clock=time.time):
        self.clock = clock
        parsed = make_url(url)
        sqlite = parsed.get_backend_name() == "sqlite"
        if sqlite and parsed.database and parsed.database != ":memory:":
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        self.db = create_engine(url, pool_pre_ping=True,
                                connect_args={"timeout": 15} if sqlite else {})
        if sqlite:
            @event.listens_for(self.db, "connect")
            def _pragmas(conn, _):
                conn.execute("PRAGMA journal_mode=WAL")
        meta.create_all(self.db)

    def now(self) -> int:
        return int(self.clock())

    def ping(self) -> bool:
        with self.db.connect() as c:
            return c.scalar(select(1)) == 1

    def _rows(self, query) -> list[dict]:
        with self.db.connect() as c:
            return [dict(r) for r in c.execute(query).mappings()]

    def _one(self, query) -> dict | None:
        rows = self._rows(query)
        return rows[0] if rows else None

    # conversations ---------------------------------------------------------------
    def conversation(self, conv_id: str) -> dict | None:
        return self._one(select(conversations).where(conversations.c.id == conv_id))

    def ensure_conversation(self, conv_id: str, channel: str) -> dict:
        row = self.conversation(conv_id)
        if row:
            return row
        now = self.now()
        try:
            with self.db.begin() as c:
                c.execute(insert(conversations).values(
                    id=conv_id, channel=channel, mode="ai", created_at=now, last_at=now))
        except IntegrityError:
            pass                                     # created by a parallel request
        return self.conversation(conv_id)

    def update_conversation(self, conv_id: str, **values) -> None:
        with self.db.begin() as c:
            c.execute(update(conversations).where(conversations.c.id == conv_id).values(**values))

    def add_message(self, conv_id: str, role: str, text: str, ms: int | None = None) -> int:
        now = self.now()
        with self.db.begin() as c:
            r = c.execute(insert(messages).values(conv_id=conv_id, role=role, text=text,
                                                  ms=ms, at=now))
            c.execute(update(conversations).where(conversations.c.id == conv_id)
                      .values(last_at=now))
            return r.inserted_primary_key[0]

    def messages(self, conv_id: str, after: int = 0) -> list[dict]:
        return self._rows(select(messages).where(
            messages.c.conv_id == conv_id, messages.c.id > after).order_by(messages.c.id))

    def history(self, conv_id: str) -> list:
        row = self.conversation(conv_id)
        return json.loads(row["history"] or "[]") if row else []

    def save_history(self, conv_id: str, history: list) -> None:
        self.update_conversation(conv_id, history=json.dumps(history))

    def add_question(self, conv_id: str, topic: str, question: str, answered: bool) -> None:
        with self.db.begin() as c:
            c.execute(insert(questions).values(
                conv_id=conv_id, topic=topic[:200], question=question[:500],
                answered=int(answered), at=self.now()))

    # appointments ------------------------------------------------------------------
    def _claim_cells(self, c, provider: str, start: int, end: int, ref: str) -> None:
        try:
            c.execute(insert(cells), [{"provider": provider, "cell": t, "ref": ref}
                                      for t in range(start, end, self.CELL)])
        except IntegrityError:
            raise SlotTaken from None

    def busy_cells(self, provider: str, start: int, end: int, except_ref: str = "") -> set[int]:
        return {r["cell"] for r in self._rows(select(cells.c.cell).where(
            cells.c.provider == provider, cells.c.cell >= start, cells.c.cell < end,
            cells.c.ref != except_ref))}

    def create_appointment(self, **a) -> dict:
        """Reserves the time and saves the appointment in one transaction."""
        a.setdefault("created_at", self.now())
        with self.db.begin() as c:
            self._claim_cells(c, a["provider"], a["start"], a["end"], a["ref"])
            c.execute(insert(appointments).values(
                **{"status": "booked", "reminder": "pending", **a}))
        return self.appointment(a["ref"])

    def move_appointment(self, ref: str, provider: str, start: int, end: int) -> dict:
        with self.db.begin() as c:
            c.execute(delete(cells).where(cells.c.ref == ref))
            self._claim_cells(c, provider, start, end, ref)      # a conflict undoes the delete
            c.execute(update(appointments).where(appointments.c.ref == ref).values(
                provider=provider, start=start, end=end, reminder="pending", reminder_at=None))
        return self.appointment(ref)

    def cancel_appointment(self, ref: str) -> bool:
        with self.db.begin() as c:
            r = c.execute(update(appointments).where(
                appointments.c.ref == ref, appointments.c.status == "booked")
                .values(status="cancelled"))
            c.execute(delete(cells).where(cells.c.ref == ref))
            return r.rowcount > 0

    def appointment(self, ref: str) -> dict | None:
        return self._one(select(appointments).where(appointments.c.ref == ref))

    def set_event_id(self, ref: str, event_id: str) -> None:
        with self.db.begin() as c:
            c.execute(update(appointments).where(appointments.c.ref == ref)
                      .values(event_id=event_id))

    def upcoming(self, conv_id: str) -> list[dict]:
        a = appointments.c
        return self._rows(select(appointments).where(
            a.conv_id == conv_id, a.status == "booked", a.start > self.now()).order_by(a.start))

    def claim_reminders(self, hours: int, limit: int = 50) -> list[dict]:
        """Visits due a reminder. Each is handed out once; a claim that was never confirmed
        (n8n stopped half way) is offered again after 30 minutes."""
        now, a, out = self.now(), appointments.c, []
        free = or_(a.reminder == "pending",
                   and_(a.reminder == "claimed", a.reminder_at < now - 1800))
        # someone who booked within the last hour does not need a reminder yet
        due = and_(a.status == "booked", a.demo == 0, a.start > now + 1800,
                   a.start <= now + hours * 3600, a.created_at <= now - 3600, free)
        for row in self._rows(select(appointments).where(due).order_by(a.start).limit(limit)):
            with self.db.begin() as c:
                if c.execute(update(appointments).where(a.ref == row["ref"], due).values(
                        reminder="claimed", reminder_at=now)).rowcount:
                    out.append(row)
        return out

    def reminder_sent(self, ref: str) -> bool:
        with self.db.begin() as c:
            return c.execute(update(appointments).where(
                appointments.c.ref == ref, appointments.c.reminder == "claimed")
                .values(reminder="sent", reminder_at=self.now())).rowcount > 0

    # outbox --------------------------------------------------------------------------
    def enqueue(self, kind: str, payload: dict) -> str:
        id_, now = str(uuid.uuid4()), self.now()
        with self.db.begin() as c:
            c.execute(insert(outbox).values(id=id_, kind=kind, payload=json.dumps(payload),
                                            attempts=0, next_at=now, state="pending",
                                            created_at=now))
        return id_

    def due_events(self, limit: int = 20) -> list[dict]:
        return self._rows(select(outbox).where(
            outbox.c.state == "pending", outbox.c.next_at <= self.now())
            .order_by(outbox.c.seq).limit(limit))

    def event_result(self, id_: str, attempts: int, state: str, next_at: int,
                     error: str = "") -> None:
        with self.db.begin() as c:
            c.execute(update(outbox).where(outbox.c.id == id_).values(
                attempts=attempts, state=state, next_at=next_at, error=error[:500]))

    def dead_events(self) -> int:
        with self.db.connect() as c:
            return c.scalar(select(func.count()).select_from(outbox)
                            .where(outbox.c.state == "dead"))

    # budget, limits, de-duplication -----------------------------------------------------
    def spent_today(self) -> float:
        row = self._one(select(usage.c.cost_usd).where(usage.c.day == utc_day(self.clock())))
        return row["cost_usd"] if row else 0.0

    def add_usage(self, cost: float) -> None:
        day = utc_day(self.clock())
        change = update(usage).where(usage.c.day == day).values(
            calls=usage.c.calls + 1, cost_usd=usage.c.cost_usd + cost)
        with self.db.begin() as c:
            if c.execute(change).rowcount:
                return
        try:
            with self.db.begin() as c:
                c.execute(insert(usage).values(day=day, calls=1, cost_usd=cost))
        except IntegrityError:
            with self.db.begin() as c:
                c.execute(change)

    def hit(self, key: str, limit: int) -> bool:
        """Counts one use of `key`; False when the limit is already reached."""
        if limit <= 0:
            return False
        bump = update(counters).where(counters.c.key == key, counters.c.n < limit).values(
            n=counters.c.n + 1)
        with self.db.begin() as c:
            if c.execute(bump).rowcount:
                return True
        try:
            with self.db.begin() as c:
                c.execute(insert(counters).values(key=key, n=1, at=self.now()))
            return True
        except IntegrityError:
            with self.db.begin() as c:
                return c.execute(bump).rowcount > 0

    def first_time_seen(self, id_: str) -> bool:
        try:
            with self.db.begin() as c:
                c.execute(insert(seen).values(id=id_[:200], at=self.now()))
            return True
        except IntegrityError:
            return False

    # housekeeping -------------------------------------------------------------------------
    def release_stale_handoffs(self, minutes: int) -> int:
        with self.db.begin() as c:
            return c.execute(update(conversations).where(
                conversations.c.mode == "human", conversations.c.demo == 0,
                conversations.c.handoff_at < self.now() - minutes * 60)
                .values(mode="ai")).rowcount

    def purge(self, days: int) -> None:
        """Deletes conversations with no activity for `days`, and everything tied to them."""
        cut = self.now() - days * 86400
        stale = and_(conversations.c.last_at < cut, conversations.c.demo == 0)
        old = select(conversations.c.id).where(stale)
        with self.db.begin() as c:
            c.execute(delete(cells).where(cells.c.ref.in_(
                select(appointments.c.ref).where(appointments.c.conv_id.in_(old)))))
            for t in (messages, questions, appointments):
                c.execute(delete(t).where(t.c.conv_id.in_(old)))
            c.execute(delete(conversations).where(stale))
            c.execute(delete(outbox).where(outbox.c.created_at < cut,
                                           outbox.c.state != "pending"))

    def purge_counters(self) -> None:
        with self.db.begin() as c:
            for t in (seen, counters):
                c.execute(delete(t).where(t.c.at < self.now() - 3 * 86400))

    # reporting ------------------------------------------------------------------------------
    def dashboard(self, demo: bool, days: int = 30) -> dict:
        conv, a, m, q = conversations.c, appointments.c, messages.c, questions.c
        mine = select(conv.id).where(conv.demo == int(demo),
                                     conv.created_at >= self.now() - days * 86400)
        with self.db.connect() as c:
            booked = c.scalar(select(func.count(func.distinct(a.conv_id)))
                              .where(a.conv_id.in_(mine)))
            handed = c.scalar(select(func.count()).where(conv.id.in_(mine),
                                                         conv.handoff_at.is_not(None)))
            avg_ms = c.scalar(select(func.avg(m.ms)).where(m.conv_id.in_(mine),
                                                           m.ms.is_not(None)))
        topics = self._rows(
            select(q.topic, func.count().label("n"), func.sum(q.answered).label("answered"))
            .where(q.conv_id.in_(mine)).group_by(q.topic)
            .order_by(func.count().desc(), q.topic).limit(8))
        per_day, channels, total = {}, {}, 0
        for r in self._rows(select(conv.created_at, conv.channel).where(conv.id.in_(mine))
                            .order_by(conv.created_at)):
            day = utc_day(r["created_at"])
            per_day[day] = per_day.get(day, 0) + 1
            channels[r["channel"]] = channels.get(r["channel"], 0) + 1
            total += 1
        return {"days": days, "conversations": total, "booked": booked, "handoffs": handed,
                "conversion": round(booked / total, 3) if total else 0,
                "avg_reply_ms": round(float(avg_ms)) if avg_ms else None,
                "channels": channels, "topics": topics, "per_day": per_day}

    def list_conversations(self, demo: bool, limit: int = 50) -> list[dict]:
        c = conversations.c
        rows = self._rows(select(c.id, c.channel, c.mode, c.handoff_reason, c.name, c.phone,
                                 c.email, c.interest, c.created_at, c.last_at)
                          .where(c.demo == int(demo)).order_by(c.last_at.desc()).limit(limit))
        booked = {r["conv_id"] for r in self._rows(select(appointments.c.conv_id).where(
            appointments.c.conv_id.in_([r["id"] for r in rows])))}
        return [{**r, "booked": r["id"] in booked} for r in rows]

    def list_appointments(self, demo: bool, limit: int = 100) -> list[dict]:
        a = appointments.c
        return self._rows(select(appointments).where(
            a.demo == int(demo), a.start > self.now() - 86400).order_by(a.start).limit(limit))
