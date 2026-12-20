"""Runs the test set against the real Claude API:  python -m evals.run

Every chat gets its own empty database, so runs do not affect each other. The checks are plain
code, no AI judges the AI. Writes evals/results/latest.json and prints a summary.
"""

import argparse
import json
import logging
import os
import re
import statistics
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from app.agent import Assistant
from app.business import load_business
from app.config import ROOT, Settings
from app.knowledge import KnowledgeBase
from app.scheduling import Scheduler
from app.store import Store, appointments, outbox

from .cases import CASES

BUSINESS = load_business(ROOT / "config" / "business.toml")
KB = KnowledgeBase.load(ROOT / "knowledge")
NOW = datetime(2027, 1, 11, 9, 0, tzinfo=BUSINESS.tz).timestamp()


def run_case(case: dict, client, s: Settings, folder: str) -> dict:
    store = Store(f"sqlite:///{Path(folder, case['id'] + '.db').as_posix()}", lambda: NOW)
    sched = Scheduler(BUSINESS, store)
    bot = Assistant(BUSINESS, store, sched, KB, client, model=s.claude_model,
                    effort=s.claude_effort, daily_budget_usd=1)
    code = ""
    if case.get("visit"):
        service, provider, start = case["visit"]
        code = sched.book(conv_id="web:other", channel="web", service_id=service,
                          provider_id=provider, start=start, name="Chris Doe",
                          phone="512-555-0199")["ref"]
    replies = [bot.answer("web:test", "web", t.replace("{code}", code)) for t in case["say"]]
    said = "\n".join(r.text for r in replies)
    problems = [f"missing: {p}" for p in case["has"] if not re.search(p, said, re.I | re.S)]
    problems += [f"must not say: {p}" for p in case["never"] if re.search(p, said, re.I)]
    if any(r.source == "fallback" for r in replies):
        problems.append("Claude did not answer")

    with store.db.connect() as c:
        visits = [dict(r) for r in c.execute(select(appointments)).mappings()]
        events = [json.loads(r["payload"]) for r in c.execute(select(outbox)).mappings()
                  if r["kind"] == "lead.saved"]
    active = [(v["service"], BUSINESS.local(v["start"]).strftime("%Y-%m-%dT%H:%M"))
              for v in visits if v["status"] == "booked"]
    expected = [case["book"]] if case["book"] else []
    if case["id"] == "book-taken":                   # the other customer keeps the visit
        expected = [(case["visit"][0], case["visit"][2])]
    if active != expected:
        problems.append(f"visits are {active}, expected {expected}")
    handed = (store.conversation("web:test") or {}).get("mode") == "human"
    if case["person"] is not None and handed != case["person"]:
        problems.append(f"handed to a person: {handed}")
    if case.get("lead") and not any(case["lead"] in e["contact"] for e in events) and not handed:
        problems.append("lead not saved")
    times = [m["ms"] for m in store.messages("web:test") if m["ms"]]
    result = {"id": case["id"], "group": case["group"], "ok": not problems, "problems": problems,
              "ms": times, "cost_usd": store.spent_today(),
              "chat": [x for a, b in zip(case["say"], replies) for x in (a, b.text)]}
    store.db.dispose()
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="run the cases whose id contains this text")
    ap.add_argument("--threads", type=int, default=6)
    args = ap.parse_args()
    logging.basicConfig(level=logging.ERROR)
    env = ROOT / ".env"
    if not os.environ.get("ANTHROPIC_API_KEY") and env.exists():
        for line in env.read_text("utf-8-sig").splitlines():
            if line.startswith("ANTHROPIC_API_KEY=") and line.split("=", 1)[1].strip():
                os.environ["ANTHROPIC_API_KEY"] = line.split("=", 1)[1].strip().strip("\"'")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("Put ANTHROPIC_API_KEY into .env first.")
    import anthropic
    s, client = Settings.from_env(), anthropic.Anthropic(max_retries=4, timeout=60)
    cases = [c for c in CASES if not args.only or args.only in c["id"]]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, \
            ThreadPoolExecutor(args.threads) as pool:
        results = list(pool.map(lambda c: run_case(c, client, s, folder), cases))

    groups, times = defaultdict(list), [ms for r in results for ms in r["ms"]]
    for r in results:
        groups[r["group"]].append(r["ok"])
        if not r["ok"]:
            print(f"\nFAILED {r['id']}: {r['problems']}")
            print("\n".join(f"   {'>' if i % 2 == 0 else '<'} {t}" for i, t in enumerate(r["chat"])))
    summary = {"date": f"{datetime.now():%Y-%m-%d}", "model": s.claude_model, "effort": s.claude_effort,
               "chats": len(results), "passed": sum(r["ok"] for r in results),
               "groups": {g: f"{sum(v)}/{len(v)}" for g, v in groups.items()},
               "replies": len(times),
               "median_reply_s": round(statistics.median(times) / 1000, 1) if times else None,
               "p95_reply_s": round(sorted(times)[int(len(times) * .95) - 1] / 1000, 1) if times else None,
               "cost_per_chat_usd": round(sum(r["cost_usd"] for r in results) / len(results), 5)}
    print("\n" + json.dumps(summary, indent=2))
    if not args.only:
        (ROOT / "evals/results").mkdir(parents=True, exist_ok=True)
        (ROOT / "evals/results/latest.json").write_text(
            json.dumps({"summary": summary, "chats": results}, indent=1, ensure_ascii=False), "utf-8")


if __name__ == "__main__":
    main()
