"""The sync of the whole library: users, libraries and items from Jellyfin.

Part of the package scanner (see jellyscope/scanner/__init__.py)."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import access, db, i18n
from ..jellyfin import (JellyfinClient, JellyfinError, extract_streams, extract_tech_from_item, extract_versions,
                        id_without_dashes, video_range_of)
from ..stats.kinds import NOT_LIBRARY_TYPES, is_video_library
from ..webhooks.new_titles import around_sync
from .copies import recount_copies_after_sync
from .disk_snapshots import write_daily_snapshots
from .disks import remember_folders
from .from_series import Series, _genres, fill_from_series, library_series
from .item_types import is_wrapper
from .task_state import (
    _add_progress,
    _clear_progress,
    _clear_stop,
    _scan_lock,
    _start_progress,
    finish_task_log,
    start_task_log,
    stop_requested,
)
from .writing import _library_names, _unconfirmed_libraries, _write_batch, not_seen, settle_the_gone

log = logging.getLogger("jellyscope.scanner")


# ---------------------------------------------------------------------------
# 1. The library sync
# ---------------------------------------------------------------------------

async def sync_library() -> dict[str, Any]:
    """Download the users, the libraries and all items from Jellyfin."""
    if _scan_lock.locked():
        return {"status": "busy", "message": "Another task is already running."}

    async with _scan_lock, around_sync("items"):
        _clear_stop()
        scan_id = await asyncio.to_thread(start_task_log, "library")
        started_at = db.utcnow()
        counts = {"users": 0, "libraries": 0, "items": 0}
        stopped = False

        try:
            async with JellyfinClient(*db.jellyfin_connection()) as client:
                counts["users"] = await _sync_users(client)
                libraries = await _sync_libraries(client)
                counts["libraries"] = len(libraries)
                # A starting Jellyfin lists no library, or only some: the items of a library it left out are still
                # there. They keep their state until the library is missing from two lists in a row.
                spared = await asyncio.to_thread(_unconfirmed_libraries, libraries)
                if not libraries and spared:
                    raise JellyfinError("Jellyfin did not list the libraries with movies and series. It may still be "
                                        "starting, so nothing was marked as gone.")

                use_jellyfin_tech = db.get_setting("tech_source") == "jellyfin"

                # First we ask how much there will be - one quick call per library. Without it the progress bar
                # would have nothing to compute percentages against.
                #
                # When it fails, the sync goes on. It is extra information for the progress bar, not a condition of
                # the work - bringing the whole scan down because of it would be out of proportion.
                total = 0
                try:
                    for library in libraries:
                        total += await client.item_count(parent_id=library["id"])
                except Exception as exc:      # noqa: BLE001
                    log.warning("the item count could not be determined: %s", exc)
                    total = 0
                _start_progress("library", total)

                for library in libraries:
                    counts["items"] += await _sync_items_of_library(
                        client, library, use_jellyfin_tech
                    )
                    if stop_requested():
                        stopped = True
                        break

                # Items we did not see in this run are no longer in Jellyfin. We do not delete them - the play history
                # refers to them - we only mark them.
                #
                # After a stop this step MUST be skipped. We have not gone through the rest of the library yet, so we
                # would mark as "unseen" titles that are in Jellyfin as usual - they would disappear from the library
                # and end in the archive. An unfinished sync rather changes nothing than lies.
                if not stopped:
                    unseen = await asyncio.to_thread(not_seen, started_at, [library["id"] for library in libraries])
                    still_there = {str(item["Id"]) for item in await client.items_by_ids(unseen) if item.get("Id")} if unseen else set()
                    await asyncio.to_thread(settle_the_gone, started_at, spared, still_there)

                # Which copy of a movie stands for the record (a movie twice in one library) - only after the gone items
                # are marked, those are no copies. After a stop too: the recount only reads what is in the database.
                await asyncio.to_thread(recount_copies_after_sync)

                # How much space is left - by Jellyfin ITSELF. We ask here while the client is open: the snapshot is
                # written only afterwards and is synchronous. When it does not work out (an older Jellyfin lacks the
                # endpoint), it goes on - it is extra information, not a condition of the work.
                try:
                    # The library folders with the disk's id - the Disks card tells from them which library lies on
                    # which disk, and how much is left there.
                    storage = await client.storage()
                    await asyncio.to_thread(lambda: remember_folders(_only_libraries(storage)))
                except Exception as exc:      # noqa: BLE001
                    log.info("could not get the free space from Jellyfin: %s", exc)

            # Now we know the users and the items - we straighten the history that was imported before Jellyfin was
            # connected. Such an import has "?" instead of names in the history, does not know the item's type, and
            # its ItemId need not match any title in the library.
            #
            # We call the whole link_imported_history(), not just filling in the values: it also takes care of the
            # look-up by tmdb ID, which could not be done at the time of the import (Jellyfin was not connected
            # yet).
            #
            # The import only here, not at the top: importers imports the scanner already, and a circular import
            # would bring the app down at start-up.
            from .. import importers
            try:
                await importers.link_imported_history()
            except Exception as exc:      # noqa: BLE001
                # The library is downloaded and stored already. When straightening the history fails, it is a pity -
                # not a reason to report the whole sync as failed. It is tried at the next one.
                log.warning("aligning the imported history failed: %s", exc)

        except JellyfinError as exc:
            _clear_progress()
            await asyncio.to_thread(finish_task_log, scan_id, "error", message=exc)
            return {"status": "error", "message": i18n.error_text(exc)}
        except Exception as exc:  # noqa: BLE001
            log.exception("the library sync failed")
            _clear_progress()
            await asyncio.to_thread(finish_task_log, scan_id, "error", message=exc)
            return {"status": "error", "message": i18n.translate_with("Unexpected error: {error}", None, error=exc)}

        _clear_progress()
        if stopped:
            await asyncio.to_thread(
                finish_task_log, scan_id, "stopped", total=counts["items"], ok=counts["items"],
                message=i18n.Message(
                    "Stopped at your request after {n} items (libraries: {libraries}, users: {users}). What was "
                    "downloaded is saved; the rest stayed unchanged.", n=counts["items"],
                    libraries=counts["libraries"], users=counts["users"]),
            )
            return {"status": "stopped", **counts}

        # The library snapshot is written only here: after a successful sync, when the state is complete. After a
        # stopped or failed one it would capture half the library and the growth chart would show a drop that never
        # happened.
        await asyncio.to_thread(write_daily_snapshots)

        message = i18n.Message("libraries: {libraries}, users: {users}",
                               libraries=counts["libraries"], users=counts["users"])
        if spared:
            message = i18n.join_messages([message, i18n.Message(
                "Jellyfin did not list these libraries this time, so their titles were kept: {names}",
                names=", ".join(await asyncio.to_thread(_library_names, spared)))], ". ")
        await asyncio.to_thread(finish_task_log, scan_id, "done", total=counts["items"], ok=counts["items"], message=message)
        return {"status": "ok", **counts}


async def _sync_users(client: JellyfinClient) -> int:
    return await asyncio.to_thread(_store_users, await client.users())


def _store_users(users: list[dict[str, Any]]) -> int:
    now = db.utcnow()
    # The administrator's rights of the users whose Policy says - for their accounts (see the end).
    rights: dict[str, bool] = {}
    with db.connect() as conn:
        for user in users:
            # What the answer does not say is not changed: a user without Policy (or without one of its two
            # values) keeps the stored state - a missing IsDisabled must not enable a disabled person again.
            policy = user.get("Policy") if isinstance(user.get("Policy"), dict) else {}
            admin, disabled = policy.get("IsAdministrator"), policy.get("IsDisabled")
            if admin is not None:
                rights[str(user.get("Id") or "")] = bool(admin)
            # Decided here, not by CASE WHEN in SQL (test_dialect): a value the answer does not say is not updated.
            updated = ["name"] + (["is_administrator"] if admin is not None else []) \
                + (["is_disabled"] if disabled is not None else []) + ["last_activity", "synced_at", "image_tag"]
            conn.execute(
                "INSERT INTO users (id, name, is_administrator, is_disabled, last_activity, synced_at, image_tag)"
                " VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                + ", ".join(f"{column} = excluded.{column}" for column in updated),
                (
                    user.get("Id"),
                    user.get("Name") or "?",
                    1 if admin else 0,
                    1 if disabled else 0,
                    user.get("LastActivityDate"),
                    now,
                    # The tag of the profile picture; without a picture Jellyfin does not send it at all. An empty string =
                    # none too.
                    user.get("PrimaryImageTag") or None,
                ),
            )
        # A new viewer gets the next "Viewer N", the others keep theirs (A1-06).
        access.number_new_viewers(conn)

    # Rows in `users` are not deleted - the history of a removed person still has someone to belong to. What is
    # deleted is their LOGIN account to Jellyscope: whom the admin removed in Jellyfin is not to have a door here.
    from .. import accounts  # only here, so that no cycle comes up at import

    removed = accounts.remove_without_jellyfin(
        {str(user.get("Id") or "") for user in users})
    if removed:
        log.info("accounts without a user in Jellyfin removed: %s",
                 ", ".join(removed))
    # Names and an administrator's rights follow Jellyfin now, not only at the next sign-in (rights: users whose Policy says).
    accounts.follow_jellyfin_names({str(user.get("Id") or ""): str(user.get("Name") or "") for user in users})
    accounts.follow_jellyfin_rights(rights)
    return len(users)


# How long Jellyfin may answer with no library at all before the answer counts (see _sync_libraries).
EMPTY_ANSWER_COUNTS_AFTER = timedelta(hours=1)


def _only_libraries(answer: Any) -> Any:
    """Jellyfin's storage answer without the folders that are no library (Collections, Playlists).

    /System/Info/Storage lists the libraries from the same place as /Library/VirtualFolders - the Collections
    folder too (verified on 12.1.0: the same Id, its own DeviceId, the configuration folder). The library sync
    stores no such folder (stats.kinds.NOT_LIBRARY_TYPES), so a storage library whose Id the `libraries` table
    does not know is left out: it would become a disk and its free space would enter the sum. The Ids are
    compared without dashes and case. A library without an Id, or no library stored at all, changes nothing.
    """
    if not isinstance(answer, dict) or not isinstance(answer.get("Libraries"), list):
        return answer
    known = {id_without_dashes(row["id"]) for row in db.query_all("SELECT id FROM libraries")}
    if not known:
        return answer
    kept = [library for library in answer["Libraries"]
            if not isinstance(library, dict) or not library.get("Id") or id_without_dashes(library["Id"]) in known]
    return {**answer, "Libraries": kept}


async def _sync_libraries(client: JellyfinClient) -> list[dict[str, Any]]:
    """Store every Jellyfin library; return the video ones, whose items the caller reads.

    The Library page shows every library Jellyfin has (16. 11. 2026) - music, and also types
    Jellyscope does not collect yet, with a sentence saying so. Movies and episodes still come
    only from video libraries (stats.kinds.VIDEO_LIBRARY_TYPES).

    A library Jellyfin did not return this time counts one more run without it
    (`missing_runs`); the Library page hides it from the second run in a row, and a library
    that comes back starts over. An empty answer is what a starting Jellyfin gives (the
    frequent "recently added" sync can get it twice within minutes), so it counts only for
    libraries Jellyfin has not listed for over EMPTY_ANSWER_COUNTS_AFTER - that is a Jellyfin
    whose libraries were really all removed.
    """
    return await asyncio.to_thread(_store_libraries, await client.virtual_folders())


def _store_libraries(folders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now, result = db.utcnow(), []
    seen: list[str] = []
    with db.connect() as conn:
        # Collections and playlists are no library (stats.kinds.NOT_LIBRARY_TYPES); 1.9.0 stored them.
        marks = ",".join("?" * len(NOT_LIBRARY_TYPES))
        conn.execute(f"DELETE FROM libraries WHERE collection_type IN ({marks})", NOT_LIBRARY_TYPES)
        for folder in folders:
            collection_type = folder.get("CollectionType")
            if collection_type in NOT_LIBRARY_TYPES:
                continue
            library = {
                "id": folder.get("ItemId"),
                "name": folder.get("Name") or "?",
                "collection_type": collection_type,
            }
            if not library["id"]:
                continue

            conn.execute(
                """
                INSERT INTO libraries (id, name, collection_type, paths, synced_at, missing_runs)
                VALUES (?,?,?,?,?,0)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    collection_type = excluded.collection_type,
                    paths = excluded.paths,
                    synced_at = excluded.synced_at,
                    missing_runs = 0
                """,
                (
                    library["id"],
                    library["name"],
                    collection_type,
                    json.dumps(folder.get("Locations") or []),
                    now,
                ),
            )
            seen.append(library["id"])
            if is_video_library(collection_type):
                result.append(library)

        if seen:
            marks = ",".join("?" * len(seen))
            conn.execute(f"UPDATE libraries SET missing_runs = missing_runs + 1 WHERE id NOT IN ({marks})", seen)
        else:
            cutoff = (datetime.now(UTC) - EMPTY_ANSWER_COUNTS_AFTER).strftime(db.TIME_FORMAT)
            conn.execute("UPDATE libraries SET missing_runs = missing_runs + 1 WHERE synced_at < ?", (cutoff,))

    return result


def tmdb_id_of(item: dict[str, Any]) -> str | None:
    """The item's TMDB id; for an episode the SERIES' one.

    Jellyfin's TMDB provider gives an episode only its IMDB and TVDB ids, so `fill_from_series` puts the ids of its series
    beside it (`SeriesProviderIds`, no field of Jellyfin). It does not tell the episode: whoever wants to recognise one by it
    needs its season and number too (same_title.py). The keys are written differently by version and item type ("Tmdb",
    "TmdbId", "tmdb"), so they are compared in lower case.
    """
    ids = item.get("SeriesProviderIds" if item.get("Type") == "Episode" else "ProviderIds")
    for key, value in ids.items() if isinstance(ids, dict) else ():
        if str(key).lower() in ("tmdb", "tmdbid") and value:
            return str(value)
    return None


def title_row(item: dict[str, Any]) -> dict[str, Any]:
    """An item of Jellyfin as same_title.py reads it."""
    return {"id": item.get("Id"), "type": item.get("Type"), "name": item.get("Name"), "tmdb_id": tmdb_id_of(item), "series_id": item.get("SeriesId"),
            "series_name": item.get("SeriesName"), "parent_index_number": item.get("ParentIndexNumber"), "index_number": item.get("IndexNumber"),
            "production_year": item.get("ProductionYear"), "library_id": None, "path": item.get("Path"), "size_bytes": None}


def _item_row(item: dict[str, Any], library_id: Any,
              tech: dict[str, Any], now: str) -> tuple[Any, ...]:
    """Compose one row of the table `items` from Jellyfin's answer.

    A function of its own, because two different tasks need it - the full sync and the quick one over newly
    added titles. If they were two copies, adding a column would be forgotten once and one of the ways would
    quietly store less.
    """
    return (
        item.get("Id"),
        item.get("Name") or "?",
        item.get("Type") or "?",
        library_id,
        item.get("SeriesId"),
        item.get("SeriesName"),
        item.get("SeasonName"),
        item.get("IndexNumber"),
        item.get("ParentIndexNumber"),
        item.get("ProductionYear"),
        item.get("RunTimeTicks"),
        item.get("DateCreated"),
        item.get("Path"),
        tmdb_id_of(item),
        # We join genres with a vertical bar - a comma occurs in genre names.
        "|".join(_genres(item)) or None,
        tech.get("container"),
        tech.get("video_codec"),
        tech.get("audio_codec"),
        tech.get("audio_channels"),
        tech.get("width"),
        tech.get("height"),
        tech.get("bitrate"),
        tech.get("size_bytes"),
        tech.get("video_range"),
        # What Jellyfin says about the range. It is stored in the ffprobe mode too, where the rest of the technical
        # data is not taken from Jellyfin: Dolby Vision in Matroska can be read only by ffmpeg 5, so an older
        # ffprobe reports just "HDR" - and Jellyfin is then the only one who knows about DV.
        video_range_of(item),
        tech.get("audio_languages"),
        tech.get("subtitle_languages"),
        tech.get("default_audio_language"),
        "jellyfin" if tech else None,
        now if tech else None,
        # The tag of the poster of the series the episode belongs to. Empty for a movie.
        item.get("SeriesPrimaryImageTag"),
        # The poster's tag. When Jellyfin does not report it, it stays empty - the image then behaves as before, only
        # without recognising a change.
        (item.get("ImageTags") or {}).get("Primary"),
        now,
    )


def _already_known(ids: list[str]) -> set[str]:
    """Which of these IDs are in the table items already."""
    return {str(row["id"]) for row in db.query_all_in("SELECT id FROM items WHERE id IN ({})", ids)}


async def _store(client: JellyfinClient, items: list[dict[str, Any]], library_id: Any, use_jellyfin_tech: bool,
                 series: Series, now: str) -> None:
    """Write items of one library: a batch of the full sync, the newcomers of the quick one, one title read again."""
    await fill_from_series(client, items, series)
    rows: list[tuple[Any, ...]] = []
    streams: list[tuple[str, list[dict[str, Any]]]] = []
    # Versions are collected always, with the source "ffprobe" too: they are files, not measured values - and only
    # Jellyfin tells that a title lies on the disk twice.
    versions: list[tuple[str, list[dict[str, Any]]]] = []
    for item in items:
        tech = extract_tech_from_item(item) if use_jellyfin_tech else {}
        found = extract_streams(item) if use_jellyfin_tech else []
        if found:
            streams.append((str(item.get("Id")), found))
        versions.append((str(item.get("Id") or ""), extract_versions(item)))
        rows.append(_item_row(item, library_id, tech, now))
    # In a thread: the sync of a big library would hold the event loop and the whole web would not answer meanwhile.
    await asyncio.to_thread(_write_batch, rows, streams, versions, not use_jellyfin_tech)


async def _save_new_items(client: JellyfinClient, items: list[dict[str, Any]], library_id: Any,
                          use_jellyfin_tech: bool) -> list[str]:
    """Store the items of one library. Used by the quick sync and by the refresh of one title.

    `library_id` is passed from outside, because Jellyfin does not carry it in the answer. It used to be taken
    from the record stored already - but for a NEW title there is none, so it stayed empty. And on the next run
    the empty value was only copied, so it never mended itself.

    **All are written, but only the ids of the really new ones are returned.** The boundary for downloading is
    moved a few minutes back on purpose (see `_last_added()`), so the newest title known already is downloaded
    again - and it used to count as new. The result then never showed zero, even when nothing was added since
    last time. Rewriting a title known already makes sense, though: exactly that fixes a record Jellyfin had not
    filed into the library at its first pass.
    """
    # The same guard as in the full sync: what is neither a movie nor an episode (collections from Jellyfin 12)
    # is not written.
    items = [i for i in items if not is_wrapper(i)]
    if not items:
        return []
    known = await asyncio.to_thread(_already_known, [str(i["Id"]) for i in items if i.get("Id")])
    await _store(client, items, library_id, use_jellyfin_tech, {}, db.utcnow())
    return [str(i["Id"]) for i in items if i.get("Id") and str(i["Id"]) not in known]


async def _sync_items_of_library(
    client: JellyfinClient,
    library: dict[str, Any],
    use_jellyfin_tech: bool,
) -> int:
    """Read and store all items of one library."""
    now = db.utcnow()
    series = await library_series(client, library["id"])
    count = skipped = 0
    batch: list[dict[str, Any]] = []
    async for item in client.iter_items(parent_id=library["id"]):
        # A guard on the item's kind. The server asks only for movies and episodes, but Jellyfin 12 can send a
        # collection instead of the movie in it (see CollapseBoxSetItems in jellyfin.py). What is neither a movie
        # nor an episode is not written - otherwise `_mark_missing()` would send it to the archive every night and an
        # "archived" collection would haunt the library.
        if is_wrapper(item):
            skipped += 1
            continue
        batch.append(item)
        count += 1

        # We write in batches. One INSERT per item would mean tens of thousands of separate transactions with a big
        # library, and the scan would drag.
        if len(batch) >= 200:
            await _store(client, batch, library["id"], use_jellyfin_tech, series, now)
            _add_progress(len(batch))
            batch = []

        # With a big library this is the only place to end in time; a check between libraries would mean waiting even
        # tens of minutes with one big library. What was read is written.
        if stop_requested():
            break

    if batch:
        await _store(client, batch, library["id"], use_jellyfin_tech, series, now)
        _add_progress(len(batch))

    if skipped:
        log.warning("library %s: Jellyfin sent %s items that are neither "
                    "movies nor episodes (collections?), skipped",
                    library.get("name"), skipped)
    return count
