# -*- coding: utf-8 -*-
"""Merging a library's archive into another library: everything that is there too at once, the rest by hand.

The owner, 22 Dec 2026: whoever removes the 4K library and does not want to lose its data merges the archive with the
files of another library - "what can be, automatically, so that one does not do it title by title and only finishes the
rest". A title is the same by its TMDB id (an episode with its season and number), without one a film by its name and
year, an episode by the series' name and its numbers; two different TMDB ids never are.

Run:
    .venv/bin/python tests/test_archive_merge.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_archive_merge.py
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
import time
from html import unescape
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "merge.db")
os.environ["SECRET_KEY"] = "archive-merge-test-key-long-enough-01234"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _jellyfin import plays  # noqa: E402
from _network import refuse_network  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, db, scanner, stats, tasks, web  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
db.set_setting("ui_language", "en")
accounts.create("admin", "longpassword", is_admin=True)
accounts.create("reader", "longpassword")
admin, reader = TestClient(web.app), TestClient(web.app)
for name, client in (("admin", admin), ("reader", reader)):
    client.post("/login", data={"username": name, "password": "longpassword"})


def run(sql: str, rows: list[tuple[Any, ...]]) -> None:
    with db.connect() as conn:
        conn.executemany(sql, rows)
        conn.commit()


def world(libraries: dict[str, int], items: list[tuple[Any, ...]], plays: dict[str, int]) -> None:
    """Libraries {id: missing_runs}, items (id, library, archived, type, name, tmdb, year, series, season, episode), plays."""
    with db.connect() as conn:
        for table in ("playback", "item_streams", "item_versions", "items", "libraries"):
            conn.execute(f"DELETE FROM {table}")
        conn.commit()
    run("INSERT INTO libraries (id, name, missing_runs) VALUES (?, ?, ?)", [(key, key.title(), runs) for key, runs in libraries.items()])
    run("INSERT INTO items (id, library_id, is_missing, type, name, tmdb_id, production_year, series_name, series_id, parent_index_number, index_number)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(i, library, gone, kind, title, tmdb, year, series, series and f"{library}-{series}", season, number)
         for i, library, gone, kind, title, tmdb, year, series, season, number in items])
    run("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, library_id, started_at, last_seen_at, watched_seconds, is_active)"
        " VALUES (?, 'u1', 'Jana', ?, 'old name', 'Movie', 'uhd', '2026-01-01 10:00:00', '2026-01-01 11:00:00', 3000, 0)",
        [(f"{item}-{n}", item) for item, count in plays.items() for n in range(count)])
    scanner.recount_copies()


def film(item: str, library: str, title: str, tmdb: str | None = None, year: int | None = 2021, gone: int = 0) -> tuple[Any, ...]:
    return (item, library, gone, "Movie", title, tmdb, year, None, None, None)


def episode(item: str, library: str, series: str, number: int, tmdb: str | None = None, gone: int = 0, season: int = 1) -> tuple[Any, ...]:
    return (item, library, gone, "Episode", f"Episode {number}", tmdb, None, series, season, number)


def targets(library: str = "uhd") -> dict[str, tuple[int, int, int]]:
    return {t["id"]: (t["files"], t["plays"], t["left"]) for t in stats.merge_targets(library)}


print("--- which titles are the same ---")
ARCHIVE = [film("u-dune", "uhd", "Dune", "438631", gone=1), film("u-home", "uhd", "Home video", gone=1), film("u-thing", "uhd", "The Thing", "1091", 1982, gone=1),
           film("u-only", "uhd", "Only in 4K", "999", gone=1), film("u-noyear", "uhd", "No year", None, None, gone=1),
           episode("u-o1", "uhd", "The Office", 1, gone=1), episode("u-o2", "uhd", "The Office", 2, gone=1), episode("u-uk1", "uhd", "Getaway", 1, "111", gone=1),
           episode("u-s0", "uhd", "Scrubs", 1, "4556", gone=1), (*episode("u-nonum", "uhd", "The Office", 0, gone=1)[:8], None, None)]
LIVE = [film("h-dune", "hd", "Dune: Part One", "438631", 2020), film("h-dune-hd", "hd", "Dune: Part One", "438631", 2020), film("h-home", "hd", "HOME VIDEO"),
        film("h-thing", "hd", "The Thing", "60935", 1982), film("h-noyear", "hd", "No year", None, None), episode("h-o1", "hd", "the office", 1),
        episode("h-uk1", "hd", "Getaway", 1, "222"), episode("h-s0", "hd", "Scrubs (2001)", 1, "4556"), film("k-dune", "kids", "Dune", "438631"),
        film("r-dune", "ripped", "Dune", "438631")]
world({"uhd": 2, "hd": 0, "kids": 0, "ripped": 2}, ARCHIVE + LIVE,
      {"u-dune": 2, "u-home": 1, "u-thing": 3, "u-only": 4, "u-o1": 5, "u-o2": 6, "u-uk1": 7, "u-s0": 8, "h-dune-hd": 9})
check(targets() == {"hd": (4, 16, 6), "kids": (1, 2, 9)},
      f"by TMDB and by name, not the remake nor another series of that name; a removed library is no target, the one with the most first ({targets()})")
found = {t["id"]: t for t in stats.merge_targets("uhd")}
check([(t["name"], t["files"], t["plays"]) for t in found["hd"]["titles"]] == [("Scrubs", 1, 8), ("The Office", 1, 5), ("Dune (2021)", 1, 2), ("Home video (2021)", 1, 1)],
      f"what would be merged, a series as one title, the most played first ({found['hd']['titles']})")
check(targets("hd") == {}, "a library without an archive has nothing to merge")

print("--- merging ---")
result = stats.merge_archive_into("uhd", "hd")
main = db.query_value("SELECT id FROM items WHERE tmdb_id = '438631' AND library_id = 'hd' AND main_id IS NULL")
left = {row["id"] for row in db.query_all("SELECT id FROM items WHERE library_id = 'uhd'")}
now = plays()
check(result == {"files": 4, "plays": 16, "left": 6} and left == {"u-thing", "u-only", "u-noyear", "u-o2", "u-uk1", "u-nonum"},
      f"the ones with a counterpart are gone from the archive, the rest waits ({result}, {sorted(left)})")
check(now.get(main) == (2 if main == "h-dune" else 11) and now.get("h-home") == 1 and now.get("h-o1") == 5 and now.get("h-s0") == 8 and now.get("u-only") == 4,
      f"their history is with the title there, with its main copy ({now})")
row = db.query_one("SELECT item_name, item_type, series_name, library_id FROM playback WHERE item_id = 'h-o1'")
check((row["item_name"], row["item_type"], row["series_name"], row["library_id"]) == ("Episode 1", "Episode", "the office", "hd"),
      f"...under its name, kind and library ({dict(row)})")
tile = [(r["id"], r["file_count"], r["plays"]) for r in stats.library_rows(50, 0, "hd", "dune")]
check(len(tile) == 1 and tile[0][1:] == (2, 11), f"two copies in the other library stay one title with all the plays ({tile})")
try:
    stats.merge_archive_into("uhd", "hd")
    refused = ""
except stats.AssignmentError as error:
    refused = str(error)
check(bool(refused) and plays() == now, f"a second click merges nothing and says so ({refused!r})")
check(targets() == {}, f"what is left has no counterpart anywhere, not even in the other library's copies ({targets()})")

print("--- the archive's page ---")
world({"uhd": 2, "hd": 0, "kids": 0}, ARCHIVE + LIVE[:9], {"u-dune": 2, "u-home": 1, "u-only": 4, "u-o1": 5})
ARCHIVE_PAGE = "/library/uhd?tab=media&archived=1"
page = unescape(admin.get(ARCHIVE_PAGE).text)
window = page[page.index('id="modal-merge"'):page.index("</dialog>", page.index('id="modal-merge"'))]
check('data-modal="modal-merge"' in page and window.count('action="/library/uhd/archive/merge"') == 2 and "Hd" in window and "Kids" in window,
      "the button and the window with both libraries it can be merged into")
check("The Office" in window and "Only in 4K" not in window and re.search(r"\b6\b", window) is not None, "what would be merged, and how many stay")
check("modal-merge" not in reader.get(ARCHIVE_PAGE).text and "modal-merge" not in admin.get("/library/hd?tab=media&archived=1").text,
      "not for a reader, nor where there is nothing to merge")
BACKUPS = Path(_tmp) / "data" / "backups"
answer = reader.post("/library/uhd/archive/merge", data={"target": "hd"}, follow_redirects=False)
check(answer.status_code in (303, 403) and plays()["u-dune"] == 2, f"a reader merges nothing ({answer.status_code})")
for wrong in ("", "nowhere", "uhd"):
    page = admin.post("/library/uhd/archive/merge", data={"target": wrong}).text
    check("Nothing was merged" in page and plays()["u-dune"] == 2 and not BACKUPS.exists(), f"target {wrong!r}: nothing merged, no backup made for nothing")
real_backup = tasks.backup_before_delete


async def failing_backup() -> dict[str, Any]:
    return {"status": "error", "message": "the disk is full"}


tasks.backup_before_delete = failing_backup
page = admin.post("/library/uhd/archive/merge", data={"target": "hd"}).text
tasks.backup_before_delete = real_backup
check("the disk is full" in page and plays()["u-dune"] == 2, "without a backup nothing is merged")
asyncio.run(scanner.task_lock().acquire())
page = admin.post("/library/uhd/archive/merge", data={"target": "hd"}).text
scanner.task_lock().release()
check("Another task is already running" in page and plays()["u-dune"] == 2 and not BACKUPS.exists(), "while a sync runs nothing is merged and nobody waits for its end")
answer = admin.post("/library/uhd/archive/merge", data={"target": "hd"}, follow_redirects=False)
page = unescape(admin.get(answer.headers["location"]).text)
check(answer.headers["location"] == ARCHIVE_PAGE and "Merged into Hd" in page and 'data-modal="modal-assignment"' in page and "u-dune" not in plays(),
      f"merged: back in the archive, the rest is for assigning by hand ({answer.headers['location']})")
check(len(list(BACKUPS.glob("*before-delete*"))) == 1, "a backup was made right before")

print("--- the last title gone: the removed library goes too ---")
world({"uhd": 2, "hd": 0}, [film("u-dune", "uhd", "Dune", "438631", gone=1), film("h-dune", "hd", "Dune", "438631")], {"u-dune": 2})
answer = admin.post("/library/uhd/archive/merge", data={"target": "hd"}, follow_redirects=False)
page = unescape(admin.get(answer.headers["location"]).text)
check(answer.headers["location"] == "/library" and "nothing is left in Uhd" in page and "/library/uhd" not in page and plays() == {"h-dune": 2},
      f"the page leads to the libraries and says it is gone ({answer.headers['location']})")
check(admin.get("/library/uhd").status_code == 200, "an old link to it still opens")

print("--- one archived title: the same one elsewhere is offered ---")
world({"uhd": 2, "hd": 0}, [film("u-dune", "uhd", "Dune", "438631", gone=1), film("u-only", "uhd", "Only", "999", gone=1), film("h-dune", "hd", "Dune", "438631")], {"u-dune": 2})
offered = stats.same_title_elsewhere("u-dune")
check(offered is not None and offered["id"] == "h-dune" and offered["library"] == "Hd" and stats.same_title_elsewhere("u-only") is None
      and stats.same_title_elsewhere("h-dune") is None and stats.same_title_elsewhere("nothing") is None,
      f"the same film in the other library, none for a title that is nowhere nor for a live one ({offered})")
page = unescape(admin.get("/item/u-dune").text)
check('data-chosen=\'{' in page and '"id": "h-dune"' in page and "data-chosen" not in admin.get("/item/u-only").text, "it is chosen in the window already, one click is enough")

print("--- a big library: 5000 archived episodes ---")
SERIES = 25
world({"uhd": 2, "hd": 0}, [episode(f"{key}{s}-{n}", library, f"Series {s}", n, gone=gone, season=n // 20 + 1)
                            for s in range(SERIES) for n in range(200) for key, library, gone in (("u", "uhd", 1), ("h", "hd", 0))],
      {f"u{s}-{n}": 1 for s in range(SERIES) for n in range(0, 200, 4)})
began = time.monotonic()
page = admin.get(ARCHIVE_PAGE)
opened = time.monotonic() - began
began = time.monotonic()
answer = admin.post("/library/uhd/archive/merge", data={"target": "hd"}, follow_redirects=False)
merged = time.monotonic() - began
check(page.status_code == 200 and opened < 6 and merged < 12 and not db.query_value("SELECT COUNT(*) FROM items WHERE library_id = 'uhd'"),
      f"the window opens in {opened:.1f} s, merged in {merged:.1f} s")
check(sum(plays().values()) == SERIES * 50 and all(item.startswith("h") for item in plays()), "all the history is in the other library")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
