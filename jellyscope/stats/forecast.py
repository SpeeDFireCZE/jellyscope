"""When the space runs out: of every disk, of the one that fills first, and of the whole storage.

Two sources stand under it and neither knows of the other: what the disks' snapshots measured (disks.py) and how the
library's files grew (growth.py).

Part of the statistics package (see jellyscope/stats/__init__.py)."""
from __future__ import annotations

from typing import Any

from .. import db
from .disks import DISK_KINDS, _forecast_note, _segment, disk_pace, disk_snapshots, files_forecast
from .growth import disk_growth, library_increase


# ---------------------------------------------------------------------------
# The disks
# ---------------------------------------------------------------------------

def _pace_of(disk: str, row: dict[str, Any], series: list[dict[str, Any]], fingerprint: str | None,
             days: Any) -> tuple[float | None, int | None, str | None]:
    """disk_pace() of the disk's snapshots in the period (`series`; `row` has its source and free space). While they give
    none, the pace of its files (files_forecast) - only for a disk measured in the period: a past one before its first
    snapshot has no free space of its own (the chart says nothing there), today's would be a number for another time."""
    daily, days_left, freed_on = disk_pace(str(row["source"] or ""), row["free"], _segment(series, fingerprint))
    if daily is None and row["free"] is not None and series:
        growth = disk_growth(days, disk)
        if growth.get("enough_data"):
            daily, days_left = growth["daily"], files_forecast(row["free"], growth)
    return daily, days_left, freed_on


def disks_overview(days: Any = 90) -> dict[str, Any]:
    """The Disks card: today's state of the disks with the pace and the forecast.

    To `scanner.disk_state()` it adds `daily` and `days_left` for every disk. A Jellyfin that does not break the disks
    down (10.x) has one row "Library": it shows the same forecast as the Library growth, not another. A disk whose
    snapshots give no pace yet gets the forecast from its file growth (files_forecast), the same number as the Library
    growth chart for that disk.
    """
    # `scanner` only here: it pulls in stats itself, so at the top it would make a cycle.
    from .. import scanner

    state = scanner.disk_state()
    series_by_disk = disk_snapshots(days)
    for row in state["disks"]:
        if row["kind"] not in DISK_KINDS:
            growth_result = library_growth(days)
            row["daily"] = growth_result.get("daily") if growth_result.get("enough_data") else None
            row["days_left"] = growth_result.get("days_left")
            continue
        snapshots = series_by_disk.get(row["key"], [])
        daily, days_left, freed_on = _pace_of(row["key"], row, snapshots, row["fingerprint"], days)
        row["daily"], row["days_left"], row["freed_on"] = daily, days_left, freed_on
        # Why there is none - not for a past period before the disk's first snapshot (nothing measured there).
        row["forecast_note"] = _forecast_note(daily, days_left, row["free"], freed_on) if snapshots else None
    return state


def _paces(days: Any) -> list[dict[str, Any]] | None:
    """The disks of the last snapshot with their pace: {key, name, free, daily, days_left}. None = no snapshots."""
    series_by_disk = disk_snapshots(days)
    if not series_by_disk:
        return None
    last_day = max(series[-1]["day"] for series in series_by_disk.values())
    disks = []
    for disk, series in series_by_disk.items():
        last_row = series[-1]
        if last_row["day"] != last_day or last_row["kind"] not in DISK_KINDS:
            continue
        daily, days_left, _ = _pace_of(disk, last_row, series, None, days)
        disks.append({"key": disk, "name": last_row["name"], "free": last_row["free"], "daily": daily, "days_left": days_left})
    return disks


def disk_forecasts(days: Any) -> list[dict[str, Any]] | None:
    """Every measured disk with its pace and forecast ({key, name, free, daily, days_left}), the soonest full first -
    the space watch tells about each one. None as in runs_out_first: the disks have nothing to say yet."""
    disks = _paces(days)
    if disks is None or all(disk["daily"] is None and disk["days_left"] is None for disk in disks):
        return None
    return sorted(disks, key=lambda disk: (disk["days_left"] is None, disk["days_left"] or 0))


def runs_out_first(days: Any = 90) -> dict[str, Any] | None:
    """The disk whose space runs out first - from the disks' snapshots.

    For Library growth "All" (the tile "Fills first"). The snapshot is written after the sync
    and after a change of capacity, so it is fresh. Only the disks of the last snapshot count - a deleted virtual
    disk plays no role any more.

    Returns {key, name, free, daily, days_left, disk_count}, or None:

    * None - the disks have nothing to say yet (no snapshots, Jellyfin 10.x without the disks broken down, or only
      one day of measuring). Then the estimate from the library's growth holds as before.
    * `days_left` None (and `key` None) - the disks are measured, but none is filling. The estimate from the
      library's growth would contradict the Disks card here.

    A disk whose snapshots have no pace yet has the forecast from its file growth; that walks the disk's files, so only
    for such disks.
    """
    disks = _paces(days)
    if disks is None:
        return None
    filling = [disk for disk in disks if disk["days_left"] is not None]
    if filling:
        best = min(filling, key=lambda disk: disk["days_left"])
    elif any(disk["daily"] is not None for disk in disks):
        best = {"key": None, "name": None, "free": None, "daily": None, "days_left": None}
    else:
        return None
    return {**best, "disk_count": len(disks)}


# ---------------------------------------------------------------------------
# The library
# ---------------------------------------------------------------------------

def _free_space_now(from_snapshot: Any) -> int | None:
    """How much space is left NOW, not how much there was at the last sync.

    The snapshot carries the free space from the moment it was written - and that tends to be at night. When the
    storage's capacity is entered by hand in the settings meanwhile, the estimate "the space runs out in X days"
    must be recomputed right away; waiting for the next sync would mean the entered value seemed to do nothing.

    `scanner` only here: it pulls in stats itself, so at the top it would make a cycle.
    """
    try:
        from .. import scanner

        now_free = scanner.free_space_now()
    except Exception:                     # noqa: BLE001
        # Finding out the space touches the disk and the settings - when it fails, the last known value from the
        # snapshot holds.
        return from_snapshot
    return now_free if now_free is not None else from_snapshot


def library_growth(days: Any = 90) -> dict[str, Any]:
    """Where the library is heading: how much it grew in the period and what follows from it.

    The estimate has two forms, because we know the free space only where the app sees the files:

    * if we know it, it answers "how long until it runs out";
    * otherwise it says how big the library will be in a year.

    Promising the first where only the second holds would be worse than staying silent. The comparison of periods shows
    no forecast, so it asks library_increase() alone (a disk's forecast can walk the disk's files).
    """
    result = library_increase(days)
    if not result["enough_data"]:
        return result
    # The same value for the row "free space" and for the estimate "the space runs out in": a capacity entered by hand
    # would otherwise show in the first, while the second kept counting with what was there at night.
    result["free_space"] = _free_space_now(result["free_space"])
    # A shrinking or standing library needs no estimate - and dividing by zero even less. But a disk can fill up
    # anyway (downloads, data outside Jellyfin), so the disks' forecast is asked in any case.
    if result["daily"] > 0:
        result["per_year"] = int(result["size"] + result["daily"] * 365)
        if result["free_space"]:
            result["days_left"] = int(result["free_space"] / result["daily"])
    return _all_disks(result, days)


def _all_disks(result: dict[str, Any], days: Any) -> dict[str, Any]:
    """"All" when Jellyscope knows the library's disks (the user, 23. 11. 2026, variant B).

    The free space is the sum of the disks (scanner.free_space_now) and "the space runs out in" the sum / the
    library's growth - the whole storage. Beside it `fills_first` names the disk whose space runs out first
    ({"name", "days_left", "free"}, with at least two disks and one of them filling): a full disk takes no file,
    however much space is left elsewhere. A single disk is the whole storage: its own forecast holds (the measured
    drop of free space catches downloads too), as before. Without the disks' snapshots nothing changes.
    """
    result["fills_first"] = None
    first_out = runs_out_first(days)
    if first_out is None:
        return result
    if first_out["disk_count"] == 1:
        # Measured, but not filling = no forecast, as on the Disks card.
        result["days_left"] = first_out["days_left"]
        if first_out["free"] is not None:
            result["free_space"] = first_out["free"]
        return result
    _without_unknown_disks(result, days)
    if first_out["days_left"] is not None:
        result["fills_first"] = {"name": first_out["name"], "days_left": first_out["days_left"],
                                 "free": first_out["free"]}
    return result


def _without_unknown_disks(result: dict[str, Any], days: Any) -> None:
    """"All"'s forecast without the files on disks whose free space is unknown (in place).

    The sum of free space leaves such a disk out (Jellyfin cannot measure it, old numbers, a cloud without a
    capacity), so the growth of its files must not shorten the forecast either: the known free space takes only
    the growth of the files on the known disks. A disk without a curve (too little data) takes nothing away.
    """
    unknown = [str(row["disk"]) for row in db.query_all(
        "SELECT disk, kind, free FROM library_disk_snapshot WHERE day = (SELECT MAX(day) FROM library_disk_snapshot)")
        if row["kind"] in DISK_KINDS and row["free"] is None]
    if not unknown or result.get("days_left") is None:
        return
    growths = [disk_growth(days, key) for key in unknown]
    daily = result["daily"] - sum(growth["daily"] for growth in growths if growth.get("enough_data"))
    result["days_left"] = int(result["free_space"] / daily) if result.get("free_space") and daily > 0 else None
