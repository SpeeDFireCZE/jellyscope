"""Duplicates between two import sources.

Part of the package importers (see jellyscope/importers/__init__.py)."""
from __future__ import annotations

import logging
from typing import Any

from .. import db
from ..jellyfin import id_without_dashes
from .base import split_episode_title
from .matching import _epoch, merged_keys

log = logging.getLogger("jellyscope.importers")


# ---------------------------------------------------------------------------
# Duplicates between two import sources
# ---------------------------------------------------------------------------
#
# `duplicate_playback_groups()` (in cleanup.py) looks for **an overlap in time**. For duplicates from two
# collectors that is enough, since both describe the same session and differ by seconds. Between Jellystat
# and Playback Reporting an overlap is not enough, though: each writes down another moment (the start of the
# play vs. the write into the table), so the same two and a half hours of a movie come out at 18:15 here,
# at 18:49 there - and with night watching even the next morning.
#
# It can be recognised by something else, though: **an equally long play**. When the same person on the
# same device watched the same title for the same time (to a few minutes) and within one day, those are
# two writes about one evening's viewing, not two viewings.
#
# It is an estimate, not a proof - so it is used only between two SOURCES, and a source has one record of a
# viewing: two rows of one import are two viewings (a song heard five times a day, a cartoon seen twice), and
# so are two rows of our own collection. Which sources a viewing has a record of already is kept with it
# (matching.py): a listen only one source has would otherwise join another one of that day the next night. The
# name alone does not say it is one title either - every series has its "Episode 3" (the audit of 22 Dec 2026: the
# nightly tidy deleted such plays).

# How much the watched time may differ for it to still be the same experience.
LENGTH_TOLERANCE_S = 180

# How far apart the starts may be.
MAX_GAP_S = 24 * 3600


def _title_for_comparison(row: dict[str, Any]) -> str:
    """The name the title is recognised by across sources.

    The library's name comes first: every source names the title its own way ("Hra o truny - s08e05 -
    Zvony" vs. "Zvony"), but as soon as both records point at the same item, it has the same name.
    """
    return str(row.get("library_item_name") or row.get("item_name") or "").strip().lower()


def _import_exists() -> bool:
    """Is there at least one row from an import in the history?

    A cheap question instead of an expensive answer. A group counts only when it holds at least one
    imported record - who never imported anything always gets an empty result, only after going through
    the whole history.

    Measured on 150,000 rows: this query 100 ms, the whole pass 2,943 ms. Who has an import pays the extra
    100 ms and the counting goes on.
    """
    return bool(db.query_value(
        "SELECT 1 FROM playback WHERE session_key LIKE 'import:%' LIMIT 1"))


def _sources(row: dict[str, Any]) -> set[str]:
    """Which tools have a record of the viewing: "import:pbr", "import:jst", "" for our own collection."""
    return {":".join(key.split(":")[:2]) if key.startswith("import:") else "" for key in (str(row["session_key"]), *merged_keys(row))}


def import_duplicate_groups() -> list[list[dict[str, Any]]]:
    """Groups of records that describe the same viewing in two sources. What plays right now is in none: it has no
    length yet, only one that passes through every other on its way."""
    if not _import_exists():
        return []

    rows = db.query_all(
        """
        SELECT p.id, p.user_id, p.item_id, p.item_name, p.device_name,
               p.session_key, p.merged_keys, p.started_at, p.ended_at, p.watched_seconds,
               p.paused_seconds, p.audio_language, p.subtitle_language,
               p.library_id, p.series_name,
               i.id AS library_item_id, i.name AS library_item_name, i.series_name AS library_series
          FROM playback p
     LEFT JOIN items i ON i.id = p.item_id
         WHERE p.user_id IS NOT NULL AND p.user_id != ''
           AND p.watched_seconds > 0 AND p.is_active = 0
         ORDER BY p.started_at, p.id
        """
    )

    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        start = _epoch(row["started_at"])
        title = _title_for_comparison(row)
        if start is None or not title:
            continue
        row["_since"] = start
        row["_sources"] = _sources(row)
        # The device is NOT in the group's key on purpose - when one of the sources does not report it, the
        # key would drift apart and the duplicate would not be found. It is compared only in
        # `_belong_together()`, where an unknown device contradicts nobody.
        key = (id_without_dashes(row["user_id"]), title)
        groups.setdefault(key, []).append(row)

    result: list[list[dict[str, Any]]] = []
    for records in groups.values():
        if len(set().union(*(record["_sources"] for record in records))) < 2:
            continue
        # A song heard three times in an evening is in both sources three times: each record goes to the oldest viewing
        # that has none of its source yet.
        viewings: list[list[dict[str, Any]]] = []
        near: list[list[dict[str, Any]]] = []       # of them those the next record may still belong to
        for record in sorted(records, key=lambda r: r["_since"]):
            near = [viewing for viewing in near if record["_since"] - viewing[0]["_since"] <= MAX_GAP_S]
            viewing = next((v for v in near if all(_belong_together(member, record) for member in v)), None)
            if viewing is not None:
                viewing.append(record)
            else:
                viewings.append([record])
                near.append(viewings[-1])
        result += [viewing for viewing in viewings if len(viewing) > 1]
    return result


def _series(row: dict[str, Any]) -> str:
    """The series an episode's record names - by the library, by the record, or in a composed title ("Dark - s01e03")."""
    parts = split_episode_title(row.get("item_name")) or {}
    return str(row.get("library_series") or row.get("series_name") or parts.get("series") or "").strip().casefold()


def _belong_together(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """Do these two records of the same name describe the same viewing?

    Only when two sources wrote them, and when nothing says they are two titles: two different items the library
    has, or two different series.
    """
    if first["_sources"] & second["_sources"]:
        return False
    if abs(second["_since"] - first["_since"]) > MAX_GAP_S:
        return False
    items = {first["library_item_id"], second["library_item_id"]}
    if None not in items and len(items) == 2:
        return False
    series = {_series(first), _series(second)}
    if "" not in series and len(series) == 2:
        return False

    # The devices must not contradict each other. One person may play the same movie on the TV and on the
    # phone; an unknown device contradicts nobody, otherwise a record from a source that does not send it
    # would never pair.
    device_a = str(first.get("device_name") or "").strip().lower()
    device_b = str(second.get("device_name") or "").strip().lower()
    if device_a and device_b and device_a != device_b:
        return False

    length_a = int(first["watched_seconds"] or 0)
    length_b = int(second["watched_seconds"] or 0)
    return abs(length_a - length_b) <= LENGTH_TOLERANCE_S


def _ours(row: dict[str, Any]) -> bool:
    """Did our own collection write the record?"""
    return not str(row["session_key"]).startswith("import:")


def _completeness(row: dict[str, Any]) -> tuple[int, ...]:
    """How rich the record is - the one that stays is chosen by it."""
    return (
        1 if _ours(row) else 0,
        1 if row.get("audio_language") else 0,
        1 if row.get("subtitle_language") else 0,
        1 if row.get("library_id") else 0,
        1 if row.get("series_name") else 0,
        int(row.get("watched_seconds") or 0),
    )


def merge_import_duplicates() -> dict[str, Any]:
    """Merge records that describe the same viewing twice.

    The richest stays - typically the one from our own collection, which knows the language and the way of
    playing. They are not added up: two writes about one evening's movie are not two viewings.

    The start is taken as the group's earliest; it is closer to when the playing really started than the
    moment some tool wrote it down. Our own collection knows it, so its record keeps its own. The keys of the
    others stay with the one that remains: importing them again brings nothing back.
    """
    groups = import_duplicate_groups()
    if not groups:
        return {"status": "ok", "groups": 0, "removed": 0}

    deleted = 0
    with db.connect() as conn:
        for group in groups:
            group.sort(key=_completeness, reverse=True)
            main, others = group[0], group[1:]

            conn.execute(
                "UPDATE playback SET started_at = ?, watched_seconds = ?, merged_keys = ? WHERE id = ?",
                (main["started_at"] if _ours(main) else min(r["started_at"] for r in group),
                 # The longer of both: the shorter record tends to be the one somebody stopped before the
                 # end was written.
                 max(int(r["watched_seconds"] or 0) for r in group),
                 "\n".join([*merged_keys(main), *(key for r in others for key in (r["session_key"], *merged_keys(r)))]),
                 main["id"]),
            )
            for record in others:
                conn.execute("DELETE FROM playback WHERE id = ?", (record["id"],))
                deleted += 1

    log.info("merged %d duplicate groups from the import, deleted %d rows",
             len(groups), deleted)
    return {"status": "ok", "groups": len(groups), "removed": deleted}


def import_duplicate_count() -> int:
    """How many rows the merge across sources would delete."""
    return sum(len(group) - 1 for group in import_duplicate_groups())
