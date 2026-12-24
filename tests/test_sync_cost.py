# -*- coding: utf-8 -*-
r"""What the nightly work costs must not grow with every title (the audit of 22 Dec 2026).

* A4-14: the library sync had a transaction for every title's streams - five waits for the disk each, 27 minutes for
  40 000 titles on an ordinary disk although nothing had changed.
* A4-19: a language guessed from a file's name was guessed, and written, again every night.
* A4-21: Jellyfin's answers about all titles without a language were in memory at once.
* A4-22: forgetting posters went through the whole cache once for every title.
* The tidy that gives the stored languages today's codes went through all the titles once for every list of languages
  there is: with 6 000 of them in 40 000 titles nobody could write for a minute and a half.

Run:
    .venv/bin/python tests/test_sync_cost.py
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "sync-cost.db")
os.environ["SECRET_KEY"] = "sync-cost-test-key-long-enough-0123"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _jellyfin import Jellyfin, film  # noqa: E402
from jellyscope import db, images, importers, scanner  # noqa: E402
from jellyscope.scanner import stream_languages  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
opened = [0]
real_connect = db.connect


@contextlib.contextmanager
def counted(*args: Any, **kwargs: Any) -> Iterator[Any]:
    opened[0] += 1
    with real_connect(*args, **kwargs) as conn:
        yield conn


db.connect = counted                                    # type: ignore[assignment]

print("--- the library sync ---")
server = Jellyfin().install()


def cost_of_sync(titles: int) -> int:
    server.library("films", "Movies", "movies", [film(f"f{n}", f"Film {n}", str(100 + n)) for n in range(titles)])
    for _ in range(2):                                  # the second one: nothing changed
        opened[0] = 0
        assert asyncio.run(scanner.sync_library())["status"] == "ok"
    return opened[0]


few, many = cost_of_sync(20), cost_of_sync(180)
check(many <= few + 5, f"takes as many transactions for 180 titles as for 20 ({few}, {many})")
check(db.query_value("SELECT COUNT(*) FROM item_streams") == 2 * 180, "and the streams of all are there")

print()
print("--- languages from file names ---")
with db.connect() as conn:
    for table in ("item_streams", "items"):
        conn.execute(f"DELETE FROM {table}")
    for n in range(50):
        conn.execute("INSERT INTO items (id, name, type, path) VALUES (?, ?, 'Movie', ?)", (f"g{n}", f"Film {n}", f"/media/Film.{n}.2021.{'CZ' if n % 2 else 'xx'}.1080p.mkv"))
        conn.executemany("INSERT INTO item_streams (item_id, stream_index, type, language, language_source) VALUES (?, ?, 'Audio', 'und', 'unknown')", [(f"g{n}", 1), (f"g{n}", 2)])
found = scanner.candidates_for_language_from_name()
check(len(found) == 50 and scanner.fill_languages_from_name(found) == 25, "a name gives the title a language that nobody can give to one of its two tracks")
opened[0] = 0
again = scanner.candidates_for_language_from_name()
helped = scanner.fill_languages_from_name(again)
check(helped == 0, f"the next night it helps nobody ({helped})")
check(opened[0] <= 4, f"and names that say nothing are read together ({opened[0]} questions for {len(again)} titles)")

print()
print("--- languages stored under an older code ---")


def cost_of_languages(lists: int) -> tuple[int, int]:
    """What SQLite has to do (its virtual machine's steps, in thousands) to rewrite 2 000 titles with so many different lists of languages."""
    with real_connect() as conn:
        conn.execute("DELETE FROM items")
        conn.executemany("INSERT INTO items (id, name, type, subtitle_languages) VALUES (?, 'x', 'Movie', ?)",
                         [(f"t{n}", "ice," + ",".join(f"q{digit}{digit}" for digit in str(n % lists))) for n in range(2000)])
    steps = [0]

    @contextlib.contextmanager
    def watched(*args: Any, **kwargs: Any) -> Iterator[Any]:
        with real_connect(*args, **kwargs) as conn:
            if not conn.is_postgres:
                conn._raw.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1), 1000)
            yield conn

    db.connect = watched                                # type: ignore[assignment]
    changed = importers.unify_languages()
    db.connect = counted                                # type: ignore[assignment]
    return changed, steps[0]


(all_alike, few), (all_different, many) = cost_of_languages(2), cost_of_languages(1000)
check(all_alike == all_different == 2000 and db.query_value("SELECT COUNT(*) FROM items WHERE subtitle_languages LIKE 'is,%'") == 2000,
      f"every title gets today's code ({all_alike}, {all_different})")
check(many < 5 * few + 50, f"for a thousand different lists with about the work for two ({few}, {many} thousand steps)")
with real_connect() as conn:
    conn.execute("DELETE FROM items")

print()
print("--- answers of Jellyfin about many titles ---")
held, most = [0], [0]


class Client:
    def __init__(self, *_: Any, **__: Any) -> None:
        pass

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(self, *_: Any) -> bool:
        return False

    async def items_by_ids(self, ids: list[str]) -> list[dict[str, Any]]:
        held[0] += len(ids)
        most[0] = max(most[0], held[0])
        return [{"Id": item_id} for item_id in ids]


real_client, real_fill = stream_languages.JellyfinClient, stream_languages._fill_item_languages


def read_one(_item: dict[str, Any]) -> int:
    held[0] -= 1
    return 1


stream_languages.JellyfinClient, stream_languages._fill_item_languages = Client, read_one       # type: ignore[assignment]
filled = asyncio.run(scanner.fill_languages_from_jellyfin([f"t{n}" for n in range(1000)]))
stream_languages.JellyfinClient, stream_languages._fill_item_languages = real_client, real_fill  # type: ignore[assignment]
check(filled == 1000 and most[0] <= 200, f"are read a part at a time ({most[0]} held at once of {filled})")

print()
print("--- forgetting posters ---")
where = images.folder()
for n in range(300):
    for kind, width in (("Primary", 200), ("Backdrop", 1280)):
        (where / f"id{n}-{kind}-{width}-tag{n % 7}.img").touch()
(where / "id1x-Primary-200-tag.img").touch()
(where / "title-movie-603.img").touch()
scans = [0]
real_scandir, real_glob = os.scandir, Path.glob
os.scandir = lambda *args: (scans.__setitem__(0, scans[0] + 1), real_scandir(*args))[1]       # type: ignore[assignment]
Path.glob = lambda self, *args, **kwargs: (scans.__setitem__(0, scans[0] + 1), real_glob(self, *args, **kwargs))[1]        # type: ignore[assignment,method-assign]
deleted = images.forget_items([f"id{n}" for n in range(200)] + ["", "../x"])
os.scandir, Path.glob = real_scandir, real_glob         # type: ignore[assignment,method-assign]
left = {path.name.split("-")[0] for path in where.iterdir()}
check(deleted == 400 and left == {f"id{n}" for n in range(200, 300)} | {"id1x", "title"}, f"deletes those of the given titles and no other ({deleted}, {len(left)} titles left)")
check(scans[0] <= 5, f"going through the folder once, not once a title ({scans[0]})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
