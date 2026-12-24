# -*- coding: utf-8 -*-
r"""Which title a play belongs to: the linking after every library sync and the nightly tidy (the audit of 22 Dec 2026).

* A4-02: TMDB numbers films and series apart and a name says nothing about the kind. Plays of the series Futurama
  (tv/615) became plays of the film with the number 615, plays of the TV channel Nova those of the film Nova, a film
  called Pilot an episode of that name.
* A4-03: a song, a home video and a TV channel somebody played got a "series" - their own name.
* A4-07: songs of a Jellystat backup, which names no kinds, stood among the films for good.
* A4-08: a library renamed in Jellyfin comes under another id and lost its activity.
* A4-09: when Jellyfin's names of episodes were corrected, the tidy moved everybody's plays with the names.
* A4-18: every old title of an import that is nowhere cost a walk through the whole library, every night.

Run:
    .venv/bin/python tests/test_plays_and_titles.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_plays_and_titles.py
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "plays-and-titles.db")
os.environ["SECRET_KEY"] = "plays-and-titles-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["UI_LANGUAGE"] = "en"

from fastapi.testclient import TestClient  # noqa: E402

from _jellyfin import Jellyfin, episode, film, play, plays, rows  # noqa: E402
from jellyscope import accounts, api, books, db, importers, music, scanner, stats, web  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
db.set_setting("ui_language", "en")
clock = [datetime.now(UTC).replace(microsecond=0) - timedelta(days=3)]      # it only goes forward, and stays before today
db.utcnow = lambda: clock[0].strftime(db.TIME_FORMAT)


def world() -> Jellyfin:
    """An empty Jellyscope and a made-up Jellyfin."""
    with db.connect() as conn:
        for table in ("playback", "item_streams", "item_versions", "items", "libraries", "music_track", "music_album", "book"):
            conn.execute(f"DELETE FROM {table}")
    db.set_settings({"music_full_pass": "", "books_full_pass": ""})
    return Jellyfin().install()


def ago(days: int, minutes: int = 0) -> str:
    return (clock[0] - timedelta(days=days, minutes=-minutes)).strftime(db.TIME_FORMAT)


def sync(times: int = 1) -> None:
    for _ in range(times):
        clock[0] += timedelta(hours=1)
        result = asyncio.run(scanner.sync_library())
        assert result["status"] == "ok", result


print("--- a title of another kind is another title ---")
CHANNEL = {"Id": "chan-nova", "Name": "Nova", "Type": "TvChannel", "ProviderIds": {}}
TRAILER = {"Id": "trail-dune", "Name": "Dune", "Type": "Trailer", "ProviderIds": {}}
SERIES = {"Id": "ser-futurama", "Name": "Futurama", "Type": "Series", "IsFolder": True, "ProviderIds": {"Tmdb": "615"}}
for known, label in ((True, "Jellyfin knows them by their ids"), (False, "Jellyfin does not know them any more")):
    server = world()
    server.library("films", "Movies", "movies", [film("nova", "Nova", "9001", 1984), film("dune", "Dune", "438631"),
                                                 film("passion", "The Passion of the Christ", "615", 2004), film("solo", "Solo", "7")])
    server.library("shows", "Shows", "tvshows", [episode("pilot", "ser1", "Some Show", 1, 1, "Pilot"), episode("zvony", "ser2", "Hra o truny", 8, 5, "Zvony")])
    if known:
        server.library("other", "Live TV", "livetv", [CHANNEL, TRAILER, SERIES])
    for day in (1, 2, 3):
        play("chan-nova", "Nova", "TvChannel", f"2026-02-0{day} 19:00:00", 7200)
    play("trail-dune", "Dune", "Trailer", "2026-02-04 19:00:00", 120)
    for n in (1, 2):
        play("ser-futurama", f"Futurama - s01e0{n} - Episode {n}", None, f"2026-03-0{n} 19:00:00", 1300, key=f"import:jst:{n}:ser-futurama", series="Futurama")
    play("gone-pilot", "Pilot", "Movie", "2025-02-05 19:00:00", 6000, key="import:pbr:1:gone-pilot")
    play("gone-solo", "Solo", "Movie", "2025-02-06 19:00:00", 6000, key="import:pbr:2:gone-solo")
    play("gone-zvony", "Zvony", None, "2025-02-07 19:00:00", 4000, key="import:pbr:3:gone-zvony")
    play("jst-zvony", "Zvony", "Movie", "2025-02-20 19:00:00", 4000, key="import:jst:9:jst-zvony")
    sync()
    asyncio.run(importers.tidy_data())
    have = plays()
    check(have.get("chan-nova") == 3 and "nova" not in have, f"{label}: three evenings of the channel Nova are not the film Nova ({have})")
    check("trail-dune" in have, "a trailer stays a trailer")
    check("passion" not in have, "the series Futurama is not the film with its TMDB number")
    check("gone-pilot" in have, "a film called Pilot is not an episode called so")
    check(have.get("solo") == 1, "a film found again by its name is linked")
    check(have.get("zvony") == 2, "and so is an episode whose source does not say what it is, or says it wrong (Jellystat has no kinds)")
    kinds = dict(rows("SELECT item_id, MIN(item_type) FROM playback GROUP BY item_id"))
    check(kinds.get("chan-nova") == "TvChannel" and kinds.get("trail-dune") == "Trailer", "and the kinds stay as they were")

print()
print("--- what is neither a film nor an episode has no series ---")
server = world()
SONGS = [{"Id": f"song{n}", "Name": f"Song number {n}", "Type": "Audio", "ProviderIds": {}, "Album": "Blue", "ArtistItems": [{"Id": "ar1", "Name": "The Band"}],
          "MediaSources": [{"Id": f"song{n}", "Path": f"/music/{n}.flac", "Size": 1}], "DateCreated": "2025-01-01T00:00:00Z"} for n in range(3)]
server.library("films", "Movies", "movies", [film("dune", "Dune", "438631")])
server.library("music", "Music", "music", SONGS)
server.library("tv", "Live TV", "livetv", [CHANNEL])
server.library("home", "Home videos", "homevideos", [{"Id": "holiday", "Name": "Holiday 2019", "Type": "Video", "ProviderIds": {}, "Path": "/home/h.mp4"}])
asyncio.run(music.synchronize())
for n in range(3):
    play(f"song{n}", f"Song number {n}", "Audio", ago(2, n), 200)
play("chan-nova", "Nova", "TvChannel", ago(2, 10), 3600)
play("holiday", "Holiday 2019", "Video", ago(2, 20), 1200)
play("old-holiday", "Holiday 2018", "Video", ago(3), 1200, series="Holiday 2018")       # what 1.10.2 wrote
play("same-name", "Dark", "Episode", ago(4), 1200, series="Dark")             # an episode called as its series
server.requests.clear()
sync()
series = dict(rows("SELECT item_id, series_name FROM playback"))
check(all(series[key] is None for key in ("song0", "song1", "song2", "chan-nova", "holiday")), f"after the library sync ({series})")
check(server.asked_about("song0") == 0 and server.asked_about("holiday") == 0, "and Jellyfin is not asked about them")
asyncio.run(importers.tidy_data())
series = dict(rows("SELECT item_id, series_name FROM playback"))
check(series["old-holiday"] is None and series["same-name"] == "Dark", f"the tidy takes back what earlier versions wrote ({series})")
accounts.create("admin", "longpassword", is_admin=True)
admin = TestClient(web.app)
admin.post("/login", data={"username": "admin", "password": "longpassword"})
token = api.create_token("test")["token"]
answer = admin.get("/api/v1/history?limit=20", headers={"Authorization": f"Bearer {token}"}).json()
entries = next(value for value in answer.values() if isinstance(value, list))
check(len(entries) == 7 and not any(e.get("series") for e in entries if e.get("type") in ("Audio", "Video", "TvChannel")), "the API names no series for them")
page = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", admin.get("/history?kind=all").text))
check("Holiday 2019" in page and "Holiday 2019 – Holiday 2019" not in page and "Nova – Nova" not in page, "nor does the page History")

print()
print("--- a source that names no kinds: songs and audiobooks of a Jellystat backup ---")
server = world()
SONG = {**SONGS[0], "Id": "a" * 32, "Name": "Nothing Else Matters"}
BOOK = {"Id": "b" * 32, "Name": "The Hobbit", "Type": "AudioBook", "DateCreated": "2025-01-01T00:00:00Z", "ProviderIds": {},
        "MediaSources": [{"Id": "b" * 32, "Path": "/books/hobbit.m4b", "Size": 1}]}
server.library("films", "Movies", "movies", [film("dune", "Dune", "438631")])
server.library("music", "Music", "music", [SONG])
server.library("books", "Books", "books", [BOOK])
backup = [{"jf_playback_activity": [{"Id": str(n), "UserId": "u1", "UserName": "Jana", "NowPlayingItemId": item, "NowPlayingItemName": name, "SeriesName": None,
                                     "EpisodeId": None, "PlaybackDuration": "388", "ActivityDateInserted": ago(9 - n).replace(" ", "T") + ".000Z"}
                                    for n, (item, name) in enumerate([(SONG["Id"], SONG["Name"])] * 3 + [(BOOK["Id"], BOOK["Name"])] * 2 + [("dune", "Dune")])]}]
imported = asyncio.run(importers.import_jellystat_json(json.dumps(backup).encode()))
assert imported["imported"] == 6, imported
sync()
asyncio.run(music.synchronize())
asyncio.run(books.synchronize())
kinds = dict(rows("SELECT item_name, MIN(item_type) FROM playback GROUP BY item_name"))
check(kinds == {"Nothing Else Matters": "Audio", "The Hobbit": "AudioBook", "Dune": "Movie"}, f"each is what it is ({kinds})")

print()
print("--- a library renamed in Jellyfin keeps its activity ---")
server = world()
FILMS = [film(f"f{n}", f"Film {n}", str(100 + n)) for n in range(5)]
server.library("lib-old", "Filmy", "movies", FILMS)
sync(2)
for n in range(5):
    play(f"f{n}", f"Film {n}", "Movie", ago(20 - n), 5400, library="lib-old")


def activity(library: str) -> tuple[Any, Any]:
    totals = stats.library_activity(library, 90)["totals"]
    return totals["plays"], round(totals["hours"], 1)


assert activity("lib-old") == (5, 7.5), activity("lib-old")
# Jellyfin makes a library's id from its folder's name: a rename is another library with the same titles.
server.libraries["lib-new"] = {**server.libraries.pop("lib-old"), "Name": "Movies"}
sync(3)
check(activity("lib-new") == (5, 7.5), f"all of it under its new id {activity('lib-new')}")
server.library("lib-uhd", "Movies 4K", "movies", [film("uhd-0", "Film 0", "100")])
server.drop("lib-new", "f0")
sync(2)
check(activity("lib-uhd") == (1, 1.5) and activity("lib-new") == (4, 6.0),
      f"a film moved to another library takes its play along {activity('lib-uhd')}, {activity('lib-new')}")

print()
print("--- Jellyfin's names of episodes were corrected: what was watched stays ---")
TITLES = ["The Train Job", "Bushwhacked", "Shindig", "Safe", "Our Mrs. Reynolds"]
server = world()
server.library("shows", "Shows", "tvshows", [episode(f"file-{n + 1}", "ser", "Firefly", 1, n + 1, name) for n, name in enumerate(TITLES)])
sync()
for n in range(3):
    play(f"file-{n + 1}", TITLES[n], "Episode", ago(20 - n), 2600, library="shows", series="Firefly")
asyncio.run(importers.tidy_data())
server.library("shows", "Shows", "tvshows", [episode(f"file-{n + 1}", "ser", "Firefly", 1, n + 1, name) for n, name in enumerate(["Serenity", *TITLES[:4]])])
sync()
asyncio.run(importers.tidy_data())
names = dict(rows("SELECT item_id, item_name FROM playback"))
check(names == {"file-1": "Serenity", "file-2": "The Train Job", "file-3": "Bushwhacked"}, f"the same three files, under the names of today ({names})")

print()
print("--- titles that are nowhere cost the same whether there are ten or hundreds ---")
asked: list[str] = []
real_all = db.query_all


def counted_queries(orphans: int) -> int:
    world_server = world()
    world_server.library("films", "Movies", "movies", [film(f"f{n}", f"Film {n}", str(100 + n)) for n in range(5)])
    world_server.library("shows", "Shows", "tvshows", [episode(f"e{n}", "ser", "Dark", 1, n, f"Tale {n}") for n in range(5)])
    sync()
    for n in range(orphans):
        name, kind = (f"Lost series - s01e{n % 90:02d} - Tale {n}", "Episode") if n % 2 else (f"Lost film {n}", "Movie")
        play(f"lost-{n}", name, kind, f"2025-01-{n % 28 + 1:02d} 19:00:00", key=f"import:pbr:{n}:lost-{n}")
    play("lost-dark", "Dark - s01e03 - Tale 3", "Episode", "2025-02-01 19:00:00", key="import:pbr:x:lost-dark")
    asked.clear()
    db.query_all = lambda *a, **k: (asked.append(a[0]), real_all(*a, **k))[1]
    try:
        importers.relink_orphans()
    finally:
        db.query_all = real_all
    check(plays().get("e3") == 1, "an episode is found by its series and number")
    return len(asked)


few, many = counted_queries(10), counted_queries(300)
check(many == few, f"the library is read once for all of them ({few} questions for 10, {many} for 300)")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
