# -*- coding: utf-8 -*-
r"""What the API promises and did not keep (audit of 22 Dec 2026, A8).

A) It only reads: the note "last used" of a key is a write on the side - under another writer's lock the answer comes at once
   (it waited 15 s and ended in a 500, every minute anew).
B) A live address costs the app one load, however many ask at the moment.
C) A key takes a part of the server's workers: its burst waits in a line of its own, the pages and the other keys go on.
D) A key written into an address as well is not in the API's log nor in the other logs shown; the end of a big log is read at once.
E) A viewer's id may be written with dashes, as Jellyfin's pages have it - in every history.
F) The index and the guide: what they say an address takes, it takes.
G) An app that does not answer is unknown (null), not "nothing there".

Run:
    .venv/bin/python tests/test_api_promises.py
"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "api-promises.db")
os.environ["SECRET_KEY"] = "api-promises-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from _apps import (bazarr_client, bazarr_handler, connect_bazarr, connect_prowlarr, connect_seerr, not_responding,  # noqa: E402
                   prowlarr_client, prowlarr_handler, seerr_client, seerr_handler)
from _package import substitute  # noqa: E402
from jellyscope import api, api_arr, api_endpoints, api_seerr, applog, db, seerr, stats, web  # noqa: E402
from jellyscope.arr import bazarr, prowlarr  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition else f' ({detail})'}")
    if not condition:
        failures += 1


db.init_db()
KEY = api.create_token("tool")["token"]
HEADERS = {"Authorization": f"Bearer {KEY}"}
client = TestClient(web.app, raise_server_exceptions=False)


def ask(path: str) -> httpx.Response:
    return client.get(path, headers=HEADERS)


print("--- A) the note of the last use is a write on the side ---")
check(ask("/api/v1/summary").status_code == 200 and api.list_tokens()[0]["last_used_at"], "it is written")
if db.current_dialect() == "sqlite":
    with db.connect() as conn:
        conn.execute("UPDATE api_tokens SET last_used_at = '2026-01-01 00:00:00'")
    writer = sqlite3.connect(os.environ["DATABASE_PATH"], isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    status = ask("/api/v1/summary").status_code
    took = time.monotonic() - started
    writer.execute("ROLLBACK")
    writer.close()
    check(status == 200 and took < 5, "another writer holds the database: the answer comes, and at once", (status, f"{took:.1f} s"))
    check(ask("/api/v1/summary").status_code == 200 and api.list_tokens()[0]["last_used_at"] > "2026-01-02", "the next request writes it")

print("--- B) one load of a live state ---")
asked: list[str] = []


def slowly(handler: Any) -> Any:
    async def answer(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.1)
        return handler(request)
    return answer


connect_prowlarr()
connect_bazarr()
connect_seerr()
undo = [substitute(prowlarr, "ProwlarrClient", prowlarr_client(slowly(prowlarr_handler(asked)))),
        substitute(bazarr, "BazarrClient", bazarr_client(slowly(bazarr_handler(asked)))),
        substitute(seerr, "SeerrClient", seerr_client(slowly(seerr_handler(asked))))]


async def many(path: str, count: int) -> Counter[int]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://test", headers=HEADERS, timeout=30) as tool:
        return Counter(r.status_code for r in await asyncio.gather(*(tool.get(path) for _ in range(count))))


for path, cache in (("/api/v1/arr/prowlarr/health", prowlarr.live.CACHE), ("/api/v1/arr/bazarr/health", bazarr.live.CACHE),
                    ("/api/v1/seerr/pending", seerr.live.CACHE)):
    cache.clear()
    asked.clear()
    codes = asyncio.run(many(path, 8))
    names = [a for a in asked if "/movie/" not in a and "/tv/" not in a and not re.match(r"(movie|tv)/", a)]
    check(codes == {200: 8} and len(names) == len(set(names)) and names, f"{path}: eight at once, every request to the app once", (codes, sorted(names)))
for restore in undo:
    restore()

print("--- C) a burst waits in a line ---")
running = most = 0
finished: list[str] = []
counting = threading.Lock()


def slow_overview(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """A statistic that takes a while; how many of them run at once is counted."""
    global running, most
    with counting:
        running += 1
        most = max(most, running)
    time.sleep(0.03)
    with counting:
        running -= 1
    return {}


async def question(token: str, path: str = "/api/v1/summary", reading: float = 0) -> None:
    """One question straight to the application. The answer's body takes `reading` seconds to read."""
    asked, over = False, asyncio.Event()

    async def receive() -> dict[str, Any]:
        nonlocal asked
        if asked:
            await over.wait()
            return {"type": "http.disconnect"}
        asked = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            await asyncio.sleep(reading)

    await web.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http", "path": path, "raw_path": path.encode(),
                   "query_string": b"", "headers": [(b"authorization", f"Bearer {token}".encode())], "client": ("127.0.0.1", 1), "server": ("test", 80)}, receive, send)
    over.set()
    finished.append(token)


async def burst(*questions: Any) -> float:
    """The questions at once. How long they took."""
    global most
    most = 0
    finished.clear()
    started = time.monotonic()
    await asyncio.gather(*questions)
    return time.monotonic() - started


OTHER = api.create_token("another tool")["token"]
restore = substitute(stats, "overview", slow_overview)
asyncio.run(burst(*(question(KEY) for _ in range(40)), question(OTHER)))
check(1 < most <= 6 and len(finished) == 41, "forty questions of a key: a few at a time, all answered", (most, len(finished)))
check(OTHER in finished[:12], "another key does not wait behind them", finished.index(OTHER))
took = asyncio.run(burst(*(question(KEY, reading=0.3) for _ in range(16))))
check(most <= 6 and took < 0.9, "a tool that reads its answers slowly holds nobody up", (most, f"{took:.1f} s"))
restore()

print("--- D) the logs ---")
check(ask(f"/api/v1/summary?api_key={KEY}&days=7").status_code == 400, "a key in the address: 400")
line = applog.read_api()["rows"][0]
check(KEY not in line["path"] and "js_***" in line["path"] and "days=7" in line["path"], "the log has the address without it", line["path"])
(applog.log_dir() / "out.log").write_text(f'INFO:     127.0.0.1:5 - "GET /api/v1/summary?key={KEY} HTTP/1.1" 401 Unauthorized\n', encoding="utf-8")
shown = applog.read_lines("out.log")["lines"][0]["text"]
check(KEY not in shown and "js_***" in shown and "401" in shown, "nor does the page show it out of the server's own output", shown)
big = applog.log_dir() / "big.log"
lines = [f"{n} " + "x" * (n % 700) for n in range(40000)]
big.write_text("\n".join(lines) + "\n", encoding="utf-8")
started = time.monotonic()
tail = applog._tail(big, 20000)
took = time.monotonic() - started
check(tail == lines[-20000:] and took < 1.0, "the last 20 000 lines of a big log, at once", f"{len(tail)} lines, {took:.2f} s")
check(applog._tail(big, 5) == lines[-5:] and applog._tail(big, 10 ** 6) == lines, "the last five; all of them")

print("--- E) a viewer's id with dashes ---")
VIEWER, DASHED = "34d3f8d3ab12cd3434d3f8d3ab12cd34", "34D3F8D3-AB12-CD34-34D3-F8D3AB12CD34"
with db.connect() as conn:
    conn.execute("INSERT INTO users (id, name) VALUES (?, 'anna')", (VIEWER,))
    conn.execute("INSERT INTO music_track (id, name) VALUES ('t1', 'Song')")
    conn.execute("INSERT INTO book (id, kind, name, title, title_key, path) VALUES ('b1', 'audiobook', 'Book', 'Book', 'book|', '/b')")
    for item, kind in (("m1", "Movie"), ("t1", "Audio"), ("b1", "AudioBook")):
        conn.execute("INSERT INTO playback (session_key, user_id, item_id, item_name, item_type, started_at, last_seen_at, watched_seconds) VALUES (?, ?, ?, ?, ?, ?, ?, 900)",
                     (item, VIEWER, item, item, kind, db.utcnow(), db.utcnow()))
for path, name, count in (("/api/v1/history", "playbacks", 3), ("/api/v1/music/history", "listens", 1), ("/api/v1/books/history", "readings", 1)):
    found = [len(ask(f"{path}?user={who}").json()[name]) for who in (VIEWER, DASHED, "f" * 32)]
    check(found == [count, count, 0], f"{path}: the same viewer either way, a stranger has nothing", found)

print("--- F) the index and the guide ---")
index = ask("/api/v1").json()
without_limit = [path for path in index["lists"] if ask(path.replace("{app}", "sonarr") + "?limit=1").json().get("error") == "unknown_parameter"]
check(not without_limit, "every address with a list takes limit, as the index says", without_limit)
calendar = api_endpoints.by_path("/api/v1/arr/{app}/calendar")
days = int(re.search(r"days=(\d+)", calendar.example).group(1))
check(days <= api_arr.LIVE_CALENDAR_DAYS and f"?days={days}" in calendar.summary, "the calendar's example asks for a window there is", calendar.example)
summary = api_endpoints.by_path("/api/v1/seerr/requests").summary
check(set(re.search(r"status=([\w|]+)", summary).group(1).split("|")) == set(api_seerr.STATUSES), "every state of a request is named", summary)

with db.connect() as conn:
    conn.execute("UPDATE playback SET bitrate = 8000000, started_at = ? WHERE session_key = 'm1'",
                 ((datetime.now(UTC) - timedelta(minutes=15)).strftime(db.TIME_FORMAT),))
answer = ask("/api/v1/bandwidth?days=7").json()          # not days=1, today: just after midnight the play is yesterday's
check(re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", str(answer.get("peak_time"))) is not None, "the moment of the peak with its year, in UTC as every time", answer)

print("--- G) an app that does not answer ---")
restore = substitute(bazarr, "BazarrClient", bazarr_client(not_responding()))
bazarr.live.CACHE.clear()
answer = ask("/api/v1/arr/bazarr/stats").json()
check(answer["providers_now"] is None and answer["missing_episodes"] is None and answer["obtained"] == 0, "Bazarr is off: its providers are unknown, the database's numbers stay", answer)
restore()

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
