"""The business: opening hours, people and services, read from business.toml."""

import tomllib
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    minutes: int
    price: str
    providers: tuple[str, ...]


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    role: str
    days: tuple[str, ...]
    lunch: tuple[time, time] | None


@dataclass(frozen=True)
class Business:
    name: str
    assistant_name: str
    tz: ZoneInfo
    address: str
    phone: str
    email: str
    booking: dict
    hours: dict[str, tuple[time, time]]
    closed: dict[date, str]
    providers: dict[str, Provider]
    services: dict[str, Service]

    def facts(self) -> str:
        """Core facts for the system prompt. Details come from the knowledge base."""
        hours = "; ".join(f"{d} {self.hours[d][0]:%H:%M}-{self.hours[d][1]:%H:%M}"
                          if d in self.hours else f"{d} closed" for d in DAYS)
        lines = [f"Business: {self.name}, {self.address}. Phone {self.phone}, email {self.email}.",
                 f"Hours ({self.tz.key}): {hours}.",
                 "Closed on: " + ", ".join(f"{d} ({why})" for d, why in self.closed.items()) + ".",
                 "Services (id | name | minutes | price | providers):"]
        lines += [f"- {s.id} | {s.name} | {s.minutes} | {s.price} | {', '.join(s.providers)}"
                  for s in self.services.values()]
        lines.append("Providers (id | name | role | works on):")
        lines += [f"- {p.id} | {p.name} | {p.role} | {', '.join(p.days)}"
                  for p in self.providers.values()]
        return "\n".join(lines)

    def local(self, ts: int) -> datetime:
        return datetime.fromtimestamp(ts, self.tz)

    def spoken(self, ts: int) -> str:
        d = self.local(ts)
        return f"{d:%A, %B} {d.day} at {d.hour % 12 or 12}:{d:%M} {'am' if d.hour < 12 else 'pm'}"


def _pair(value) -> tuple[time, time]:
    start, end = (time.fromisoformat(v) for v in value)
    if start >= end:
        raise ValueError(f"start must be before end: {value}")
    return start, end


def load_business(path: Path) -> Business:
    raw = tomllib.loads(Path(path).read_text("utf-8"))
    b = raw["business"]
    providers = {p["id"]: Provider(p["id"], p["name"], p["role"], tuple(p["days"]),
                                   _pair(p["lunch"]) if p.get("lunch") else None)
                 for p in raw["providers"]}
    services = {s["id"]: Service(s["id"], s["name"], int(s["minutes"]), s["price"],
                                 tuple(s["providers"])) for s in raw["services"]}
    step = int(raw["booking"]["slot_step_minutes"])
    for s in services.values():
        unknown = set(s.providers) - providers.keys()
        if unknown or not s.providers:
            raise ValueError(f"service {s.id}: unknown or missing providers {unknown}")
        if s.minutes <= 0 or s.minutes % 15 or step % 15:
            raise ValueError("service length and slot step must be multiples of 15 minutes")
    return Business(
        name=b["name"], assistant_name=b["assistant_name"], tz=ZoneInfo(b["timezone"]),
        address=b["address"], phone=b["phone"], email=b["email"], booking=raw["booking"],
        hours={d: _pair(v) for d, v in raw["hours"].items()},
        closed={date.fromisoformat(c["date"]): c.get("reason", "closed")
                for c in raw.get("closed", [])},
        providers=providers, services=services)
