"""The import from a Jellystat backup (JSON).

Part of the package importers (see jellyscope/importers/__init__.py)."""
from __future__ import annotations

import asyncio
import codecs
import json
import logging
import re
from typing import Any

from .. import db, i18n, scanner
from .base import _build_row, _insert, _parse_time, duration_seconds, failed_import, one_import_at_a_time, plain
from .linking import link_imported_history
from .matching import (
    _already_there,
    _known_items,
    _known_keys,
    _known_users,
    _note_merged,
    _playback_index,
    _put_back_times,
    _remember,
)

log = logging.getLogger("jellyscope.importers")


def _jellystat_item_type(record: dict[str, Any]) -> str | None:
    """A movie or an episode? Jellystat does not say it in its backup directly.

    The table jf_playback_activity has no column with the type - it knows the series' name and the
    episode's id, though. When either is filled in, it is an episode; otherwise a movie.

    `NowPlayingItemName`, i.e. **the title's name**, used to be read here by mistake. Then for example
    "Duna" was stored into the column item_type and everything that tells movies from series stopped
    working - the chart of watching by days stayed empty, although the hours in the summary matched.
    """
    explicit = _pick(record, "ItemType", "item_type", "NowPlayingItemType", "Type")
    if explicit in ("Movie", "Episode", "Series", "Audio", "Book", "AudioBook"):
        return explicit

    if _pick(record, "SeriesName", "series_name") \
            or _pick(record, "EpisodeId", "SeasonId"):
        return "Episode"
    return "Movie"


# ---------------------------------------------------------------------------
# 2. Jellystat (a JSON backup)
# ---------------------------------------------------------------------------

# Jellystat stores plays in the table jf_playback_activity. The backup may hold either a list directly, or a
# dict with the tables' names.
JELLYSTAT_TABLES = ("jf_playback_activity", "playback_activity", "jf_playback")


def _find_jellystat_rows(payload: Any) -> list[dict[str, Any]]:
    """Find the list of plays in a JSON backup.

    Jellystat changed the backup's format between versions, so we do not rely on one shape and look for
    several possibilities. When nothing fits, we say so out loud instead of importing emptiness and
    pretending it is done.
    """
    if isinstance(payload, list):
        # Either a list of records directly, or a list of tables.
        if payload and isinstance(payload[0], dict):
            if any(key in payload[0] for key in ("UserId", "userid", "NowPlayingItemId")):
                return payload
            for entry in payload:
                for name in JELLYSTAT_TABLES:
                    if isinstance(entry, dict) and isinstance(entry.get(name), list):
                        return entry[name]
        return []

    if isinstance(payload, dict):
        for name in JELLYSTAT_TABLES:
            value = payload.get(name)
            if isinstance(value, list):
                return value
        # Sometimes everything is wrapped one level lower.
        for value in payload.values():
            if isinstance(value, (list, dict)):
                found = _find_jellystat_rows(value)
                if found:
                    return found

    return []


def _in_ascii(raw: bytes, piece: int = 1024 * 1024) -> str:
    """The backup as a text of ASCII letters only, "č" as \\u010d: with one emoji in it Python keeps four bytes for every
    letter of the whole text, 760 MB for a file of 190."""
    if raw.isascii():
        return raw.decode("ascii")
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pieces = (decoder.decode(raw[start:start + piece], start + piece >= len(raw)) for start in range(0, len(raw), piece))
    return "".join(text if text.isascii() else _NOT_ASCII.sub(lambda found: json.dumps(found.group())[1:-1], text) for text in pieces)


_NOT_ASCII = re.compile(r"[^\x00-\x7f]+")


# What tells a record of a table from what the tables are wrapped in.
_RECORD_IDS = {"Id", "id", "UserId", "userid", "user_id", "NowPlayingItemId", "nowplayingitemid"}


def _without_streams(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """One object of the backup as it is read: a record without its lists and objects.

    Every play and every item in the backup carries the streams of its file, most of the file's size, and nothing here
    reads them. With them (and the text, _in_ascii) a backup of 190 MB took 1.2 to 2.3 GB of memory (the audit of
    22 Dec 2026)."""
    found = dict(pairs)
    if _RECORD_IDS.isdisjoint(found):
        return found
    return {key: value for key, value in found.items() if not isinstance(value, (list, dict))}


def _pick(record: dict[str, Any], *names: str) -> Any:
    """Return the first filled-in field of several possible names (the case of the letters does not matter)."""
    lowered = {str(k).lower(): v for k, v in record.items()}
    for name in names:
        value = plain(lowered.get(name.lower()))
        if value not in (None, ""):
            return value
    return None


def _by_source(existing: set[str]) -> dict[str, str]:
    """A source row of the backup → the key it is in the database under already. A repair is recognised by it.

    The source row is recognised by the key's prefix `import:jst:<the row's id in the backup>`; what
    follows is the item the record points at.
    """
    return {":".join(parts[:3]): key for key in existing if len(parts := key.split(":")) >= 4}


def _read_record(record: Any, index: int) -> dict[str, Any] | None:
    """What one record of the backup holds: the time, the length, the episode or the series, the viewer, the names and the key.

    `None` = the record cannot be used (it is not a dict, or it has no time).
    """
    if not isinstance(record, dict):
        return None

    started_at = _parse_time(
        _pick(record, "ActivityDateInserted", "activity_date_inserted",
              "DateCreated", "date_created", "LastActivityDate")
    )
    if not started_at:
        return None

    duration = duration_seconds(_pick(record, "PlaybackDuration", "playback_duration", "PlayDuration", "duration"))

    # For an episode Jellystat sends TWO different ids and it matters which is taken:
    #
    #   NowPlayingItemId  = the SERIES' id    ("Tym SEAL")
    #   EpisodeId         = the EPISODE's id  (what we want)
    #
    # The first one used to be taken, so the whole history of a series ended up on one id nothing in the
    # library leads to - and since the record was called by the series' name, the episode could not be
    # worked out at all. No look-up fixes that any more; the only way is to take the right id right at the
    # import.
    episode_id = _pick(record, "EpisodeId", "episode_id")
    item_id = episode_id or _pick(record, "NowPlayingItemId", "ItemId")
    user_id = _pick(record, "UserId", "user_id")

    # The same story with the name: NowPlayingItemName is the series' name for an episode. The episode's
    # name is in EpisodeName - and we keep the series' name apart, so that the play files under its series.
    series_name = _pick(record, "SeriesName", "NowPlayingItemName", "ItemName", "item_name")
    episode_name = _pick(record, "EpisodeName", "episode_name")
    name = (episode_name if episode_id else None) or _pick(
        record, "NowPlayingItemName", "ItemName", "item_name")

    # The key has the shape "import:jst:<the row's id in the backup>:<the item's id>". The first two parts
    # identify the SOURCE ROW, the third what it points at - and exactly that one changes with a repair.
    source_id = _pick(record, "Id")
    base = f"import:jst:{source_id or index}"
    key = f"{base}:{item_id}"
    # A key from the position in the file (a record without an Id) is not the same record in another backup: such a
    # one is never "repaired" (audit 14 Dec 2026, A4-02).
    return {"started_at": started_at, "duration": duration, "episode_id": episode_id,
            "item_id": item_id, "user_id": user_id, "series_name": series_name,
            "name": name, "base": base, "key": key, "stable": bool(source_id)}


def _fix_redirected(entry: dict[str, Any], record: dict[str, Any],
                    by_source: dict[str, str], existing: set[str]) -> bool:
    """A repair of an old import: the same row of the backup is in the database already, it only points elsewhere -
    exactly the state after an import that took the series' id instead of the episode's.

    It repairs it in place (inserted as a new one, one would have every play twice) and changes `by_source` and
    `existing` as if the record had been imported right straight away. `False` = there was nothing to repair.
    """
    key, base = entry["key"], entry["base"]
    old_key = by_source.get(base) if entry["stable"] else None
    if not old_key:
        return False
    with db.connect() as conn:
        changed = conn.execute(
            """UPDATE playback
                  SET session_key = ?, item_id = ?, item_name = ?,
                      series_name = COALESCE(?, series_name),
                      item_type = ?
                WHERE session_key = ?""",
            (key, entry["item_id"], entry["name"] or "?", entry["series_name"] if entry["episode_id"] else None,
             _jellystat_item_type(record), old_key),
        ).rowcount
    if not changed:
        # Nothing in the database under it (only a record of this run had that key): inserted as its own play.
        return False
    by_source[base] = key
    existing.discard(old_key)
    existing.add(key)
    return True


def _row_from_record(entry: dict[str, Any], record: dict[str, Any],
                     users: dict[str, str], items: dict[str, dict[str, Any]]) -> tuple[Any, ...]:
    """A history row for a new record - in the order of columns `_insert` expects."""
    return _build_row(
        key=entry["key"],
        user_id=entry["user_id"],
        item_id=entry["item_id"],
        started_at=entry["started_at"],
        duration=entry["duration"],
        item_type=_jellystat_item_type(record),
        item_name=entry["name"],
        series_name=entry["series_name"] if entry["episode_id"] else None,
        client=_pick(record, "Client"),
        device=_pick(record, "DeviceName", "device_name"),
        method=_pick(record, "PlayMethod", "play_method", "PlaybackMethod"),
        users=users,
        items=items,
        user_name=_pick(record, "UserName", "user_name"),
    )


def _store_jellystat(raw: bytes, min_seconds: int, scan_id: int) -> dict[str, Any]:
    """The import's work on the database - in a thread (import_jellystat_json): reading a file of up to 200 MB, the
    records and the writes used to stand on the web's event loop (audit 14 Dec 2026, A4-01). An error answer
    (status "error") is final; otherwise the counts."""
    try:
        payload = json.loads(_in_ascii(raw), object_pairs_hook=_without_streams)
    except (ValueError, RecursionError) as exc:
        scanner.finish_task_log(scan_id, "error", message="The file is not valid JSON.")  # the key, translated
        return {"status": "error",
                "message": i18n.translate_with("The file is not valid JSON: {error}", None, error=exc)}

    records = _find_jellystat_rows(payload)
    if not records:
        no_table = "There is no playback table (jf_playback_activity) in the file. Is it really a Jellystat backup?"
        scanner.finish_task_log(scan_id, "error", message=no_table)
        return {"status": "error", "message": no_table}

    users = _known_users()
    items = _known_items()
    _put_back_times("import:jst:", (entry for index, record in enumerate(records) if (entry := _read_record(record, index))))
    existing, merged = _known_keys("import:jst:")
    by_source, merged_sources = _by_source(existing), _by_source(merged)
    repaired = 0
    time_index = _playback_index()

    rows: list[tuple[Any, ...]] = []
    noted: list[tuple[int, str]] = []
    skipped_short = 0
    skipped_duplicate = 0
    skipped_known = 0

    for index, record in enumerate(records):
        entry = _read_record(record, index)
        if entry is None:
            continue
        if entry["duration"] < min_seconds:
            skipped_short += 1
            continue

        key = entry["key"]
        if key in existing:
            skipped_duplicate += 1
            continue

        if _fix_redirected(entry, record, by_source, existing):
            repaired += 1
            continue

        existing.add(key)
        # by_source stays what the database held before this run: a second record of one source key in the same
        # file is another play, not a repair of the first (A4-02).

        # The same record may be in the database already from Playback Reporting or from the collector.
        known = 0 if key in merged or (entry["stable"] and entry["base"] in merged_sources) else _already_there(
            time_index, entry["user_id"], entry["item_id"], entry["started_at"], entry["duration"])
        if known is not None:
            if known:
                noted.append((known, key))
            skipped_known += 1
            continue
        _remember(time_index, entry["user_id"], entry["item_id"],
                  entry["started_at"], entry["duration"])

        rows.append(_row_from_record(entry, record, users, items))

    imported = _insert(rows)
    _note_merged(noted)
    return {"status": "ok", "records": len(records), "imported": imported, "repaired": repaired,
            "duplicate": skipped_duplicate, "known_elsewhere": skipped_known, "too_short": skipped_short}


@one_import_at_a_time
async def import_jellystat_json(raw: bytes, min_seconds: int = 60) -> dict[str, Any]:
    """Take over the history from a Jellystat JSON backup."""
    scan_id = await asyncio.to_thread(scanner.start_task_log, "import")
    try:  # from the run's start: an odd file (a number among the records, JSON too deep) must not stay "running"
        counts = await asyncio.to_thread(_store_jellystat, raw, min_seconds, scan_id)
        if counts["status"] != "ok":
            return counts

        # A Jellystat backup holds no tmdb ID - we look it up ourselves.
        linked = await link_imported_history()

        await asyncio.to_thread(
            scanner.finish_task_log, scan_id, "done", total=counts["records"], ok=counts["imported"], failed=0,
            message=i18n.Message(
                "Jellystat - new: {imported}, repaired: {repaired}, already there: {duplicates}, from another source: "
                "{known}, too short: {short}", imported=counts["imported"], repaired=counts["repaired"],
                duplicates=counts["duplicate"], known=counts["known_elsewhere"], short=counts["too_short"]),
        )
    except Exception as exc:  # noqa: BLE001 - an answer to the page, not its error 500; and the run must not stay "running"
        return await asyncio.to_thread(failed_import, scan_id, exc)
    if counts["repaired"]:
        log.info("import: %s records moved from the series to a specific episode",
                 counts["repaired"])
    return {"status": "ok", "source": "Jellystat", "found": counts.pop("records"), **counts, "linked": linked}
