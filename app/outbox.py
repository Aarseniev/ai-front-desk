"""Delivers events to n8n and Google Calendar, and retries until they arrive.

Events are written to the database first, so a restart or an outage of another service never
loses a lead. After MAX_ATTEMPTS an event is marked "dead" and shown in the admin panel.
"""

import json
import logging
import threading

import httpx

from .calendars import CalendarError

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 12
DELAYS = [5, 15, 60, 300, 900, 3600]             # seconds; the last one repeats


class Outbox:
    def __init__(self, store, scheduler, webhook_url: str = "", secret: str = "",
                 http: httpx.Client | None = None, housekeeping=None):
        self.store, self.scheduler = store, scheduler
        self.url, self.secret = webhook_url, secret
        self.http = http or httpx.Client(timeout=15)
        self.housekeeping = housekeeping
        self._stop = threading.Event()
        self._run_lock = threading.Lock()

    def _deliver(self, e: dict) -> None:
        payload = json.loads(e["payload"])
        if e["kind"] == "calendar.sync":
            a = self.store.appointment(payload["ref"])
            if a and self.scheduler.calendar.enabled:
                service = self.scheduler.business.services[a["service"]]
                self.store.set_event_id(a["ref"], self.scheduler.calendar.sync(
                    a, f"{service.name}: {a['name']}", payload.get("old_provider", "")))
            return
        if not self.url:
            return                                # n8n is optional
        r = self.http.post(self.url, headers={"X-Frontdesk-Secret": self.secret}, json={
            "id": e["id"], "type": e["kind"], "created_at": e["created_at"], "data": payload})
        r.raise_for_status()

    def run_once(self) -> int:
        """Sends everything that is due. Returns how many events were delivered."""
        done = 0
        with self._run_lock:
            for e in self.store.due_events():
                attempts = e["attempts"] + 1
                try:
                    self._deliver(e)
                except (httpx.HTTPError, CalendarError, KeyError) as err:
                    dead = attempts >= MAX_ATTEMPTS
                    delay = DELAYS[min(attempts - 1, len(DELAYS) - 1)]
                    self.store.event_result(e["id"], attempts, "dead" if dead else "pending",
                                            self.store.now() + delay, f"{type(err).__name__}: {err}")
                    log.log(logging.ERROR if dead else logging.WARNING,
                            "event %s (%s) failed, attempt %s", e["id"], e["kind"], attempts)
                else:
                    self.store.event_result(e["id"], attempts, "done", self.store.now())
                    done += 1
        return done

    def start(self) -> None:
        def loop():
            ticks = 0
            while not self._stop.wait(2):
                ticks += 1
                try:
                    self.run_once()
                    if self.housekeeping and ticks % 30 == 1:
                        self.housekeeping()
                except Exception:
                    log.exception("outbox worker error")
        threading.Thread(target=loop, daemon=True, name="outbox").start()

    def stop(self) -> None:
        self._stop.set()
