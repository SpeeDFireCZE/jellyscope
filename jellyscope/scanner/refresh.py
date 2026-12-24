"""Refreshing one item and a series, recent changes and their review.

Part of the package scanner (see jellyscope/scanner/__init__.py)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

from .. import db, i18n, same_title
from ..jellyfin import JellyfinClient, JellyfinError
from ..webhooks.new_titles import around_sync
from .copies import recount_copies_after_sync
from .sync import _save_new_items, _sync_libraries, _sync_users
from .task_state import (
    _add_progress,
    _clear_progress,
    _clear_stop,
    _scan_lock,
    _start_progress,
    finish_task_log,
    start_task_log,
)
from .tech_scan import run_tech_scan
from .writing import _forget_images, archive, merge_archive_into_live

log = logging.getLogger("jellyscope.scanner")


# How many minutes the quick sync goes back before the last known title. Originally five minutes - a guard
# against falling through at the boundary. A day is here because of what Jellyfin does during a scan: an
# episode we stored already may still be filed under its series or created again under a new id - with the same
# date added. With five minutes the quick sync never came back to it and it stood outside its series in Recently
# added until the full sync rewrote it. See `_review_recent()`.
RECENT_OVERLAP_MINUTES = 24 * 60

# How many recent items are checked by id in one run at most (those Jellyfin did not send in this run). A cap
# against the day a whole new collection pours into the library.
REVIEW_CAP = 500


def _last_added() -> str | None:
    """The date of the last title we have in the library already.

    The quick sync starts from there: what is newer we do not know yet. Returns None when the library is empty -
    then simply the newest items are taken, as many as fit under the cap.

    A day is subtracted (`RECENT_OVERLAP_MINUTES`). Going through the same title a second time costs nothing - it
    is written through ON CONFLICT - and exactly that fixes an episode Jellyfin had not filed under its series at
    the first pass.
    """
    newest = db.query_value(
        "SELECT MAX(date_created) FROM items WHERE date_created IS NOT NULL")
    if not newest:
        return None

    # Jellyfin sends the time with a T and fractions of a second; we store it as it came. For comparing we bring it
    # to our shape.
    text = str(newest).replace("T", " ")[:19]
    try:
        when = datetime.strptime(text, db.TIME_FORMAT)
    except ValueError:
        return None
    # Never past now: one item with a DateCreated in the future made every quick sync look only past it - nothing
    # newer was found any more (audit 14 Dec 2026, A4-07).
    when = min(when, datetime.strptime(db.utcnow(), db.TIME_FORMAT))
    return (when - timedelta(minutes=RECENT_OVERLAP_MINUTES)).strftime(db.TIME_FORMAT)


def _last_read() -> str | None:
    """When the last sync of titles that went through began; None = none has yet."""
    return db.query_value("SELECT MAX(started_at) FROM scan_log WHERE kind IN ('library', 'recent') AND status = 'done'")


async def _with_old_dates(client: JellyfinClient, library_id: str, since: str | None, sent: set[str]) -> list[dict[str, Any]]:
    """New titles whose files carry an old time: unpacked or copied with their times kept, or dated by Sonarr and Radarr
    by the release. Jellyfin files them among those of years ago, where the quick sync does not look - but it knows when it
    wrote them. Without this they came only with the full sync at night (the audit of 22 Dec 2026)."""
    if since is None:
        return []
    ids = [item_id for item_id in await client.saved_since(since, library_id) if item_id not in sent]
    here = {row["id"] for row in await asyncio.to_thread(
        db.query_all_in, "SELECT id FROM items WHERE is_missing = 0 AND id IN ({})", ids)}
    new = [item_id for item_id in ids if item_id not in here]
    return await client.items_by_ids(new) if new else []


async def refresh_item(item_id: str) -> dict[str, Any]:
    """Download one single item from Jellyfin again.

    What it is for: you fix the metadata of one movie in Jellyfin (a wrong year, a swapped name, a missing stream
    language) and want to see it here right away, without starting the sync of the whole library for it.

    We do exactly what the sync does - only for one id: the values are read again, the streams and versions rewritten,
    and with the source "ffprobe" the file is measured again right away. Jellyfin is only **read** meanwhile (GET
    /Items).

    We do not take the lock: it is one request and one write. When a big sync is running, they will not get in
    each other's way - this item is written twice in a row the same at most.
    """
    stored = await asyncio.to_thread(db.query_one, "SELECT name, library_id FROM items WHERE id = ?", (item_id,))
    if stored is None:
        return {"status": "error", "message": "There is no such item in the database."}
    # The library from the stored record: Jellyfin does not send it in the answer and overwriting it with an empty one
    # would drop the item from the overviews.
    found, answer = await _read_again([item_id], stored["library_id"])
    if found is None:
        return answer
    if not found:
        # The item is no longer in Jellyfin. We do not delete it - the play history refers to it -, we only say it
        # out loud.
        return {"status": "error",
                "message": "Jellyfin no longer knows this item. It disappeared from the library, or its ItemId changed."}
    return {"status": "ok", "name": found[0].get("Name") or stored["name"], **answer}


async def refresh_series(series_id: str) -> dict[str, Any]:
    """Download all episodes of one series from Jellyfin again.

    What it is for: when a wrongly identified series is fixed in Jellyfin, it changes at all episodes at once -
    names, numbers and posters. Refreshing them one by one would mean clicking fifty times.

    Images: the tag (`ImageTags`) is compared for every episode and when it differs, its image is deleted from
    the cache - otherwise Jellyscope would keep showing the wrong one. The poster of the series itself is always
    forgotten: we keep no item for it, so there is nothing to compare with, and it is exactly the image one came
    here to look at.

    Jellyfin is only read (GET /Items).
    """
    episodes = await asyncio.to_thread(db.query_all, "SELECT id, library_id FROM items WHERE series_id = ?", (series_id,))
    if not episodes:
        return {"status": "error", "message": "There is no such series in the database."}
    library = next((d["library_id"] for d in episodes if d["library_id"]), None)
    found, answer = await _read_again([str(d["id"]) for d in episodes], library)
    if found is None:
        return answer
    if not found:
        return {"status": "error",
                "message": "Jellyfin no longer knows any episode of this series."}
    await asyncio.to_thread(_forget_images, [series_id])
    log.info("series %s refreshed: %s episodes", series_id, len(found))
    return {"status": "ok", "episode_count": len(found),
            "name": next((i.get("SeriesName") for i in found if i.get("SeriesName")), ""), **answer}


async def _read_again(ids: list[str], library_id: str | None) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    """The items Jellyfin still knows, written as the sync writes them (_save_new_items), and what more the answer says:
    the measuring of their files. (None, the error's answer) when Jellyfin did not answer."""
    use_jellyfin_tech = db.get_setting("tech_source") == "jellyfin"
    try:
        async with JellyfinClient(*db.jellyfin_connection()) as client:
            found = await client.items_by_ids(ids)
            await _save_new_items(client, found, library_id, use_jellyfin_tech)
    except JellyfinError as exc:
        return None, {"status": "error", "message": i18n.error_text(exc)}
    if use_jellyfin_tech or not found:
        return found, {}
    # With the source ffprobe the technical data are not taken from Jellyfin, so they would stay old after the refresh.
    # We measure right away.
    return found, {"tech": await run_tech_scan(only_missing=False, item_ids=[str(i["Id"]) for i in found if i.get("Id")])}


def _recent_message(since: str | None, added: int, seen: int,
                    replaced: int = 0, gone: int = 0) -> i18n.Message:
    """The message for the log of the task "recently added titles".

    The sentences about the archive end with a full stop, the start of the message does not ("Nothing new (40
    checked)"). They used to be glued with ". ", and with both of them two full stops stood in a row in the log.
    """
    if not since:
        message = i18n.Message("{n} newest titles (the library was empty)", n=added)
    elif added:
        message = i18n.Message("{n} new titles ({total} checked)", n=added, total=seen)
    else:
        # Zero is a completely usual result - the task runs every few minutes. It must look like it too, otherwise
        # one looks in vain for what was added.
        message = i18n.Message("Nothing new ({total} checked)", total=seen)
    sentences: list[i18n.Message] = []
    # When it was about replaced files, the task's log is to show it - otherwise "3 new titles" is confusing: they
    # are not new, only of another size.
    if since and added and replaced:
        sentences.append(i18n.Message("{n} of them replaced an older file and took over its history.", n=replaced))
    if gone:
        sentences.append(i18n.Message("{n} titles are no longer in Jellyfin; they are in the archive.", n=gone))
    if not sentences:
        return message
    # The first sentence has no full stop of its own ("3 new titles (40 checked)").
    return i18n.join_messages([message, i18n.join_messages(sentences)], ". ")


async def sync_recent(max_items: int = 2000) -> dict[str, Any]:
    """The quick sync: only titles we do not have in the library yet.

    Why this one beside the full sync:

    The full sync goes through the **whole** library. With tens of thousands of items that means hundreds of calls
    to Jellyfin and several minutes of work, so it runs once in several hours - and a newly added movie may show
    in Jellyscope only half a day later. This task looks only at what was added and can run every few minutes.

    **The boundary is set by the last title we have already** (see `_last_added()`), not by the clock. Originally
    it was a time window derived from the task's interval - but then it mattered whether the task ran on schedule.
    When the app stood for half a day, the window was shorter than the outage and the titles of that time fell
    through until the full sync. This way nothing is skipped, however irregularly the task runs.

    **It goes library by library.** Jellyfin does not send in the answer which library an item belongs to, so
    when we ask for everything at once, we have nowhere to file it. The extra calls are a few - libraries tend to
    be single digits.

    **_mark_missing() is NOT called here.** That function marks as gone everything the run did not see - and this
    run sees only a handful of the newest items. The rest of the library would disappear into the archive. So
    cleaning up deleted titles stays with the full sync, which really goes through everything.
    """
    if _scan_lock.locked():
        return {"status": "busy", "message": "Another task is already running."}

    async with _scan_lock, around_sync("items"):         # no await between the question above and the lock
        _clear_stop()
        since, began = await asyncio.to_thread(_last_added), db.utcnow()
        scan_id = await asyncio.to_thread(start_task_log, "recent")
        seen = 0
        new_ids: list[str] = []
        sent: set[str] = set()
        gone: list[str] = []

        try:
            async with JellyfinClient(*db.jellyfin_connection()) as client:
                # The users too - it is one call and thanks to it the account of a removed person disappears within a few
                # minutes, not only after the nightly full sync.
                await _sync_users(client)
                libraries = await _sync_libraries(client)
                use_jellyfin_tech = db.get_setting("tech_source") == "jellyfin"
                _start_progress("recent", 0)

                last_read = await asyncio.to_thread(_last_read)
                for library in libraries:
                    items = await client.recent_items(
                        since, cap=max_items, parent_id=library["id"])
                    sent.update(str(i["Id"]) for i in items if i.get("Id"))
                    items += await _with_old_dates(client, library["id"], last_read, sent)
                    seen += len(items)
                    new_ids += await _save_new_items(client, items, library["id"], use_jellyfin_tech)
                    _add_progress(len(items))

                # What we stored during that day and Jellyfin did not send now is checked by id - otherwise an episode
                # from the time Jellyfin had not filed it under its series would hang there. Not when Jellyfin listed
                # no library: a starting one finds nothing, and every title of the last day was archived (audit
                # 14 Dec 2026, A4-05 - the rule of the full sync).
                if since and libraries:
                    gone = await _review_recent(client, since, sent, use_jellyfin_tech)

                # New titles often are not new titles but new FILES of the same title. It must be straightened right
                # away - otherwise the same movie stands in the library twice until the full sync, and that is overnight.
                #
                # Inside `async with`: it needs to ask Jellyfin whether it still knows the old ItemId.
                if new_ids:
                    gone += await straighten_after_new(client, new_ids)
                # What went to the archive may have a successor an earlier run stored, and what is new may have been in
                # the archive for long.
                if new_ids or gone:
                    await asyncio.to_thread(merge_archive_into_live, True, gone)

        except JellyfinError as exc:
            _clear_progress()
            await asyncio.to_thread(finish_task_log, scan_id, "error", message=exc)
            return {"status": "error", "message": i18n.error_text(exc)}
        except Exception as exc:  # noqa: BLE001
            _clear_progress()
            log.exception("the quick sync failed")
            await asyncio.to_thread(finish_task_log, scan_id, "error", message=exc)
            return {"status": "error", "message": i18n.translate_with("Unexpected error: {error}", None, error=exc)}

        _clear_progress()
        added = len(new_ids)
        replaced, left = await asyncio.to_thread(_replaced_and_gone, new_ids, began, gone)
        message = _recent_message(since, added, seen, replaced=replaced, gone=left)
        await asyncio.to_thread(finish_task_log, scan_id, "done", total=seen, ok=added, message=message)

    # Only after the lock: the tech analysis takes it itself.
    #
    # With the data source "ffprobe" the technical values are not taken from Jellyfin on purpose, so a new title
    # stayed completely empty - without a container, resolution or size - and waited for the daily task. Now it is
    # measured right away, and only the one just added: it is a few files, not the whole library.
    tech = {}
    if new_ids and db.get_setting("tech_source") == "ffprobe":
        tech = await run_tech_scan(only_missing=True, item_ids=new_ids)
        if tech.get("ok"):
            log.info("quick sync: measured %s new files", tech["ok"])

    # A new movie may be the second copy of one that is in the library already.
    await asyncio.to_thread(recount_copies_after_sync)

    return {"status": "ok", "items": len(new_ids), "checked": seen,
            "since": since, "tech": tech}


def _replaced_and_gone(new_ids: list[str], began: str, archived: list[str]) -> tuple[int, int]:
    """How many of the new titles are only new files of titles the library had before the run began (they have it since the
    old one came, same_title.take_over), and how many of the archived ones nothing has taken over."""
    replaced = db.query_all_in("SELECT id FROM items WHERE (first_seen_at IS NULL OR first_seen_at < ?) AND id IN ({})", new_ids, (began,))
    left = db.query_all_in("SELECT id FROM items WHERE is_missing = 1 AND id IN ({})", archived)
    return len(replaced), len(left)


async def _review_recent(client: JellyfinClient, since: str, sent: set[str],
                         use_jellyfin_tech: bool) -> list[str]:
    """Recently stored items Jellyfin did not send in this run. Returns those that went to the archive.

    The quick sync sees only what Jellyfin sends - and during a scan the items change under one's hands. An
    episode first shows up not yet filed under its series, or Jellyfin creates it again under a new id when filing
    it. That first record then stayed with us: it stood in Recently added as an episode of its own beside the
    series it belongs to, and only the full sync cleaned it up (it archives everything it did not see).

    Here the same is done, only for the last day: every item added since `since` that did not come in this run
    is checked by id.

    * Jellyfin does not know it -> into the item with the same path when there is one, else into the archive. Exactly
      what the full sync would do with it.
    * Jellyfin knows it (it only did not send it, say because of the cap) -> it is written again, with everything
      Jellyfin knows about it now.

    Nothing is merged by a guess here - only what Jellyfin says about a particular id decides.
    """
    rows = await asyncio.to_thread(
        db.query_all,
        "SELECT id, library_id FROM items"
        " WHERE is_missing = 0 AND date_created IS NOT NULL"
        "   AND REPLACE(date_created, 'T', ' ') >= ?"
        " ORDER BY date_created DESC",
        (since,))
    candidates = {str(r["id"]): r["library_id"] for r in rows
                  if str(r["id"]) not in sent}
    if not candidates:
        return []
    ids = list(candidates)[:REVIEW_CAP]

    known = {str(i["Id"]): i for i in await client.items_by_ids(ids) if i.get("Id")}

    # The known ones are written again library by library - Jellyfin does not carry `library_id` in the answer, the
    # stored one is taken.
    by_library: dict[Any, list[dict[str, Any]]] = {}
    for item_id, item in known.items():
        by_library.setdefault(candidates[item_id], []).append(item)
    for library_id, items in by_library.items():
        await _save_new_items(client, items, library_id, use_jellyfin_tech)

    unknown = [i for i in ids if i not in known]
    await asyncio.to_thread(archive, unknown)
    pairs = await asyncio.to_thread(_successors_by_path, unknown)
    await asyncio.to_thread(same_title.take_over, pairs)
    gone = [i for i in unknown if i not in pairs]
    if gone:
        log.info("quick sync: Jellyfin no longer knows %s recent items; they "
                 "are in the archive", len(gone))
    return gone


def _successors_by_path(old_ids: list[str]) -> dict[str, str]:
    """A live item with the same path to the file - {old id: new id}.

    When Jellyfin creates an episode again, the old record often has no series filled in (that is why it was
    created again), so the tidy by "series + episode number" does not pair it. The path is the same, though - it is
    still the same file - and that can be relied on: two different titles do not lie in one file.
    """
    if not old_ids:
        return {}
    pairs: dict[str, str] = {}
    for old in old_ids:
        row = db.query_one(
            "SELECT n.id FROM items s JOIN items n"
            "  ON n.path = s.path AND n.id <> s.id AND n.is_missing = 0"
            " WHERE s.id = ? AND s.path IS NOT NULL AND s.path <> ''"
            # COALESCE: PostgreSQL would put NULL first with DESC, SQLite last - and LIMIT 1 would pick a different row
            # each time.
            " ORDER BY COALESCE(n.date_created, '') DESC LIMIT 1", (old,))
        if row:
            pairs[old] = str(row["id"])
    return pairs


def older_alike(new_ids: list[str]) -> list[str]:
    """The live titles that look like one of the newcomers.

    By the TMDB id, which survives transcoding, renaming the file and Jellyfin filling in another name; an episode by its
    series and its numbers too, a film by its name and year (same_title). Whether it really is a replacement and not
    a second copy is decided only by Jellyfin - see `straighten_after_new`.
    """
    if not new_ids:
        return []
    rows = {row["id"]: row for row in db.query_all(f"SELECT {', '.join(same_title.COLUMNS)} FROM items WHERE is_missing = 0")}
    live = same_title.titles(rows.values(), year_known=False)
    found: set[str] = set()
    for new_id in set(new_ids) & set(rows):
        # Not an episode by the name of its series: two series of one name in a library are two.
        by = same_title.EVERY_MARK if rows[new_id]["type"] != "Episode" else (same_title.BY_FILE, same_title.BY_SERIES, same_title.BY_TMDB)
        found |= {str(old["id"]) for old in same_title.same(rows[new_id], live, by, year_known=False)}
    return sorted(found)


async def straighten_after_new(client: JellyfinClient, new_ids: list[str]) -> list[str]:
    """After new titles, straighten the library so that no duplicates stand in it. Returns what was replaced: it is in
    the archive now, and goes into the new title from there (writing.merge_archive_into_live).

    Jellyfin is asked whether it still knows the older items that look like the same thing. This is the whole decision:
    what it knows is a second copy (4K beside 1080p) and must not be merged; what it does not know is a replaced file.
    Without this "I have a movie in two qualities" would become one movie and half the history would disappear.
    """
    older = await asyncio.to_thread(older_alike, new_ids)
    if not older:
        return []
    known = {str(item["Id"]) for item in await client.items_by_ids(older) if item.get("Id")}
    replaced = [item_id for item_id in older if item_id not in known]
    if replaced:
        await asyncio.to_thread(archive, replaced)
        log.info("after the new titles: %s files are gone from Jellyfin", len(replaced))
    return replaced
