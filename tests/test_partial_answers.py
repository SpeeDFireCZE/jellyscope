# -*- coding: utf-8 -*-
r"""What one answer of Jellyfin does not hold is not gone from Jellyfin (the audit of 22 Dec 2026, A4-05, A4-11).

* A file deleted while the library is read moves every later page by one, so another title is on none of them; a page
  comes back empty. The rest of the library went to the archive, "no longer in Jellyfin", and the day's snapshot said a
  small library - the full sync, the music and the books asked nobody.
* One title Jellyfin describes oddly (the same version twice, a NUL character in a name on PostgreSQL) ended the whole
  sync, every night, and the libraries after it were never read.
* An empty body is no answer: "nobody plays", "there are no users", "there are no libraries".

Run:
    .venv/bin/python tests/test_partial_answers.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_partial_answers.py
"""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "partial.db")
os.environ["SECRET_KEY"] = "partial-answers-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

import httpx  # noqa: E402

from _jellyfin import Jellyfin, film, play, plays, rows  # noqa: E402
from jellyscope import books, db, jellyfin, music, scanner  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
clock = [datetime(2026, 12, 1, 3, 0, 0, tzinfo=UTC)]
db.utcnow = lambda: clock[0].strftime(db.TIME_FORMAT)
server = Jellyfin().install()
COUNT = 700
server.library("films", "Movies", "movies", [film(f"f{n:04d}", f"Film {n:04d}", str(1000 + n)) for n in range(COUNT)])
Answer = Callable[[httpx.Request], httpx.Response | None]


def sync(before: Answer | None = None) -> str:
    clock[0] += timedelta(hours=1)
    server.before = before
    try:
        return str(asyncio.run(scanner.sync_library())["status"])
    finally:
        server.before = None


def archived() -> list[str]:
    return [str(row[0]) for row in rows("SELECT id FROM items WHERE is_missing = 1 ORDER BY id")]


def at_page(start: int, kind: str, then: Callable[[], httpx.Response | None]) -> Answer:
    """`then` answers the page of items of the kind that begins at `start`."""
    def answer(request: httpx.Request) -> httpx.Response | None:
        asked = dict(request.url.params)
        return then() if asked.get("StartIndex") == str(start) and kind in asked.get("IncludeItemTypes", "") else None
    return answer


def once(what: Callable[[], None]) -> Callable[[], None]:
    done: list[bool] = []

    def run() -> None:
        if not done:
            done.append(True)
            what()
    return run


def empty_list() -> httpx.Response:
    return httpx.Response(200, json={"Items": [], "TotalRecordCount": COUNT, "StartIndex": 300})


print("--- films ---")
assert sync() == "ok" and not archived()
sync(at_page(300, "Movie", once(lambda: server.drop("films", "f0010"))))         # of the first page, which was read already
check(archived() == [], f"a file deleted between two pages: no other title is gone ({archived()})")
sync()
check(archived() == ["f0010"], f"and that one is, once it is not seen ({archived()})")
play("f0650", "Film 0650", "Movie", "2026-11-01 10:00:00", library="films")
server.library("uhd", "Movies 4K", "movies", [film("uhd-0650", "Film 0650", "1650")])      # the same film came to another library yesterday
sync()
status = sync(at_page(300, "Movie", lambda: httpx.Response(200)))
check(status == "error" and archived() == ["f0010"], f"a page with an empty body: the sync says it failed, nothing is gone ({status}, {len(archived())} titles)")
status = sync(at_page(300, "Movie", empty_list))
check(status == "ok" and archived() == ["f0010"], f"a page that says there is nothing: what it does not hold is asked for by its id ({status}, {len(archived())} titles)")
check(plays() == {"f0650": 1}, f"and no play goes to the copy in the other library ({plays()})")
snapshots = {row[0] for row in rows("SELECT item_count FROM library_snapshot")}
check(min(snapshots) > COUNT - 5, f"the growth chart has no day with a small library ({sorted(snapshots)})")
server.requests.clear()
sync()
check(sum("Ids=" in str(request.url) for request in server.requests) == 0, "when everything was seen nobody is asked again")
server.drop("films", "f0011")
sync()
check(archived() == ["f0010", "f0011"], f"what Jellyfin really does not have is in the archive ({archived()})")

server.library("clips", "Music videos", "musicvideos", [film("holiday", "Holiday", "77")])
play("holiday", "Holiday", "Movie", "2026-11-02 10:00:00", key="import:pbr:1:holiday")
sync()                                              # the linking creates it: Jellyfin knows it, in a library that is not read
sync()
state = rows("SELECT library_id, is_missing FROM items WHERE id = 'holiday'")
check(state == [(None, 0)], f"a film of a library that is not read is not gone either ({state})")

print()
print("--- music and books ---")
for library, kind, module, table in (("music", "Audio", music, "music_track"), ("books", "Book", books, "book")):
    server.library(library, library.title(), library, [
        {"Id": f"{library}{n:04d}", "Name": f"{kind} {n}", "Type": kind, "MediaSources": [{"Path": f"/{library}/{n}", "Size": 1}], "ProviderIds": {},
         "DateCreated": f"2025-01-01T{n // 3600:02d}:{n // 60 % 60:02d}:{n % 60:02d}Z"} for n in range(COUNT)])
    asyncio.run(module.synchronize(True))

    def missing(before: Answer | None = None) -> tuple[str, list[str]]:
        server.before = before
        try:
            asyncio.run(module.synchronize(True))
            said = "ok"
        except Exception as error:  # noqa: BLE001 - what the sync says
            said = type(error).__name__
        finally:
            server.before = None
        return said, [str(row[0]) for row in rows(f"SELECT id FROM {table} WHERE missing = 1 ORDER BY id")]

    said, gone = missing(at_page(400, kind, lambda: httpx.Response(200)))
    check(said != "ok" and not gone, f"{library}: a page with an empty body is an error ({said}, {len(gone)} missing)")
    said, gone = missing(at_page(400, kind, empty_list))
    check(said == "ok" and not gone, f"{library}: a page that says there is nothing takes nothing ({said}, {len(gone)} missing)")
    newest = f"{library}{COUNT - 3:04d}"                                        # read from the newest: it is on the first page
    said, gone = missing(at_page(200, kind, once(lambda: server.drop(library, newest))))
    check(gone == [], f"{library}: one deleted while the library is read, no other is missing ({gone[:4]})")
    check(missing()[1] == [newest], f"{library}: and that one is, once it is not seen")

print()
print("--- one odd title ---")
server = Jellyfin().install()
FILMS = [film(f"a{n}", f"Film {n}", str(100 + n)) for n in range(5)]
server.library("a", "A movies", "movies", copy.deepcopy(FILMS))
server.library("b", "B movies", "movies", [])
sync()
sync()


def with_odd(label: str, **changes: Any) -> None:
    """The third film of the first library is odd, and a new one came to the second library."""
    odd = copy.deepcopy(FILMS)
    odd[2].update(changes)
    server.libraries["a"]["items"] = odd
    new = f"new-{len(server.libraries['b']['items'])}"
    server.put("b", film(new, new, f"9{new[-1]}"))
    status = sync()
    stored = [row[0] for row in rows("SELECT id FROM items WHERE is_missing = 0 AND library_id = 'b'")]
    check(status == "ok" and new in stored, f"{label}: the sync goes on and stores the new film of the next library ({status})")


VERSION = FILMS[2]["MediaSources"][0]
with_odd("one version of a film twice", MediaSources=[VERSION, VERSION])
check(db.query_value("SELECT COUNT(*) FROM item_versions WHERE item_id = 'a2'") == 1, "and the film has it once")
with_odd("a NUL character in a name", Name="Film\x00 2")
with_odd("a NUL in the title of a track", MediaSources=[{**VERSION, "MediaStreams": [{"Type": "Audio", "Index": 1, "Codec": "ac3", "Title": "5.1\x00"}]}])

print()
print("--- an answer that is none ---")
CALLS: dict[str, Callable[[jellyfin.JellyfinClient], Any]] = {
    "sessions": lambda client: client.sessions(), "users": lambda client: client.users(), "libraries": lambda client: client.virtual_folders(),
    "items": lambda client: client.items_page(0, 10), "items by ids": lambda client: client.items_by_ids(["a"])}


async def refused(body: bytes, call: Callable[[jellyfin.JellyfinClient], Any]) -> bool:
    server.before = lambda request: httpx.Response(200, content=body)
    try:
        async with jellyfin.JellyfinClient("http://jellyfin.test", "test-key") as client:
            await call(client)
    except jellyfin.JellyfinError:
        return True
    finally:
        server.before = None
    return False


for name, call in CALLS.items():
    wrong = [body for body in (b"", b"5", b'{"error": "x"}', b'"x"') if not asyncio.run(refused(body, call))]
    check(not wrong, f"{name}: an empty body, a number, somebody else's JSON are an error ({wrong})")
check(not asyncio.run(refused(b"[]", CALLS["sessions"])) and not asyncio.run(refused(b'{"Items": []}', CALLS["items"])), "an empty list is an answer")

print()
print("--- a Jellyfin that stumbles ---")
naps: list[float] = []
real_sleep = jellyfin.asyncio.sleep


async def nap(seconds: float) -> None:
    naps.append(seconds)


async def asked_with(timeouts: int) -> tuple[int, str]:
    """How many times a query was sent when the first `timeouts` of them time out, and how it ended."""
    sent = [0]

    def answer(request: httpx.Request) -> httpx.Response | None:
        sent[0] += 1
        if sent[0] <= timeouts:
            raise httpx.ReadTimeout("slow", request=request)
        return None

    server.before = answer
    jellyfin.asyncio.sleep = nap                     # type: ignore[assignment]
    try:
        async with jellyfin.JellyfinClient("http://jellyfin.test", "test-key") as client:
            await client.users()
        said = "ok"
    except jellyfin.JellyfinError as error:
        said = str(error)
    finally:
        server.before, jellyfin.asyncio.sleep = None, real_sleep           # type: ignore[assignment]
    return sent[0], said


check(asyncio.run(asked_with(2)) == (3, "ok") and naps == [2, 4], f"two timeouts are survived, with a rest between ({naps})")
sent, said = asyncio.run(asked_with(9))
check(sent == 3 and "in time" in said, f"after the third one it is an error ({sent}, {said[:60]})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
