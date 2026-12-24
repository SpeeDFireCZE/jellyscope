"""Sonarr's history in the database: what a record of it is.

How a history is read, stored and deleted is the same for every app that downloads into a library: ../history_sync.py.

Sonarr's history is a list of events: a grab (`grabbed`), an import into the library
(`downloadFolderImported`, `seriesFolderImported`), a failure, a deletion and a renaming of a file.
What is stored of them is in `event_from_history`; schema.sql describes the columns.
"""
from __future__ import annotations

from ...services import utc_time
from ..history_sync import HistorySync, Row, number, shared_columns, text
from . import posters, titles
from .client import NAME, SETTINGS_PREFIX, SonarrClient


def event_from_history(record: Row) -> Row:
    """One record from /api/v3/history/since as a row of Sonarr's history."""
    data = record.get("data") or {}
    series, episode = record.get("series") or {}, record.get("episode") or {}
    season, order = episode.get("seasonNumber"), episode.get("episodeNumber")
    return {
        **shared_columns(record),
        # A deleted series: the history stays, but `series` is null. The release's name
        # ("Show.S01E02.1080p...") is still better than nothing.
        "title": text(series.get("title") or record.get("sourceTitle")),
        "episode": f"S{season:02d}E{order:02d}" if isinstance(season, int) and isinstance(order, int) else "",
        "item_id": number(record.get("episodeId")),
        "title_id": number(record.get("seriesId")),
        "resolution": number(((record.get("quality") or {}).get("quality") or {}).get("resolution")),
        "client": text(data.get("downloadClientName") or data.get("downloadClient")),
        "released_at": utc_time(episode.get("airDateUtc")),
        "cf_score": number(record.get("customFormatScore")),
        # Only an import names its file. One with several episodes is written once per episode, each time with the size of
        # the whole file - the statistics put it together by this (stats/sonarr.py, _files).
        "file_id": number(data.get("fileId")) or None,
    }


class SonarrHistory(HistorySync):
    name, prefix, table = NAME, SETTINGS_PREFIX, "sonarr_event"
    columns = ("arr_id", "event_type", "happened_at", "title", "episode", "item_id", "title_id", "quality",
               "resolution", "size_bytes", "indexer", "release_group", "client", "protocol", "source", "reason",
               "download_id", "released_at", "cf_score", "file_id")
    client, titles, posters = SonarrClient, titles, posters
    imported = frozenset({"downloadFolderImported"})
    version = "2"               # version 2 added the file of an import (`file_id`)
    row = staticmethod(event_from_history)


HISTORY = SonarrHistory()
synchronize, refresh_counts, delete_downloaded_data = HISTORY.synchronize, HISTORY.refresh_counts, HISTORY.delete_downloaded_data
sync_running, sync_state, event_count = HISTORY.is_running, HISTORY.state, HISTORY.count
