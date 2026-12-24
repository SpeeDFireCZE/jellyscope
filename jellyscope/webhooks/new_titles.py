"""`library.added`: the titles a sync added to a library that had some - one message for a run.

New is a title the library did not have, not an id it did not know: a better file of a film, an episode Jellyfin filed
anew or a second version come under a new id and are no news. `around_sync()` remembers what the library held before
the sync and tells the difference after it, however it ended - what a failed run stored the next one already knows, so
nobody would tell it any more (the audit of 22 Dec 2026).
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, NamedTuple

from .. import db
from . import delivery, store
from .sources import _guarded

LISTED = 50          # titles listed in one message; the count covers all

Row = dict[str, Any]
Marks = set[tuple[Any, ...]]


def _item_marks(row: Row) -> Marks:
    """A movie or an episode: its file, its TMDB id (an episode's is the id of its series, hence the numbers), and for
    a movie its name and year too - a new file has no TMDB id until Jellyfin identifies it."""
    library, marks = row["library_id"], set()
    if row["path"]:
        marks.add(("path", row["path"]))
    if row["type"] != "Episode":
        marks.add((library, str(row["name"]).casefold(), row["production_year"]))
        if row["tmdb_id"]:
            marks.add((library, "tmdb", row["tmdb_id"]))
    elif row["index_number"] is not None:
        marks |= {(library, series, row["parent_index_number"], row["index_number"])
                  for series in (row["tmdb_id"], row["series_id"]) if series}
    return marks


class _Kind(NamedTuple):
    """One kind of titles: its table, the column that marks a gone one, and how a row is recognised and listed."""
    gone: str
    columns: str
    order: str
    marks: Callable[[Row], Marks]
    listed: Callable[[Row], Row]


KINDS: dict[str, _Kind] = {
    "items": _Kind("is_missing", "id, library_id, name, type, series_id, series_name, production_year, tmdb_id,"
                   " parent_index_number, index_number, path, date_created", "date_created", _item_marks,
                   lambda row: {"name": row["name"], "type": row["type"], "series": row["series_name"] or "",
                                "year": row["production_year"]}),
    "music_album": _Kind("missing", "id, library_id, name, artist, year, added_at", "added_at",
                         lambda row: {(row["library_id"], row["artist"].casefold(), row["name"].casefold(), row["year"])},
                         lambda row: {"name": row["name"], "type": "MusicAlbum", "series": row["artist"], "year": row["year"]}),
    # The files of one audiobook share its title key: together they are one title, the book.
    "book": _Kind("missing", "id, library_id, kind, name, title, title_key, series, year, added_at", "added_at",
                  lambda row: {(row["library_id"], row["kind"], row["title_key"] or row["id"])},
                  lambda row: {"name": row["title"] or row["name"], "type": row["kind"], "series": row["series"],
                               "year": row["year"]}),
}


class _Held(NamedTuple):
    """What the library held before the sync."""
    ids: set[str]              # a title that comes back (its disk was away) has its old id
    libraries: set[str]        # the first sync of a library is no news
    marks: Marks


@_guarded
def _held(table: str) -> _Held | None:
    """None when no webhook wants the event: then nothing is read."""
    if not store.any_subscriber(["library.added"]):
        return None
    kind = KINDS[table]
    rows = db.query_all(f"SELECT {kind.columns}, {kind.gone} AS gone FROM {table}")
    marks: Marks = set()
    for row in rows:
        if not row["gone"]:
            marks |= kind.marks(row)
    return _Held({row["id"] for row in rows}, {row["library_id"] for row in rows}, marks)


@_guarded
def _tell(table: str, held: _Held | None) -> None:
    if held is None:
        return
    kind = KINDS[table]
    fresh = [row["id"] for row in db.query_all(f"SELECT id, library_id FROM {table} WHERE {kind.gone} = 0")
             if row["id"] not in held.ids and row["library_id"] in held.libraries]
    if not fresh:
        return
    seen, new = set(held.marks), []
    for row in sorted(db.query_all_in(f"SELECT {kind.columns} FROM {table} WHERE id IN ({{}})", fresh),
                      key=lambda row: str(row[kind.order] or ""), reverse=True):
        marks = kind.marks(row)
        if not marks & seen:
            new.append(row)
        seen |= marks
    if new:
        names = {row["id"]: row["name"] for row in db.query_all("SELECT id, name FROM libraries")}
        delivery.emit("library.added", {"count": len(new), "items": [
            {**kind.listed(row), "library": names.get(row["library_id"]) or ""} for row in new[:LISTED]]})


@asynccontextmanager
async def around_sync(table: str) -> AsyncIterator[None]:
    """Around a sync that writes into `table`, under the sync's own lock (two overlapping ones would tell twice)."""
    held = await asyncio.to_thread(_held, table)
    try:
        yield
    finally:
        await asyncio.to_thread(_tell, table, held)
