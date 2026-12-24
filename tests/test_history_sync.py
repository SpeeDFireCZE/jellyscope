# -*- coding: utf-8 -*-
"""The shared sync of a history (arr/history_sync.py) in Sonarr, Radarr, Lidarr and Readarr, each with its own client and
table: a history read after a long gap, and one that repeats itself (audit 14 Dec 2026, A6-02, A6-03).

A6-02 after the first sync every sync asked history/since <the mark> - in ONE answer, parsed on the event loop. After
      weeks without a sync (or with an unreadable mark: the whole history) that is hundreds of MB. A gap longer than
      LONG_GAP is read page by page, newest first, until a record older than the mark.
A6-03 the paged read could not tell a page that repeats or a missing totalRecords, and the mark moved past what it
      never read. Now that is an error and the mark stays.
A6-04 /arr/<app>/poster/<id> with an id beyond 64 bits was a 500 on SQLite (OverflowError), not a 404.

Run:
    .venv/bin/python tests/test_history_sync.py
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "history-sync.db")
os.environ["SECRET_KEY"] = "arr-long-gap-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, db, web  # noqa: E402
from jellyscope.arr import history_sync, lidarr, radarr, readarr, sonarr  # noqa: E402
from jellyscope.services import ServiceError  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
APPS = {"sonarr": sonarr, "radarr": radarr, "lidarr": lidarr, "readarr": readarr}
NOW = datetime.now(UTC).replace(microsecond=0)
# 3000 records, one every 15 minutes back from now: about a month. The same for every app - each reads its own title's id.
HISTORY = [{"id": n, "date": (NOW - timedelta(minutes=15 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"), "eventType": "downloadFolderImported",
            "seriesId": 7, "movieId": 7, "albumId": 7, "bookId": 7} for n in range(3000)]
asked: list[str] = []
BEHAVIOUR = {"repeat": False, "no_total": False, "no_records": False}
app = ""            # the app whose turn it is


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path.split("/api/v", 1)[-1].split("/", 1)[-1]
    params = dict(request.url.params)
    asked.append(path if path != "history" else f"history?page={params.get('page')}&dir={params.get('sortDirection')}")
    if path == "system/status":
        return httpx.Response(200, json={"appName": APPS[app].NAME, "version": "5.0.0"})
    if path == "history/since":
        return httpx.Response(200, json=[r for r in HISTORY if r["date"] >= params["date"]])
    if path == "history":
        page, size = 1 if BEHAVIOUR["repeat"] else int(params["page"]), int(params["pageSize"])
        ordered = HISTORY if params["sortDirection"] == "descending" else list(reversed(HISTORY))
        body: dict[str, Any] = {"records": ordered[(page - 1) * size: page * size], "page": page, "totalRecords": len(HISTORY)}
        for missing, key in (("no_records", "records"), ("no_total", "totalRecords")):
            if BEHAVIOUR[missing]:
                del body[key]
        return httpx.Response(200, json=body)
    return httpx.Response(200, json=[])


def events() -> int:
    return int(db.query_value(f"SELECT COUNT(*) FROM {app}_event") or 0)


def mark() -> str:
    return db.get_setting(f"arr_{app}_last_sync")


def start_over(marked: str) -> None:
    """No history stored, and the mark of a sync before."""
    with db.connect() as conn:
        conn.execute(f"DELETE FROM {app}_event")
    db.set_setting(f"arr_{app}_last_sync", marked)


def run(**behaviour: bool) -> Any:
    """One sync of the app over a history that behaves so: its answer, or its error."""
    asked.clear()
    BEHAVIOUR.update(dict.fromkeys(BEHAVIOUR, False) | behaviour)
    try:
        return asyncio.run(APPS[app].synchronize(httpx.MockTransport(handler)))
    except ServiceError as error:
        return error


titles_seen: list[set[Any]] = []
tidied: list[str] = []


async def recording_titles(client: Any, seen: Any = ()) -> int:
    titles_seen.append(set(seen))
    return 0


GAP_MARK = (NOW - timedelta(days=10)).strftime(db.TIME_FORMAT)
accounts.create("boss", "longpassword", is_admin=True)
browser = TestClient(web.app, raise_server_exceptions=False)
browser.post("/login", data={"username": "boss", "password": "longpassword"})

for app in APPS:
    print(f"=== {app} ===")
    db.set_settings({f"arr_{app}_enabled": "1", f"arr_{app}_url": f"http://{app}.test:8989", f"arr_{app}_api_key": "k" * 32,
                     f"arr_{app}_history_version": APPS[app].sync.HISTORY.version})       # else the whole history comes once more

    print("--- A6-02 a long gap is read page by page, newest first ---")
    start_over(GAP_MARK)
    result = run()
    expected = sum(1 for r in HISTORY if r["date"] >= (NOW - timedelta(days=10, hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    check(not isinstance(result, Exception) and events() == expected, f"the ten days since the mark arrived ({events()} of {expected}; {result})")
    pages = [a for a in asked if a.startswith("history?page=")]
    check("history/since" not in asked and any(a.endswith("descending") for a in pages), f"in pages, newest first, not one answer ({pages[:4]})")
    check(len(pages) < 3000 // history_sync.PAGE_SIZE + 1, "it stops at the first record older than the mark, not at the end of the history")
    check(mark() > (NOW - timedelta(minutes=5)).strftime(db.TIME_FORMAT), "the mark moved")

    print("--- a short gap stays one answer ---")
    run()
    check("history/since" in asked and not any(a.startswith("history?page=") for a in asked), f"history/since ({asked[:3]})")

    print("--- A6-03 a history that repeats itself or says no total ---")
    start_over("")
    result = run(repeat=True)
    check(isinstance(result, ServiceError) and mark() == "", f"the same page again: an error, the mark does not move ({result!r})")
    result = run(no_total=True)
    check(isinstance(result, ServiceError) and mark() == "", f"a full page without totalRecords: an error, the mark does not move ({result!r})")
    result = run()
    check(not isinstance(result, Exception) and events() == len(HISTORY), f"a proper history: all of it ({events()})")

    print("--- an answer without its records, and the titles of a long gap ---")
    # The final review of 14 Dec 2026: a page without records (an error body with 200) ended the read quietly and the mark
    # moved past the whole gap; and the titles of a long gap never reached the list of titles (sync_titles got none).
    start_over(GAP_MARK)
    result = run(no_records=True)
    check(isinstance(result, ServiceError) and mark() == GAP_MARK and events() == 0, f"a page without records: an error, the mark stays ({result!r})")
    titles, posters = APPS[app].titles, APPS[app].posters
    real = titles.sync_titles, posters.clean_up_posters
    titles.sync_titles, posters.clean_up_posters = recording_titles, lambda app=app: tidied.append(app)
    result = run()                                          # the long gap again, read in pages
    titles.sync_titles, posters.clean_up_posters = real
    check(not isinstance(result, Exception) and titles_seen[-1:] == [{7}] and tidied[-1:] == [app],
          f"the titles of a long gap go to the list of titles, then the provisional posters are tidied up ({titles_seen[-1:]}, {tidied}, {result})")

    print("--- a mark that cannot be read ---")
    start_over("no time")
    result = run()
    check(not isinstance(result, Exception) and events() == len(HISTORY) and "history/since" not in asked,
          f"the whole history again, in pages, not in one answer ({events()}, {asked[:3]})")

    print("--- A6-04 a poster id beyond 64 bits ---")
    answer = browser.get(f"/arr/{app}/poster/" + "9" * 25)
    check(answer.status_code == 404, f"a 25-digit id: no poster, not a 500 ({answer.status_code})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
