"""Fills the public demo panel with fictional customers:  python -m app.seed

Names, numbers (555-01xx is reserved for fiction) and chats are invented. Seeded rows are marked
demo=1: they are never sent to n8n or Google and real visitors never see each other's chats.
Run it again at any time to move the sample data to the current week.
"""

import logging
import random

from sqlalchemy import delete, insert, select, update

from .business import load_business
from .config import Settings
from .scheduling import BookingError, Scheduler
from .store import Store, appointments, cells, conversations, messages, questions

NAMES = ["Avery Stone", "Jordan Pike", "Casey Holt", "Riley Marsh", "Morgan Vale", "Quinn Archer",
         "Taylor Brook", "Reese Calder", "Skyler Finch", "Rowan Hale", "Emerson Lake",
         "Parker Dunn", "Harper Wells", "Finley Cross", "Sage Morrow", "Dakota Reed",
         "Jamie North", "Blake Summers", "Drew Ashby", "Kendall Frost"]
TOPICS = [("Insurance plans", "Do you take Cigna?", "Yes, we are in network with Cigna DPPO. Would you like to book a visit?", 1),
          ("Prices", "How much is a cleaning?", "A cleaning is $120 and takes about an hour. Shall I look for a time?", 1),
          ("Cancellation and late changes", "Is there a fee if I cancel?", "It's free up to 24 hours before the visit. After that there is a $40 fee.", 1),
          ("Parking and how to find us", "Where can I park?", "Patients park free for up to two hours in the garage behind the building.", 1),
          ("Nervous patients and sedation", "I'm really nervous about dentists", "You're not alone. We can plan extra time, and we offer laughing gas for $65.", 1),
          ("Children and minimum age", "Do you see kids? Mine is 5", "Yes, we see children from age 4. A parent needs to stay in the building.", 1),
          ("Not in the knowledge base", "Do you sell gift cards?", "I'm not sure about gift cards. Would you like me to ask the team?", 0)]
WEIGHTS = [9, 8, 4, 4, 5, 3, 4]
CHANNELS = ["web", "whatsapp", "telegram", "voice"]


def seed(store: Store, scheduler: Scheduler, count: int = 64) -> None:
    rng, now = random.Random(42), store.now()
    with store.db.begin() as c:
        old = select(conversations.c.id).where(conversations.c.demo == 1)
        c.execute(delete(cells).where(cells.c.ref.in_(
            select(appointments.c.ref).where(appointments.c.demo == 1))))
        for t in (messages, questions):
            c.execute(delete(t).where(t.c.conv_id.in_(old)))
        c.execute(delete(appointments).where(appointments.c.demo == 1))
        c.execute(delete(conversations).where(conversations.c.demo == 1))

    services = list(scheduler.business.services)
    for i in range(count):
        at = now - int(rng.random() ** 1.3 * 29 * 86400) - 1800
        conv, channel = f"demo:{i:03d}", rng.choices(CHANNELS, [10, 6, 3, 4])[0]
        name, phone = NAMES[i % len(NAMES)], f"512-555-01{i % 100:02d}"
        topic, question, answer, known = rng.choices(TOPICS, WEIGHTS)[0]
        handoff, wants = rng.random() < 0.12, rng.random() < 0.42
        lines = [("customer", question), ("assistant", answer)]
        if handoff:
            lines += [("customer", "Can I talk to someone about my last bill?"),
                      ("assistant", "Of course. I've passed this chat to our team and they will reply here."),
                      ("staff", "Hi, this is the front desk. I'm looking at your bill now.")]
        booked = None
        if wants and not handoff:
            service = rng.choice(services)
            day = scheduler.business.local(now + rng.randint(1, 18) * 86400).date().isoformat()
            slots = scheduler.open_slots(service, day)
            if slots:
                slot = rng.choice(slots)
                start = scheduler.business.local(slot["start"]).isoformat()
                try:
                    booked = scheduler.book(conv_id=conv, channel=channel, service_id=service,
                                            provider_id=slot["provider"], start=start, name=name,
                                            phone=phone, demo=1)
                except BookingError:
                    booked = None
        if booked:
            d = scheduler.describe(booked)
            lines += [("customer", f"Can I book: {d['service'].lower()}?"),
                      ("assistant", f"{d['when']} with {d['provider']} is free. Shall I book it? I need your full name and phone number."),
                      ("customer", f"Yes please. {name}, {phone}"),
                      ("assistant", f"Done! {d['service']} on {d['when']} with {d['provider']}. Your booking code is {d['ref']}.")]
        with store.db.begin() as c:
            c.execute(insert(conversations).values(
                id=conv, channel=channel, mode="human" if handoff and i % 3 == 0 else "ai",
                handoff_at=at + 60 if handoff else None, demo=1, created_at=at, last_at=at + 200,
                handoff_reason="Billing question" if handoff else "", history="[]",
                name=name if booked or handoff else "", phone=phone if booked else "", email="",
                interest=d["service"] if booked else ""))
            c.execute(insert(messages), [{"conv_id": conv, "role": r, "text": t, "ms": None,
                                          "at": at + n * 25} for n, (r, t) in enumerate(lines)])
            c.execute(insert(questions).values(conv_id=conv, topic=topic, question=question,
                                               answered=known, at=at))
            c.execute(update(appointments).where(appointments.c.conv_id == conv)
                      .values(created_at=at))


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    s = Settings.from_env()
    business, store = load_business(s.business_config), Store(s.database_url)
    seed(store, Scheduler(business, store))
    print("Demo data is ready.")


if __name__ == "__main__":
    main()
