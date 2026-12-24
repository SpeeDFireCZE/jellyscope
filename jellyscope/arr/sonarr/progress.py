"""The live downloads of Sonarr: whose a record of its queue is, and which episodes a download carries.

How the queue is read, remembered and put together is the same for every app that has one: ../download_queue.py.

A pack of a whole season is one download in the client, but Sonarr's queue has a record for every episode - all with the
same `downloadId`, the same size and the same rest. The records of one series and one `downloadId` are one download, and the
card says which episodes it carries.
"""
from __future__ import annotations

from typing import Any

from ...jellyfin import digits_only
from ...services import as_dict, integer
from ..download_queue import DownloadQueue, Row
from .client import NAME, SETTINGS_PREFIX, SonarrClient

# Up to how many episodes a non-contiguous download is listed episode by episode (`S02E01, E10`);
# above that only the season.
MAX_LISTED = 4


def _episode(record: Row) -> tuple[int, int, str] | None:
    episode = as_dict(record.get("episode"))
    season, number = episode.get("seasonNumber"), episode.get("episodeNumber")
    return (season, number, str(episode.get("title") or "")) if isinstance(season, int) and isinstance(number, int) else None


def _description(episodes: list[tuple[int, int, str]]) -> str:
    """What a download carries - language-neutral, the count of episodes goes alongside separately.

    One episode `S01E07 · name`. Several episodes of one season the range `S02E01-E10`, but only when
    they are contiguous: `S02E01-E10` for two episodes would promise ten. Non-contiguous episodes as a
    list (`S02E01, E10`) when there are a few, else only the season (`S02`). A pack over several
    seasons as a range of seasons (`S01-S03`), when not contiguous as a list (`S01, S03`); nothing for
    a long non-contiguous list.
    """
    if not episodes:
        return ""
    if len(episodes) == 1:
        season, number, name = episodes[0]
        return f"S{season:02d}E{number:02d}" + (f" · {name}" if name else "")
    seasons = sorted({season for season, _, _ in episodes})
    if len(seasons) > 1:
        if seasons[-1] - seasons[0] + 1 == len(seasons):
            return f"S{seasons[0]:02d}-S{seasons[-1]:02d}"
        return ", ".join(f"S{season:02d}" for season in seasons) if len(seasons) <= MAX_LISTED else ""
    numbers = sorted({number for _, number, _ in episodes})
    if numbers[-1] - numbers[0] + 1 == len(numbers):
        return f"S{seasons[0]:02d}E{numbers[0]:02d}-E{numbers[-1]:02d}"
    if len(numbers) <= MAX_LISTED:
        return f"S{seasons[0]:02d}" + ", ".join(f"E{number:02d}" for number in numbers)
    return f"S{seasons[0]:02d}"


class SonarrQueue(DownloadQueue):
    name, prefix, table = NAME, SETTINGS_PREFIX, "sonarr_event"
    client = SonarrClient

    def title(self, record: Row) -> Row:
        """The series: its id in Sonarr, the name and the TMDB id."""
        series = as_dict(record.get("series"))
        tmdb = str(series.get("tmdbId") or "")
        return {"title_id": integer(record.get("seriesId"), None), "title": str(series.get("title") or record.get("title") or "?"),
                "tmdb_id": tmdb if digits_only(tmdb) and tmdb != "0" else ""}

    def unnamed(self, record: Row, order: int) -> Any:
        """A release held by a delay profile has no `downloadId` and is listed once per episode, each time with the size of
        the whole: the release's name tells what is one download."""
        return str(record.get("title") or order)

    def finish_download(self, download: Row, records: list[Row]) -> None:
        episodes = sorted({episode for episode in map(_episode, records) if episode})
        # The block takes `_episode_numbers` over and drops it: the same episode in two downloads is still one episode.
        download.update(description=_description(episodes), episode_count=len(episodes),
                        _episode_numbers={(season, number) for season, number, _ in episodes})

    def finish_block(self, block: Row, downloads: list[Row], titles: int) -> None:
        block.update(episode_count=len(set().union(*(d.pop("_episode_numbers") for d in downloads))),
                     description=downloads[0]["description"] if len(downloads) == 1 else "")


QUEUE = SonarrQueue()
download_state = QUEUE.state


def fresh_tmdb(series_id: int) -> str:
    """The series' TMDB id from the queue read last, else "".

    For the poster of a series that is still downloading and not in the list of series yet (the list is
    fetched once a day or with the history).
    """
    return QUEUE.titles.get(series_id, {}).get("tmdb_id", "")
