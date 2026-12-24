"""Free space on the disk (from the capacity or the disk under the app) and the library's daily snapshot.

Part of the package scanner (see jellyscope/scanner/__init__.py)."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

# `stats` and `formatting` because of the library's daily snapshot (write_snapshot). Neither pulls the scanner
# back, so no cycle comes up - unlike `tasks`, which is imported only inside a function for that reason.
from .. import content_kinds, db, formatting, probe, stats

log = logging.getLogger("jellyscope.scanner")


# ---------------------------------------------------------------------------
# How much space is left when Jellyfin does not say it (10.10 and older; a newer one breaks down the disks, disks.py)
# ---------------------------------------------------------------------------
#
# Two sources, in this order - and the page then says which one it was:
#
#   1. A capacity ENTERED BY HAND. When the library lies in a cloud or on shared storage, only the admin knows it.
#   2. THE DISK UNDER THE APP. It holds only when the data lie on the same machine - otherwise we measure a completely
#      foreign disk, and that was wrong.

CAPACITY_KEY = "library_capacity_bytes"      # entered by hand, in bytes
SOURCE_KEY = "free_space_source"              # manual / disk


def _free_from_capacity() -> int | None:
    """Free space from a capacity entered by hand: the capacity minus the library's size.

    It is an estimate and the page says so: it assumes nothing else lies on that storage. The admin knows a
    number nobody else knows, though - for a library in a cloud it is the only way to say anything.
    """
    capacity = db.get_int_setting(CAPACITY_KEY, 0, 10 ** 18, 0)
    if capacity <= 0:
        return None
    size = int(db.query_value(
        "SELECT COALESCE(SUM(COALESCE(size_bytes, 0)), 0) FROM items"
        " WHERE is_missing = 0", default=0) or 0)
    # Every file Jellyfin has, music too - the Library row counts it as Jellyfin data.
    size += sum(totals["size"] for totals in content_kinds.totals().values())
    return max(0, capacity - size)


def _note_source(source: str) -> None:
    """Where the number is from, for Settings - written only when it changes. The Library asks on every opening, and a
    page that writes stands and falls with whoever else writes: during a long import it was a 500 after fifteen seconds."""
    if db.get_setting(SOURCE_KEY, "") != source:
        db.set_setting(SOURCE_KEY, source)


def _library_free_space() -> int | None:
    """Free space where the library lies. None when we do not know it.

    For the order of the sources see the comment at the start of this section.
    """
    manual = _free_from_capacity()
    if manual is not None:
        _note_source("manual")
        return manual

    # `tasks` only here: it pulls the scanner itself, so at the top it would make a cycle.
    from .. import tasks

    path = str(db.query_value("SELECT path FROM items WHERE is_missing = 0 AND path IS NOT NULL AND path != ''"
                              " ORDER BY COALESCE(size_bytes, 0) DESC LIMIT 1", default=""))
    if not path:
        _note_source("")
        return None
    # The file's folder, not the file itself - `disk_usage` wants a directory.
    free = tasks.free_space(str(Path(probe.apply_path_mappings(path, db.get_json("path_mappings", []))).parent))
    _note_source("disk" if free is not None else "")
    return free


def write_snapshot(free_bytes: int | None = None) -> dict[str, Any] | None:
    """Store today's state of the library - one row a day.

    `free_bytes` is sent by whoever knows it better (disk_snapshots.write_daily_snapshots: the free space of
    the disks from the Disks card). Without it the sources described above hold.

    The same day is overwritten: the day's last known state holds, not the first. When something gets
    analysed or added during the day, the snapshot is to show it.

    The day is taken in the APP'S ZONE, so that the rows match what the charts show - not in UTC, where an
    evening sync would be written to tomorrow already.
    """
    # The same sums the end of the growth curve draws and the tile "Total size" shows - one function, so
    # those three numbers cannot drift apart. See stats.library_state().
    summary = stats.library_state()
    if not summary or not (summary.get("item_count") or summary.get("kinds")):
        return None          # an empty library (not even music): nothing to record

    day = datetime.now(formatting.zone()).strftime("%Y-%m-%d")
    row = {
        "day": day,
        "item_count": int(summary["item_count"] or 0),
        "movie_count": int(summary["movie_count"] or 0),
        "episode_count": int(summary["episode_count"] or 0),
        "size_bytes": int(summary["size_bytes"] or 0),
        "uhd": int(summary["uhd"] or 0),
        "hdr": int(summary["hdr"] or 0),
        "without_tech": int(summary["without_tech"] or 0),
        "free_space": free_bytes if free_bytes is not None else _library_free_space(),
        "written_at": db.utcnow(),
        # Parts by every content kind, zeros included (`size_bytes` above is the whole): a kind in
        # the JSON was measured, a missing one - or NULL, a snapshot written before kinds were
        # counted - is computed when read (stats/content_history.py).
        "kinds": json.dumps({kind.key: (summary.get("kinds") or {}).get(kind.key, {"items": 0, "size": 0})
                             for kind in content_kinds.KINDS}, sort_keys=True),
    }

    # The values are listed, not taken from `row.values()`: relying on the order of keys in a dict is a trap
    # that shows when a column is added by the numbers swapping places - and nobody notices.
    columns = ("day", "item_count", "movie_count", "episode_count", "size_bytes", "uhd", "hdr",
               "without_tech", "free_space", "written_at", "kinds")
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO library_snapshot
                (day, item_count, movie_count, episode_count, size_bytes, uhd, hdr,
                 without_tech, free_space, written_at, kinds)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT (day) DO UPDATE SET
                item_count     = excluded.item_count,
                movie_count       = excluded.movie_count,
                episode_count      = excluded.episode_count,
                size_bytes    = excluded.size_bytes,
                uhd         = excluded.uhd,
                hdr         = excluded.hdr,
                without_tech = excluded.without_tech,
                free_space = excluded.free_space,
                written_at   = excluded.written_at,
                kinds       = excluded.kinds
            """,
            tuple(row[name] for name in columns),
        )

    log.info("library snapshot %s: %s items, %s bytes",
             day, row["item_count"], row["size_bytes"])
    return row
