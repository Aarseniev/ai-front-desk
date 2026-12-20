"""Free times, booking, moving and cancelling. All rules are checked here, never by the AI."""

import re
import secrets
from datetime import date, datetime, timedelta

from .business import DAYS, Business, Service
from .calendars import CalendarError, NoCalendar
from .store import SlotTaken, Store

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"      # no 0/O, 1/I/L: easy to read out loud


class BookingError(Exception):
    """Something the customer can fix or should be told; the message is safe to show."""


def new_ref() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(6))


def phone_digits(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


class Scheduler:
    def __init__(self, business: Business, store: Store, calendar=None):
        self.business, self.store = business, store
        self.calendar = calendar or NoCalendar()

    # helpers ---------------------------------------------------------------------
    def _service(self, service_id: str) -> Service:
        if service := self.business.services.get(service_id):
            return service
        raise BookingError("Unknown service. Use one of: " + ", ".join(self.business.services))

    def _parse_day(self, day: str) -> date:
        try:
            return date.fromisoformat(day)
        except (TypeError, ValueError):
            raise BookingError("The date must look like 2027-01-15.") from None

    def _providers(self, service: Service, provider_id: str | None) -> list[str]:
        if not provider_id:
            return list(service.providers)
        if provider_id not in self.business.providers:
            raise BookingError("Unknown provider. Use one of: " + ", ".join(service.providers))
        if provider_id not in service.providers:
            raise BookingError(f"{self.business.providers[provider_id].name} does not do "
                               f"{service.name}. Available: {', '.join(service.providers)}")
        return [provider_id]

    def _at(self, day: date, t) -> int:
        return int(datetime.combine(day, t, self.business.tz).timestamp())

    def _closed_reason(self, day: date) -> str | None:
        if day in self.business.closed:
            return self.business.closed[day]
        name = DAYS[day.weekday()]
        return None if name in self.business.hours else f"closed on {day:%A}s"

    def _window(self) -> tuple[int, int]:
        rules = self.business.booking
        now = self.store.now()
        return now + rules["min_notice_minutes"] * 60, now + rules["horizon_days"] * 86400

    # free times --------------------------------------------------------------------
    def open_slots(self, service_id: str, day: str, provider_id: str | None = None,
                   except_ref: str = "") -> list[dict]:
        """Every start time that can really be booked, from the rules, our database and the
        provider's calendar."""
        service, d = self._service(service_id), self._parse_day(day)
        out = []
        for pid in self._providers(service, provider_id):
            out += self._provider_slots(service, pid, d, except_ref)
        return sorted(out, key=lambda s: (s["start"], s["provider"]))

    def _provider_slots(self, service: Service, pid: str, d: date, except_ref: str) -> list[dict]:
        provider, name = self.business.providers[pid], DAYS[d.weekday()]
        if self._closed_reason(d) or name not in provider.days:
            return []
        opens, closes = (self._at(d, t) for t in self.business.hours[name])
        earliest, latest = self._window()
        if closes <= earliest or opens > latest:
            return []
        taken = [(c, c + Store.CELL) for c in
                 self.store.busy_cells(pid, opens, closes, except_ref)]
        if provider.lunch:
            taken.append(tuple(self._at(d, t) for t in provider.lunch))
        ignore = (self.store.appointment(except_ref) or {}).get("event_id", "") if except_ref else ""
        taken += self.calendar.busy(pid, opens, closes, ignore)
        length, step = service.minutes * 60, self.business.booking["slot_step_minutes"] * 60
        return [{"provider": pid, "start": t} for t in range(opens, closes - length + 1, step)
                if earliest <= t <= latest
                and not any(t < end and start < t + length for start, end in taken)]

    def next_days(self, service_id: str, day: str, provider_id: str | None = None,
                  count: int = 3) -> list[str]:
        """The next dates with at least one free time, for "nothing that day" answers."""
        d, found = self._parse_day(day), []
        for i in range(1, 22):
            candidate = (d + timedelta(days=i)).isoformat()
            if self.open_slots(service_id, candidate, provider_id):
                found.append(candidate)
                if len(found) == count:
                    break
        return found

    def why_empty(self, day: str) -> str:
        d = self._parse_day(day)
        earliest, latest = self._window()
        if self._at(d, datetime.max.time()) < self.store.now():
            return "this date is in the past"
        if self._at(d, datetime.min.time()) > latest:
            return f"online booking is open {self.business.booking['horizon_days']} days ahead"
        return self._closed_reason(d) or "no free time left on this day"

    def _parse_start(self, start: str) -> int:
        try:
            when = datetime.fromisoformat(start)
        except (TypeError, ValueError):
            raise BookingError("The start must look like 2027-01-15T09:30.") from None
        return int((when if when.tzinfo else when.replace(tzinfo=self.business.tz)).timestamp())

    def _check_free(self, service_id: str, provider_id: str, start: str,
                    except_ref: str = "") -> int:
        ts = self._parse_start(start)
        day = self.business.local(ts).date().isoformat()
        if not any(s["start"] == ts for s in
                   self.open_slots(service_id, day, provider_id, except_ref)):
            raise BookingError("That time is not available. Check the free times again and offer "
                               "another one.")
        return ts

    # changes -------------------------------------------------------------------------
    def book(self, *, conv_id: str, channel: str, service_id: str, provider_id: str, start: str,
             name: str, phone: str, email: str = "", demo: int = 0) -> dict:
        service = self._service(service_id)
        name, phone, email = (name or "").strip(), (phone or "").strip(), (email or "").strip()
        if len(name) < 2:
            raise BookingError("A full name is needed.")
        if not 7 <= len(phone_digits(phone)) <= 15:
            raise BookingError("A valid phone number is needed.")
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise BookingError("The email address does not look right.")
        # the same request twice (double click, repeated message) returns the first booking
        wanted = (service_id, provider_id, self._parse_start(start))
        for a in self.store.upcoming(conv_id):
            if (a["service"], a["provider"], a["start"]) == wanted:
                return a
        ts = self._check_free(service_id, provider_id, start)
        if len(self.store.upcoming(conv_id)) >= 3:
            raise BookingError("There are already three upcoming visits in this chat. "
                               "Please ask the front desk to add more.")
        try:
            a = self.store.create_appointment(
                ref=new_ref(), conv_id=conv_id, channel=channel, service=service_id,
                provider=provider_id, start=ts, end=ts + service.minutes * 60,
                name=name[:120], phone=phone[:60], email=email[:160], demo=demo)
        except SlotTaken:
            raise BookingError("Someone has just taken that time. Offer another one.") from None
        self._announce("appointment.booked", a)
        return a

    def find(self, conv_id: str, ref: str, phone: str = "") -> dict:
        """A visit can be changed from the chat that booked it, or with its code and phone."""
        a = self.store.appointment((ref or "").strip().upper())
        same_phone = a and phone_digits(phone)[-7:] == phone_digits(a["phone"])[-7:]
        if not a or a["status"] != "booked" or not (
                a["conv_id"] == conv_id or (len(phone_digits(phone)) >= 7 and same_phone)):
            raise BookingError("No active visit matches that booking code and phone number.")
        cutoff = self.business.booking["cancel_cutoff_hours"]
        if a["start"] - self.store.now() < cutoff * 3600:
            raise BookingError(f"Online changes close {cutoff} hours before the visit. "
                               f"Please call {self.business.phone}.")
        return a

    def reschedule(self, conv_id: str, ref: str, start: str, provider_id: str = "",
                   phone: str = "") -> dict:
        a = self.find(conv_id, ref, phone)
        provider_id = provider_id or a["provider"]
        ts = self._check_free(a["service"], provider_id, start, a["ref"])
        try:
            moved = self.store.move_appointment(a["ref"], provider_id, ts, ts + a["end"] - a["start"])
        except SlotTaken:
            raise BookingError("Someone has just taken that time. Offer another one.") from None
        self._announce("appointment.moved", moved, old=a)
        return moved

    def cancel(self, conv_id: str, ref: str, phone: str = "") -> dict:
        a = self.find(conv_id, ref, phone)
        if self.store.cancel_appointment(a["ref"]):
            self._announce("appointment.cancelled", {**a, "status": "cancelled"})
        return a

    def describe(self, a: dict) -> dict:
        b = self.business
        return {"ref": a["ref"], "service": b.services[a["service"]].name,
                "provider": b.providers[a["provider"]].name, "when": b.spoken(a["start"]),
                "start": b.local(a["start"]).isoformat(), "status": a["status"],
                "name": a["name"], "phone": a["phone"], "email": a["email"] or "",
                "channel": a["channel"], "conversation": a["conv_id"]}

    def _announce(self, kind: str, a: dict, old: dict | None = None) -> None:
        if a["demo"]:
            return
        # Through the outbox: the booking stands even if Google or n8n is down, and both are
        # retried until they have it.
        if self.calendar.enabled:
            self.store.enqueue("calendar.sync", {
                "ref": a["ref"], "old_provider": old["provider"] if old else ""})
        self.store.enqueue(kind, self.describe(a))


__all__ = ["BookingError", "CalendarError", "Scheduler"]
