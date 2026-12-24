"""The live downloads of Lidarr: which album a record of its queue is, and how many of its tracks are in the library.

How the queue is read, remembered and put together is the same for every app that has one: ../download_queue.py.

A record is one album of a download: a release that carries several albums (a discography) shows up as several records with
the same `downloadId`, each with the size and the rest of the *whole* release. Those are not merged - every album is its own
block - but a block knows how many albums its download has (`download_albums`), so that the card can say the size is shared.
"""
from __future__ import annotations

from typing import Any

from ...services import as_dict, integer
from ..download_queue import DownloadQueue, Row
from .client import NAME, SETTINGS_PREFIX, LidarrClient

# How many tracks of the album have a file, and how many it has.
TRACK_COUNTS = {"track_has_file_count": "trackHasFileCount", "track_file_count": "trackFileCount"}


def _count(value: Any) -> int | None:
    """A count of tracks; None = the app did not say (a record from an older version)."""
    return None if value is None else max(0, integer(value, 0) or 0)


class LidarrQueue(DownloadQueue):
    name, prefix, table = NAME, SETTINGS_PREFIX, "lidarr_event"
    client = LidarrClient

    def title(self, record: Row) -> Row:
        """The album: its id in Lidarr, "artist - album" and the two apart. An unpaired record has only the release's name."""
        album = str(as_dict(record.get("album")).get("title") or record.get("title") or "?")
        artist = str(as_dict(record.get("artist")).get("artistName") or "")
        return {"title_id": integer(record.get("albumId"), None), "title": f"{artist} - {album}" if artist else album, "album": album, "artist": artist}

    def finish_download(self, download: Row, records: list[Row]) -> None:
        download.update({key: _count(records[0].get(field)) for key, field in TRACK_COUNTS.items()})

    def finish_block(self, block: Row, downloads: list[Row], titles: int) -> None:
        block["download_albums"] = titles
        for key in TRACK_COUNTS:            # the biggest known count, not the sum: the same album in two downloads is one album
            block[key] = max((d[key] for d in downloads if d[key] is not None), default=None)


QUEUE = LidarrQueue()
download_state = QUEUE.state


def in_queue(album_id: int) -> bool:
    """Was the album in the queue read last? Such an album may have a provisional cover even before the list of albums knows it."""
    return album_id in QUEUE.titles
