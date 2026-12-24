# -*- coding: utf-8 -*-
r"""A title in another file: replaced, copied beside, transcoded in place, of an old date (the audit of 22 Dec 2026).

* A4-06: "a title both libraries had waits for the administrator" had two ways round it - the quick sync gave the plays of
  a deleted HD film to the 4K one replaced that day, and a replaced file looked new altogether, so what a removed library
  has of the title counted as moved here.
* A4-10: with ffprobe as the source, a file transcoded under its own name was never measured again.
* A4-15: Jellyfin sends no TMDB id with an episode, so a replaced one was without its plays until the night's tidy.
* A4-16: a new file with an old time (unpacked, copied with its times kept) came only with the full sync at night.
* A4-26: "Reload metadata" did not store the versions of a title.
* A film without a TMDB id replaced within a day of its coming lost its plays to the archive for good.
* A series taken for its namesake and put right by a renamed folder ("The Office (US) [tmdbid-2316]") has new ids in Jellyfin
  and another TMDB id at once: its whole history stayed in the archive. The files say it is the same.

Run:
    .venv/bin/python tests/test_other_file.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_other_file.py
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "other-file.db")
os.environ["SECRET_KEY"] = "other-file-test-key-long-enough-012"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

import httpx  # noqa: E402

from _jellyfin import Jellyfin, episode, film, play, plays, rows  # noqa: E402
from jellyscope import books, db, i18n, music, scanner  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
clock = [datetime(2026, 9, 1, 3, 0, 0, tzinfo=UTC)]
db.utcnow = lambda: clock[0].strftime(db.TIME_FORMAT)


def world() -> Jellyfin:
    with db.connect() as conn:
        for table in ("playback", "items", "libraries", "scan_log"):
            conn.execute(f"DELETE FROM {table}")
    return Jellyfin().install()


def full(times: int = 1) -> None:
    for _ in range(times):
        clock[0] += timedelta(hours=24)
        result = asyncio.run(scanner.sync_library())
        assert result["status"] == "ok", result


def quick() -> int:
    clock[0] += timedelta(hours=1)
    result = asyncio.run(scanner.sync_recent())
    assert result["status"] == "ok", result
    return int(result["items"])


def when(days_ago: float = 0) -> str:
    return (clock[0] - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.0000000Z")


def archived() -> list[str]:
    return [str(row[0]) for row in rows("SELECT id FROM items WHERE is_missing = 1 ORDER BY id")]


def said() -> str:
    record = scanner.last_scan("recent") or {}
    return i18n.stored_text(record.get("message"), record.get("message_values"), "en")


print("--- two libraries, two histories ---")
server = world()
server.library("hd", "Movies", "movies", [film("hd-dune", "Dune", "438631"), film("hd-heat", "Heat", "949"), film("latest", "The latest", "1", added=when(2))])
server.library("uhd", "Movies 4K", "movies", [film("uhd-dune", "Dune", "438631"), film("uhd-heat", "Heat", "949")])
server.library("shows", "Shows", "tvshows", [episode("hd-e1", "ser-hd", "The Office", 1, 1)])
server.library("shows4k", "Shows 4K", "tvshows", [episode("uhd-e1", "ser-uhd", "The Office", 1, 1)])
full(5)
for hour, (item, count) in enumerate((("hd-dune", 5), ("uhd-dune", 2), ("hd-heat", 4), ("uhd-heat", 3), ("hd-e1", 1), ("uhd-e1", 6))):
    for n in range(count):
        play(item, item, "Episode" if "-e" in item else "Movie", f"2026-0{n + 1}-01 {hour * 3:02d}:00:00")
server.drop("hd", "hd-dune")
server.drop("uhd", "uhd-dune")
clock[0] += timedelta(hours=10)
server.put("uhd", film("uhd-dune-better", "Dune", "438631", added=when()))
quick()
check(plays().get("hd-dune") == 5 and plays().get("uhd-dune-better") == 2 and archived() == ["hd-dune"],
      f"the HD film deleted and the 4K one replaced on one day: the HD plays wait in the archive ({plays()})")
check("1 of them replaced an older file and took over its history. 1 title is no longer in Jellyfin; it is in the archive." in said(), f"the task's log ({said()})")
full()
check(plays().get("hd-dune") == 5 and plays().get("uhd-dune-better") == 2, f"after the full sync as well ({plays()})")
server.libraries.pop("uhd")
server.libraries.pop("shows4k")
full(20)
assert {"uhd-heat", "uhd-e1"} <= set(archived()), archived()
server.put("hd", film("hd-heat-better", "Heat", "949", added=when()))           # copied beside the old one ...
server.put("shows", episode("hd-e1-better", "ser-hd", "The Office", 1, 1, DateCreated=when()))
quick()
full()
check(plays().get("uhd-heat") == 3 and plays().get("uhd-e1") == 6, f"a copy beside a title the library has for long is no move ({plays()})")
server.drop("hd", "hd-heat")                                                     # ... which goes a day later
server.drop("shows", "hd-e1")
full()
check(plays().get("hd-heat-better") == 4 and plays().get("hd-e1-better") == 1, f"a file replaced later keeps the title's plays ({plays()})")
scanner.merge_archive_into_live()
check(plays().get("uhd-heat") == 3 and plays().get("uhd-e1") == 6, f"those of the removed 4K library still wait ({plays()})")

print()
print("--- an episode replaced ---")
server = world()
server.library("shows", "Shows", "tvshows", [episode(f"old-{n}", "ser", "Dark", 1, n) for n in range(1, 4)] + [film("latest", "Latest", "1", added=when(1))])
full()
for n in range(1, 4):
    play(f"old-{n}", f"Episode {n}", "Episode", f"2026-08-0{n} 19:00:00", series="Dark")
server.libraries["shows"]["items"] = [episode(f"new-{n}", "ser", "Dark", 1, n) for n in range(1, 4)] + server.libraries["shows"]["items"][3:]
full()
check(plays() == {"new-1": 1, "new-2": 1, "new-3": 1} and archived() == [], f"has its plays right after the full sync ({plays()}, archive {archived()})")

print()
print("--- a series that was taken for its namesake ---")


def office(folder: str, series_id: str, saved: str) -> list[dict[str, Any]]:
    """Its three episodes in the folder: the files are the same, Jellyfin makes the ids of their paths."""
    found = []
    for n in range(1, 4):
        item, path = episode(f"{series_id}-{n}", series_id, "The Office", 1, n, _saved=saved), f"/tv/{folder}/S01E0{n}.mkv"
        found.append({**item, "Path": path, "MediaSources": [{**item["MediaSources"][0], "Path": path, "Size": 900_000_000 + n}]})
    return found


def tmdb(series_id: str, number: str) -> dict[str, Any]:
    return {"Id": series_id, "Name": "The Office", "Type": "Series", "ProviderIds": {"Tmdb": number}}


for name, look in (("the full sync", full), ("the quick sync", quick)):
    server = world()
    server.library("films", "Movies", "movies", [film("latest", "Latest", "1", added=when(1))])
    server.library("shows", "Shows", "tvshows", office("The Office", "uk", when()))
    server.library("hidden", "Series", "hidden", [tmdb("uk", "2996")])
    full()
    for n in range(1, 4):
        play(f"uk-{n}", f"Episode {n}", "Episode", f"2026-08-0{n} 19:00:00", series="The Office")
    clock[0] += timedelta(hours=5)
    server.library("shows", "Shows", "tvshows", office("The Office (US) [tmdbid-2316]", "us", when()))
    server.library("hidden", "Series", "hidden", [tmdb("us", "2316")])
    look()
    check(plays() == {"us-1": 1, "us-2": 1, "us-3": 1} and archived() == [],
          f"put right by a renamed folder it has its plays right after {name} ({plays()}, archive {archived()})")
    check(rows("SELECT DISTINCT tmdb_id FROM items WHERE type = 'Episode'") == [("2316",)], "and its right TMDB id")

print()
print("--- a library moved to another disk ---")
server = world()
for disk in ("old", "new"):
    server.library("home", "Home", "movies", [film(f"{disk}-{n}", f"Holiday {n}", year=2000 + n, added=when(100), path=f"/{disk} disk/Holiday {n}.mkv", size=2_000_000_000 + n) for n in (1, 2)])
    full()
    if disk == "old":
        for n in (1, 2):
            play(f"old-{n}", f"Holiday {n}", "Movie", f"2026-08-0{n} 19:00:00")
check(plays() == {"new-1": 1, "new-2": 1} and archived() == [], f"films without a TMDB id keep their plays: the files are the same ({plays()}, archive {archived()})")

print()
print("--- a film without a TMDB id replaced within a day ---")
server = world()
server.library("films", "Movies", "movies", [film("base", "Base", "1", added=when(3))])
full()
server.put("films", film("home-1", "Our holiday", year=2020, added=when()))
quick()
play("home-1", "Our holiday", "Movie", "2026-08-01 19:00:00")
server.drop("films", "home-1")
clock[0] += timedelta(hours=2)
server.put("films", film("home-2", "Our holiday", year=2020, added=when()))
quick()
check(plays() == {"home-2": 1} and archived() == [], f"has its play ({plays()}, archive {archived()})")
server.drop("films", "home-2")
clock[0] += timedelta(hours=2)
quick()
check(archived() == ["home-2"] and "1 title is no longer in Jellyfin" in said(), f"and one deleted for good is in the archive ({archived()}, {said()})")

print()
print("--- a file of an old date ---")
server = world()
server.library("films", "Movies", "movies", [film(f"f{n}", f"Film {n}", str(100 + n), added=when(n + 1)) for n in range(3)])
full()
assert quick() == 0
server.put("films", film("old-date", "Unpacked", "555", added="2019-05-01T10:00:00.0000000Z", _saved=when()))
check(quick() == 1 and rows("SELECT date_created FROM items WHERE id = 'old-date'")[0][0].startswith("2019"), f"comes with the next quick sync ({said()})")
server.requests.clear()
check(quick() == 0 and server.asked_about("old-date") == 0, "and is not read again")
server.libraries["films"]["items"] = [{**item, "_saved": when()} for item in server.libraries["films"]["items"]]
server.put("films", *[film(f"many{n}", f"Many {n}", str(5000 + n), added="2018-01-01T00:00:00Z", _saved=when()) for n in range(2001)])
server.requests.clear()
check(quick() == 0 and server.asked_about("many7") == 0, "after a refresh of the whole library it waits for the full sync")
server = world()
server.library("films", "Movies", "movies", [film("f1", "Film 1", "101", added=when(1))])
full()
server.before = lambda request: httpx.Response(500) if "MinDateLastSaved" in str(request.url) else None
clock[0] += timedelta(hours=1)
result = asyncio.run(scanner.sync_recent())
check(result["status"] == "error", f"an error of this question is an error of the run: the next one asks again ({result})")
server.before = None

server = world()
for library, kind, name in (("music", "Audio", "a song"), ("books", "Book", "a book")):
    module, table = ((music, "music_track"), (books, "book"))[library == "books"]
    server.library(library, library, library, [
        {"Id": f"{library}{n:04d}", "Name": f"{kind} {n}", "Type": kind, "ProviderIds": {}, "MediaSources": [{"Path": f"/{library}/{n}", "Size": 1}],
         "DateCreated": f"2025-01-01T00:{n // 60:02d}:{n % 60:02d}Z", "_saved": "2025-01-01T00:00:00Z"} for n in range(300)])
    asyncio.run(module.synchronize(True))
    server.put(library, {"Id": f"{library}-old", "Name": f"{kind} of 2009", "Type": kind, "ProviderIds": {}, "MediaSources": [{"Path": f"/{library}/old", "Size": 1}],
                         "DateCreated": "2009-01-01T00:00:00Z", "_saved": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")})
    result = asyncio.run(module.synchronize(False))
    stored = db.query_value(f"SELECT name FROM {table} WHERE id = ?", (f"{library}-old",))
    check(result["new_count"] == 1 and stored == f"{kind} of 2009", f"{name} of an old date comes with the next run ({result['new_count']} new, {stored})")
    server.requests.clear()
    asyncio.run(module.synchronize(False))
    check(server.asked_about(f"{library}-old") == 0, "and is not read again")

print()
print("--- a file transcoded in place, measured with ffprobe ---")
media = Path(_tmp) / "media"
media.mkdir()
ffprobe = Path(_tmp) / "ffprobe"
ffprobe.write_text('#!/bin/sh\nfor last; do :; done\ncat "$last"\n')            # says what the "file" itself holds
ffprobe.chmod(ffprobe.stat().st_mode | stat.S_IXUSR)
db.set_settings({"tech_source": "ffprobe", "ffprobe_path": str(ffprobe)})
server = world()


def night(codec: str, size: int, measured: bool = True) -> tuple[str, int, str]:
    """The file becomes that, Jellyfin says so, and the night's sync and analysis run."""
    if measured:
        (media / "Dune.mkv").write_text(json.dumps({"format": {"format_name": "matroska,webm", "size": str(size), "bit_rate": "8000000"}, "streams": [
            {"index": 0, "codec_type": "video", "codec_name": codec, "width": 1920, "height": 1080},
            {"index": 1, "codec_type": "audio", "codec_name": "ac3", "channels": 6, "tags": {"language": "cze"}}]}))
    server.library("films", "Movies", "movies", [film("dune", "Dune", "438631", path=str(media / "Dune.mkv"), size=size, codec=codec)])
    full()
    asyncio.run(scanner.run_tech_scan(only_missing=True))
    return rows("SELECT video_codec, size_bytes, tech_source FROM items WHERE id = 'dune'")[0]


check(night("h264", 20_000_000_000) == ("h264", 20_000_000_000, "ffprobe"), "the first night it is measured")
before = rows("SELECT tech_updated_at FROM items")
clock[0] += timedelta(days=1)
night("h264", 20_000_000_000)
check(rows("SELECT tech_updated_at FROM items") == before, "the next one it is not: nothing changed")
state = night("hevc", 6_000_000_000)
check(state == ("hevc", 6_000_000_000, "ffprobe"), f"after the transcoding it is again ({state})")
db.set_settings({"tech_source": "jellyfin", "ffprobe_path": ""})

print()
print("--- the tracks of the file that was there before ---")
server = world()
two_tracks = film("dune", "Dune", "438631")
server.library("films", "Movies", "movies", [two_tracks])
two_tracks["MediaSources"][0]["MediaStreams"].append({"Type": "Audio", "Index": 2, "Codec": "aac", "Language": "eng", "Channels": 2})
full()
assert db.query_value("SELECT COUNT(*) FROM item_streams") == 3
two_tracks["MediaSources"][0]["MediaStreams"].pop()
full()
check(rows("SELECT stream_index, codec FROM item_streams ORDER BY stream_index") == [(0, "hevc"), (1, "ac3")], "go with it: a dub cut out of the file is not listed any more")

print()
print("--- Reload metadata of a title with a file added beside ---")
server = world()
dune = film("dune", "Dune", "438631")
server.library("films", "Movies", "movies", [dune])
full()
dune["MediaSources"] = [{**dune["MediaSources"][0], "Id": "dune-4k", "Name": "2160p", "Size": 40_000_000_000}, dune["MediaSources"][0]]
result = asyncio.run(scanner.refresh_item("dune"))
check(result["status"] == "ok" and rows("SELECT source_id, size_bytes FROM item_versions ORDER BY position") == [("dune-4k", 40_000_000_000), ("dune", 5_000_000_000)],
      f"both files are there ({rows('SELECT source_id, size_bytes FROM item_versions ORDER BY position')})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
