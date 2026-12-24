# -*- coding: utf-8 -*-
r"""What "Indexer availability" says of an indexer that fails by the real rules of Prowlarr (audit of 22 Dec 2026, A8).

Prowlarr leaves a failing indexer out for 1 minute, then 5, 15, 30 minutes, 1, 3, 6, 12 and 24 hours (EscalationBackOff);
between two blocks it waits for the next query. A query that works lowers the level by one and ends the block; the time of
the first failure stays until the level is back at zero (ProviderStatusServiceBase). Its API lists the blocks that run by its
own clock.

A) An indexer dead for a day is one outage of a day - not a handful of them, and not available whenever nobody asked.
B) One that fails now and then keeps its short outages, two outages stay two.
C) Prowlarr's clock some minutes behind ours: no outage is lost.
D) An indexer switched off by hand is not "temporarily disabled" while its last block runs out.
E) The API's `status_now` says what the page does, and nothing (null) while nobody knows.
F) "Delete downloaded data" while the loop measures: its next round starts a new sample.

Run:
    .venv/bin/python tests/test_prowlarr_outages.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "prowlarr-outages.db")
os.environ["SECRET_KEY"] = "prowlarr-outages-test-key-0123456789"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402

from _apps import connect_prowlarr, not_responding, prowlarr_client  # noqa: E402
from _package import substitute  # noqa: E402
from jellyscope import db, stats  # noqa: E402
from jellyscope.arr import prowlarr  # noqa: E402
from jellyscope.arr.prowlarr import watch  # noqa: E402
from jellyscope.stats.periods import Period  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition else f' ({detail})'}")
    if not condition:
        failures += 1


db.init_db()
db.set_setting("app_timezone", "Europe/Prague")
connect_prowlarr()
BLOCKS = (0, 60, 300, 900, 1800, 3600, 10800, 21600, 43200, 86400)       # seconds by the level (Prowlarr's EscalationBackOff)
START = datetime(2026, 12, 10)


class Status:
    """One indexer's status as Prowlarr keeps it."""

    def __init__(self) -> None:
        self.level, self.first, self.last, self.until = 0, START, START, START

    def query(self, now: datetime, works: bool) -> None:
        if self.until > now:                    # left out: Prowlarr does not ask it
            return
        if works:
            self.level, self.until = max(0, self.level - 1), START
            return
        self.first = now if self.level == 0 else self.first
        self.level, self.last = min(len(BLOCKS) - 1, self.level + 1), now
        self.until = now + timedelta(seconds=BLOCKS[self.level])


def text(moment: datetime) -> str:
    return moment.strftime(db.TIME_FORMAT)


def measured(hours: float, every: int, works: Callable[[int], bool], behind: int = 0) -> dict[str, Any]:
    """The card's row of an indexer asked every `every` minutes, measured by the loop every minute. `behind`: how many
    minutes Prowlarr's clock is behind ours."""
    with db.connect() as conn:
        conn.execute("DELETE FROM prowlarr_sample")
        conn.execute("DELETE FROM prowlarr_indexer")
        conn.execute("INSERT INTO prowlarr_indexer (id, name, enabled) VALUES (1, 'Alpha', 1)")
    status, now, chain = Status(), [START], watch.Chain()

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/indexer"):
            return httpx.Response(200, json=[{"id": 1, "name": "Alpha", "enable": True}])
        times = {"disabledTill": status.until, "mostRecentFailure": status.last, "initialFailure": status.first}
        return httpx.Response(200, json=[{"indexerId": 1, **{k: (t - timedelta(minutes=behind)).strftime("%Y-%m-%dT%H:%M:%SZ") for k, t in times.items()}}]
                              if status.until > now[0] else [])

    async def minutes() -> None:
        for minute in range(int(hours * 60) + 1):
            now[0] = START + timedelta(minutes=minute)
            if minute % every == 0:
                status.query(now[0], works(minute))
            now[0] += timedelta(seconds=20)
            await watch.watch_once(chain, httpx.MockTransport(answer), now=text(now[0]))
    asyncio.run(minutes())
    end = START + timedelta(hours=hours)
    period = Period(since=text(START), until=text(end), days=1, relative=False)
    row = stats.prowlarr_availability(period, now=text(end))["indexers"][0]
    return {"outages": row["outages"], "availability": round(row["availability"], 3), "minutes": round(row["longest"] / 60) if row["longest"] else 0}


print("--- A) dead all the time ---")
for hours, every, label in ((12, 15, "asked every 15 minutes"), (12, 60, "asked once an hour"), (12, 180, "asked every three hours, by searches only")):
    found = measured(hours, every, lambda minute: False)
    check(found["outages"] == 1 and found["availability"] < 0.01 and abs(found["minutes"] - hours * 60) <= 1, f"{label}: one outage, never available", found)
found = measured(12, 15, lambda minute: not 240 <= minute < 360)
check(found["outages"] == 1 and 110 <= found["minutes"] <= 150, "dead for two hours: one outage of about two hours", found)

print("--- B) now and then ---")
found = measured(6, 15, lambda minute: (minute // 15) % 2 == 0)
check(found["outages"] == 12 and found["availability"] > 0.9, "every second query fails: a short outage every half an hour", found)
found = measured(12, 15, lambda minute: not (120 <= minute < 150 or 480 <= minute < 510))
check(found["outages"] == 2, "two outages with work between them stay two", found)

print("--- C) Prowlarr's clock ---")
right = measured(4, 15, lambda minute: not 60 <= minute < 75)
for behind in (6, -6):
    found = measured(4, 15, lambda minute: not 60 <= minute < 75, behind)
    check(right["outages"] == found["outages"] == 1, f"{behind} minutes behind: the outage of a minute is there", (right, found))

print("--- F) the data deleted while it is measured ---")
chain = watch.Chain()
fine = httpx.MockTransport(lambda request: httpx.Response(200, json=[{"id": 1, "name": "Alpha", "enable": True}] if request.url.path.endswith("/indexer") else []))
for minute in range(3):
    if minute == 2:
        asyncio.run(prowlarr.delete_downloaded_data())
    asyncio.run(watch.watch_once(chain, fine, now=text(START + timedelta(minutes=minute))))
samples = db.query_all("SELECT sampled_at FROM prowlarr_sample WHERE indexer_id = 0")
check([r["sampled_at"] for r in samples] == [text(START + timedelta(minutes=2))], "the round after it starts a new sample", samples)

print("--- D) switched off by hand ---")
LATER = "2099-01-01T00:00:00Z"
answers: dict[str, Any] = {
    "indexer": [{"id": 1, "name": "Alpha", "enable": True}, {"id": 2, "name": "Beta", "enable": False}, {"id": 3, "name": "Gamma", "enable": True}],
    "indexerstatus": [{"indexerId": n, "disabledTill": LATER, "mostRecentFailure": "2026-12-10T00:00:00Z", "initialFailure": "2026-12-10T00:00:00Z"} for n in (1, 2)],
    "applications": [], "health": []}


def handler(request: httpx.Request) -> httpx.Response:
    answer = answers[request.url.path.rsplit("/", 1)[-1]]
    return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)


restore = substitute(prowlarr, "ProwlarrClient", prowlarr_client(handler))


def live() -> dict[str, Any]:
    prowlarr.live.CACHE.clear()
    return asyncio.run(prowlarr.live_state())


state = live()
beta = next(r for r in state["indexers"] if r["name"] == "Beta")
check(state["unavailable_count"] == 1 and not beta["enabled"] and beta["blocked_until"] is None, "nobody asks it: it is only disabled, and not counted",
      (state["unavailable_count"], beta))

print("--- E) the API ---")
with db.connect() as conn:
    conn.execute("DELETE FROM prowlarr_indexer")
    conn.execute("DELETE FROM prowlarr_sample")
    for number, name, enabled in ((1, "Alpha", 1), (2, "Beta", 0), (3, "Gamma", 1)):
        conn.execute("INSERT INTO prowlarr_indexer (id, name, enabled) VALUES (?, ?, ?)", (number, name, enabled))
        conn.execute("INSERT INTO prowlarr_hour (hour, indexer_id, app, kind, event_count, failed_count) VALUES (?, ?, 'Sonarr', 'rss', 1, 0)",
                     (db.utcnow()[:13] + ":00:00", number))         # a query of each, so that the switched-off one is listed too


def api_states() -> dict[str, Any]:
    return {r["name"]: r["status_now"] for r in prowlarr.api_indexers(30, live())["indexers"]}


check(api_states() == {"Alpha": "failing", "Beta": "disabled", "Gamma": "ok"}, "failing, disabled, ok", api_states())
answers["indexerstatus"], answers["health"] = [], [{"type": "warning", "source": "IndexerStatusCheck", "message": "Indexers unavailable due to failures: Alpha"}]
check(api_states()["Alpha"] == "failing", "its block ran out, Prowlarr still names it: failing, as the page says", api_states())
answers["indexerstatus"] = httpx.Response(500)
check(api_states() == {"Alpha": "failing", "Beta": "disabled", "Gamma": None}, "the blocks did not load: \"ok\" is claimed for nobody", api_states())
restore()
restore = substitute(prowlarr, "ProwlarrClient", prowlarr_client(not_responding()))
check(api_states() == {"Alpha": None, "Beta": "disabled", "Gamma": None}, "Prowlarr does not answer: nobody knows; the one switched off at the last sync is", api_states())
numbers = prowlarr.api_stats(1, live())
check(numbers["failure_share"] == 0.0, "queries and no failure: 0", numbers)
with db.connect() as conn:
    conn.execute("DELETE FROM prowlarr_hour")
numbers = prowlarr.api_stats(1, live())
check(numbers["failure_share"] is None and numbers["response_ms"] is None, "no query: a share of nothing is null, not 0", numbers)
restore()

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
