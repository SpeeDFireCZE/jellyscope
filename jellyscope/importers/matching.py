"""The second guard against duplicates: a match by content (user, item, overlapping time).

Part of the package importers (see jellyscope/importers/__init__.py)."""
from __future__ import annotations

import calendar
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from .. import db
from ..jellyfin import id_without_dashes

log = logging.getLogger("jellyscope.importers")

# ---------------------------------------------------------------------------
# The second guard against duplicates: a match by content
# ---------------------------------------------------------------------------
#
# The key `import:pbr:<rowid>:<itemid>` guards a repeated import **of the same source**. It is not enough,
# though, for two cases that happen easily in practice:
#
#   1. The same history is imported from Jellystat **and** from Playback Reporting. The keys have another
#      shape (jst / pbr), so they do not know about each other and everything doubles.
#   2. A period Jellyscope collected by itself is imported. Its own records have a completely different
#      session_key.
#
# So we compare the content too. We take as the same record a play with the same user, the same item and
# **an overlapping time**.
#
# Why an overlap and not the same start: every source writes the time a little differently (the start of
# the play vs. the moment of writing into its table), so an exact match would let most duplicates through.
# An overlap is more robust and safe at the same time - one person cannot watch the same movie twice at once.
#
# The key of a record that is not stored because another source has the viewing already is kept with that viewing
# (`playback.merged_keys`), and so is the key of a record the nightly tidy merged into it (duplicates.py). A source has
# one record of a viewing: without the note the source's next record of the same song or cartoon that day would pass for
# the one this viewing lacks, and one listen would be lost (the audit of 22 Dec 2026).


def merged_keys(row: dict[str, Any]) -> list[str]:
    """The keys of the other sources' records of this viewing."""
    return [key for key in str(row.get("merged_keys") or "").split("\n") if key]


def _note_merged(noted: list[tuple[int, str]]) -> None:
    """[(the play's id, the key of another source's record of the same viewing)]."""
    if noted:
        with db.connect() as conn:
            conn.executemany("UPDATE playback SET merged_keys = COALESCE(merged_keys || ?, '') || ? WHERE id = ?",
                             [("\n", key, playback_id) for playback_id, key in noted])


def _known_keys(prefix: str) -> tuple[set[str], set[str]]:
    """The keys of this source we have: of its own records, and of those that are part of another source's viewing."""
    own = {row["session_key"] for row in db.query_all("SELECT session_key FROM playback WHERE session_key LIKE ?", (f"{prefix}%",))}
    others = {key for row in db.query_all("SELECT merged_keys FROM playback WHERE merged_keys IS NOT NULL")
              for key in merged_keys(row) if key.startswith(prefix)}
    return own, others


def _put_back_times(prefix: str, entries: Iterable[dict[str, Any]]) -> int:
    """The source's records whose start an earlier tidy moved get their own time from the file again. Returns how many.

    Up to 1.10.2 the nightly tidy took a day's plays of one song for one viewing: one record stayed, with the first one's
    start. It then reached over the times of the deleted ones, so importing the file again passed them by as known.
    `entries` are the file's records ("key", "started_at", "duration"), read only when there is such a record: an
    import writes the end as the start and the length.
    """
    moved: dict[str, dict[str, Any]] = {}
    for row in db.query_all("SELECT id, session_key, started_at, ended_at, watched_seconds FROM playback"
                            " WHERE session_key LIKE ? AND merged_keys IS NULL", (f"{prefix}%",)):
        start, end = _epoch(row["started_at"]), _epoch(row["ended_at"])
        if start is not None and end is not None and end - start > int(row["watched_seconds"] or 0):
            moved[row["session_key"]] = row
    if not moved:
        return 0
    changes = [(entry["started_at"], entry["duration"], moved[entry["key"]]["id"]) for entry in entries
               if entry["key"] in moved and moved[entry["key"]]["started_at"] < entry["started_at"]]
    if changes:
        with db.connect() as conn:
            conn.executemany("UPDATE playback SET started_at = ?, watched_seconds = ? WHERE id = ?", changes)
        log.info("import: %s plays an earlier tidy-up had moved got their own time back", len(changes))
    return len(changes)


def _epoch_slow(time: str | None) -> float | None:
    """An honest conversion through strptime. The fallback for anything unexpected."""
    try:
        return datetime.strptime(str(time), db.TIME_FORMAT).replace(
            tzinfo=UTC).timestamp()
    except (TypeError, ValueError):
        return None


def _epoch(time: str | None) -> float | None:
    """A time from the database converted to seconds, so that it can be compared.

    A fast path for the shape that really is in the database (`db.TIME_FORMAT`, i.e.
    "2026-09-09 10:20:30"): it is computed from the characters' positions. `strptime` is comfortable,
    but parses the format string again on every call - and this function is called 300,000 times when
    Settings open once, which took 1.6 seconds.

    Anything else goes the old way. That is no extra caution: if the fast path accepted something
    strptime refuses (say a time with milliseconds), it would change which rows count as duplicates -
    and that is a change of the data, not a speed-up.
    """
    if not time:
        return None
    if (type(time) is str and len(time) == 19
            and time[4] == "-" and time[7] == "-" and time[10] == " "
            and time[13] == ":" and time[16] == ":"):
        try:
            return float(calendar.timegm((
                int(time[0:4]), int(time[5:7]), int(time[8:10]),
                int(time[11:13]), int(time[14:16]), int(time[17:19]),
                0, 0, 0)))
        except ValueError:
            # E.g. "2026-13-45 99:99:99" - the shape fits, the values do not.
            return _epoch_slow(time)
    return _epoch_slow(time)


def _span(row: dict[str, Any]) -> tuple[float, float] | None:
    """When a stored play began and ended - without a usable end by the time watched. None = no readable start."""
    start, end = _epoch(row["started_at"]), _epoch(row["ended_at"])
    if start is None:
        return None
    if end is None or end <= start:
        end = start + max(int(row["watched_seconds"] or 0), 1)
    return start, end


# The time spans of the plays by viewer and item: (start, end, the play's id - 0 for one of the file being imported).
TimeIndex = dict[tuple[str, str], list[tuple[float, float, int]]]


def _playback_index() -> TimeIndex:
    """The time spans of the plays stored already, by user and item."""
    index: TimeIndex = {}

    for row in db.query_all(
        """
        SELECT id, user_id, item_id, started_at, ended_at, watched_seconds
          FROM playback
         WHERE user_id IS NOT NULL AND user_id != ''
           AND item_id IS NOT NULL AND item_id != ''
        """
    ):
        span = _span(row)
        if span is not None:
            key = (id_without_dashes(row["user_id"]), id_without_dashes(row["item_id"]))
            index.setdefault(key, []).append((*span, int(row["id"])))

    return index


def _already_there(index: TimeIndex, user_id: Any, item_id: Any, started_at: str, duration: int) -> int | None:
    """The play we have already - say from another source: its id, 0 for one of this file, None = there is none.

    When we do not know who played it or what, we rather claim nothing: without both values two different
    plays could be mixed up and we would lose data. The key `session_key` still holds in such a case.
    """
    user = id_without_dashes(user_id)
    item = id_without_dashes(item_id)
    if not user or not item:
        return None

    start = _epoch(started_at)
    if start is None:
        return None
    end = start + max(int(duration or 0), 1)

    for old_start, old_end, playback_id in index.get((user, item), []):
        # Touching spans (end == start) are no overlap - the viewer may have started the next episode right
        # after finishing the previous one.
        if start < old_end and old_start < end:
            return playback_id
    return None


def _remember(index: TimeIndex, user_id: Any, item_id: Any, started_at: str, duration: int) -> None:
    """Add the record just accepted to the index.

    Without this step duplicates **inside one file** would not be recognised - and backups hold them now
    and then.
    """
    user = id_without_dashes(user_id)
    item = id_without_dashes(item_id)
    start = _epoch(started_at)
    if not user or not item or start is None:
        return
    index.setdefault((user, item), []).append(
        (start, start + max(int(duration or 0), 1), 0))


def _known_users() -> dict[str, str]:
    return {row["id"]: row["name"] for row in db.query_all("SELECT id, name FROM users")}


def _known_items() -> dict[str, dict[str, Any]]:
    return {
        row["id"]: row
        for row in db.query_all(
            "SELECT id, name, type, series_name, library_id, default_audio_language"
            " FROM items"
        )
    }
