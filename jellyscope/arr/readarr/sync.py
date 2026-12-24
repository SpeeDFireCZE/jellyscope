"""Readarr's history in the database: what a record of it is, and what else its sync does.

How a history is read, stored and deleted is the same for every app that downloads into a library: ../history_sync.py.

Readarr's history is a list of events: a grab (`grabbed`, one record per book), an import into the
library (`bookFileImported`, one record per book file), a failure, a deletion, a renaming and a
re-tagging of a file. The same API answers in Chaptarr and Bookshelf, the forks that continue Readarr.
What is stored of them is in `event_from_history`; schema.sql describes the columns.
"""
from __future__ import annotations

from ... import images
from ...services import utc_time
from ..history_sync import HistorySync, Row, number, shared_columns, text
from . import posters, titles
from .client import NAME, SETTINGS_PREFIX, ReadarrClient
from .settings import family_name, store_app_name

# The event of a book file's import (the one that carries the client instance's name).
IMPORT = "bookFileImported"


def _client(event_type: str, data: Row) -> str:
    """The download client: an import carries the instance's name (`downloadClientName`, "SABnzbd main"), a grab and
    the failures the client's type (`downloadClient`, "SABnzbd") - the instance's name is the more telling one."""
    name, kind = text(data.get("downloadClientName")), text(data.get("downloadClient"))
    return (name or kind) if event_type == IMPORT else (kind or name)


def event_from_history(record: Row) -> Row:
    """One record from /api/v1/history/since as a row of Readarr's history."""
    data = record.get("data") or {}
    book, author = record.get("book") or {}, record.get("author") or {}
    row = shared_columns(record)
    return {
        **row,
        # A deleted book: the history stays, but `book` is null. The release's name
        # ("Author - Book (1936) EPUB") is still better than nothing.
        "title": text(book.get("title") or record.get("sourceTitle")),
        "author": text(author.get("authorName")),
        # Only an import names its book file (`fileId`): it is the file's own id, not the history record's.
        # A grab, a deletion and the rest have none. Upgrades are paired by the book, not by the file -
        # the new edition's files have other ids.
        "item_id": number(data.get("fileId")) or None,
        "title_id": number(record.get("bookId")),
        "author_id": number(record.get("authorId")),
        "client": _client(row["event_type"], data),
        "released_at": utc_time(book.get("releaseDate")),
        "cf_score": number(data.get("customFormatScore", record.get("customFormatScore"))),
    }


class ReadarrHistory(HistorySync):
    name, prefix, table = NAME, SETTINGS_PREFIX, "readarr_event"
    columns = ("arr_id", "event_type", "happened_at", "title", "author", "item_id", "title_id", "author_id", "quality",
               "size_bytes", "indexer", "release_group", "client", "protocol", "source", "reason",
               "download_id", "released_at", "cf_score")
    client, titles, posters = ReadarrClient, titles, posters
    # The download's import is the news (an audiobook's bookFileImported is one per file - a flood), its files have the sizes.
    imported, files = frozenset({"downloadImported"}), frozenset({IMPORT})
    row = staticmethod(event_from_history)

    def recognise(self, answered: str) -> bool:
        """An app of the Readarr family; which one is stored for the tab's subtitle."""
        store_app_name(answered)
        return bool(family_name(answered))

    def forget(self) -> None:
        # The provisional covers of its books go with them: once the app is disconnected nothing else would delete them.
        images.forget_kind(posters.MEDIA_TYPE)


HISTORY = ReadarrHistory()
synchronize, refresh_counts, delete_downloaded_data = HISTORY.synchronize, HISTORY.refresh_counts, HISTORY.delete_downloaded_data
sync_running, sync_state, event_count = HISTORY.is_running, HISTORY.state, HISTORY.count
