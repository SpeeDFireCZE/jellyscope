"""The live downloads of Readarr: which book a record of its queue is.

How the queue is read, remembered and put together is the same for every app that has one: ../download_queue.py.

A record is one book of a download: a release that carries several books (an omnibus or a series pack) shows up as several
records with the same `downloadId`, each with the size and the rest of the *whole* release. Those are not merged - every book
is its own block - but a block knows how many books its download has (`download_books`), so that the card can say the size is
shared.
"""
from __future__ import annotations

from ...services import as_dict, integer
from ..download_queue import DownloadQueue, Row
from .client import NAME, SETTINGS_PREFIX, ReadarrClient


class ReadarrQueue(DownloadQueue):
    name, prefix, table = NAME, SETTINGS_PREFIX, "readarr_event"
    client = ReadarrClient

    def title(self, record: Row) -> Row:
        """The book: its id in Readarr, "author - book" and the two apart. An unpaired record has only the release's name."""
        book = str(as_dict(record.get("book")).get("title") or record.get("title") or "?")
        author = str(as_dict(record.get("author")).get("authorName") or "")
        return {"title_id": integer(record.get("bookId"), None), "title": f"{author} - {book}" if author else book, "book": book, "author": author}

    def finish_block(self, block: Row, downloads: list[Row], titles: int) -> None:
        block["download_books"] = titles


QUEUE = ReadarrQueue()
download_state = QUEUE.state


def in_queue(book_id: int) -> bool:
    """Was the book in the queue read last? Such a book may have a provisional cover even before the list of books knows it."""
    return book_id in QUEUE.titles
