"""Google Calendar: reads busy times and writes visits. One calendar per provider."""

import logging
import threading
from datetime import datetime, timezone

import httpx

log = logging.getLogger(__name__)
API = "https://www.googleapis.com/calendar/v3"
SCOPE = "https://www.googleapis.com/auth/calendar"


class CalendarError(Exception):
    """The calendar could not be reached. We never guess that a time is free."""


class NoCalendar:
    """Used when Google Calendar is not connected: our own database is the calendar."""
    enabled = False

    def busy(self, provider: str, start: int, end: int, ignore_event: str = "") -> list:
        return []


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _ts(value: dict, tz) -> int:
    if "dateTime" in value:
        return int(datetime.fromisoformat(value["dateTime"]).timestamp())
    return int(datetime.fromisoformat(value["date"]).replace(tzinfo=tz).timestamp())


class GoogleCalendar:
    enabled = True

    def __init__(self, calendars: dict[str, str], tz, credentials_file: str = "", *,
                 http: httpx.Client | None = None, token=None):
        self.calendars, self.tz = calendars, tz
        self.http = http or httpx.Client(timeout=10)
        self._lock = threading.Lock()
        if token:
            self._token = token
        else:
            from google.oauth2 import service_account
            self._creds = service_account.Credentials.from_service_account_file(
                credentials_file, scopes=[SCOPE])
            self._token = self._google_token

    def _google_token(self) -> str:
        from google.auth.transport.requests import Request
        with self._lock:
            if not self._creds.valid:
                self._creds.refresh(Request())
            return self._creds.token

    def _call(self, method: str, path: str, *, ok=(), **kw) -> dict:
        try:
            r = self.http.request(method, API + path,
                                  headers={"Authorization": f"Bearer {self._token()}"}, **kw)
        except Exception as e:                       # network, or Google refused the credentials
            raise CalendarError(f"{method} failed: {type(e).__name__}") from e
        if r.status_code >= 400 and r.status_code not in ok:
            raise CalendarError(f"{method} failed: HTTP {r.status_code}")
        return r.json() if r.content and r.status_code < 400 else {}

    def _path(self, provider: str) -> str:
        if provider not in self.calendars:
            raise CalendarError(f"no calendar configured for {provider}")
        return f"/calendars/{httpx.URL('', params={'c': self.calendars[provider]}).query.decode()[2:]}/events"

    def busy(self, provider: str, start: int, end: int, ignore_event: str = "") -> list:
        out, page = [], None
        while True:
            params = {"timeMin": _iso(start), "timeMax": _iso(end), "singleEvents": "true",
                      "maxResults": "250"}
            if page:
                params["pageToken"] = page
            data = self._call("GET", self._path(provider), params=params)
            for e in data.get("items", []):
                if (e.get("status") == "cancelled" or e.get("transparency") == "transparent"
                        or (ignore_event and e.get("id") == ignore_event)):
                    continue
                out.append((_ts(e["start"], self.tz), _ts(e["end"], self.tz)))
            page = data.get("nextPageToken")
            if not page:
                return out

    def sync(self, a: dict, title: str, old_provider: str = "") -> str:
        """Makes the calendar match the appointment. Safe to repeat: the event id comes from the
        booking code, so a retry updates the same event instead of adding a second one."""
        # event ids may use 0-9 and a-v only, so the code is written in hex
        event_id = "fd" + a["ref"].encode().hex()
        if old_provider and old_provider != a["provider"]:
            self._call("DELETE", f"{self._path(old_provider)}/{event_id}", ok=(404, 410))
        path = self._path(a["provider"])
        if a["status"] == "cancelled":
            self._call("DELETE", f"{path}/{event_id}", ok=(404, 410))
            return event_id
        body = {"id": event_id, "status": "confirmed", "summary": title,
                "description": f"Booking code {a['ref']}\nPhone {a['phone']}\n"
                               f"Booked by the AI front desk ({a['channel']})",
                "start": {"dateTime": _iso(a["start"])}, "end": {"dateTime": _iso(a["end"])}}
        try:
            r = self.http.put(API + f"{path}/{event_id}", json=body,
                              headers={"Authorization": f"Bearer {self._token()}"})
        except Exception as e:
            raise CalendarError(f"PUT failed: {type(e).__name__}") from e
        if r.status_code == 404:
            self._call("POST", path, json=body)
        elif r.status_code >= 400:
            raise CalendarError(f"PUT failed: HTTP {r.status_code}")
        return event_id
