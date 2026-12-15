# -*- coding: utf-8 -*-
"""Readarr's history read after a long gap, and a history that repeats itself (audit 14 Dec 2026, A6-02, A6-03).

A6-02 after the first sync every sync asked history/since <the mark> - in ONE answer, parsed on the event loop. After
      weeks without a sync (or with an unreadable mark: the whole history) that is hundreds of MB. A gap longer than
      LONG_GAP is read page by page, newest first, until a record older than the mark.
A6-03 the paged read could not tell a page that repeats or a missing totalRecords, and the mark moved past what it
      never read. Now that is an error and the mark stays.
A6-04 /arr/<app>/poster/<id> with an id beyond 64 bits was a 500 on SQLite (OverflowError), not a 404.

Run:
    .venv/bin/python tests/test_readarr_long_gap.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "readarr-long-gap.db")
os.environ["SECRET_KEY"] = "arr-long-gap-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

import httpx  # noqa: E402

from jellyscope import db  # noqa: E402
from jellyscope.arr.readarr import sync as readarr_sync  # noqa: E402
from jellyscope.arr.readarr.client import ReadarrError  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
db.set_settings({"arr_readarr_enabled": "1", "arr_readarr_url": "http://readarr.test:8989", "arr_readarr_api_key": "k" * 32})
NOW = datetime.now(UTC).replace(microsecond=0)
# 3000 records, one every 15 minutes back from now: about a month.
HISTORY = [{"id": n, "date": (NOW - timedelta(minutes=15 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "eventType": "downloadFolderImported", "seriesId": 1, "episodeId": n,
            "series": {"id": 1, "title": "Show", "tvdbId": 1},
            "episode": {"seasonNumber": 1, "episodeNumber": n, "title": f"E{n}"}} for n in range(3000)]
asked: list[str] = []
BEHAVIOUR = {"repeat": False, "no_total": False}


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path.split("/api/v", 1)[-1].split("/", 1)[-1]
    params = dict(request.url.params)
    asked.append(path if path != "history" else f"history?page={params.get('page')}&dir={params.get('sortDirection')}")
    if path == "system/status":
        return httpx.Response(200, json={"appName": "Readarr", "version": "0.4.0"})
    if path == "history/since":
        since = params["date"]
        return httpx.Response(200, json=[r for r in HISTORY if r["date"] >= since])
    if path == "history":
        page, size = int(params["page"]), int(params["pageSize"])
        newest = params.get("sortDirection") == "descending"
        ordered = HISTORY if newest else list(reversed(HISTORY))
        if BEHAVIOUR["repeat"]:
            page = 1
        body: dict[str, Any] = {"records": ordered[(page - 1) * size: page * size], "page": page}
        if BEHAVIOUR.get("no_records"):
            body.pop("records")
        if not BEHAVIOUR["no_total"]:
            body["totalRecords"] = len(HISTORY)
        return httpx.Response(200, json=body)
    return httpx.Response(200, json=[])


TRANSPORT = httpx.MockTransport(handler)


def events() -> int:
    return int(db.query_value("SELECT COUNT(*) FROM readarr_event") or 0)


def run() -> Any:
    try:
        return asyncio.run(readarr_sync.synchronize(TRANSPORT))
    except ReadarrError as error:
        return error


print("--- A6-02 a long gap is read page by page, newest first ---")
db.set_setting("arr_readarr_last_sync", (NOW - timedelta(days=10)).strftime(db.TIME_FORMAT))
asked.clear()
result = run()
expected = sum(1 for r in HISTORY if r["date"] >= (NOW - timedelta(days=10, hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
check(not isinstance(result, Exception) and events() == expected,
      f"the ten days since the mark arrived ({events()} of {expected}; {result})")
check("history/since" not in asked and any(a.startswith("history?page=") and a.endswith("descending") for a in asked),
      f"in pages, newest first, not one answer ({[a for a in asked if a.startswith('history')][:4]})")
check(len([a for a in asked if a.startswith("history?page=")]) < 3000 // readarr_sync.PAGE_SIZE + 1,
      "it stops at the first record older than the mark, not at the end of the history")
check(db.get_setting("arr_readarr_last_sync") > (NOW - timedelta(minutes=5)).strftime(db.TIME_FORMAT),
      "the mark moved")

print("--- a short gap stays one answer ---")
asked.clear()
run()
check("history/since" in asked and not any(a.startswith("history?page=") for a in asked), f"history/since ({asked[:3]})")

print("--- A6-03 a history that repeats itself or says no total ---")
with db.connect() as conn:
    conn.execute("DELETE FROM readarr_event")
    conn.commit()
db.set_setting("arr_readarr_last_sync", "")
BEHAVIOUR["repeat"] = True
result = run()
check(isinstance(result, ReadarrError) and db.get_setting("arr_readarr_last_sync") == "",
      f"the same page again: an error, the mark does not move ({result!r})")
BEHAVIOUR.update(repeat=False, no_total=True)
result = run()
check(isinstance(result, ReadarrError) and db.get_setting("arr_readarr_last_sync") == "",
      f"a full page without totalRecords: an error, the mark does not move ({result!r})")
BEHAVIOUR["no_total"] = False
result = run()
check(not isinstance(result, Exception) and events() == len(HISTORY), f"a proper history: all of it ({events()})")

print("--- an answer without its records, and the titles of a long gap ---")
# The final review of 14 Dec 2026: a page without records (an error body with 200) ended the read quietly and the mark
# moved past the whole gap; and the titles of a long gap never reached the list of titles (sync_titles got none).
with db.connect() as conn:
    conn.execute("DELETE FROM readarr_event")
    conn.commit()
gap_mark = (NOW - timedelta(days=10)).strftime(db.TIME_FORMAT)
db.set_setting("arr_readarr_last_sync", gap_mark)
BEHAVIOUR["no_records"] = True
result = run()
BEHAVIOUR["no_records"] = False
check(isinstance(result, ReadarrError) and db.get_setting("arr_readarr_last_sync") == gap_mark and events() == 0,
      f"a page without records: an error, the mark stays ({result!r})")
titles_seen: list[set] = []
real_sync_titles = readarr_sync.sync_titles


async def recording_titles(client: Any, seen: Any = ()) -> int:
    titles_seen.append(set(seen))
    return 0


readarr_sync.sync_titles = recording_titles
db.set_setting("arr_readarr_last_sync", gap_mark)        # a long gap again, read in pages
try:
    result = run()
finally:
    readarr_sync.sync_titles = real_sync_titles
check(not isinstance(result, Exception) and bool(titles_seen) and bool(titles_seen[-1]),
      f"the titles of a long gap go to the list of titles ({titles_seen[-1:]}, {result})")

print("--- A6-04 a poster id beyond 64 bits ---")
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, web  # noqa: E402

accounts.create("boss", "longpassword", is_admin=True)
client = TestClient(web.app, raise_server_exceptions=False)
client.post("/login", data={"username": "boss", "password": "longpassword"})
answer = client.get("/arr/readarr/poster/" + "9" * 25)
check(answer.status_code == 404, f"a 25-digit id: no poster, not a 500 ({answer.status_code})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
