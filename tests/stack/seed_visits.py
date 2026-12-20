"""Runs inside the app container: two visits tomorrow that are due a reminder."""
from sqlalchemy import update

from app.business import load_business
from app.config import Settings
from app.scheduling import Scheduler
from app.store import Store, appointments

s = Settings.from_env()
b, store = load_business(s.business_config), Store(s.database_url)
sched, now = Scheduler(b, store), store.now()
for who, email in (("Pat Phone", ""), ("Eve Email", "eve@example.com")):
    for hours in (30, 54, 78, 102):                  # the next day the clinic is open
        day = b.local(now + hours * 3600).date().isoformat()
        slots = sched.open_slots("checkup", day)
        if slots:
            break
    a = sched.book(conv_id=f"web:{who}", channel="web", service_id="checkup", name=who,
                   provider_id=slots[0]["provider"], phone="512-555-0100", email=email,
                   start=b.local(slots[0]["start"]).isoformat())
    with store.db.begin() as c:                      # move it to 20 hours from now
        c.execute(update(appointments).where(appointments.c.ref == a["ref"]).values(
            start=now + 20 * 3600, created_at=now - 7200))
