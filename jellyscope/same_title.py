"""Which titles are the same one: a replaced file, a title moved to another library, a removed library merged into
another (scanner/writing.py, scanner/refresh.py, stats/archive.py), an old id in an imported history (importers/creation.py).

A title is told by its TMDB id, an episode by its series and its season and number too. The TMDB id of an episode is its
series' one (scanner.sync.tmdb_id_of), so without the numbers a season would become one episode. By name only where the ids
say nothing: an episode by the series' name, a film by its name and year. Two different TMDB ids are never the same title -
that tells "The Office" of the USA from the one of the UK and a film from its remake - and a name that belongs to both of
such is no mark: a wrong merge cannot be taken back.

Two marks decide over the TMDB ids, because a title may get another one: a series or a film Jellyfin took for a namesake is
put right. Jellyfin's own id of the series - the episodes that are there get the right TMDB id, those in the archive keep
the wrong one. And the file itself, its name and its size - the usual way is to rename the folder ("The Office (US)
[tmdbid-2316]"), and everything in it comes under another id with another TMDB id at once.

Deciding reads no database: the rows come from the table `items`. `take_over()` is how one title goes into another,
whoever decided it: a sync, the nightly tidy or the administrator.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from . import db

log = logging.getLogger("jellyscope.same_title")

# The columns a row needs here.
COLUMNS = ("id", "type", "name", "tmdb_id", "series_id", "series_name", "parent_index_number", "index_number", "production_year",
           "library_id", "path", "size_bytes")
# The marks a title can be told by, the most certain first.
BY_FILE, BY_SERIES, BY_TMDB, BY_NAME = "file", "series", "tmdb", "name"
EVERY_MARK = (BY_FILE, BY_SERIES, BY_TMDB, BY_NAME)
# A smaller file tells nothing: a link (.strm) or a placeholder is as long as the one of another title.
SMALLEST_FILE = 1_000_000
# Jellyfin scans the library a file came to before the one it left, so for a while it knows both.
MOVED_WITHIN = timedelta(days=1)

Row = dict[str, Any]
Titles = dict[tuple[Any, ...], list[Row]]


def _tmdb(row: Row) -> str:
    return str(row["tmdb_id"] or "").strip()


def _file(row: Row) -> str:
    """The size and the name of the title's file, whatever folder it is in; "" when they tell nothing."""
    size, name = int(row["size_bytes"] or 0), str(row["path"] or "").replace("\\", "/").rpartition("/")[2]
    return f"{size} {name}" if name and size >= SMALLEST_FILE else ""


def _marks(row: Row, year_known: bool = True) -> dict[str, tuple[Any, ...]]:
    kind, file = str(row["type"] or ""), _file(row)
    found: dict[str, tuple[Any, ...]] = {BY_FILE: (BY_FILE, kind, file)} if file else {}
    if kind == "Episode":
        numbers = (row["parent_index_number"], row["index_number"])
        if None in numbers:
            return found
        values = {BY_SERIES: str(row["series_id"] or ""), BY_TMDB: _tmdb(row),
                  BY_NAME: str(row["series_name"] or "").strip().casefold()}
    else:
        numbers = (row["production_year"],)
        name = str(row["name"] or "").strip().casefold()
        # A film's year belongs to its name only: Jellyfin's year of one film may differ between two files.
        values = {BY_TMDB: _tmdb(row), BY_NAME: name if numbers[0] or not year_known else ""}
    return found | {mark: (mark, kind, value, *(numbers if kind == "Episode" or mark == BY_NAME else ()))
                    for mark, value in values.items() if value}


def titles(rows: Iterable[Row], year_known: bool = True) -> Titles:
    """The rows by everything that tells them, to look the others up in (`same`). The order of the rows stays.
    `year_known=False`: two films without a year are the same by their name too - where Jellyfin is asked as well."""
    found: Titles = {}
    for row in rows:
        for mark in _marks(row, year_known).values():
            found.setdefault(mark, []).append(row)
    return found


def same(row: Row, among: Titles, by: Iterable[str] = EVERY_MARK, year_known: bool = True) -> list[Row]:
    """The rows of `among` that are the same title, told by the marks `by` - each once, in the order of the marks."""
    marks, tmdb, found = _marks(row, year_known), _tmdb(row), {}
    for mark in by:
        alike = [other for other in among.get(marks[mark], []) if other["id"] != row["id"]] if mark in marks else []
        if not tmdb and mark == BY_NAME and len({_tmdb(other) for other in alike if _tmdb(other)}) > 1:
            continue                    # a name of two titles, and nothing says which of them this is
        for other in alike:
            if mark in (BY_FILE, BY_SERIES) or not (tmdb and _tmdb(other) and tmdb != _tmdb(other)):
                found.setdefault(other["id"], other)
    return list(found.values())


def since(old: str | None, new: str | None) -> str | None:
    """Since when a library has a title whose file was replaced: the earlier of the two; None = nobody knows (before the
    column), so not since the new file."""
    return min(old, new) if old and new else None


def moved(first_seen_at: Any, last_seen_at: Any, library_removed: bool) -> bool:
    """Was a title moved to another library - did it come there after the same one was last seen where it was?

    A title both libraries had for longer is two titles: merging them by itself would mix their histories. A day
    together is still a move (MOVED_WITHIN) - but not from a library removed as a whole: what it had in common with the
    other one waits for the administrator."""
    if not first_seen_at:
        return False                # it was here before the column: nobody knows since when
    try:
        came, gone = (datetime.strptime(str(moment)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S") for moment in (first_seen_at, last_seen_at))
    except ValueError:
        return not last_seen_at
    return came > gone or (not library_removed and gone - came <= MOVED_WITHIN)


def take_over(pairs: dict[str, str]) -> int:
    """{old: new}: the title `old` goes into `new`, the same one in another file. Returns how many plays it had.

    Its plays get the new one's name, kind and library, those of a forgotten viewer in the bin too, and the library has the
    title since the old one came: with the day of the new file it would look new altogether, and what a removed library has
    of the title would count as moved here and be merged by itself, although both libraries had it (moved()). The old row
    is deleted, with it the streams and versions of its file (ON DELETE CASCADE). All in one transaction.
    """
    rows = {row["id"]: row for row in db.query_all_in(
        "SELECT id, name, type, series_name, library_id, first_seen_at FROM items WHERE id IN ({})", {*pairs, *pairs.values()})}
    moved = 0
    with db.connect() as conn:
        for old_id, new_id in pairs.items():
            old, new = rows.get(old_id), rows.get(new_id)
            if old is None or new is None:
                continue
            for table in ("playback", db.PLAYBACK_BIN):
                count = conn.execute(
                    f"UPDATE {table} SET item_id = ?, item_name = ?, item_type = ?, series_name = ?, library_id = ? WHERE item_id = ?",
                    (new_id, new["name"], new["type"], new["series_name"], new["library_id"], old_id)).rowcount or 0
                moved += count if table == "playback" else 0
            if old["library_id"] in (None, new["library_id"]):
                new["first_seen_at"] = since(old["first_seen_at"], new["first_seen_at"])
                conn.execute("UPDATE items SET first_seen_at = ? WHERE id = ?", (new["first_seen_at"], new_id))
            conn.execute("DELETE FROM items WHERE id = ?", (old_id,))
            del rows[old_id]                # nothing goes into it any more
            log.info("merged: %s -> %s", old_id, new_id)
        # Copies that pointed at it as at the main one (scanner/copies.py) would lead nowhere until the next recount.
        gone = list(pairs)
        for start in range(0, len(gone), 400):
            part = gone[start:start + 400]
            conn.execute(f"UPDATE items SET main_id = NULL WHERE main_id IN ({', '.join('?' * len(part))})", part)
    if moved:
        db.note_plays_rewritten()
    return moved
