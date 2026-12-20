"""Webhooks: the events of the places where things happen (jellyscope/webhooks/sources.py and its callers) -
playback, new titles, failed tasks, new versions, sign-in blocks.

Run: .venv/bin/python tests/test_webhooks_sources.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402

import jellyscope  # noqa: E402
from jellyscope import accounts, collector, db, updates, webhooks  # noqa: E402
from jellyscope.scanner import task_state  # noqa: E402
from jellyscope.webhooks import catalog, delivery, sources, store  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
# A webhook that wants everything: the closed playbacks are read only when somebody wants them.
store.save_webhook(None, "All", "https://all.example/hook", "", list(catalog.EVENTS), True)
sent: list[tuple[str, dict[str, Any]]] = []


def keep(event: str, data: dict[str, Any]) -> None:
    sent.append((event, data))


# Every place calls webhooks.emit through the module, so one substitute catches them all.
webhooks.emit = keep
delivery.emit = keep


def events(name: str) -> list[dict[str, Any]]:
    return [data for event, data in sent if event == name]


# --- playback ----------------------------------------------------------------------------------------------------------
def session(session_id: str, item: dict[str, Any], method: str = "DirectPlay") -> dict[str, Any]:
    return {"Id": session_id, "UserId": "u1", "UserName": "Eva", "DeviceName": f"{session_id}-device", "Client": "Jellyfin Web",
            "PlayState": {"PlayMethod": method, "IsPaused": False, "PositionTicks": 600_000_000},
            "NowPlayingItem": item}


movie = {"Id": "film-1", "Name": "Dune", "Type": "Movie", "RunTimeTicks": 60_000_000_000}
episode = {"Id": "ep-1", "Name": "Pilot", "Type": "Episode", "SeriesName": "Severance", "ParentIndexNumber": 1,
           "IndexNumber": 1, "RunTimeTicks": 30_000_000_000}
collector._store_sessions([session("tv", movie), session("phone", episode, "Transcode")], 300)
started = events("playback.started")
check(len(started) == 2, "two new playbacks: two playback.started", f"{len(started)}")
by_item = {s["item"]["name"]: s for s in started}
check(by_item.get("Dune", {}).get("user") == "Eva" and by_item["Dune"]["method"] == "direct"
      and by_item["Dune"]["client"] == "Jellyfin Web" and by_item["Dune"]["device"] == "tv-device"
      and by_item["Dune"]["item"]["type"] == "Movie", "the movie's data", repr(by_item.get("Dune")))
check(by_item.get("Pilot", {}).get("item", {}).get("series") == "Severance" and by_item["Pilot"]["item"]["season"] == 1
      and by_item["Pilot"]["item"]["episode"] == 1 and by_item["Pilot"]["method"] == "transcode",
      "the episode's series, season, episode and transcoding", repr(by_item.get("Pilot")))
sent.clear()
collector._store_sessions([session("tv", movie), session("phone", episode, "Transcode")], 300)
check(events("playback.started") == [] and events("playback.stopped") == [], "the same snapshot again: nothing")
collector._store_sessions([session("tv", movie)], 300)
stopped = events("playback.stopped")
check(len(stopped) == 1 and stopped[0]["item"]["name"] == "Pilot" and stopped[0]["user"] == "Eva"
      and "watched_seconds" in stopped[0] and stopped[0]["item"]["series"] == "Severance",
      "the vanished one: one playback.stopped with the watched seconds", repr(stopped))
sent.clear()
collector._store_sessions([], 300)
check(len(events("playback.stopped")) == 1, "the last one ends too")

# A player that vanishes on a pause and comes back: the playback is resumed - it says so (review I4).
collector._store_sessions([session("tv", movie)], 300)
collector._store_sessions([], 300)
sent.clear()
collector._store_sessions([session("tv", movie)], 300)
resumed = events("playback.started")
check(len(resumed) == 1 and resumed[0]["resumed"] is True and resumed[0]["item"]["name"] == "Dune",
      "a resumed playback: playback.started with resumed true, so started and stopped pair up", repr(resumed))
check(by_item["Dune"]["resumed"] is False, "a new playback: resumed false")
collector._store_sessions([], 300)

# The webhooks' question failing must not lose the collector's write (review M12).
real_any = collector.webhook_store.any_subscriber
collector.webhook_store.any_subscriber = lambda events: (_ for _ in ()).throw(RuntimeError("cache broken"))
try:
    before_rows = int(db.query_value("SELECT COUNT(*) FROM playback") or 0)
    collector._store_sessions([session("radio", {**movie, "Id": "film-9", "Name": "Arrival"})], 300)
    check(int(db.query_value("SELECT COUNT(*) FROM playback") or 0) == before_rows + 1,
          "a failing webhook question: the playback is written all the same")
except Exception as error:  # noqa: BLE001
    check(False, "a failing webhook question: the playback is written all the same", repr(error))
finally:
    collector.webhook_store.any_subscriber = real_any
collector._store_sessions([], 300)

# --- new titles ----------------------------------------------------------------------------------------------------------
with db.connect() as conn:
    conn.execute("INSERT INTO libraries (id, name, collection_type) VALUES ('lib-1', 'Movies', 'movies')")
    for number in range(60):
        conn.execute("INSERT INTO items (id, name, type, library_id, production_year) VALUES (?, ?, 'Movie', 'lib-1', 2024)",
                     (f"new-{number}", f"Film {number}"))
    conn.commit()
sent.clear()
sources.library_added([f"new-{number}" for number in range(60)])
added = events("library.added")
check(len(added) == 1 and added[0]["count"] == 60 and len(added[0]["items"]) == sources.LIBRARY_ITEMS == 50,
      "60 new titles: one message, the count of all, 50 of them listed", repr(added)[:200])
first = added[0]["items"][0] if added else {}
check(first.get("library") == "Movies" and first.get("type") == "Movie" and first.get("year") == 2024
      and first.get("name", "").startswith("Film"), "a listed title has its library, type and year", repr(first))
sent.clear()
sources.library_added([])
check(events("library.added") == [], "nothing new: no message")

# --- new albums and books: the real syncs over the recorded answers of Jellyfin --------------------------------------
sys.path.insert(0, str(PROJECT / "tests"))
from _books import fake_jellyfin_books  # noqa: E402
from _music import fake_jellyfin  # noqa: E402
from _package import substitute  # noqa: E402

from jellyscope import books, music  # noqa: E402
from jellyscope.books import sync as books_sync  # noqa: E402
from jellyscope.music import sync as music_sync  # noqa: E402


def run(module, package, client: type) -> None:
    restore = substitute(module, "JellyfinClient", client)
    try:
        asyncio.run(package.synchronize(full=True))
    finally:
        restore()


sent.clear()
run(music_sync, music, fake_jellyfin())
check(events("library.added") == [], "the first music sync of an empty library: no news")
gone_album = db.query_one("SELECT id, name FROM music_album ORDER BY name LIMIT 1")
with db.connect() as conn:
    conn.execute("DELETE FROM music_album WHERE id = ?", (gone_album["id"],))
    conn.commit()
run(music_sync, music, fake_jellyfin())
albums = events("library.added")
check(len(albums) == 1 and albums[0]["count"] == 1 and albums[0]["items"][0]["name"] == gone_album["name"]
      and albums[0]["items"][0]["type"] == "MusicAlbum", "an album new to a known music library: library.added", repr(albums))

sent.clear()
run(books_sync, books, fake_jellyfin_books())
check(events("library.added") == [], "the first books sync of an empty library: no news")
gone_book = db.query_one("SELECT id, name, kind FROM book ORDER BY name LIMIT 1")
with db.connect() as conn:
    conn.execute("DELETE FROM book WHERE id = ?", (gone_book["id"],))
    conn.commit()
run(books_sync, books, fake_jellyfin_books())
added_books = events("library.added")
check(len(added_books) == 1 and added_books[0]["count"] == 1 and added_books[0]["items"][0]["name"] == gone_book["name"]
      and added_books[0]["items"][0]["type"] == gone_book["kind"], "a book new to a known library: library.added",
      repr(added_books))

# --- failed tasks ----------------------------------------------------------------------------------------------------------
scan = task_state.start_task_log("recent")
task_state.finish_task_log(scan, "error", message="boom")
failed = events("jellyscope.task.failed")
check(len(failed) == 1 and failed[0]["task"] == "recent" and failed[0]["message"] == "boom",
      "a task that ends with an error: jellyscope.task.failed", repr(failed))
sent.clear()
scan = task_state.start_task_log("recent")
task_state.finish_task_log(scan, "done", message="fine")
check(events("jellyscope.task.failed") == [], "a task that ends well: nothing")
for message in ("boom", "boom again"):
    scan = task_state.start_task_log("recent")
    task_state.finish_task_log(scan, "error", message=message)
check([d["message"] for d in events("jellyscope.task.failed")] == ["boom"],
      "two failed runs in a row: one message - it goes once per change (review I2)", repr(events("jellyscope.task.failed")))

# --- a new version ---------------------------------------------------------------------------------------------------------
real_client = httpx.AsyncClient


def github(version: str):
    listed = [{"tag_name": f"v{version}", "name": version, "html_url": f"https://github.com/x/y/releases/tag/v{version}",
               "body": "", "draft": False, "prerelease": False}]

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/releases"):
            return httpx.Response(200, json=listed)
        return httpx.Response(404, json={"message": "Not Found"})

    def factory(**kwargs):
        kwargs.pop("transport", None)
        return real_client(transport=httpx.MockTransport(respond), **kwargs)
    return factory


real_version = jellyscope.__version__
try:
    jellyscope.__version__ = "1.9.0"
    sent.clear()
    httpx.AsyncClient = github("1.9.7")
    asyncio.run(updates.check(forced=True))
    found = events("jellyscope.update.available")
    check(len(found) == 1 and found[0] == {"version": "1.9.7", "current": "1.9.0"}, "a newer version: one message",
          repr(found))
    sent.clear()
    asyncio.run(updates.check(forced=True))
    check(events("jellyscope.update.available") == [], "the same version again: nothing (once per version)")
    jellyscope.__version__ = "1.9.7"
    asyncio.run(updates.check(forced=True))
    check(events("jellyscope.update.available") == [], "the running version is the newest: nothing")
finally:
    httpx.AsyncClient = real_client
    jellyscope.__version__ = real_version

# --- sign-in blocks ----------------------------------------------------------------------------------------------------------
sent.clear()
accounts._block("203.0.113.7")
blocked = events("jellyscope.signin.blocked")
check(len(blocked) == 1 and blocked[0]["kind"] == "address" and blocked[0]["address"] == "203.0.113.7"
      and blocked[0]["level"] == 1 and blocked[0]["seconds"] > 0 and blocked[0]["permanent"] is False,
      "a blocked address", repr(blocked))
sent.clear()
while accounts.take_name_try("local", "admin", known=True):
    pass
names = events("jellyscope.signin.blocked")
check(len(names) == 1 and names[0]["kind"] == "name" and names[0]["name"] == "admin" and names[0]["blocks"] == 1
      and names[0]["seconds"] > 0, "a blocked name of an account: one message", repr(names))
sent.clear()
while accounts.take_name_try("local", "nobody-typed-this", known=False):
    pass
check(events("jellyscope.signin.blocked") == [], "a blocked name without an account: nothing (it may be a password)")

# --- the sync of an *Arr app --------------------------------------------------------------------------------------------
from jellyscope import services  # noqa: E402
from jellyscope.arr.sonarr import SonarrError  # noqa: E402

sent.clear()
services.write_state("arr_sonarr_state", "ok", 3)
check(sent == [], "a sync that works: nothing")
services.write_state("arr_sonarr_state", "error", 0, SonarrError("Sync failed: {reason}", reason="timeout"))
sync_failed = events("arr.sync.failed")
check(len(sync_failed) == 1 and sync_failed[0]["app"] == "sonarr" and "timeout" in sync_failed[0]["error"],
      "an *Arr sync that fails after working: arr.sync.failed", repr(sync_failed))
sent.clear()
services.write_state("arr_sonarr_state", "error", 0, SonarrError("Sync failed: {reason}", reason="timeout"))
check(sent == [], "failing again: nothing new")
services.write_state("arr_sonarr_state", "ok", 0)
check(events("arr.sync.recovered") == [{"app": "sonarr"}], "working again: arr.sync.recovered", repr(sent))
sent.clear()
services.write_state("arr_prowlarr_state", "error", 0, RuntimeError("down"))
check([d["app"] for d in events("arr.sync.failed")] == ["prowlarr"], "Prowlarr is an *Arr app too")
sent.clear()
services.write_state("music_state", "error", 0, RuntimeError("down"))
services.write_state("seerr_state", "error", 0, RuntimeError("down"))
check(sent == [], "music, books and Seerr are no *Arr apps")

# --- one budget per run, freshness since the last sync, no exception out (review I3/M9/M10/M12) -------------------------
from datetime import UTC, datetime, timedelta  # noqa: E402


def history(first: int, count: int, hours_ago: float) -> list[dict[str, Any]]:
    when = (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime(db.TIME_FORMAT)
    return [{"arr_id": n, "event_type": "downloadFolderImported", "happened_at": when, "title": f"T{n}", "quality": "",
             "size_bytes": 1} for n in range(first, first + count)]


IMPORTED, FAILED = frozenset({"downloadFolderImported"}), frozenset({"downloadFailed"})
sent.clear()
sources.arr_history("radarr", history(1, 15, 0.1), IMPORTED, FAILED)
sources.arr_history("radarr", history(100, 15, 0.1), IMPORTED, FAILED)
check(len(events("arr.download.imported")) == sources.MAX_PER_RUN, "two pages of one sync run: 20 messages in all",
      f"{len(events('arr.download.imported'))}")

sent.clear()
sources.arr_history("lidarr", history(1, 1, 10), IMPORTED, FAILED)
check(events("arr.download.imported") == [], "no sync before: a record 10 hours old is old news")
db.set_setting("arr_readarr_state", json.dumps({"at": (datetime.now(UTC) - timedelta(hours=12)).strftime(db.TIME_FORMAT),
                                                "result": "ok"}))
sources.arr_history("readarr", history(1, 1, 10), IMPORTED, FAILED)
check(len(events("arr.download.imported")) == 1,
      "the last sync 12 hours ago (a long interval): a record 10 hours old is news")

real_query = db.query_all_in
db.query_all_in = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("database gone"))
try:
    sources.library_added(["x"])
    check(True, "a failing source raises nothing into the place it is called from")
except Exception as error:  # noqa: BLE001
    check(False, "a failing source raises nothing into the place it is called from", repr(error))
finally:
    db.query_all_in = real_query

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
