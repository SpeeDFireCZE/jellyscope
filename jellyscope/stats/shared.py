"""Calculations that know no app: time in the zone, the quantile, pairing grabs with imports, downloads, failures.

Part of the statistics package (see jellyscope/stats/__init__.py). The statistics of the single apps
(stats/<app>.py) take from here what they share. What knows names from some app's API, its table, or what is an
episode and what a movie does not belong here - that is in the app's file (tests/test_arr_tree.py guards it).

Pairing works with rows as dicts: grabs and imports have the keys `arr_id` (the record's number in the app's
history), `item_id` (an episode, a movie), `download_id` and `happened_at`. It is a row's shape, not a table.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import db, formatting

# How long after a file deleted with the reason "upgrade" the import that caused it is looked for. The app deletes the old
# file, then moves or copies the new one and writes its import after that: 80 GB over a gigabit network are twelve minutes.
# (It used to be ten minutes: such an upgrade was "new", from a quality to none - the audit of 22 Dec 2026.)
UPGRADE_PAIRING_WINDOW = timedelta(hours=3)
# And how long before it (clocks, the same second).
UPGRADE_SLACK = timedelta(minutes=10)
# How far before the period's start to look for the grab of an import in the period. A grab imported only after a
# month is a fault, not a statistic.
GRAB_WINDOW = timedelta(days=30)
# Buckets "how long after the release": the upper bound in seconds (inclusive).
BUCKETS = (("1h", 3600), ("6h", 6 * 3600), ("1d", 24 * 3600), ("7d", 7 * 24 * 3600))
UNKNOWN = "–"


def _time(text: str) -> datetime:
    """A time from the database (db.TIME_FORMAT). fromisoformat, not strptime: a page over the whole history of an app
    reads half a million of them, and strptime (twenty times slower) was two thirds of its time."""
    return datetime.fromisoformat(text)


def local_fast(text: str, zone: Any) -> datetime:
    """A time from the database (UTC) in the zone - for whoever converts many of them and has the zone ready."""
    return _time(text).replace(tzinfo=UTC).astimezone(zone)


def _local(text: str) -> datetime:
    """A time from the database (UTC) in the app's zone."""
    return local_fast(text, formatting.zone())


def _shift(text: str, by: timedelta) -> str:
    """A period's bound shifted by `by`. The infinite end (END_OF_TIME) is not shifted."""
    try:
        return (_time(text) + by).strftime(db.TIME_FORMAT)
    except (OverflowError, ValueError):
        return text


def _quantile(values: list[float], q: float) -> int | None:
    """A quantile by linear interpolation by rank (like numpy's "linear"). Empty = None."""
    if not values:
        return None
    ordered = sorted(values)
    position = q * (len(ordered) - 1)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return round(ordered[low] + (position - low) * (ordered[high] - ordered[low]))


def _people(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """The plays by the person: [({"user_id", "user_name", "seconds"}, their plays)], who has the most time first."""
    plays: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in rows:
        plays[x["user_id"] or "name:" + str(x["user_name"])].append(x)
    people = [({"user_id": theirs[0]["user_id"], "user_name": theirs[0]["user_name"],
                "seconds": sum(x["watched_seconds"] for x in theirs)}, theirs) for theirs in plays.values()]
    # Equal times by the viewer's id: the names' order would tell who is who where names are hidden.
    return sorted(people, key=lambda p: (-p[0]["seconds"], str(p[0]["user_id"] or ""), str(p[0]["user_name"] or "").lower()))


def _pair_grabs(grabs: list[dict[str, Any]], imports: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """For every import its grab: {arr_id of the import: the grab's row}.

    With the same `download_id` **the last grab before the import** is taken. One `download_id` can repeat: it
    is a torrent's hash or an id in the client, and the same release grabbed again (after the file was deleted)
    gets the same one. The first grab in the window would then pair a grab weeks old with the new import. A pack
    of several items keeps working - one grab, many imports after it.

    Without `download_id` (a client that does not report it with the grab) the last not yet paired grab of the
    same item before the import is taken.
    """
    by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    without_id: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for g in grabs:                       # sorted by time
        (by_id[g["download_id"]] if g["download_id"] else without_id[g["item_id"]]).append(g)
    used: set[int] = set()
    result: dict[int, dict[str, Any]] = {}
    for i in imports:
        same_id = by_id.get(i["download_id"], []) if i["download_id"] else []
        before_import = [k for k in same_id if k["happened_at"] <= i["happened_at"]]
        # None before the import (a clock off): at least the first with the same id - the source is right anyway.
        g = before_import[-1] if before_import else (same_id[0] if same_id else None)
        if g is None:
            candidates = [k for k in without_id.get(i["item_id"], [])
                          if k["happened_at"] <= i["happened_at"] and k["arr_id"] not in used]
            g = candidates[-1] if candidates else None
            if g is not None:
                used.add(g["arr_id"])
        if g is not None:
            result[i["arr_id"]] = g
    return result


def _downloads(grabs: list[dict[str, Any]], imported: set[int], failed: set[int]) -> list[dict[str, Any]]:
    """The grabs put together into downloads: [{"grab": its last grab, "imported": bool, "failed": bool}].

    One release can stand for several items - a season pack, a double episode, a release of several albums: the app
    writes a grab (and an import, a failure) per item, all with the same `download_id`, and every outcome pairs with
    the last grab of that id before it (`_pair_grabs`). So the grabs of one `download_id` up to the one an outcome is
    paired with are one download; a grab of the same id after it is the release grabbed again - a download of its
    own. A grab without `download_id` cannot be put together with anything: a download of its own.

    `imported` and `failed` are the arr_ids of the grabs an import or a failure is paired with. A download is
    imported when any of its grabs is, failed when one is failed and none imported, otherwise neither (still
    downloading). `grabs` are sorted by time; the result is sorted by the downloads' last grabs.
    """
    parts: list[list[dict[str, Any]]] = []
    open_by_id: dict[str, list[dict[str, Any]]] = {}
    for g in grabs:
        if not g["download_id"]:
            parts.append([g])
            continue
        part = open_by_id.setdefault(g["download_id"], [])
        part.append(g)
        if g["arr_id"] in imported or g["arr_id"] in failed:
            parts.append(open_by_id.pop(g["download_id"]))
    parts += open_by_id.values()
    downloads = []
    for part in parts:
        ids = {g["arr_id"] for g in part}
        was_imported = bool(ids & imported)
        downloads.append({"grab": part[-1], "imported": was_imported, "failed": not was_imported and bool(ids & failed)})
    return sorted(downloads, key=lambda d: (d["grab"]["happened_at"], d["grab"]["arr_id"]))


def _failed_downloads(grabs: list[dict[str, Any]], failures: list[dict[str, Any]]) -> int:
    """How many downloads the failures are of. The app writes one per item of a release - a season pack of ten episodes
    that failed is ten records - so those paired with one grab are one, and so are those of one `download_id` without a
    grab in the history."""
    paired = _pair_grabs(grabs, failures)
    return len({("grab", paired[f["arr_id"]]["arr_id"]) if f["arr_id"] in paired else ("id", f["download_id"] or f["arr_id"])
                for f in failures})


def _pair_upgrades(upgrades: list[dict[str, Any]], imports: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """For every upgrade (a file deleted) the import that caused it: {arr_id of the deletion: the import}.

    It is the first import of the same item from the deletion on (UPGRADE_PAIRING_WINDOW), else the last one shortly
    before it (UPGRADE_SLACK). `imports` are sorted by time.
    """
    by_item: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for i in imports:
        by_item[i["item_id"]].append(i)
    used: set[int] = set()
    result: dict[int, dict[str, Any]] = {}
    for d in upgrades:
        moment = _time(d["happened_at"])
        near = [(_time(i["happened_at"]) - moment, i) for i in by_item.get(d["item_id"], []) if i["arr_id"] not in used]
        after = [i for distance, i in near if timedelta(0) <= distance <= UPGRADE_PAIRING_WINDOW]
        before = [i for distance, i in near if -UPGRADE_SLACK <= distance < timedelta(0)]
        if after or before:
            cause = after[0] if after else before[-1]
            used.add(cause["arr_id"])
            result[d["arr_id"]] = cause
    return result


def _ranked(counts: Counter, sizes: Counter) -> list[dict[str, Any]]:
    """[{name, count, size_bytes}] by count, on a tie by size (descending), then alphabetically."""
    return [{"name": n, "count": counts[n], "size_bytes": sizes[n]}
            for n in sorted(counts, key=lambda n: (-counts[n], -sizes[n], n))]
