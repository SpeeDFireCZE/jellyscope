# -*- coding: utf-8 -*-
"""Which titles are the same one (same_title.py), and what an archived title gives to the live one.

The situation it solves: you transcode a movie and replace the original file. Jellyfin does not see it as a change - it
creates a new item with a new ItemId and the old one goes. Without merging the play history would fall apart into two
titles, one of them in the archive.

The other side is a merge that must not happen: it cannot be taken back. Two copies of a movie are two while Jellyfin has
both; an episode's TMDB id is its series' one, so the season and the number belong to it; and two series called "The
Office" are two (the audit of 22 Dec 2026: Jellyfin sends no TMDB id with an episode, so they were told by the name alone).

Run:
    .venv/bin/python tests/test_merge.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_merge.py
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
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
# Its own home: without it DATABASE_PATH would override the database chosen in data/database.json and the test
# would run against the live database.
os.environ["JELLYSCOPE_HOME"] = str(_tmp)
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "merge.db")
os.environ["SECRET_KEY"] = "merge-test-key-long-enough-0123456789"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _jellyfin import Jellyfin, episode, film, play, plays, rows  # noqa: E402
from jellyscope import db, same_title, scanner  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()

print("--- the TMDB id from Jellyfin's answer ---")
for ids, expected, label in (({"Tmdb": "603"}, "603", "the key Tmdb"), ({"TmdbId": "603"}, "603", "the key TmdbId"), ({"tmdb": 603}, "603", "in small letters, a number"),
                             ({"Imdb": "tt0133093"}, None, "another provider is not mistaken for TMDB"), ({"Tmdb": ""}, None, "an empty value does not count"),
                             ("nonsense", None, "a broken answer does not fail"), (None, None, "without ProviderIds there is none")):
    check(scanner.tmdb_id_of({"Type": "Movie", "ProviderIds": ids}) == expected, label)
check(scanner.tmdb_id_of({"Type": "Episode", "ProviderIds": {"Tmdb": "63056"}, "SeriesProviderIds": {"Tmdb": "1396"}}) == "1396", "for an episode it is its series' id")
check(scanner.tmdb_id_of({"Type": "Episode", "ProviderIds": {"Tmdb": "63056"}}) is None, "never its own")

print()
print("--- which titles are the same ---")
_count = [0]


def title(kind: str = "Movie", name: str = "Film", **values: Any) -> dict[str, Any]:
    _count[0] += 1
    return {**dict.fromkeys(same_title.COLUMNS), "id": f"t{_count[0]}", "type": kind, "name": name, **values}


def ep(series_id: str | None, series: str, season: int | None, number: int | None, tmdb: str | None = None, name: str = "An episode") -> dict[str, Any]:
    return title("Episode", name, series_id=series_id, series_name=series, parent_index_number=season, index_number=number, tmdb_id=tmdb)


def alike(one: dict[str, Any], *others: dict[str, Any], **how: Any) -> list[int]:
    """Which of the others are the same title, by their order."""
    found = same_title.same(one, same_title.titles(others, **how), **how)
    return [others.index(other) for other in found]


check(alike(title(tmdb_id="603", production_year=1999), title(name="Matrix", tmdb_id="603", production_year=2000), title(tmdb_id="604", production_year=1999)) == [0],
      "a film by its TMDB id, whatever its name and year")
check(alike(title(production_year=2019), title(name="FILM ", production_year=2019), title(production_year=2020), title(name="Other", production_year=2019)) == [0],
      "without one by its name and year")
check(alike(title(), title()) == [] and alike(title(), title(), year_known=False) == [0], "without a year only where Jellyfin is asked too")
check(alike(title(tmdb_id="603"), title("Episode", tmdb_id="603", series_id="s", series_name="x", parent_index_number=1, index_number=1)) == [], "a film is not an episode of its number")
check(alike(ep("s1", "Dark", 1, 3), ep("s1", "Dark", 1, 3), ep("s1", "Dark", 1, 4), ep("s2", "Fargo", 1, 3)) == [0], "an episode by its series and its numbers")
check(alike(ep("s1", "Dark", 1, 3, "70523"), ep("s9", "Dark (2017)", 1, 3, "70523"), ep("s9", "Dark (2017)", 1, 4, "70523")) == [0],
      "in another library by the series' TMDB id and its numbers, whatever the series is called there")
check(alike(ep(None, "dark ", 1, 3), ep("s9", "Dark", 1, 3, "70523")) == [0], "by the series' name where nothing else is known")
check(alike(ep("s1", "Dark", None, 3), ep("s1", "Dark", None, 3)) == [], "an episode without its numbers cannot be told")
check(alike(ep("s1", "Dark", 1, 3, "1111"), ep("s1", "Dark", 1, 3, "70523"), ep("s2", "Dark", 1, 3, "2222")) == [0],
      "a series somebody gave another TMDB id in Jellyfin is still that series")
FILE = {"path": "/tv/The Office/S01E01.mkv", "size_bytes": 734_003_200}
right = title("Episode", series_id="right", series_name="The Office", parent_index_number=1, index_number=1, tmdb_id="2316",
              **{**FILE, "path": "D:\\tv\\The Office (US) [tmdbid-2316]\\S01E01.mkv"})
for name, wrong, expected in (("the same file in another folder is the same title, whatever the ids say", FILE, [0]), ("a file of another size is not", {**FILE, "size_bytes": 1_000_000_000}, []),
                              ("nor is one of another name", {**FILE, "path": "/tv/The Office/S01E02.mkv"}, []), ("a link in a small file tells nothing", {**FILE, "size_bytes": 87}, [])):
    there = {**right, "size_bytes": wrong["size_bytes"]} if wrong["size_bytes"] == 87 else right
    check(alike(title("Episode", series_id="wrong", series_name="The Office", parent_index_number=1, index_number=1, tmdb_id="2996", **wrong), there) == expected, name)
us, uk = ep("us", "The Office", 1, 1, "2316"), ep("uk", "The Office", 1, 1, "2996")
check(alike(us, uk) == [] and alike(ep("x", "The Office", 1, 1, "2996"), us, uk) == [1], "two series of one name are two")
check(alike(ep("x", "The Office", 1, 1), us, uk) == [], "and what does not say which of them it is belongs to neither")
check(alike(title(name="Home", production_year=2015), title(name="Home", production_year=2015, tmdb_id="1"), title(name="Home", production_year=2015, tmdb_id="2")) == [],
      "the same with two films of one name and year")

print()
print("--- was a title moved to another library, or did both have it ---")
GONE = "2026-05-10 12:00:00"                              # when it was last seen where it was
for came, removed, expected, label in (("2026-05-11 12:00:00", False, True, "it came after the other one went"), ("2026-05-11 12:00:00", True, True, "the same from a library that was removed"),
                                       ("2026-05-09 13:00:00", False, True, "both were there for less than a day"), ("2026-05-09 11:00:00", False, False, "both were there for more than a day"),
                                       ("2026-05-10 11:00:00", True, False, "an hour together with a library that was then removed"), (None, False, False, "nobody knows since when it is here")):
    check(same_title.moved(came, GONE, removed) is expected, f"{label}: {'moved' if expected else 'two titles'}")

print()
print("--- one title goes into another ---")
server = Jellyfin().install()
server.library("films", "Movies", "movies", [film("old", "Matrix", "603"), film("other", "Other", "999")])
server.library("shows", "Shows", "tvshows", [episode("e1", "ser", "Dark", 1, 1), episode("e2", "ser", "Dark", 1, 2)])
server.library("hidden", "Series", "hidden", [{"Id": "ser", "Name": "Dark", "Type": "Series", "ProviderIds": {"Tmdb": "70523"}, "Genres": ["Drama"]}])


clock = [datetime(2026, 4, 1, 3, 0, 0, tzinfo=UTC)]
db.utcnow = lambda: clock[0].strftime(db.TIME_FORMAT)


def sync() -> None:
    clock[0] += timedelta(hours=1)
    result = asyncio.run(scanner.sync_library())
    assert result["status"] == "ok", result


sync()
check(rows("SELECT DISTINCT tmdb_id, genres FROM items WHERE type = 'Episode'") == [("70523", "Drama")], "the episodes have the TMDB id and the genres of their series")
play("old", "Matrix", "Movie", "2026-01-01 10:00:00", 5400, library="films")
play("e1", "Episode 1", "Episode", "2026-01-02 10:00:00", series="Dark", library="shows")
play("e2", "Episode 2", "Episode", "2026-01-03 10:00:00", series="Dark", library="shows")
with db.connect() as conn:
    conn.execute("UPDATE items SET first_seen_at = '2026-01-01 00:00:00' WHERE id = 'old'")
server.drop("films", "old")
server.put("films", film("new", "The Matrix", "603"))
server.drop("shows", "e1")
server.put("shows", episode("e1-hevc", "ser", "Dark", 1, 1, "Secrets"))
sync()
check(plays() == {"new": 1, "e1-hevc": 1, "e2": 1}, f"a transcoded film and episode have their plays, the other episodes theirs ({plays()})")
check(rows("SELECT item_name FROM playback WHERE item_id IN ('new', 'e1-hevc') ORDER BY item_name") == [("Secrets",), ("The Matrix",)], "under the names Jellyfin has now")
check(rows("SELECT id FROM items WHERE is_missing = 1") == [] and rows("SELECT first_seen_at FROM items WHERE id = 'new'") == [("2026-01-01 00:00:00",)],
      "nothing of them is left in the archive, and the library has the title since the old file came")
before = plays()
sync()
sync()
check(plays() == before, f"more syncs move nothing ({plays()})")

print()
print("--- what must not be merged ---")
server.put("films", film("copy", "The Matrix", "603"))
sync()
play("copy", "The Matrix", "Movie", "2026-02-01 10:00:00")
sync()
check(plays().get("new") == 1 and plays().get("copy") == 1, f"two copies of a movie are two while Jellyfin has both ({plays()})")
with db.connect() as conn:                               # another series of that name, and an episode the first one really lost
    conn.execute("INSERT INTO items (id, name, type, library_id, series_id, series_name, parent_index_number, index_number, is_missing) VALUES"
                 " ('lost', 'Episode 9', 'Episode', 'shows', 'ser', 'Dark', 1, 9, 1), ('namesake', 'Episode 9', 'Episode', 'shows', 'ser-2', 'Dark', 1, 9, 0)")
play("lost", "Episode 9", "Episode", "2026-02-03 10:00:00")
scanner.merge_archive_into_live()
check(plays().get("lost") == 1 and "namesake" not in plays(), "an episode of a series that is still there is not looked for by the series' name")
scanner.archive(["other"])
play("other", "Other", "Movie", "2026-02-02 10:00:00")
check(scanner.merge_archive_into_live() == 0 and plays().get("other") == 1, "an archived title nothing is the same as stays")
for item_id, seconds in (("gone-1", 100), ("gone-2", 9000)):
    with db.connect() as conn:
        conn.execute("INSERT INTO items (id, name, type, tmdb_id, library_id, is_missing) VALUES (?, 'Dune', 'Movie', '438631', 'films', 1)", (item_id,))
    play(item_id, "Dune", "Movie", f"2026-03-0{item_id[-1]} 10:00:00", seconds)
server.put("films", film("dune", "Dune", "438631"))
sync()
check(plays().get("dune") == 2, f"of a title replaced twice everything joins the one that is there ({plays()})")
check(same_title.take_over({"dune": "nowhere", "nowhere": "dune"}) == 0 and plays().get("dune") == 2, "into a title that does not exist nothing goes")
check(same_title.take_over({"new": "copy", "copy": "new"}) == 1 and plays().get("copy") == 2 and not {"new"} & {row[0] for row in rows("SELECT id FROM items")},
      f"two titles pointed at each other end as one, no play is lost ({plays()})")

with db.connect() as conn:
    conn.execute("INSERT INTO items (id, name, type, tmdb_id, library_id, is_missing) VALUES ('gone-3', 'Dune', 'Movie', '438631', 'films', 1),"
                 " ('dune-0', 'Dune', 'Movie', '438631', 'films', 0)")
play("gone-3", "Dune", "Movie", "2026-03-05 10:00:00")
scanner.merge_archive_into_live()
check(plays().get("dune") == 3 and "dune-0" not in plays(), f"of two copies it joins the one that was watched ({plays()})")

print()
print("--- the archive of a release that kept an episode's own TMDB id (up to 1.10.2; files with NFO have one) ---")
server.library("shows", "Shows", "tvshows", [episode(f"nfo-{n}", "ser", "Dark", 2, n, ProviderIds={"Tmdb": f"90{n}"}) for n in (1, 2, 3)]
               + [episode("fargo", "ser-f", "Fargo", 1, 1, ProviderIds={"Tmdb": "777"})])
server.library("hidden", "Series", "hidden", [{"Id": "ser", "Name": "Dark", "Type": "Series", "ProviderIds": {"Tmdb": "70523"}}])
sync()
for n in (1, 2):
    play(f"nfo-{n}", f"Episode {n}", "Episode", f"2026-04-0{n} 10:00:00", series="Dark", library="shows")
play("fargo", "Episode 1", "Episode", "2026-04-04 10:00:00", series="Fargo", library="shows")
with db.connect() as conn:                               # as 1.10.2 left it
    conn.execute("UPDATE items SET tmdb_id = '90' || index_number WHERE id LIKE 'nfo-%'")
    conn.execute("UPDATE items SET tmdb_id = '777' WHERE id = 'fargo'")
    conn.execute("UPDATE items SET is_missing = 1 WHERE id IN ('nfo-1', 'fargo')")
    conn.execute("ALTER TABLE items DROP COLUMN first_seen_at")
films = rows("SELECT id, tmdb_id FROM items WHERE type = 'Movie' ORDER BY id")
check("items.first_seen_at" in db.init_db() and rows("SELECT COUNT(*) FROM items WHERE type = 'Episode' AND tmdb_id IS NOT NULL") == [(0,)]
      and rows("SELECT id, tmdb_id FROM items WHERE type = 'Movie' ORDER BY id") == films, "the update forgets the episodes' own ids, not those of the films")
server.library("shows", "Shows", "tvshows", [episode(f"new-{n}", "ser", "Dark", 2, n, ProviderIds={"Tmdb": f"90{n}"}) for n in (1, 2, 3)]
               + [episode("fargo-2", "ser-f2", "Fargo", 1, 1, ProviderIds={"Tmdb": "777"})])
server.library("hidden", "Series", "hidden", [{"Id": "ser", "Name": "Dark", "Type": "Series", "ProviderIds": {"Tmdb": "70523"}},
                                              {"Id": "ser-f2", "Name": "Fargo", "Type": "Series", "ProviderIds": {"Tmdb": "60622"}}])
sync()
scanner.merge_archive_into_live()
have = {item: count for item, count in plays().items() if item[:3] in ("nfo", "new", "far")}
check(have == {"new-1": 1, "new-2": 1, "fargo-2": 1},
      f"an episode archived before it, one replaced in the night of the update and a series added again have their plays ({have})")
check(db.init_db() == [] and rows("SELECT COUNT(*) FROM items WHERE type = 'Episode' AND is_missing = 0 AND tmdb_id = '70523'") == [(3,)], "the next start forgets nothing")
server.library("shows", "Shows", "tvshows", [episode("new-1", "ser", "Dark", 2, 1), episode("better-2", "ser", "Dark", 2, 2)])
server.library("hidden", "Series", "hidden", [{"Id": "ser", "Name": "Dark", "Type": "Series", "ProviderIds": {"Tmdb": "99999"}}])
sync()
check(plays().get("better-2") == 1 and "new-2" not in plays(), f"nor does an episode lose its plays when its series is identified anew ({plays().get('better-2')})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
