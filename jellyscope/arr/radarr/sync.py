"""Radarr's history in the database: what a record of it is.

How a history is read, stored and deleted is the same for every app that downloads into a library: ../history_sync.py.

Radarr's history is a list of events: a grab (`grabbed`), an import into the library
(`downloadFolderImported`, `movieFolderImported`), a failure, a deletion and a renaming of a file.
What is stored of them is in `event_from_history`; schema.sql describes the columns.
"""
from __future__ import annotations

from ...services import utc_time
from ..history_sync import HistorySync, Row, number, shared_columns, text
from . import posters, titles
from .client import NAME, SETTINGS_PREFIX, RadarrClient


def event_from_history(record: Row) -> Row:
    """One record from /api/v3/history/since as a row of Radarr's history."""
    data, movie = record.get("data") or {}, record.get("movie") or {}
    # When the movie "came out" for a home library: the earlier of the digital and the physical
    # release (a cinema premiere cannot be downloaded).
    released = [day for day in (utc_time(movie.get("digitalRelease")), utc_time(movie.get("physicalRelease"))) if day]
    return {
        **shared_columns(record),
        # A deleted movie: the history stays, but `movie` is null. The release's name
        # ("Movie.2021.1080p...") is still better than nothing.
        "title": text(movie.get("title") or record.get("sourceTitle")),
        "item_id": number(record.get("movieId")),
        "title_id": number(record.get("movieId")),
        "resolution": number(((record.get("quality") or {}).get("quality") or {}).get("resolution")),
        "client": text(data.get("downloadClientName") or data.get("downloadClient")),
        "released_at": min(released) if released else None,
        "cf_score": number(record.get("customFormatScore")),
    }


class RadarrHistory(HistorySync):
    name, prefix, table = NAME, SETTINGS_PREFIX, "radarr_event"
    columns = ("arr_id", "event_type", "happened_at", "title", "item_id", "title_id", "quality",
               "resolution", "size_bytes", "indexer", "release_group", "client", "protocol", "source", "reason",
               "download_id", "released_at", "cf_score")
    client, titles, posters = RadarrClient, titles, posters
    imported = frozenset({"downloadFolderImported"})
    row = staticmethod(event_from_history)


HISTORY = RadarrHistory()
synchronize, refresh_counts, delete_downloaded_data = HISTORY.synchronize, HISTORY.refresh_counts, HISTORY.delete_downloaded_data
sync_running, sync_state, event_count = HISTORY.is_running, HISTORY.state, HISTORY.count
