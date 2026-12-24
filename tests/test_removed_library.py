# -*- coding: utf-8 -*-
"""A library removed from Jellyfin: its titles and their history stay until somebody decides what to do with them.

The owner, 22 Dec 2026: "When somebody removes a library in Jellyfin, it must not disappear from Jellyscope as long as
there are files or an archive in it; once the archive is empty and nothing is in the library, only then it may." And: a
film in 4K and in HD in one library is one title, in two libraries they are two, each with its own history - so merging
what a removed library left with another one is a choice, not something that happens by itself.

A) what the syncs and the tidy do by themselves: a replaced file inside a library and a title moved to another library are
   merged, a title both libraries had is not;
B) the tile and the page of a removed library, for films and series, music and books;
C) deleting it with its history.

The merging itself is in tests/test_archive_merge.py. Everything goes through the real syncs over a made-up Jellyfin.

Run:
    .venv/bin/python tests/test_removed_library.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_removed_library.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "removed.db")
os.environ["SECRET_KEY"] = "removed-library-test-key-long-enough-012"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _jellyfin import Jellyfin, episode, film, plays  # noqa: E402
from _jellyfin import play as one_play  # noqa: E402
from _network import refuse_network  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, api, db, importers, insights, scanner, stats, web  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
db.set_setting("ui_language", "en")

jf = Jellyfin().install()
# The stamps of the syncs have seconds: each sync here is an hour after the last one.
clock = [datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)]
real_utcnow = db.utcnow
db.utcnow = lambda: clock[0].strftime(db.TIME_FORMAT)                   # type: ignore[assignment]


def full_sync(times: int = 1) -> None:
    for _ in range(times):
        clock[0] += timedelta(hours=1)
        result = asyncio.run(scanner.sync_library())
        assert result["status"] == "ok", result


def quick_sync(*added: str) -> None:
    """After Jellyfin has written the `added` items."""
    clock[0] += timedelta(hours=1)
    for item in (item for library in jf.libraries.values() for item in library["items"] if item["Id"] in added):
        item["_saved"] = clock[0].isoformat()
    result = asyncio.run(scanner.sync_recent())
    assert result["status"] == "ok", result


def tidy() -> None:
    """Data tidy-up, as every night - without the look-up in Jellyfin."""
    scanner.merge_archive_into_live()
    importers.relink_orphans()


number = [0]


def play(item_id: str, times: int = 1, item_type: str = "Movie", minutes: int = 50) -> None:
    """Plays of the item, each on a day of its own."""
    for _ in range(times):
        number[0] += 1
        one_play(item_id, kind=item_type, started=(datetime(2026, 1, 1) + timedelta(days=number[0])).strftime(db.TIME_FORMAT), seconds=minutes * 60)


def archived() -> set[str]:
    return {row["id"] for row in db.query_all("SELECT id FROM items WHERE is_missing = 1")}


def tiles() -> dict[str, tuple[bool, int]]:
    """The tiles of the Library page: {library: (removed from Jellyfin, titles left in it)}."""
    return {row["id"]: (bool(row["removed"]), row["left_count"]) for row in stats.library_cards()}


print("--- A) a title both libraries had waits in the archive of the removed one ---")
# The latest title: only what was added around it is recent for the quick sync.
jf.library("hd", "Movies", None, [
    film("hd-latest", "The latest", "1", added="2026-06-01T00:00:00Z"), film("hd-dune", "Dune", "438631"), film("hd-home", "Home video"),
    episode("hd-s1", "ser-hd", "The Office", 1, 1), episode("hd-s2", "ser-hd", "The Office", 1, 2)])
jf.library("uhd", "Movies 4K", None, [
    film("uhd-dune", "Dune", "438631"), film("uhd-home", "Home video"), film("uhd-only", "Only in 4K", "999"),
    episode("uhd-s1", "ser-uhd", "The Office", 1, 1), episode("uhd-s2", "ser-uhd", "The Office", 1, 2)])
full_sync(2)
WATCHED = {"hd-dune": 5, "hd-s1": 4, "uhd-dune": 2, "uhd-home": 1, "uhd-only": 3, "uhd-s1": 1, "uhd-s2": 2}
for item, count in WATCHED.items():
    play(item, count, "Episode" if "-s" in item else "Movie")
removed = jf.libraries.pop("uhd")
full_sync()
check(tiles() == {"hd": (False, 5), "uhd": (False, 5)}, f"left out of Jellyfin's list once (it may be starting): nothing changes ({tiles()})")
quick_sync()
check(tiles()["uhd"] == (True, 5) and not archived(), f"twice: the tile says it is gone, its titles are not in the archive yet ({tiles()})")
full_sync(2)
check(tiles()["uhd"] == (True, 5), f"...and stays with the archive ({tiles()})")
tidy()
full_sync()
check(archived() == {"uhd-dune", "uhd-home", "uhd-only", "uhd-s1", "uhd-s2"} and plays() == WATCHED,
      f"films and episodes alike: in the archive, each with its own plays ({sorted(archived())}, {plays()})")

print("--- the library comes back (a disk that was away) ---")
jf.libraries["uhd"] = removed
full_sync()
check(not archived() and plays() == WATCHED, f"everything is where it was ({sorted(archived())}, {plays()})")

print("--- a series ripped anew in the 4K library: its history stays there ---")
# New files, new ids - of the series too. The HD copy was watched more, and it used to get the history.
jf.library("uhd", "Movies 4K", None, [*removed["items"][:3], episode("uhd-new-s1", "ser-uhd-2", "The Office", 1, 1),
                                      episode("uhd-new-s2", "ser-uhd-2", "The Office", 1, 2)])
full_sync()
tidy()
now = plays()
check((now.get("uhd-new-s1"), now.get("uhd-new-s2"), now.get("hd-s1")) == (1, 2, 4) and not archived(),
      f"each episode's plays are with the new file of the same library ({now}, {sorted(archived())})")

print("--- a title moved to another library: its history goes with it ---")
# Jellyfin scans the library it came to first: for a while it knows both, and the new one is stored before the old one goes.
jf.put("uhd", film("uhd-heat", "Heat", "949"), episode("uhd-scrubs", "ser-scrubs", "Scrubs", 1, 1))
full_sync()
play("uhd-heat", 3)
play("uhd-scrubs", 2, "Episode")
jf.put("hd", film("hd-heat", "Heat", "949"), episode("hd-scrubs", "ser-scrubs-hd", "Scrubs", 1, 1))
quick_sync("hd-heat", "hd-scrubs")
check(plays().get("uhd-heat") == 3, f"while Jellyfin knows both, they are two titles ({plays()})")
jf.drop("uhd", "uhd-heat", "uhd-scrubs")
full_sync()
tidy()
full_sync()
now = plays()
check(now.get("hd-heat") == 3 and now.get("hd-scrubs") == 2 and "uhd-heat" not in now and "uhd-scrubs" not in now and not archived(),
      f"the film's and the episode's plays are in the library they moved to ({now}, {sorted(archived())})")

print("--- a better file in both libraries at once, found by the quick sync ---")
# A film without a TMDB id is told by its name: one new file took the history of both old ones, the last library's.
play("hd-home", 4)
for key in ("hd", "uhd"):
    jf.drop(key, f"{key}-dune", f"{key}-home")
    jf.put(key, film(f"{key}-dune-2", "Dune", "438631"), film(f"{key}-home-2", "Home video"))
quick_sync("hd-dune-2", "uhd-dune-2", "hd-home-2", "uhd-home-2")
now = plays()
check([now.get(item) for item in ("hd-dune-2", "uhd-dune-2", "hd-home-2", "uhd-home-2")] == [5, 2, 4, 1], f"each library's history is with its new file ({now})")
full_sync()
now = plays()
check([now.get(item) for item in ("hd-dune-2", "uhd-dune-2", "hd-home-2", "uhd-home-2")] == [5, 2, 4, 1], f"...after the full sync too ({now})")

print("--- a title that came back after a year, into another library ---")
jf.drop("uhd", "uhd-only")
full_sync(2)
check("uhd-only" in archived() and plays()["uhd-only"] == 3, "gone from Jellyfin: in the archive with its plays")
jf.put("hd", film("hd-only", "Only in 4K", "999"))
quick_sync("hd-only")
full_sync()
check(plays().get("hd-only") == 3 and "uhd-only" not in archived(), f"the history goes on with the new file, as the archive promises ({plays()})")

print("--- B) the tile and the page of a removed library ---")
jf.libraries.pop("uhd")
full_sync(3)
db.utcnow = real_utcnow                 # the sessions of the pages live by the real time
accounts.create("admin", "longpassword", is_admin=True)
accounts.create("reader", "longpassword")
clients = {}
for name in ("admin", "reader"):
    clients[name] = TestClient(web.app)
    clients[name].post("/login", data={"username": name, "password": "longpassword"})
left = db.query_value("SELECT COUNT(*) FROM items WHERE library_id = 'uhd'")
for name, client in clients.items():
    html = client.get("/library").text
    tile = html[html.index('href="/library/uhd'):]
    tile = tile[:tile.index("</a>")]
    check('href="/library/uhd?tab=media&amp;archived=1"' in tile and "Not in Jellyfin" in tile and "Movies 4K" in tile and f">{left}<" in tile,
          f"{name}: the tile says so, counts what is left ({left}) and leads to the archive")
    page = client.get("/library/uhd").text
    check("This library is no longer in Jellyfin" in page and "Dune" in page and 'class="chip active"' in page.replace("chip  active", "chip active"),
          f"{name}: the library opens on its archive, with a word why")
    check("This library is no longer in Jellyfin" in client.get("/library/uhd?tab=overview").text
          and "This library is no longer in Jellyfin" not in client.get("/library/hd").text, f"{name}: ...on its other tabs too, not in a living library")
key = api.create_token("probe")["token"]
listed = {row["id"] for row in TestClient(web.app).get("/api/v1/libraries", headers={"Authorization": f"Bearer {key}"}).json()["libraries"]}
check(listed == {"hd"}, f"the API lists the libraries Jellyfin has ({listed})")
check({row["label"] for row in insights.storage_efficiency(30)} == {"Movies"}, "and so does what the space is used for")

with db.connect() as conn:
    conn.execute("UPDATE items SET library_id = 'hd' WHERE library_id = 'uhd'")          # as if everything was assigned
    conn.commit()
check("uhd" not in tiles(), f"once nothing is left in it, it disappears ({tiles()})")

# Music and books keep their own tables; photos have none.
with db.connect() as conn:
    for library, kind in (("songs", "music"), ("shelf", "books"), ("photos", "photos")):
        conn.execute("INSERT INTO libraries (id, name, collection_type, missing_runs) VALUES (?, ?, ?, 2)", (library, library.title(), kind))
    conn.execute("INSERT INTO music_album (id, name, library_id, missing) VALUES ('al', 'Album', 'songs', 1)")
    conn.execute("INSERT INTO music_track (id, name, album_id, artist_id, artist, library_id, missing) VALUES ('t1', 'Song', 'al', 'ar', 'Artist', 'songs', 1),"
                 " ('t2', 'Song 2', 'al', 'ar', 'Artist', 'songs', 1)")
    conn.execute("INSERT INTO book (id, kind, name, title, library_id, missing) VALUES ('b1', 'book', 'Book', 'Book', 'shelf', 1)")
    conn.commit()
check({key: value for key, value in tiles().items() if key != "hd"} == {"songs": (True, 2), "shelf": (True, 1)},
      f"music counts its tracks, books their files; a library of photos has nothing to stay for ({tiles()})")
html = clients["reader"].get("/library").text
check(html.count("Not in Jellyfin") == 2 and 'href="/library/songs"' in html and 'href="/library/shelf"' in html, "both have their tile")
check(all("This library is no longer in Jellyfin" in clients["admin"].get(f"/library/{key}").text for key in ("songs", "shelf")), "...and the word on their page")
with db.connect() as conn:
    conn.execute("UPDATE libraries SET missing_runs = 0 WHERE id = 'songs'")
    conn.commit()
check(tiles()["songs"] == (False, 2) and "no longer in Jellyfin" not in clients["admin"].get("/library/songs").text, "back in Jellyfin: a library like any other")

print("--- C) deleting a removed library with its history ---")
with db.connect() as conn:
    conn.execute("UPDATE libraries SET missing_runs = 2 WHERE id = 'songs'")
    conn.execute("INSERT INTO libraries (id, name, missing_runs) VALUES ('old', 'Old films', 3)")
    conn.execute("INSERT INTO items (id, name, type, library_id, is_missing) VALUES ('o1', 'Old 1', 'Movie', 'old', 1), ('o2', 'Old 2', 'Movie', 'old', 1)")
    conn.execute("INSERT INTO item_streams (item_id, stream_index, type) VALUES ('o1', 0, 'Video')")
    conn.execute("INSERT INTO item_versions (item_id, source_id, position, name) VALUES ('o1', 's', 0, '4K')")
    conn.execute("INSERT INTO libraries (id, name, collection_type) VALUES ('more-songs', 'More songs', 'music')")
    conn.execute("INSERT INTO music_artist (id, name, missing) VALUES ('ar', 'Artist', 1), ('both', 'In both', 0)")
    conn.execute("INSERT INTO music_track (id, name, artist_id, artist, library_id, missing) VALUES ('t3', 'Song 3', 'both', 'In both', 'songs', 1),"
                 " ('m1', 'Song', 'both', 'In both', 'more-songs', 0)")
    db._ensure_playback_bin(conn)
    conn.commit()
for item, kind in (("o1", "Movie"), ("o1", "Movie"), ("t1", "Audio"), ("t3", "Audio"), ("m1", "Audio"), ("b1", "Book")):
    play(item, 1, kind)
with db.connect() as conn:                 # a forgotten viewer's plays, in the bin until the night
    shared = ", ".join(sorted(conn.table_columns("playback")))
    conn.execute(f"INSERT INTO {db.PLAYBACK_BIN} ({shared}) SELECT {shared} FROM playback WHERE item_id = 'o1'")
    conn.commit()
before = plays()
page = clients["admin"].get("/library/songs").text
check('action="/library/songs/delete"' in page and 'action="/library/songs/delete"' not in clients["reader"].get("/library/songs").text,
      "the administrator can delete it from its page, a reader cannot")
check(clients["reader"].post("/library/old/delete", follow_redirects=False).status_code in (303, 403) and plays() == before, "...nor by the address")
page = clients["admin"].post("/library/hd/delete").text
check("is in Jellyfin" in page and plays() == before and "hd" in tiles(), "a library Jellyfin has is refused")
page = clients["admin"].post("/library/nothing/delete").text
check(plays() == before, "a library nobody knows changes nothing")
asyncio.run(scanner.task_lock().acquire())
page = clients["admin"].post("/library/old/delete").text
scanner.task_lock().release()
check("Another task is already running" in page and plays() == before and "old" in tiles(), "while a sync runs nothing is deleted and nobody waits for its end")
backups = Path(_tmp) / "data" / "backups"
answer = clients["admin"].post("/library/old/delete", follow_redirects=False)
page = clients["admin"].get(answer.headers["location"]).text
check(answer.headers["location"] == "/library" and "Old films deleted: 2 files, 2 playbacks" in page and 'href="/library/old' not in page
      and len(list(backups.glob("*before-delete*"))) == 1, "films: deleted after a backup, and the page says what")
rest = {table: int(db.query_value(f"SELECT COUNT(*) FROM {table} WHERE item_id IN ('o1', 'o2')")) for table in ("playback", db.PLAYBACK_BIN, "item_streams", "item_versions")}
check(not any(rest.values()) and stats.library("old") is None, f"...with their streams, versions and plays, the forgotten viewers' too ({rest})")
for key in ("songs", "shelf"):
    clients["admin"].post(f"/library/{key}/delete")
now = plays()
check(set(tiles()) == {"hd", "more-songs"} and now == {item: count for item, count in before.items() if item not in ("o1", "t1", "t3", "b1")},
      f"music and books the same; what is played elsewhere stays ({tiles()}, {now})")
artists = {row["id"] for row in db.query_all("SELECT id FROM music_artist")}
check(artists == {"both"} and not db.query_value("SELECT COUNT(*) FROM music_album"), f"an artist nothing is left of goes too, one of another library stays ({artists})")
check(clients["admin"].get("/music/overview").status_code == 200 and clients["admin"].get("/library").status_code == 200, "the pages still open")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
