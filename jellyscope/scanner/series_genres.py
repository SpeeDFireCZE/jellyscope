"""An episode's genres from its series.

Jellyfin keeps a series' genres on the series, and most episodes have none of their own. The library does not store
the series (it is a wrapper, see item_types.WRAPPER_TYPES), so without this the genres of series were nearly empty
wherever they are counted - a viewer's genres, the genre cards, the Year in review.

The full sync reads all series of a library once (`library_series_genres`); the quick sync and refreshing one title
ask only for the series of their episodes (`fill_series_genres` with an empty `known`). An episode with genres of
its own keeps them. Either step is an extra, not a condition of the sync: when Jellyfin cannot list a library's series
the episodes ask for theirs by id, and when it cannot answer that either, an episode keeps the genres the library
already has for it (it would be saved without them otherwise).

Part of the package scanner (see jellyscope/scanner/__init__.py).
"""
from __future__ import annotations

import logging
from typing import Any

from .. import db
from ..jellyfin import JellyfinClient

log = logging.getLogger("jellyscope.scanner")

BATCH = 100         # series asked for in one request by id


def _genres(item: dict[str, Any]) -> list[str]:
    return [str(genre).strip() for genre in item.get("Genres") or [] if str(genre).strip()]


async def library_series_genres(client: JellyfinClient, library_id: str) -> dict[str, list[str] | None]:
    """Every series of the library and its genres (an empty list for a series without any); {} when Jellyfin cannot
    list them - the episodes then ask for their series by id."""
    found: dict[str, list[str] | None] = {}
    try:
        async for series in client.iter_items(item_types="Series", parent_id=library_id):
            if series.get("Id"):
                found[str(series["Id"])] = _genres(series)
    except Exception as error:  # noqa: BLE001 - an extra of the sync, not its condition
        log.info("the genres of the series in library %s could not be read: %s", library_id, error)
        return {}
    return found


def _stored_genres(item_ids: list[str]) -> dict[str, list[str]]:
    """The genres the library has for these items now (by their id)."""
    stored: dict[str, list[str]] = {}
    for start in range(0, len(item_ids), BATCH):
        part = item_ids[start:start + BATCH]
        for row in db.query_all(f"SELECT id, genres FROM items WHERE id IN ({','.join('?' * len(part))})", part):
            stored[str(row["id"])] = [genre for genre in str(row["genres"] or "").split("|") if genre.strip()]
    return stored


async def fill_series_genres(client: JellyfinClient | None, items: list[dict[str, Any]],
                             known: dict[str, list[str] | None]) -> None:
    """Give an episode without genres of its own the genres of its series - in place. Series missing in `known` are
    asked for by id (in batches) and added to it, those without genres too, so each is asked for once. A series
    Jellyfin could not answer for is None there: its episodes keep the genres the library already has."""
    lacking = [item for item in items
               if item.get("Type") == "Episode" and item.get("SeriesId") and not _genres(item)]
    if client is None or not lacking:
        return
    missing = sorted({str(item["SeriesId"]) for item in lacking} - set(known))
    for start in range(0, len(missing), BATCH):
        part = missing[start:start + BATCH]
        try:
            answer = await client.items_by_ids(part)
        except Exception as error:  # noqa: BLE001 - an extra of the sync, not its condition
            log.info("the genres of %s series could not be read: %s", len(part), error)
            known.update(dict.fromkeys(part))       # not known: not asked again in this sync
            continue
        for series in answer:
            if str(series.get("Id") or "") in part:
                known[str(series["Id"])] = _genres(series)
        for series_id in part:
            known.setdefault(series_id, [])
    unanswered = [str(item["Id"]) for item in lacking if known.get(str(item["SeriesId"])) is None]
    stored = _stored_genres(unanswered) if unanswered else {}
    for item in lacking:
        genres = known.get(str(item["SeriesId"]))
        if genres is None:
            genres = stored.get(str(item["Id"]), [])
        if genres:
            item["Genres"] = list(genres)
