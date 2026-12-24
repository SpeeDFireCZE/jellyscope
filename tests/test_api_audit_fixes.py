# -*- coding: utf-8 -*-
"""The API's findings of the audit of 14 Dec 2026 (A2-01 to A2-05).

A2-01 /api/v1/arr/<app>/calendar accepted days up to 90 (default 14) and said so in its answer, but the live
      state behind it holds 7 days: the answer says the window it really has.
A2-02 an integer parameter of more than 4300 digits was a 500 (Python refuses to convert it), not a 400.
A2-03 a disabled key wrote a full line to api.log for every refused request - whoever holds a leaked key could
      rotate the record of its earlier use away. Refused requests of one key are logged once a minute with a count.
A2-04 /api/v1/history with sort= held the whole period in memory; it keeps only the rows it returns.
A2-05 the async /api/v1/seerr/pending read the database on the event loop.

Run:
    .venv/bin/python tests/test_api_audit_fixes.py
"""
from __future__ import annotations

import asyncio
import inspect
import os
import sys
import time
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "api-fixes.db")
os.environ["SECRET_KEY"] = "api-audit-fixes-test-key-0123456789abcd"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from jellyscope import api, api_arr, api_query, db  # noqa: E402
from jellyscope.arr.sonarr import live as sonarr_live  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()

print("--- A2-01 the calendar's window ---")


class App:
    async def live_state(self):
        return {"available": True, "calendar": [{"title": "Soon", "at": "2000-01-01 00:00:00"}]}


real_app = api_arr._app
api_arr._app = lambda key, part: App()
try:
    answer = asyncio.run(api_arr.calendar("sonarr", {}, api_query.Query(values={"days": "30"})))
finally:
    api_arr._app = real_app
check(answer["days"] == sonarr_live.CALENDAR_DAYS, f"30 days asked, the window the live state holds said ({answer['days']})")

print("--- A2-02 a huge number ---")
try:
    api_query.integer(api_query.Query(values={"limit": "9" * 5000}), "limit", 10, 1, 100)
    check(False, "a 5000-digit number is refused")
except api_query.ApiError as error:
    check(error.status == 400, "a 5000-digit number is a 400")
except ValueError as error:
    check(False, "a 5000-digit number is a 400, not a ValueError (a 500)", f"({str(error)[:80]})")

print("--- A2-03 a disabled key does not flood the log ---")
source = inspect.getsource(api)
check("REFUSED_LOG_SECONDS" in source, "refused requests are logged at most once a minute per key")
if hasattr(api, "refused_line_due"):
    first = api.refused_line_due(7)
    rest = [api.refused_line_due(7) for _ in range(100)]
    check(first == (True, 0) and not any(due for due, _ in rest), f"one line, the rest only counted ({first}, {rest[-1]})")
    # A minute and a second ago - not 0.0: on a freshly started machine (the CI) the monotonic clock itself is below a minute.
    api._REFUSED_SEEN[7] = (time.monotonic() - api.REFUSED_LOG_SECONDS - 1, 100)
    check(api.refused_line_due(7) == (True, 100), "the next line a minute later says how many were left out")

print("--- A2-04 a sorted history keeps only what it returns ---")
body = source.split("for batch in stats.history_for_api")[1].split("return {")[0]
check("if sorts:" in body and "plays = api_query.apply(plays, [], sorts, limit)" in body.split("if sorts:")[1],
      "with a sort the rows kept between batches are cut to the limit")
# Cutting to the best `limit` after every batch gives the same answer as sorting the whole period at once: the kept
# rows come first and the sort is stable, so ties keep the order of the whole list.
rows = [{"n": n, "seconds": (n * 37) % 50 or None} for n in range(4000)]
sorts = [api_query.Sort(**{**{f: v for f, v in (("list_name", "playbacks"), ("field", "seconds"), ("kind", "number"),
                                              ("descending", True)) if f in api_query.Sort.__dataclass_fields__}})]
whole = api_query.apply(rows, [], sorts, 25)
kept: list[dict] = []
for i in range(0, len(rows), 500):
    kept = api_query.apply(kept + rows[i:i + 500], [], sorts, 25)
check(kept == whole, "batch by batch the same 25 rows in the same order as over the whole period")

print("--- A2-05 the Seerr pending list off the event loop ---")
pending_source = inspect.getsource(sys.modules["jellyscope.api_seerr"])
check("to_thread" in pending_source, "pending builds its rows in a thread")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
