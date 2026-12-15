# -*- coding: utf-8 -*-
"""The collector's and the scheduler's database work does not stand on the event loop (audit 14 Dec 2026, A3-06).

After every poll the collector wrote four settings (status, error, its values, the last poll) on the web's event
loop - even when nothing changed. A locked SQLite or a full pool makes each write wait up to its timeout, and the
whole web stands meanwhile. The scheduler read the settings and the task log of every task on the loop each minute.
Now the post-poll bookkeeping is one write in a thread (only what changed besides the last poll), and the
scheduler decides what is due in a thread.

Run:
    .venv/bin/python tests/test_loops_off_event_loop.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "loops.db")
os.environ["SECRET_KEY"] = "loops-off-event-loop-test-key-0123456789"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from jellyscope import collector, db, tasks  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
writes: list[tuple[str, bool]] = []          # (what, on the event loop's thread)
loop_thread: list[int] = []


def on_loop() -> bool:
    return bool(loop_thread) and threading.get_ident() == loop_thread[0]


real_set_setting, real_set_settings = db.set_setting, db.set_settings
db.set_setting = lambda key, value: (writes.append((key, on_loop())), real_set_setting(key, value))[1]
db.set_settings = lambda values: (writes.append((",".join(values), on_loop())), real_set_settings(values))[1]


class FakeClient:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "FakeClient":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def sessions(self) -> list[dict[str, Any]]:
        return []


collector.JellyfinClient = FakeClient
db.set_setting("poll_interval", "2")


async def run_collector() -> None:
    loop_thread.append(threading.get_ident())
    running = asyncio.create_task(collector.run_forever())
    await asyncio.sleep(2.5)
    running.cancel()
    try:
        await running
    except asyncio.CancelledError:
        pass

writes.clear()
asyncio.run(run_collector())
polls = [w for w in writes if collector.LAST_POLL_KEY in w[0]]
check(len(polls) >= 2, f"the collector polled and noted it ({len(polls)} times)")
check(writes and not any(on for _, on in writes), f"none of its writes ran on the event loop ({writes[:6]})")
check(all(collector.STATUS_KEY not in what for what, _ in writes[1:]),
      f"an unchanged status is not written again ({[w for w, _ in writes][:6]})")

print("--- the scheduler decides in a thread ---")
decided: list[bool] = []
real_due = tasks._is_due
tasks._is_due = lambda task: (decided.append(on_loop()), False)[1]


async def one_tick() -> None:
    loop_thread[:] = [threading.get_ident()]
    await tasks._tick()

try:
    asyncio.run(one_tick())
finally:
    tasks._is_due = real_due
check(decided and not any(decided), f"whether a task is due is decided off the event loop ({decided[:4]})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
