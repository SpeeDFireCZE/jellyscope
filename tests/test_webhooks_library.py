"""Webhooks: `library.added` - the titles a sync added (jellyscope/webhooks/new_titles.py), through the real quick,
full, music and books syncs over an invented Jellyfin.

A title is new when the library did not have it - not when Jellyfin gives it a new id (a better file of a film, an
episode filed anew) - and it is told whatever the end of the sync that stored it.

Run: .venv/bin/python tests/test_webhooks_library.py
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
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "library.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402
from _books import fake_jellyfin_books  # noqa: E402
from _jellyfin import Jellyfin, film  # noqa: E402
from _music import fake_jellyfin  # noqa: E402
from _package import substitute  # noqa: E402

from jellyscope import books, db, music, scanner  # noqa: E402
from jellyscope.books import sync as books_sync  # noqa: E402
from jellyscope.music import sync as music_sync  # noqa: E402
from jellyscope.webhooks import delivery, new_titles, store  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
webhook = ("Titles", "https://titles.example/hook", "", ["library.added"])
store.save_webhook(None, *webhook, True)
sent: list[tuple[str, dict[str, Any]]] = []
delivery.emit = lambda event, data: sent.append((event, data))


def added() -> list[tuple[int, list[str]]]:
    """What library.added said since the last question: (count, the names listed)."""
    told = [(data["count"], [item["name"] for item in data["items"]]) for event, data in sent if event == "library.added"]
    sent.clear()
    return told


# --- the invented Jellyfin: libraries with their items; one in `silent` does not answer ----------------------------------
def ago(minutes: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.0000000Z")


def movie(item_id: str, name: str, tmdb: str, minutes: float, path: str) -> dict[str, Any]:
    return film(item_id, name, tmdb, 2020, ago(minutes), path)


def episode(item_id: str, name: str, number: int | None, minutes: float, path: str) -> dict[str, Any]:
    filed = {"SeriesId": "ser", "SeriesName": "Show", "ParentIndexNumber": 1, "IndexNumber": number} if number else {}
    return {**film(item_id, name, year=None, added=ago(minutes), path=path), "Type": "Episode", **filed}


silent: set[str] = set()
jf = Jellyfin().install()
jf.before = lambda request: httpx.Response(503) if request.url.params.get("ParentId") in silent else None
jf.library("movies", "Movies", "movies", [movie(f"old-{n}", f"Film {n}", str(100 + n), 50_000 + n, f"/m/f{n}.mkv") for n in range(5)])


def quick() -> list[tuple[int, list[str]]]:
    asyncio.run(scanner.sync_recent())
    return added()


def full() -> list[tuple[int, list[str]]]:
    asyncio.run(scanner.sync_library())
    return added()


def replace(old: str, new: dict[str, Any], library: str = "movies") -> None:
    jf.drop(library, old)
    jf.put(library, new)


print("--- movies and episodes ---")
check(full() == [], "the first sync of an empty library: no news")
jf.put("movies", movie("new-1", "Really new", "900", 1, "/m/new1.mkv"))
check(quick() == [(1, ["Really new"])], "a new movie: one message")
check(quick() == [] and full() == [], "the next syncs know it")

# Radarr takes a better release: the file is replaced and Jellyfin makes a new item of the same movie (the audit, A1-05).
replace("old-2", movie("better-2", "Film 2", "102", 0, "/m/f2-1080p.mkv"))
check(quick() == [], "a better file of a movie the library has is no new title (the quick sync)")
replace("old-3", movie("better-3", "Film 3", "103", 45_000, "/m/f3-1080p.mkv"))
check(full() == [], "nor for the full sync")
replace("old-4", movie("better-4", "Film 4", "", 0, "/m/f4-1080p.mkv"))
check(quick() == [], "nor when Jellyfin has not identified the new file yet (no TMDB id)")
jf.put("movies", movie("pair-a", "Pair", "950", 1, "/m/pair-1080p.mkv"), movie("pair-b", "Pair", "950", 1, "/m/pair-4k.mkv"))
check(quick() == [(1, ["Pair"])], "two files of one new movie: one title")

# A fresh episode is first stored as Jellyfin found it, then Jellyfin files it under its series - under another id.
jf.library("shows", "Shows", "tvshows", [episode("tv-1", "Pilot", 1, 90_000, "/tv/s01e01.mkv")])
check(full() == [], "(a library of shows; its first sync is no news)")
jf.put("shows", episode("tv-a", "Show S01E02", None, 1, "/tv/s01e02.mkv"))
check(quick() == [(1, ["Show S01E02"])], "a new episode, not filed under its series yet")
replace("tv-a", episode("tv-b", "Second", 2, 1, "/tv/s01e02.mkv"), "shows")
check(quick() == [], "the same file filed under a new id is not told again")

jf.library("kids", "Kids", "movies", [movie(f"kid-{n}", f"Kid {n}", str(5000 + n), 2, f"/k/{n}.mkv") for n in range(60)])
check(quick() == [], "a brand-new library: no news from the quick sync either (A1-19)")
jf.put("kids", movie("kid-new", "Film 0", "100", 1, "/k/f0.mkv"))
check(quick() == [(1, ["Film 0"])], "a movie new to one library, though another one has it")

# The first library is stored, the second does not answer: the movie was never told, the next run knew it (A1-06).
jf.put("movies", movie("new-2", "Stored before the failure", "901", 0, "/m/new2.mkv"))
silent.add("kids")
failed = quick()
silent.clear()
check(failed == [(1, ["Stored before the failure"])], "a sync that fails half-way tells what it stored", repr(failed))
check(quick() == [] and full() == [], "and nobody tells it again")

jf.put("movies", *(movie(f"many-{n}", f"Many {n}", str(7000 + n), 1, f"/m/many{n}.mkv") for n in range(60)))
asyncio.run(scanner.sync_recent())
many = [data for event, data in sent if event == "library.added"]
sent.clear()
check(len(many) == 1 and many[0]["count"] == 60 and len(many[0]["items"]) == new_titles.LISTED == 50,
      "60 new titles: one message, the count of all, 50 of them listed", repr(many)[:200])
first = many[0]["items"][0] if many else {}
check({**first, "name": ""} == {"name": "", "type": "Movie", "series": "", "year": 2020, "library": "Movies"},
      "a listed title has its type, year and library", repr(first))

# A library's disk was away: Jellyfin dropped its items and has them back under the same ids.
kids = jf.libraries.pop("kids")
full(), full()
jf.libraries["kids"] = kids
returned = full()
check(returned == [], "titles that come back are not new", repr(returned)[:150])

print("--- music and books ---")


def run(module: Any, package: Any, client: type) -> list[tuple[int, list[str]]]:
    restore = substitute(module, "JellyfinClient", client)
    try:
        asyncio.run(package.synchronize(full=True))
    except Exception:  # noqa: BLE001 - a failing sync is one of the cases
        pass
    finally:
        restore()
    return added()


check(run(music_sync, music, fake_jellyfin()) == [], "the first music sync: no news")
album = db.query_one("SELECT * FROM music_album WHERE missing = 0 ORDER BY name LIMIT 1")
with db.connect() as conn:
    conn.execute("DELETE FROM music_album WHERE id = ?", (album["id"],))
    conn.commit()
told = run(music_sync, music, fake_jellyfin(fail_at=("Audio", 0)))
check(told == [(1, [album["name"]])], "a new album, told even though Jellyfin stopped answering right after it", repr(told))
with db.connect() as conn:                 # Jellyfin gave the album another id (its folder was renamed)
    conn.execute("UPDATE music_album SET id = 'before-the-rename' WHERE id = ?", (album["id"],))
    conn.commit()
check(run(music_sync, music, fake_jellyfin()) == [], "an album under a new id is not new")

check(run(books_sync, books, fake_jellyfin_books()) == [], "the first books sync: no news")
parts = db.query_all("SELECT title_key, MIN(title) AS title, COUNT(*) AS n FROM book WHERE missing = 0 AND title_key <> ''"
                     " GROUP BY title_key HAVING COUNT(*) > 1 ORDER BY COUNT(*) DESC")
check(bool(parts), "(an audiobook of several files is in the recorded answers)")
if parts:
    with db.connect() as conn:
        conn.execute("DELETE FROM book WHERE title_key = ?", (parts[0]["title_key"],))
        conn.commit()
    told = run(books_sync, books, fake_jellyfin_books())
    check(told == [(1, [parts[0]["title"]])], "an audiobook of several files is one title with the book's name", repr(told))

print("--- nobody asks ---")
for hook in store.list_webhooks():
    store.delete_webhook(hook["id"])
queries: list[str] = []
real_all = db.query_all
db.query_all = lambda sql, params=(): (queries.append(sql), real_all(sql, params))[1]
jf.put("movies", movie("new-3", "Unheard", "902", 0, "/m/new3.mkv"))
quiet = quick()
db.query_all = real_all
check(quiet == [] and not [q for q in queries if "date_created" in q and "l.name" in q],
      "without a webhook for it the library is not read")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
