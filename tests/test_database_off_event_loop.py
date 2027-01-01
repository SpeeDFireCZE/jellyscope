# -*- coding: utf-8 -*-
"""Nothing the event loop does by itself waits for the database: not a request on its way to a page, not a background loop.

One blocking look-up on the loop stops everybody - the styles and /health too. Measured on 1.10.2 (the audit of 22 Dec
2026, A2-03): with the pool's eight connections lent out to slow pages a stranger's style sheet took 4.4 s; with
PostgreSQL gone and nobody on the site the application answered nobody for 100 s of 101 (the webhooks' watcher,
Prowlarr's, the collector and the security headers, one after the other); with SQLite locked for 10 s one viewer signing
in through Jellyfin held every page.

A connection taken by code that runs on the loop is recorded with its place in the code. And the settings, which that
code reads all the time, come from a snapshot in memory: the loop never waits for a new one.

Run:
    .venv/bin/python tests/test_database_off_event_loop.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_database_off_event_loop.py
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "off-loop.db")
os.environ["SECRET_KEY"] = "off-event-loop-test-key-long-enough-0123"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test:8096"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _jellyfin import Jellyfin, episode, film, play  # noqa: E402
from _network import refuse_network  # noqa: E402
from _package import flat_routes, substitute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import access, accounts, api, books, collector, db, images, importers, music, scanner, seasonal, tasks, web  # noqa: E402
from jellyscope.arr.prowlarr import watch as prowlarr_watch  # noqa: E402
from jellyscope.webhooks import delivery, store, watch  # noqa: E402
from jellyscope.webhooks.catalog import EVENTS  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
db.set_setting(access.LOGIN_KEY, "1")
accounts.create("admin", "longpassword", is_admin=True)
accounts.create("reader", "longpassword")
token = api.create_token("probe")["token"]


class FakeJellyfin:
    """Knows petr (a viewer) with one right password, and a code confirmed at once."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "FakeJellyfin":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def lockout_state(self, name: str, pending: int = 0) -> str:
        return "unknown"

    async def verify_login(self, name: str, password: str) -> dict[str, Any] | None:
        return {"id": "jf-petr", "name": "petr", "is_admin": False, "is_disabled": False} if password == "right" else None

    async def quick_connect_enabled(self) -> bool:
        return True

    async def quick_connect_start(self) -> dict[str, str]:
        return {"secret": "s", "code": "123456"}

    async def quick_connect_confirmed(self, secret: str) -> bool:
        return True

    async def quick_connect_finish(self, secret: str) -> dict[str, Any]:
        return {"id": "jf-petr", "name": "petr", "is_admin": False, "is_disabled": False}

    async def sessions(self) -> list[dict[str, Any]]:
        return []

    async def system_info(self) -> dict[str, Any]:
        return {"Version": "12.1.0"}


substitute(web, "JellyfinClient", FakeJellyfin)
collector.JellyfinClient = watch.JellyfinClient = FakeJellyfin          # type: ignore[assignment, misc]

on_loop: list[str] = []
real_connect = db.connect


def connect(*args: Any, **kwargs: Any) -> Any:
    """db.connect that notes a caller running on an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        ours = [f for f in traceback.extract_stack()[:-1] if "/jellyscope/" in f.filename and not f.filename.endswith(("/db.py", "/contextlib.py"))]
        on_loop.append(f"{ours[-1].filename.split('/jellyscope/')[-1]}:{ours[-1].lineno} {ours[-1].name}" if ours else "?")
    return real_connect(*args, **kwargs)


db.connect = connect                                                    # type: ignore[assignment]


def nothing_on_loop(label: str, work: Callable[[], Any]) -> Any:
    """Does the work with the settings' snapshot too old, and names every place that took a connection on the loop."""
    db._settings_cached_at = -1e9
    on_loop.clear()
    result = work()
    check(not on_loop, f"{label} ({sorted(set(on_loop))})")
    return result


print("--- requests ---")
stranger = TestClient(web.app)
admin, reader, viewer = TestClient(web.app), TestClient(web.app), TestClient(web.app)
nothing_on_loop("a stranger's style sheet", lambda: stranger.get("/static/style.css"))
nothing_on_loop("/health of a stranger", lambda: stranger.get("/health"))
nothing_on_loop("the sign-in page", lambda: stranger.get("/login"))
for label, client, name, password, status in (("a local account", admin, "admin", "longpassword", 303), ("another", reader, "reader", "longpassword", 303),
                                              ("a wrong password", stranger, "admin", "wrong-password", 401),
                                              ("a new viewer from Jellyfin", viewer, "petr", "right", 303),
                                              ("the same viewer again", viewer, "petr", "right", 303),
                                              ("a wrong password at Jellyfin", stranger, "petr", "wrong", 401)):
    answer = nothing_on_loop(f"signing in: {label}", lambda: client.post("/login", data={"username": name, "password": password}, follow_redirects=False))
    check(answer.status_code == status, f"...answered {answer.status_code}")
quick = TestClient(web.app)
nothing_on_loop("...somebody signed in already", lambda: reader.post("/login/quick"))
answer = nothing_on_loop("signing in with a code: the start", lambda: quick.post("/login/quick"))
check("123456" in answer.text, f"...the code is there ({answer.status_code})")
answer = nothing_on_loop("...and its confirmation", lambda: quick.get("/login/quick/status"))
check(answer.json() == {"done": True}, f"...signed in ({answer.text[:60]})")
for label, client, path, status in (("the administrator's page", admin, "/settings?section=interface", 200), ("a page", reader, "/library", 200),
                                    ("/health of the signed-in", admin, "/health", 200), ("a style sheet of the signed-in", admin, "/static/style.css", 200),
                                    ("a page that is not theirs", reader, "/settings", 403), ("a viewer's own page", viewer, "/account", 200),
                                    ("a page that does not exist", admin, "/nothing-here", 404)):
    answer = nothing_on_loop(label, lambda: client.get(path, follow_redirects=False))
    check(answer.status_code == status, f"...answered {answer.status_code}")
nothing_on_loop("the API with a key", lambda: stranger.get("/api/v1/summary", headers={"Authorization": f"Bearer {token}"}))
for _ in range(9):
    stranger.post("/login", data={"username": "nobody", "password": "wrong"})
answer = nothing_on_loop("a blocked address", lambda: stranger.post("/login", data={"username": "admin", "password": "longpassword"}, follow_redirects=False))
check(answer.status_code == 429, f"...answered {answer.status_code}")
nothing_on_loop("a blocked address, with a code", lambda: stranger.post("/login/quick"))
accounts.unblock("testclient")

print("--- every page ---")
# An async page built its frame (the side panel, the versions) and drew itself on the loop: Music, Books, *Arr, Seerr, an
# album, an artist, a book. Every address a browser opens, with something to show on it.
now = db.utcnow()
with db.connect() as conn:
    for sql, values in (
            ("INSERT INTO libraries (id, name, collection_type) VALUES ('lib', 'Films', 'movies'), ('lm', 'Music', 'music'), ('lb', 'Books', 'books')", ()),
            ("INSERT INTO items (id, name, type, library_id, series_id, series_name) VALUES ('film', 'Film', 'Movie', 'lib', NULL, NULL), ('ep', 'Pilot', 'Episode', 'lib', 'show', 'Show')", ()),
            ("INSERT INTO music_artist (id, name) VALUES ('" + "a" * 32 + "', 'Artist')", ()),
            ("INSERT INTO music_album (id, name, artist_id, artist, library_id) VALUES ('" + "b" * 32 + "', 'Album', '" + "a" * 32 + "', 'Artist', 'lm')", ()),
            ("INSERT INTO music_track (id, name, album_id, album, artist_id, artist, library_id) VALUES ('" + "c" * 32 + "', 'Track', '" + "b" * 32 + "', 'Album', '" + "a" * 32 + "', 'Artist', 'lm')", ()),
            ("INSERT INTO book (id, kind, name, title, author, library_id) VALUES ('" + "d" * 32 + "', 'book', 'Book', 'Book', 'Author', 'lb')", ()),
            ("INSERT INTO users (id, name) VALUES ('viewer', 'Viewer')", ()),
            ("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, library_id, started_at, last_seen_at, ended_at,"
             " watched_seconds, paused_seconds, is_active) VALUES ('s', 'viewer', 'Viewer', 'film', 'Film', 'Movie', 'lib', ?, ?, ?, 3600, 0, 0)", (now, now, now)),
            ("INSERT INTO seerr_request (id, media_type, tmdb_id, title, status, created_at) VALUES (1, 'movie', '603', 'Wanted', 2, ?)", (now,))):
        conn.execute(sql, values)
APPS = ("arr_sonarr", "arr_radarr", "arr_lidarr", "arr_readarr", "arr_bazarr", "arr_prowlarr", "seerr")
db.set_settings({f"{app}_{field}": value for app in APPS for field, value in
                 (("enabled", "1"), ("url", "http://127.0.0.1:1"), ("api_key", "k" * 32))})
SAMPLE = {"item_id": "film", "series_id": "show", "library_id": "lib", "artist_id": "a" * 32, "album_id": "b" * 32, "book_id": "d" * 32,
          "app": "sonarr", "kind": "movie", "tmdb_id": "603", "user_id": "viewer", "year": now[:4]}
# The Year in review is open from 15 to 31 December only: by the real date its page was a 404 from 1 January and the
# test failed until the next December.
seasonal.DATE_SOURCE = lambda: date(int(now[:4]), 12, 20)
opened, wrong = {}, {}
for route in flat_routes(web.app.routes):
    path = getattr(route, "path", "")
    if "GET" not in (getattr(route, "methods", None) or ()) or path == "/logout":
        continue
    address = re.sub(r"\{(\w+)(?::\w+)?\}", lambda m: SAMPLE.get(m.group(1), "1"), path)
    db._settings_cached_at = -1e9
    on_loop.clear()
    key = {"Authorization": f"Bearer {token}"} if path.startswith("/api/") else {}
    opened[path] = admin.get(address, headers=key, follow_redirects=False).status_code
    if on_loop:
        wrong[path] = sorted(set(on_loop))
seasonal.DATE_SOURCE = None
drawn = [path for path, status in opened.items() if status == 200]
check(len(drawn) >= 70 and {"/users/{user_id}", "/year/{year}", "/api/v1/summary", "/music/overview", "/books/overview", "/arr/{app}", "/seerr", "/album/{album_id}", "/book/{book_id}",
                            "/music/artist/{artist_id}"} <= set(drawn),
      f"{len(opened)} addresses, {len(drawn)} pages drawn ({sorted(p for p, s in opened.items() if s >= 500)})")
check(not wrong, f"none of them asks the database on the loop ({wrong})")

print("--- the background loops ---")
store.save_webhook(None, "all", "http://receiver.test/hook", "", list(EVENTS), True)
db.set_settings({"notify_event_collector": "1", "notify_event_space": "1", "notify_event_summary": "1"})
nothing_on_loop("one round of the webhooks' watcher", lambda: asyncio.run(watch.watch_once()))
nothing_on_loop("one round of Prowlarr's", lambda: asyncio.run(prowlarr_watch.watch_once(prowlarr_watch.Chain())))


async def run_a_while(loop_of: Callable[[], Any], seconds: float, also: Callable[[], None] = lambda: None) -> None:
    running = asyncio.create_task(loop_of())
    await asyncio.sleep(0.05)
    also()
    await asyncio.sleep(seconds)
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


nothing_on_loop("the collector: its start and a poll", lambda: asyncio.run(run_a_while(collector.run_forever, 0.6)))
store._cache = None
nothing_on_loop("an event handed over and delivered", lambda: (store.list_webhooks(), asyncio.run(
    run_a_while(delivery.run_forever, 0.4, lambda: delivery.emit("jellyscope.test", {})))))

print("--- the scheduled tasks ---")
# Each at its start and at its end, with nobody answering: the records in the task log, the apps' states, the marks.
db.set_settings({"backup_path": str(Path(_tmp) / "backups"), "task_purge_enabled": "1"})
for key, task in tasks.TASKS.items():
    nothing_on_loop(f"the task {key}", lambda: asyncio.run((task.manual_runner or task.runner)()))

print()
print("--- the same with a Jellyfin that answers ---")
server = Jellyfin().install()
server.library("films", "Movies", "movies", [film(f"f{n}", f"Film {n}", str(100 + n)) for n in range(5)])
server.library("shows", "Shows", "tvshows", [episode(f"e{n}", "ser", "Dark", 1, n) for n in range(5)])
for library, kind in (("music", "Audio"), ("books", "Book")):
    server.library(library, library, library, [{"Id": f"{library}-1", "Name": "One", "Type": kind, "MediaSources": [{"Path": "/x", "Size": 1}], "ProviderIds": {}, "DateCreated": "2025-01-01T00:00:00Z"}])
server.storage = {"Libraries": [{"Id": "films", "Name": "Movies", "Folders": [{"Path": "/media/Movies", "FreeSpace": 1 << 40, "UsedSpace": 1 << 40, "DeviceId": "d1"}]}]}
play("unknown", "Dark - s01e02 - Episode 2", "Episode", key="import:pbr:1:unknown")
play("e1", "Episode 1", "Episode", "2026-01-02 10:00:00")
db.set_settings({"ffprobe_path": "/bin/true", "tech_source": "ffprobe"})
JELLYSTAT = json.dumps({"jf_playback_activity": [{"Id": "1", "UserId": "u1", "NowPlayingItemId": "f1", "PlaybackDuration": 600, "ActivityDateInserted": "2026-01-01 10:00:00"}]}).encode()
PBR = (b"DateCreated\tUserId\tItemId\tItemType\tItemName\tPlaybackMethod\tClientName\tDeviceName\tPlayDuration\n"
       b"2026-01-02 10:00:00\tu1\tf1\tMovie\tF\tD\tW\tP\t600")
WORK: dict[str, Callable[[], Any]] = {
    "the library sync": scanner.sync_library, "recently added titles": scanner.sync_recent, "the full pass of music": lambda: music.synchronize(True),
    "the full pass of books": lambda: books.synchronize(True), "music since the last pass": lambda: music.synchronize(False), "the tidy": importers.tidy_data,
    "the analysis of files": lambda: scanner.run_tech_scan(only_missing=False), "a title read again": lambda: scanner.refresh_item("f1"),
    "a series read again": lambda: scanner.refresh_series("ser"), "a Jellystat backup": lambda: importers.import_jellystat_json(JELLYSTAT),
    "a file of Playback Reporting": lambda: importers.import_playback_reporting_tsv(PBR), "a poster not in the cache": lambda: images.item_image("f1", "Primary", 300)}
for name, work in WORK.items():
    result = nothing_on_loop(name, lambda: asyncio.run(work()))
    check(not isinstance(result, dict) or result.get("status", "ok") == "ok", f"... and it went through ({str(result)[:90]})")

print("--- no async function asks the database by itself ---")
# What runs only when something answers (a sync that goes through) is not seen above: the code itself is read.
BLOCKING = {"query_all", "query_one", "query_value", "query_iter", "set_setting", "set_settings", "note_plays_rewritten",
            "start_task_log", "finish_task_log", "write_state", "_write_state"}


def called(node: ast.AST) -> list[ast.Call]:
    """The calls made right in a function - not in the functions and lambdas defined in it (those go to a thread)."""
    found = []
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            found += [child] if isinstance(child, ast.Call) else []
            found += called(child)
    return found


straight = []
for path in sorted((PROJECT / "jellyscope").rglob("*.py")):
    if path.name == "start.py":                    # the lifespan: before anybody is served
        continue
    for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(function, ast.AsyncFunctionDef):
            straight += [f"{path.relative_to(PROJECT)}:{call.lineno} {ast.unparse(call.func)}" for call in called(function)
                         if (name := getattr(call.func, "attr", getattr(call.func, "id", ""))) in BLOCKING
                         or ast.unparse(call.func) == "db.connect"
                         or "web" in path.parts and ast.unparse(call.func).startswith(("stats.", "purge."))]
check(not straight, f"every read and write goes through a thread ({straight})")

# A helper hides what it asks (Seerr's write_images_state is a set_setting): the calls are followed through the application.
ASKS = {"query_all", "query_one", "query_value", "query_iter", "query_all_in", "connect", "set_setting", "set_settings"}
IN_MEMORY = {("jellyscope.webhooks.store", "_all")}          # the webhooks are read at the start, then from memory
KEPT = {"jellyscope.web.login login_quick"}                  # the account is kept in the request by then (the language's middleware)
TREES = {".".join(path.relative_to(PROJECT).with_suffix("").parts).removesuffix(".__init__"): ast.parse(path.read_text(encoding="utf-8"))
         for path in sorted((PROJECT / "jellyscope").rglob("*.py")) if path.name not in ("start.py", "__main__.py")}
DEFINED = {(module, node.name): node for module, tree in TREES.items() for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def meanings(name: str) -> dict[str, Any]:
    """What the names in a module mean: its own ones and those a function of it imports late."""
    module = importlib.import_module(name)
    known = dict(vars(module))
    for node in ast.walk(TREES[name]):
        if isinstance(node, ast.ImportFrom) and node.level:
            source = importlib.import_module("." * node.level + (node.module or ""), module.__package__)
            known |= {alias.asname or alias.name: getattr(source, alias.name, None) for alias in node.names if alias.asname or alias.name not in known}
    return known


MEANINGS = {name: meanings(name) for name in TREES}
ways: dict[tuple[str, str], list[str]] = {}


def way(module: str, function: ast.AST) -> list[str]:
    """How a function gets to the database by plain calls (the names on the way), [] when it does not."""
    for call in called(function):
        first, *rest = ast.unparse(call.func).split(".")
        thing = MEANINGS[module].get(first)
        for part in rest:
            thing = getattr(thing, part, None)
        key = (getattr(thing, "__module__", ""), getattr(thing, "__name__", ""))
        if key[0] == "jellyscope.db" or thing is connect:
            if key[1] in ASKS:
                return [f"db.{key[1]}"]
        elif isinstance(DEFINED.get(key), ast.FunctionDef) and key not in IN_MEMORY:
            if key not in ways:
                ways[key] = []                       # a function that calls itself
                ways[key] = way(key[0], DEFINED[key])
            if ways[key]:
                return [key[1], *ways[key]]
    return []


hidden = [f"{module} {function.name}: {' -> '.join(path)}" for module, tree in TREES.items() for function in ast.walk(tree)
          if isinstance(function, ast.AsyncFunctionDef) and f"{module} {function.name}" not in KEPT and (path := way(module, function))]
check(not hidden, f"nor does a helper called straight from the loop ({hidden})")

print("--- the settings' snapshot ---")
db.connect = real_connect                                               # type: ignore[assignment]
db.set_setting("probe", "one")


def write_as_another_process(value: str) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'probe'", (value,))
        conn.commit()


write_as_another_process("two")
check(db.get_setting("probe") == "one", "within five seconds the snapshot answers")
db._settings_cached_at = -1e9
check(db.get_setting("probe") == "two", "then the table is read again: another process's change is seen")

slow = threading.Event()


def slow_connect(*args: Any, **kwargs: Any) -> Any:
    slow.wait(3)
    return real_connect(*args, **kwargs)


async def read_on_the_loop() -> tuple[str, float, str]:
    began = time.monotonic()
    first = db.get_setting("probe")
    took = time.monotonic() - began
    slow.set()
    for _ in range(100):
        await asyncio.sleep(0.02)
        if db.get_setting("probe") != first:
            break
    return first, took, db.get_setting("probe")


write_as_another_process("three")
db._settings_cached_at = -1e9
db.connect = slow_connect                                               # type: ignore[assignment]
first, took, later = asyncio.run(read_on_the_loop())
check(first == "two" and took < 0.5, f"on the loop an old snapshot answers at once, however slow the database is ({first}, {took:.2f} s)")
check(later == "three", f"...and the new one is read in a thread meanwhile ({later})")

asked: list[bool] = []


def broken_connect(*args: Any, **kwargs: Any) -> Any:
    asked.append(True)
    raise RuntimeError("the database is gone")


db.connect = broken_connect                                             # type: ignore[assignment]
db._settings_cached_at = -1e9
values = [db.get_setting("probe") for _ in range(5)]
check(values == ["three"] * 5 and len(asked) == 1, f"a database that is gone: the last snapshot holds, asked once in five seconds ({values}, {len(asked)})")
db.forget_settings()
try:
    db.get_setting("probe")
    raised = False
except RuntimeError:
    raised = True
check(raised, "without any snapshot the error is said")

# A read that began before a save must not put the old values back after it.
db.connect = real_connect                                               # type: ignore[assignment]
db.set_setting("probe", "before")
reading, go_on = threading.Event(), threading.Event()


class HeldConnection:
    """A connection whose rows of the settings were read, but are handed over only after `go_on`."""

    def __init__(self) -> None:
        self.context = real_connect()

    def __enter__(self) -> "HeldConnection":
        self.conn = self.context.__enter__()
        return self

    def __exit__(self, *args: Any) -> Any:
        return self.context.__exit__(*args)

    def execute(self, *args: Any) -> Any:
        rows = self.conn.execute(*args).fetchall()
        self.conn.commit()
        reading.set()
        go_on.wait(5)

        class Rows:
            def fetchall(self) -> Any:
                return rows
        return Rows()


db._settings_cached_at = -1e9
db.connect = HeldConnection                                             # type: ignore[assignment, misc]
late = threading.Thread(target=db.get_setting, args=("probe",))
late.start()
reading.wait(5)
db.connect = real_connect                                               # type: ignore[assignment]
db.set_setting("probe", "after")
go_on.set()
late.join()
check(db.get_setting("probe") == "after", f"a read that began before a save does not bring the old values back ({db.get_setting('probe')})")
reads: list[bool] = []
db.connect = lambda *a, **k: (reads.append(True), real_connect(*a, **k))[1]        # type: ignore[assignment]
db.set_setting("probe", "saved")
reads.clear()
check(db.get_setting("probe") == "saved" and not reads, "one's own save is seen at once, without reading the table again")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
