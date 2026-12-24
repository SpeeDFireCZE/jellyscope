"""Books sync: the e-books and audiobooks of Jellyfin's books libraries.

Part of the books package (see jellyscope/books/__init__.py). Listening and reading themselves are not
here - the collector writes them into the playback history (`playback`, types "AudioBook" and
"Book"). This only fetches what the books libraries hold, so that they have a title, an author, a
format and a size.

The two modes of the run (incremental, a full pass once a day), libraries that are gone and the state of the last run are
the same as for music: kind_sync.py.

After every run, imported history without a type whose item is a known book is marked as
listening / reading (`item_type = 'AudioBook'` / `'Book'`).

What Jellyfin returns about books (facts in docs/superpowers/specs/2026-11-23-books-design.md, answers
built by hand in tests/books_responses/ - the test Jellyfin has no books): libraries of the type
"books"; items of the types `Book` (an e-book, its author in `People` with `Type` "Author") and
`AudioBook` (`Album`, `AlbumArtist`, `Artists`, `RunTimeTicks`); a multi-file audiobook is several
`AudioBook` items with the same `Album` and `AlbumArtist`; `ProviderIds` may hold an `Isbn`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import posixpath
from datetime import UTC, datetime
from typing import Any

from .. import db, kind_sync
from ..jellyfin import BOOK_FIELDS, JellyfinClient
from ..kind_sync import genres as _genres, image_tag as _image_tag, source as _source, text as _text
from ..services import ServiceError, integer, utc_time

log = logging.getLogger("jellyscope.books")

NAME = "Books"                                  # a translation key - the name shown in the UI
ALREADY_RUNNING = "Books sync is already running."
FIRST_SYNC_KEY = "books_first_sync"             # set once the first run succeeded (content_kinds: before it books are not measured)
ITEM_TYPES = "Book,AudioBook"
PAGE_SIZE = 200                                 # items per request


class BooksError(ServiceError):
    """The books sync failed (Jellyfin did not answer, or it is running already)."""


KIND = kind_sync.KindSync(NAME, "books", "books", ("book",), BooksError, ALREADY_RUNNING, log)


def book_title_key(title: str, author: str) -> str:
    """The key that makes the parts of a multi-file audiobook one book: the title and the author, folded.

    It is stored in the column `book.title_key` when a row is written, so that counts and charts group on
    it the same way on SQLite and PostgreSQL (their LOWER() folds different sets of letters).
    """
    return f"{db.folded(title)}|{db.folded(author)}"


# ---------------------------------------------------------------------------
# Jellyfin items to rows
# ---------------------------------------------------------------------------

def _author(item: dict[str, Any]) -> str:
    """The first People entry of the type Author, else AlbumArtist, else the first of Artists."""
    people = item.get("People")
    for person in people if isinstance(people, list) else []:
        if isinstance(person, dict) and _text(person.get("Type")).lower() == "author" and _text(person.get("Name")):
            return _text(person["Name"])
    if _text(item.get("AlbumArtist")):
        return _text(item["AlbumArtist"])
    artists = item.get("Artists")
    for artist in artists if isinstance(artists, list) else []:
        if _text(artist):
            return _text(artist)
    return ""


def _format(path: str, item: dict[str, Any]) -> str:
    """The file extension in lower case ("m4b"); without a path the first name of Jellyfin's container."""
    extension = posixpath.splitext(path.replace("\\", "/"))[1].lstrip(".").lower()
    return extension or _text(item.get("Container")).split(",")[0].lower()


def _provider_ids(item: dict[str, Any]) -> tuple[str, str]:
    """(ISBN, ProviderIds as JSON) - empty strings when Jellyfin has none."""
    ids = item.get("ProviderIds")
    if not isinstance(ids, dict) or not ids:
        return "", ""
    isbn = next((_text(v) for k, v in ids.items() if str(k).lower() == "isbn" and _text(v)), "")
    return isbn, json.dumps({str(k): _text(v) for k, v in ids.items() if _text(v)}, sort_keys=True, ensure_ascii=False)


def _book_row(item: dict[str, Any], library: str, now: str) -> dict[str, Any]:
    row = _row(item, library, now)
    row["title_key"] = book_title_key(row["title"], row["author"])
    return row


def _row(item: dict[str, Any], library: str, now: str) -> dict[str, Any]:
    audio = item.get("Type") == "AudioBook"
    source = _source(item)
    path = _text(source.get("Path")) or _text(item.get("Path"))
    name = _text(item.get("Name"))
    isbn, provider_ids = _provider_ids(item)
    return {"id": _text(item.get("Id")), "kind": "audiobook" if audio else "book", "name": name,
            # The work: the audiobook's Album when it has one (the parts of a multi-file audiobook share it).
            "title": (_text(item.get("Album")) if audio else "") or name,
            "author": _author(item), "series": _text(item.get("SeriesName")),
            "year": integer(item.get("ProductionYear"), None), "genres": _genres(item),
            "format": _format(path, item) or _format("", source), "size_bytes": integer(source.get("Size"), None),
            "runtime_ticks": (integer(item.get("RunTimeTicks"), None) or integer(source.get("RunTimeTicks"), None)) if audio else None,
            # The file path puts the book on its disk (content_kinds.py); '' = Jellyfin gave none.
            "path": path, "isbn": isbn, "provider_ids": provider_ids, "cover_tag": _image_tag(item),
            "added_at": utc_time(item.get("DateCreated")), "library_id": library, "synced_at": now, "missing": 0}


def _gone_libraries(current: set[str]) -> int:
    """See KindSync.gone_libraries. Returns the number of books."""
    libraries, books = KIND.gone_libraries(current)
    if libraries:
        log.info("books: libraries disappeared from Jellyfin (%s), %s books missing", libraries, books)
    return books


def _pair_history() -> int:
    """See KindSync.pair_history: a book's play is listening or reading, by what the book is."""
    return KIND.pair_history(("Book", "AudioBook"), "CASE WHEN (SELECT kind FROM book WHERE book.id = playback.item_id)"
                             " = 'audiobook' THEN 'AudioBook' ELSE 'Book' END")


async def _fetch(full: bool | None) -> dict[str, Any]:
    from ..webhooks.new_titles import around_sync     # here: the package loads nothing else

    async with JellyfinClient(*db.jellyfin_connection()) as client, around_sync("book"):
        libraries = await KIND.libraries(client)
        gone = await asyncio.to_thread(_gone_libraries, libraries)
        if not libraries:
            return {"library_count": 0, "missing": gone} if gone else {"library_count": 0}
        # After the gone libraries: when one is gone, the record of the full pass is cleared and this
        # run is a full one.
        full = await asyncio.to_thread(KIND.full_pass_due) if full is None else full
        now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
        # The keys of the result are shown in Settings > Tasks and stored with the task log.
        result: dict[str, Any] = {"library_count": len(libraries), "full": full, "item_count": 0, "new_count": 0}
        for library in sorted(libraries):
            read, new = await KIND.walk(client, library, ITEM_TYPES, "book", full, PAGE_SIZE, BOOK_FIELDS,
                                        lambda items, library=library: [_book_row(i, library, now) for i in items], KIND.write)
            result["item_count"] += read
            result["new_count"] += new
        if full:
            await KIND.keep_known(client, now, libraries)
    # Work over whole tables (and the whole history) in a thread: the task runs in the server's main
    # loop and the web and the collector would stand still meanwhile.
    result["missing"] = gone
    if full:
        result["missing"] += await asyncio.to_thread(KIND.mark_missing, now, libraries)
        await asyncio.to_thread(db.set_setting, KIND.full_pass_key, now[:19])
    result["paired"] = await asyncio.to_thread(_pair_history)
    return result


async def synchronize(full: bool | None = None) -> dict[str, Any]:
    """Fetch the e-books and audiobooks of Jellyfin's books libraries.

    `full` = force (True) or forbid (False) a full pass; without it the time since the last one
    decides. Without a books library it returns {"library_count": 0} (and `missing` when that confirmed a
    library is gone - see _gone_libraries). A Jellyfin error is written into the state and raises
    BooksError.
    """
    result = await KIND.run(lambda: _fetch(full))
    if not db.get_setting(FIRST_SYNC_KEY, ""):
        await asyncio.to_thread(db.set_setting, FIRST_SYNC_KEY, "1")
    if result.get("library_count"):
        log.info("books: %s new items (%s read)", result["new_count"], result["item_count"])
    return result


def sync_running() -> bool:
    return KIND.running


def sync_state() -> dict[str, Any]:
    """See KindSync.state."""
    return KIND.state()


def has_books() -> bool:
    """Has Jellyscope anything to show in the Books section? At least one item that is in Jellyfin.

    A books library alone is not enough: an empty library would give a tab with nothing in it (as with
    music). The menu entry, the cards of the dashboards and the field in Settings follow this condition.
    """
    return bool(db.query_value("SELECT 1 FROM book WHERE missing = 0 LIMIT 1"))
