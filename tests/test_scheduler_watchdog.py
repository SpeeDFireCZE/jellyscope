# -*- coding: utf-8 -*-
"""The notifications watchdog is not held up by a long task in the queue (audit 14 Dec 2026, A3-07).

The scheduled tasks run one after another (the owner's rule, 1.9.3). A library sync with the ffprobe analysis can
take tens of minutes - and the notifications task, whose job is to report a stopped collector or a filling disk,
waited behind it. The owner (14 Dec 2026): the watchdog runs outside the queue, the other tasks stay one by one.

Run:
    .venv/bin/python tests/test_scheduler_watchdog.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "watchdog.db")
os.environ["SECRET_KEY"] = "scheduler-watchdog-test-key-0123456789"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from jellyscope import db, tasks  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
events: list[tuple[str, float]] = []


async def long_sync() -> dict:
    events.append(("sync start", time.monotonic()))
    await asyncio.sleep(1.5)
    events.append(("sync end", time.monotonic()))
    return {"status": "ok"}


async def watchdog() -> dict:
    events.append(("notifications", time.monotonic()))
    return {"status": "ok"}


async def other() -> dict:
    events.append(("other", time.monotonic()))
    return {"status": "ok"}


real = {name: getattr(tasks, name) for name in ("TASKS", "_is_due", "is_daily", "TICK_SECONDS")}
real_delay = getattr(tasks, "START_DELAY_SECONDS", None)
tasks.TASKS = {key: tasks.Task(**{**vars(real["TASKS"][key]), "runner": runner})
               for key, runner in (("sync", long_sync), ("notifications", watchdog), ("tidy", other))}
tasks._is_due = lambda task: True
tasks.is_daily = lambda task: False
tasks.TICK_SECONDS = 0.1
tasks.START_DELAY_SECONDS = 0


async def scenario() -> None:
    running = asyncio.create_task(tasks.run_scheduler())
    await asyncio.sleep(1.0)
    running.cancel()
    try:
        await running
    except asyncio.CancelledError:
        pass

try:
    asyncio.run(scenario())
finally:
    for name, value in real.items():
        setattr(tasks, name, value)
    if real_delay is not None:
        tasks.START_DELAY_SECONDS = real_delay

names = [name for name, _ in events]
check("sync start" in names and "sync end" not in names, f"the long sync is still running after a second ({names})")
check(names.count("notifications") >= 2, f"the notifications watchdog ran meanwhile, more than once ({names})")
check("other" not in names, f"the other tasks wait for the sync, one after another as before ({names})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
