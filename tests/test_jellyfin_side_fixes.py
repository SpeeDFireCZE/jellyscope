# -*- coding: utf-8 -*-
"""The Jellyfin side and files: findings of the audit of 14 Dec 2026 (A4-xx).

A4-06 a path mapping for /media/tv rewrote /media/tv-kids and /media/TV (another folder on Linux) too: it matches
      on a folder's boundary now, the longest source first, without case only for Windows paths.
A4-03 an imported play's duration went in as it was: 'inf' aborted the whole import (OverflowError), absurd values
      spoiled the statistics. A duration that is no number, not positive or longer than 7 days is none.
A4-02 Jellystat: a record whose source key was seen already (in this run, or a record without an Id keyed by its
      position) "repaired" a row in place - another play rewritten, or the record dropped. Only a row really in
      the database is repaired, and never one keyed by position.
A4-12 the "unencrypted over the network" warning took the host by splitting on ':' - [::1] and user@localhost
      were "the network".
A4-07 one item with a DateCreated in the future froze the quick sync (its lower bound was the newest date).
A4-11 an import time's UTC offset was cut off, and a negative one lost the record.
A4-08 a poster for /image waited up to 180 s (the sync's timeout) and a missing one was asked again on every page.
A4-05 the quick sync had no guard for a Jellyfin that lists no library (a starting one): it archived every title
      added within the last day. Like the full sync, it now marks nothing as gone then.
A4-04 the look-up in Jellyfin matched imported plays by Jellyfin's id exactly; imports keep the source's shape
      (with dashes), so such plays were never linked. They are brought to Jellyfin's form first.
A4-01 an import (a file of up to 200 MB), its linking and the tidy-up did all their database work on the web's
      event loop - every page waited meanwhile. It runs in threads now.
A5-02 a Seerr poster with a 300-digit "id" was a 500 (the file name too long), not a plain "none".

Run:
    .venv/bin/python tests/test_jellyfin_side_fixes.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "jellyfin-side.db")
os.environ["SECRET_KEY"] = "jellyfin-side-fixes-test-key-0123456789"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from jellyscope import db, probe  # noqa: E402
from jellyscope.importers import base as import_base  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()

print("--- A4-06 path mappings by folder ---")
mappings = [{"from": "/media/tv", "to": "/data/tv"}, {"from": "/media/tv/kids", "to": "/kids"}]
for path, expected in (("/media/tv/Show/e1.mkv", "/data/tv/Show/e1.mkv"),
                       ("/media/tv", "/data/tv/"),
                       ("/media/tv-kids/Show/e1.mkv", "/media/tv-kids/Show/e1.mkv"),
                       ("/media/tvshows/a.mkv", "/media/tvshows/a.mkv"),
                       ("/media/TV/a.mkv", "/media/TV/a.mkv"),
                       ("/media/tv/kids/a.mkv", "/kids/a.mkv")):
    got = probe.apply_path_mappings(path, mappings)
    check(got.rstrip("/") == expected.rstrip("/"), f"{path} -> {expected}", f"(got {got})")
windows = probe.apply_path_mappings(r"D:\Media\Films\a.mkv", [{"from": "d:\\media", "to": "/mnt/media"}])
check(windows == "/mnt/media/Films/a.mkv", f"a Windows path ignores case ({windows})")

print("--- A4-03 imported durations ---")
for raw, expected in (("3600", 3600), (5400.7, 5400), ("inf", 0), ("nan", 0), ("1e12", 0), ("-60", 0),
                      (None, 0), ("abc", 0), (str(8 * 24 * 3600), 0), (str(7 * 24 * 3600), 7 * 24 * 3600)):
    got = import_base.duration_seconds(raw)
    check(got == expected, f"{raw!r} -> {expected}", f"(got {got})")
for name in ("jellystat.py", "pbr.py"):
    text = (PROJECT / "jellyscope" / "importers" / name).read_text(encoding="utf-8")
    check("duration_seconds(" in text and "int(float(" not in text, f"{name} reads durations through duration_seconds")

print("--- A4-02 Jellystat: no repair of what is not there ---")
import asyncio  # noqa: E402
import json  # noqa: E402

from jellyscope import importers  # noqa: E402

RECORD = {"UserId": "u1", "UserName": "Jana", "ActivityDateInserted": "2026-08-01 20:00:00", "PlaybackDuration": "1800",
          "Client": "Jellyfin Web", "DeviceName": "Chrome"}
twice = [dict(RECORD, Id="same", NowPlayingItemId="film-a", NowPlayingItemName="A"),
         dict(RECORD, Id="same", NowPlayingItemId="film-b", NowPlayingItemName="B", ActivityDateInserted="2026-08-02 20:00:00")]
result = asyncio.run(importers.import_jellystat_json(json.dumps(twice).encode(), min_seconds=60))
rows = sorted(r["item_id"] for r in db.query_all("SELECT item_id FROM playback WHERE session_key LIKE 'import:jst:same:%'"))
check(rows == ["film-a", "film-b"] and not result.get("repaired"),
      f"one Id twice in one file: two plays, nothing 'repaired' ({rows}, {result.get('repaired')})")
first = [dict(RECORD, NowPlayingItemId="film-c", NowPlayingItemName="C", ActivityDateInserted="2026-08-03 20:00:00")]
second = [dict(RECORD, NowPlayingItemId="film-d", NowPlayingItemName="D", ActivityDateInserted="2026-08-04 20:00:00")]
asyncio.run(importers.import_jellystat_json(json.dumps(first).encode(), min_seconds=60))
asyncio.run(importers.import_jellystat_json(json.dumps(second).encode(), min_seconds=60))
items = sorted(r["item_id"] for r in db.query_all("SELECT item_id FROM playback WHERE item_id IN ('film-c', 'film-d')"))
check(items == ["film-c", "film-d"], f"records without an Id in two backups do not rewrite each other ({items})")

print("--- one import at a time ---")
# The store phase reads the known keys and then writes, in a thread since A4-01: two imports at once (a double click
# on a big upload, two administrators) both missed each other's rows and every play was there twice (the final
# review of 14 Dec 2026). A second import is refused while one runs.
batch = [dict(RECORD, Id=f"twin-{n}", NowPlayingItemId=f"twin-{n}", NowPlayingItemName=f"T{n}",
              ActivityDateInserted=f"2026-07-{1 + n % 28:02d} 21:00:00") for n in range(3000)]
raw_batch = json.dumps(batch).encode()


async def two_at_once() -> list[dict]:
    return await asyncio.gather(importers.import_jellystat_json(raw_batch, min_seconds=60),
                                importers.import_jellystat_json(raw_batch, min_seconds=60))


answers = asyncio.run(two_at_once())
stored = db.query_value("SELECT COUNT(*) FROM playback WHERE session_key LIKE 'import:jst:twin-%'")
check(stored == 3000 and sorted(a["status"] for a in answers) == ["error", "ok"],
      f"two imports at once: one runs, the other is refused, every play once ({stored}, {[a['status'] for a in answers]})")
again = asyncio.run(importers.import_jellystat_json(raw_batch, min_seconds=60))
check(again["status"] == "ok", f"after it ends the next import runs ({again['status']})")

print("--- A4-12 the unencrypted warning ---")
from jellyscope import jellyfin  # noqa: E402

for url, expected in (("http://[::1]:8096", False), ("http://user@localhost:8096", False), ("http://localhost:8096", False),
                      ("http://192.168.1.5:8096", True), ("https://jf.example:8920", False), ("http://jf.example", True)):
    check(jellyfin.unencrypted_over_network(url) is expected, f"{url}: {'a warning' if expected else 'no warning'}")

print("--- A4-07 a date in the future ---")
from jellyscope.scanner import refresh  # noqa: E402

with db.connect() as conn:
    conn.execute("INSERT INTO items (id, name, type, date_created) VALUES ('soon', 'Soon', 'Movie', '2999-01-01T00:00:00.0000000Z')")
    conn.execute("INSERT INTO items (id, name, type, date_created) VALUES ('old', 'Old', 'Movie', '2026-12-01T10:00:00.0000000Z')")
    conn.commit()
bound = refresh._last_added()
check(bound is not None and bound <= db.utcnow(), f"the quick sync's lower bound is not in the future ({bound})")

print("--- A4-11 import times with an offset ---")
for raw, expected in (("2026-08-01T20:00:00+02:00", "2026-08-01 18:00:00"), ("2026-08-01T20:00:00-05:00", "2026-08-02 01:00:00"),
                      ("2026-08-01T20:00:00Z", "2026-08-01 20:00:00"), ("2026-08-01 20:00:00", "2026-08-01 20:00:00"),
                      ("2026-08-01T20:00:00.1234567+00:00", "2026-08-01 20:00:00"), ("2026-08-01", "2026-08-01 00:00:00"),
                      ("garbage", None)):
    got = import_base._parse_time(raw)
    check(got == expected, f"{raw} -> {expected}", f"(got {got})")

print("--- A4-08 a poster for a page ---")
images_source = (PROJECT / "jellyscope" / "images.py").read_text(encoding="utf-8")
check("JellyfinClient(*db.jellyfin_connection(), timeout=QUICK_TIMEOUT)" in images_source,
      "a poster for a page waits the quick timeout, not the sync's 180 s")
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, images, web  # noqa: E402

accounts.create("boss", "longpassword", is_admin=True)
client = TestClient(web.app)
client.post("/login", data={"username": "boss", "password": "longpassword"})


async def no_picture(*args, **kwargs):
    return None

real_item_image = images.item_image
images.item_image = no_picture
try:
    missing = client.get("/image/old")
finally:
    images.item_image = real_item_image
check(missing.status_code == 404 and "max-age=" in missing.headers.get("cache-control", ""),
      f"a missing poster is not asked for again on every page ({missing.status_code}, {missing.headers.get('cache-control')})")

print("--- A4-05 a quick sync while Jellyfin lists no library ---")
from _package import substitute  # noqa: E402

from jellyscope import scanner  # noqa: E402


class StartingJellyfin:
    """A Jellyfin that is starting: it lists no library and finds no item by id."""

    def __init__(self, *a, **k) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a) -> bool:
        return False

    async def virtual_folders(self) -> list:
        return []

    async def users(self) -> list:
        return []

    async def items_by_ids(self, ids) -> list:
        return []

    async def recent_items(self, *a, **k) -> list:
        return []

    async def _first_admin_id(self):
        return None


with db.connect() as conn:
    conn.execute("DELETE FROM items")
    conn.execute("INSERT INTO items (id, name, type, date_created, is_missing, synced_at) VALUES "
                 "('fresh', 'Fresh', 'Movie', ?, 0, ?)", (db.utcnow().replace(" ", "T"), db.utcnow()))
    conn.commit()
restore = substitute(scanner, "JellyfinClient", StartingJellyfin)
try:
    asyncio.run(scanner.sync_recent())
finally:
    restore()
state = db.query_one("SELECT is_missing FROM items WHERE id = 'fresh'")
check(state is not None and not state["is_missing"], f"a fresh title is not marked gone or archived ({state})")

print("--- A4-04 imported plays with a dashed id ---")
from jellyscope.importers import creation, linking  # noqa: E402

DASHED, BARE = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "aaaaaaaabbbbccccddddeeeeeeeeeeee"
with db.connect() as conn:
    for n, item in enumerate((DASHED, DASHED, "ffffffff-0000-1111-2222-333333333333")):
        conn.execute("INSERT INTO playback (session_key, user_id, item_id, started_at, last_seen_at, watched_seconds)"
                     " VALUES (?, 'u', ?, '2026-08-01 20:00:00', '2026-08-01 20:30:00', 1800)", (f"imp-{n}", item))
    conn.commit()
moved = linking._relink(BARE, "in-library")
check(moved == 2, f"a relink from Jellyfin's id takes the plays stored with dashes too ({moved})")
with db.connect() as conn:
    conn.execute("UPDATE playback SET item_id = ? WHERE session_key IN ('imp-0', 'imp-1')", (DASHED,))
    conn.commit()
waiting = creation._plays_waiting_for(BARE)
check(waiting == 2 and db.query_value("SELECT COUNT(*) FROM playback WHERE item_id = ?", (BARE,)) == 2,
      f"the creation counts them and brings them to Jellyfin's form ({waiting})")

print("--- A4-01 the import's database work off the event loop ---")
import threading  # noqa: E402

from jellyscope.importers import base as importers_base, jellystat as importers_jellystat, tidy  # noqa: E402

on_loop: list[bool] = []
loop_thread: list[int] = []
real_insert = importers_base._insert


def watched_insert(rows):
    on_loop.append(threading.get_ident() == loop_thread[0])
    return real_insert(rows)


async def run_import() -> None:
    loop_thread.append(threading.get_ident())
    await importers.import_jellystat_json(json.dumps([dict(RECORD, Id="thread-1", NowPlayingItemId="film-t",
                                                           NowPlayingItemName="T")]).encode(), min_seconds=60)
    real_steps = tidy._tidy_steps
    tidy._tidy_steps = lambda: (on_loop.append(threading.get_ident() == loop_thread[0]), real_steps())[1]
    try:
        await importers.tidy_data()
    finally:
        tidy._tidy_steps = real_steps

importers_jellystat._insert = watched_insert
try:
    asyncio.run(run_import())
finally:
    importers_jellystat._insert = real_insert
check(len(on_loop) == 2 and not any(on_loop), f"the import's writes and the tidy-up run in threads ({on_loop})")

print("--- A5-02 a poster with an absurdly long id ---")
db.set_setting("seerr_enabled", "1")
db.set_setting("seerr_url", "http://seerr.test")
db.set_setting("seerr_api_key", "x" * 32)
answer = client.get("/seerr/poster/movie/" + "9" * 300)
check(answer.status_code == 404, f"a 300-digit id: no poster, not a 500 ({answer.status_code})")
check(images.load_title("movie", "9" * 300) is None, "the store says none for it")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
