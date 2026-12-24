"""What an episode takes from its series: the genres and the TMDB id.

Jellyfin keeps a series' genres on the series, and most episodes have none of their own; and its TMDB provider gives an
episode only its IMDB and TVDB ids. The library does not store the series (it is a wrapper, see item_types.WRAPPER_TYPES),
so without this the genres of series were nearly empty wherever they are counted - a viewer's genres, the genre cards, the
Year in review - and an episode could be told only by its series' name (same_title.py).

The full sync reads all series of a library once (`library_series`); the quick sync and refreshing one title ask only for
the series of their episodes (`fill_from_series` with an empty `known`). An episode with genres of its own keeps them.
Either step is an extra, not a condition of the sync: when Jellyfin cannot list a library's series the episodes ask for
theirs by id, and when it cannot answer that either, an episode keeps what the library already has for it (it would be
saved without genres otherwise).

Part of the package scanner (see jellyscope/scanner/__init__.py).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from .. import db
from ..jellyfin import JellyfinClient

log = logging.getLogger("jellyscope.scanner")

BATCH = 100         # series asked for in one request by id

# {series id: {"genres": [...], "ids": ProviderIds}}; None = Jellyfin could not answer for it.
Series = dict[str, dict[str, Any] | None]


def _genres(item: dict[str, Any]) -> list[str]:
    return [str(genre).strip() for genre in item.get("Genres") or [] if str(genre).strip()]


def _facts(series: dict[str, Any]) -> dict[str, Any]:
    return {"genres": _genres(series), "ids": series.get("ProviderIds")}


async def library_series(client: JellyfinClient, library_id: str) -> Series:
    """Every series of the library; {} when Jellyfin cannot list them - the episodes then ask for their series by id."""
    found: Series = {}
    try:
        async for series in client.iter_items(item_types="Series", parent_id=library_id):
            if series.get("Id"):
                found[str(series["Id"])] = _facts(series)
    except Exception as error:  # noqa: BLE001 - an extra of the sync, not its condition
        log.info("the genres of the series in library %s could not be read: %s", library_id, error)
        return {}
    return found


def _stored_genres(item_ids: list[str]) -> dict[str, list[str]]:
    """The genres the library has for these items now (by their id)."""
    return {str(row["id"]): [genre for genre in str(row["genres"] or "").split("|") if genre.strip()]
            for row in db.query_all_in("SELECT id, genres FROM items WHERE id IN ({})", item_ids)}


async def fill_from_series(client: JellyfinClient, items: list[dict[str, Any]], known: Series) -> None:
    """Give every episode the ids of its series (`SeriesProviderIds`), and one without genres of its own its genres too - in
    place. Series missing in `known` are asked for by id (in batches) and added to it, so each is asked for once. The
    episodes of one Jellyfin could not answer for keep the genres the library already has (and the TMDB id,
    writing._write_items)."""
    episodes = [item for item in items if item.get("Type") == "Episode" and item.get("SeriesId")]
    if not episodes:
        return
    missing = sorted({str(item["SeriesId"]) for item in episodes} - set(known))
    for start in range(0, len(missing), BATCH):
        part = missing[start:start + BATCH]
        try:
            answer = await client.items_by_ids(part)
        except Exception as error:  # noqa: BLE001 - an extra of the sync, not its condition
            log.info("the genres of %s series could not be read: %s", len(part), error)
            known.update(dict.fromkeys(part))       # not known: not asked again in this sync
            continue
        known.update({str(series["Id"]): _facts(series) for series in answer if str(series.get("Id") or "") in part})
        for series_id in part:
            known.setdefault(series_id, {"genres": [], "ids": None})
    unanswered = [str(item["Id"]) for item in episodes if known.get(str(item["SeriesId"])) is None and not _genres(item)]
    stored = await asyncio.to_thread(_stored_genres, unanswered) if unanswered else {}
    for item in episodes:
        series = known.get(str(item["SeriesId"])) or {"genres": stored.get(str(item["Id"]), []), "ids": None}
        item["SeriesProviderIds"] = series["ids"]
        if series["genres"] and not _genres(item):
            item["Genres"] = list(series["genres"])
