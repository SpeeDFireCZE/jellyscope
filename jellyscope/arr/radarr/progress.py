"""The live downloads of Radarr: which movie a record of its queue is.

How the queue is read, remembered and put together is the same for every app that has one: ../download_queue.py.
"""
from __future__ import annotations

from ...jellyfin import digits_only
from ...services import as_dict, integer
from ..download_queue import DownloadQueue, Row
from .client import NAME, SETTINGS_PREFIX, RadarrClient


class RadarrQueue(DownloadQueue):
    name, prefix, table = NAME, SETTINGS_PREFIX, "radarr_event"
    client = RadarrClient

    def title(self, record: Row) -> Row:
        """The movie: its id in Radarr, the name and the TMDB id."""
        movie = as_dict(record.get("movie"))
        tmdb = str(movie.get("tmdbId") or "")
        return {"title_id": integer(record.get("movieId"), None), "title": str(movie.get("title") or record.get("title") or "?"),
                "tmdb_id": tmdb if digits_only(tmdb) and tmdb != "0" else ""}


QUEUE = RadarrQueue()
download_state = QUEUE.state


def fresh_tmdb(movie_id: int) -> str:
    """The movie's TMDB id from the queue read last, else "".

    For the poster of a movie that is still downloading and not in the list of movies yet (the list is
    fetched once a day or with the history).
    """
    return QUEUE.titles.get(movie_id, {}).get("tmdb_id", "")
