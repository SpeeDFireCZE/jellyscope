"""Lidarr's history in the database: what a record of it is, and what else its sync does.

How a history is read, stored and deleted is the same for every app that downloads into a library: ../history_sync.py.

Lidarr's history is a list of events: a grab (`grabbed`, one record per album), an import into the
library (`trackFileImported`, one record per track, and `downloadImported` for the whole album), a
failure, a deletion and a renaming of a file.
What is stored of them is in `event_from_history`; schema.sql describes the columns.
"""
from __future__ import annotations

from ... import images
from ...services import utc_time
from ..history_sync import HistorySync, Row, number, shared_columns, text
from . import posters, titles
from .client import NAME, SETTINGS_PREFIX, LidarrClient


def event_from_history(record: Row) -> Row:
    """One record from /api/v1/history/since as a row of Lidarr's history."""
    data = record.get("data") or {}
    album, artist = record.get("album") or {}, record.get("artist") or {}
    return {
        **shared_columns(record),
        # A deleted album: the history stays, but `album` is null. The release's name
        # ("Artist - Album (2019) [FLAC]") is still better than nothing.
        "title": text(album.get("title") or record.get("sourceTitle")),
        "artist": text(artist.get("artistName")),
        # A grab or an album's record carries trackId 0: no track.
        "item_id": number(record.get("trackId")) or None,
        "title_id": number(record.get("albumId")),
        "artist_id": number(record.get("artistId")),
        "client": text(data.get("downloadClient") or data.get("downloadClientName")),
        "released_at": utc_time(album.get("releaseDate")),
        "cf_score": number(data.get("customFormatScore", record.get("customFormatScore"))),
    }


class LidarrHistory(HistorySync):
    name, prefix, table = NAME, SETTINGS_PREFIX, "lidarr_event"
    columns = ("arr_id", "event_type", "happened_at", "title", "artist", "item_id", "title_id", "artist_id", "quality",
               "size_bytes", "indexer", "release_group", "client", "protocol", "source", "reason",
               "download_id", "released_at", "cf_score")
    client, titles, posters = LidarrClient, titles, posters
    # The whole album's import is the news (trackFileImported is one per track - a flood), its tracks have the sizes.
    imported, files = frozenset({"downloadImported"}), frozenset({"trackFileImported"})
    row = staticmethod(event_from_history)

    def forget(self) -> None:
        # The provisional covers of its albums go with them: once the app is disconnected nothing else would delete them.
        images.forget_kind(posters.MEDIA_TYPE)


HISTORY = LidarrHistory()
synchronize, refresh_counts, delete_downloaded_data = HISTORY.synchronize, HISTORY.refresh_counts, HISTORY.delete_downloaded_data
sync_running, sync_state, event_count = HISTORY.is_running, HISTORY.state, HISTORY.count
