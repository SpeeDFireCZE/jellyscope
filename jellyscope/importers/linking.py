"""Assigning imported history to items: id, TMDB, name, episode number.

Part of the package importers (see jellyscope/importers/__init__.py)."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from .. import db, scanner
from ..jellyfin import JellyfinClient, id_forms, id_without_dashes
from .base import NAMED_ORPHANS, ORPHANS, split_episode_title
from .creation import create_from_jellyfin

log = logging.getLogger("jellyscope.importers")


# ---------------------------------------------------------------------------
# Looking up items for imported history
# ---------------------------------------------------------------------------
#
# Neither Playback Reporting nor Jellystat sends a tmdb ID. They send Jellyfin's ItemId - but that changes
# every time you transcode or move a file. Imported history therefore often points at items that are no
# longer in the library under that name.
#
# Without a look-up such records would hang in the air: they would be seen in the history, but nothing in
# the library would lead to them and they would not count in the statistics by library or codec.
#
# We look up in two steps, the most reliable first:
#
#   1. **By tmdb ID.** We ask Jellyfin about the old ItemId. When it still knows it, we get ProviderIds and
#      tmdb in them. Then we only find the item with the same tmdb in our library.
#
#   2. **By name.** When Jellyfin does not know the id (the file is gone completely), we try a match of
#      names. We pair only when the result is **unambiguous** - with two equally named titles we rather join
#      nothing than wrongly.


def _unify_ids() -> dict[str, int]:
    """Rewrite identifiers from the import to the shape the library uses.

    We do it with a one-off rewrite in the history, not with a smarter comparison in every query. The
    reason: this way it is unified once and **all** other queries in the app can stay plain. If we compared
    "up to the dashes" everywhere instead, we would have to think of it in every new query - and sooner or
    later it would be forgotten.

    Only records that **would not pair otherwise** change. When an identifier matches the table
    `users`/`items` exactly, we do not touch it.
    """
    changes = {"user_id": 0, "item_id": 0}

    for table, column in (("users", "user_id"), ("items", "item_id")):
        with db.connect() as conn:
            correct: dict[str, str] = {}
            disputed: set[str] = set()
            for row in conn.execute(f"SELECT id FROM {table}").fetchall():
                key = id_without_dashes(row["id"])
                if not key:
                    continue
                if key in correct and correct[key] != str(row["id"]):
                    # Two different records with the same normalised shape. It should not happen - and when it
                    # does, we rather do not guess.
                    disputed.add(key)
                correct[key] = str(row["id"])

            if not correct:
                continue

            unpaired = conn.execute(
                f"""
                SELECT DISTINCT p.{column} AS value
                  FROM playback p
             LEFT JOIN {table} t ON t.id = p.{column}
                 WHERE p.{column} IS NOT NULL AND p.{column} != '' AND t.id IS NULL
                """
            ).fetchall()

            for row in unpaired:
                old = str(row["value"])
                key = id_without_dashes(old)
                new = correct.get(key)
                if not new or new == old or key in disputed:
                    continue
                cursor = conn.execute(
                    f"UPDATE playback SET {column} = ? WHERE {column} = ?",
                    (new, old),
                )
                changes[column] += cursor.rowcount or 0

    if any(changes.values()):
        log.info("import identifiers unified: %s", changes)
    return changes


def refresh_playback_metadata() -> dict[str, int]:
    """Fill in the history what was not known yet at the time of the import.

    The import can run before the app connects to Jellyfin - then we know neither the users' names nor the
    libraries yet, and "?" stays in the history. This function evens it out by the tables `users` and
    `items` once they fill. It runs after every import and after a library synchronization, so it is enough
    to connect Jellyfin and the old data straighten out by themselves.

    We rewrite only what is missing (or is "?"). Values filled in already are not touched: the history is to
    keep what was true at the moment of playing - say the name of a user who has renamed themselves since. But for
    the library: a play belongs where its title is, as after merging an archive by hand. A library renamed in Jellyfin
    comes under a new id, and its Activity tab started from nothing (the audit of 22 Dec 2026).
    """
    changes = {"user_names": 0, "item_types": 0, "libraries": 0, "series": 0}

    # First straighten the identifiers' shape, otherwise nothing below would pair.
    _unify_ids()

    with db.connect() as conn:
        cursor = conn.execute(
            """
            UPDATE playback
               SET user_name = (SELECT u.name FROM users u WHERE u.id = playback.user_id)
             WHERE (user_name IS NULL OR user_name = '' OR user_name = '?')
               AND user_id IS NOT NULL
               AND EXISTS (SELECT 1 FROM users u WHERE u.id = playback.user_id)
            """
        )
        changes["user_names"] = cursor.rowcount or 0

        # We always take the item's type from the library when we have it there - the import sources report
        # it unreliably and our table is authoritative.
        cursor = conn.execute(
            """
            UPDATE playback
               SET item_type = (SELECT i.type FROM items i WHERE i.id = playback.item_id)
             WHERE item_id IS NOT NULL
               AND EXISTS (SELECT 1 FROM items i WHERE i.id = playback.item_id
                             AND i.type IS NOT NULL
                             AND (playback.item_type IS NULL
                                  OR playback.item_type NOT IN ('Movie', 'Episode')
                                  OR playback.item_type != i.type))
            """
        )
        changes["item_types"] = cursor.rowcount or 0

        cursor = conn.execute(
            """
            UPDATE playback
               SET library_id = (SELECT i.library_id FROM items i WHERE i.id = playback.item_id)
             WHERE item_id IS NOT NULL
               AND EXISTS (SELECT 1 FROM items i WHERE i.id = playback.item_id
                             AND i.library_id IS NOT NULL
                             AND (playback.library_id IS NULL OR playback.library_id <> i.library_id))
            """
        )
        changes["libraries"] = cursor.rowcount or 0

        cursor = conn.execute(
            """
            UPDATE playback
               SET series_name = (SELECT i.series_name FROM items i WHERE i.id = playback.item_id)
             WHERE series_name IS NULL
               AND item_id IS NOT NULL
               AND EXISTS (SELECT 1 FROM items i WHERE i.id = playback.item_id
                             AND i.series_name IS NOT NULL)
            """
        )
        changes["series"] = cursor.rowcount or 0

    if any(changes.values()):
        log.info("history filled in: %s", changes)
    return changes


def _orphan_item_ids(limit: int = 2000) -> list[str]:
    """ItemIds from the history that nothing in the library belongs to, though they could be a film or an episode -
    not every song and home video ever played: Jellyfin is asked about them after every library sync."""
    return [str(row["item_id"]) for row in db.query_all(f"SELECT DISTINCT p.item_id {ORPHANS} LIMIT ?", (limit,))]


def _relink(old_id: str, new_id: str) -> int:
    """Rewrite history from an old ItemId to an item that is in the library - stored with dashes or without (an
    import keeps the source's shape, Jellyfin answers without; audit 14 Dec 2026, A4-04)."""
    forms = list(dict.fromkeys([old_id, *id_forms(old_id)]))     # the id itself always, its other GUID forms
    with db.connect() as conn:
        cursor = conn.execute(
            f"UPDATE playback SET item_id = ? WHERE item_id IN ({', '.join('?' * len(forms))})", (new_id, *forms)
        )
        return cursor.rowcount or 0


def _orphan_records() -> list[dict[str, Any]]:
    """History nothing in the library leads to - one row per title.

    The starting point of both fallback ways of linking (by name and by episode number). We take the name
    through MAX(): there are several records and the name may differ among them (the title was renamed over
    time), but one is enough to look for a match. `kind` is what the source said it is, NULL when it did not - and
    when it was Jellystat, whose backup has no kinds: the import takes for a film what names no series.
    """
    return db.query_all(
        f"""
        SELECT p.item_id,
               MAX(p.item_name)   AS item_name,
               MAX(p.series_name) AS series_name,
               MAX(CASE WHEN p.session_key LIKE 'import:jst:%' THEN NULL ELSE p.item_type END) AS kind
          {NAMED_ORPHANS}
      GROUP BY p.item_id
        """
    )


def _only_one(titles: list[dict[str, Any]], mark: Callable[[dict[str, Any]], Any]) -> dict[Any, str | None]:
    """{mark: the id of the title that has it}; None for a mark several have - then nobody knows which it is.

    The library is read once for all the orphans. Asked about each of them apart, it was a walk through every title
    (names have no index): with 3 000 old titles of an import a minute of the processor every night, twice.
    """
    found: dict[Any, str | None] = {}
    for title in titles:
        key = mark(title)
        found[key] = None if key in found else str(title["id"])
    return found


def _link_by_name() -> tuple[int, int]:
    """The fallback when Jellyfin no longer knows the old ItemId - a match of names.

    Pairs only unambiguous matches. When you have two titles of the same name in the library (a director's
    cut beside the theatrical version), we rather leave the record unpaired - wrongly assigned history is
    worse than none.
    """
    orphans = _orphan_records()
    if not orphans:
        return 0, 0
    titles = db.query_all("SELECT id, name, type, series_name FROM items")
    in_series = _only_one(titles, lambda title: (title["name"], title["series_name"]))
    of_kind = _only_one(titles, lambda title: (title["name"], title["type"]))
    named = _only_one(titles, lambda title: title["name"])

    items = rows = 0
    for row in orphans:
        name = row["item_name"]
        if row["series_name"]:
            new_id = in_series.get((name, row["series_name"]))
        elif row["kind"] in scanner.MANAGED_TYPES:
            # A film is looked for among films, an episode among episodes: every other series has a "Pilot" and a
            # "Gravity" (the audit of 22 Dec 2026).
            new_id = of_kind.get((name, row["kind"]))
        else:
            # Without a series and a kind by the name alone, whether the title belongs to some series or not: the
            # record may well be an EPISODE whose source does not say so ("Zvony" of "Hra o truny").
            new_id = named.get(name)
        if new_id is None:
            continue  # nothing, or more than one option - we do not guess

        rows += _relink(str(row["item_id"]), new_id)
        items += 1

    return items, rows


async def link_imported_history() -> dict[str, Any]:
    """Look up items for imported history. Runs after every import.

    Never fails so as to bring the import down - when Jellyfin does not answer, the first step is skipped
    and it goes straight to the match by name.
    """
    # Before we look anything up, we straighten the identifiers' shape - otherwise the whole imported history
    # would pose as "unknown item".
    # The database work in threads, only the question to Jellyfin on the event loop (audit 14 Dec 2026, A4-01).
    await asyncio.to_thread(_unify_ids)

    orphans = await asyncio.to_thread(_orphan_item_ids)
    if not orphans:
        # Nothing to look up - but filling in names and types always makes sense. (Say after the first library
        # synchronization, when the identifiers fit and only the users' names are missing.)
        await asyncio.to_thread(refresh_playback_metadata)
        return {"orphans": 0, "by_tmdb": 0, "by_name": 0, "rows": 0}

    tmdb_items = tmdb_rows = 0
    try:
        async with JellyfinClient(*db.jellyfin_connection()) as client:
            found = await client.items_by_ids(orphans)
            await scanner.fill_from_series(client, found, {})
        # What Jellyfin still knows by its old id is linked to the same title in the library, or created when there is
        # none. Without that the history stayed orphaned, although we knew everything about the title - we only wrote it
        # down nowhere.
        from_jellyfin = await asyncio.to_thread(create_from_jellyfin, found)
        tmdb_items = from_jellyfin["linked"] + from_jellyfin["created_count"]
        tmdb_rows = from_jellyfin["row_count"]
    except Exception as exc:  # noqa: BLE001
        # The import has run and the data are stored. When the look-up fails, it is a pity, not a reason to
        # report an error - it is tried again at the next import.
        log.warning("lookup by tmdb failed: %s", exc)

    # By the episode's number first - it is unambiguous. Jellystat and Playback Reporting both put "Serial -
    # s02e07 - Nazev" into the name, so this puts most of the imported series history in its place.
    number_items, number_rows = await asyncio.to_thread(_link_by_episode_number)
    name_items, name_rows = await asyncio.to_thread(_link_by_name)

    # Only now, when the history points at the right items, does it make sense to take the type, the library
    # and the series' name from them.
    await asyncio.to_thread(refresh_playback_metadata)

    result = {
        "orphans": len(orphans),
        "by_tmdb": tmdb_items,
        "by_episode": number_items,
        "by_name": name_items,
        "rows": tmdb_rows + number_rows + name_rows,
    }
    if result["rows"]:
        log.info("import: matched %(by_tmdb)s by tmdb, %(by_episode)s by "
                 "episode number, %(by_name)s by name (%(rows)s rows)", result)
    return result


def _link_by_episode_number() -> tuple[int, int]:
    """Link orphan records by the series and the episode's number.

    This is the strongest trace we have with imported history - and it stayed unused for a long time.
    Pairing by name looked in the library for the whole string "Seal Team 6 - s02e07 - 7. epizoda", but the
    episode is called simply "7. epizoda" there. So a match was never found.

    Series + season + episode number, on the other hand, determine one particular episode. It is no guessing
    by name: every series has a "7. epizoda", but there is only one "seventh episode of the second season of
    Seal Team 6".

    When more such episodes come out (two copies of the same), rather do not touch - wrongly assigned
    history is worse than history we know is aside.
    """
    orphans = [(record, parts) for record in _orphan_records() if (parts := split_episode_title(record["item_name"]))]
    if not orphans:
        return 0, 0
    episodes = db.query_all("SELECT id, name, series_name, parent_index_number, index_number FROM items"
                            " WHERE series_name IS NOT NULL")
    by_number = _only_one(episodes, lambda e: (e["series_name"].lower(), e["parent_index_number"], e["index_number"]))
    by_name = _only_one(episodes, lambda e: (e["series_name"].lower(), str(e["name"]).lower()))

    items = rows = 0
    for record, parts in orphans:
        series = parts["series"].lower()
        # When the episode's number does not fit, we also try the episode's name within the same series -
        # sometimes the numbering differs between sources.
        new_id = by_number.get((series, parts["season"], parts["episode"])) or (
            by_name.get((series, parts["name"].lower())) if parts["name"] else None)
        if new_id is None:
            continue

        rows += _relink(str(record["item_id"]), new_id)
        items += 1
        log.info("history: %s -> %s (by %s S%02dE%02d)",
                 record["item_id"], new_id, parts["series"], parts["season"], parts["episode"])

    return items, rows
