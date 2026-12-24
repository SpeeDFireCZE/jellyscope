"""Scheduled tasks.

Things that should happen by themselves, but must be possible to start by
hand too and to turn off completely, for example:

  * **sync**   - synchronising the library from Jellyfin; with the data source
                 'ffprobe' the file analysis follows right after it
  * **recent** - only newly added titles; quick, can run often
  * **backup** - a backup of the database into the chosen folder

All of them have the same shape, described by the class `Task`. Thanks to
that the scheduler is written once and adding another task is a matter of
five lines, not another copy of the whole loop.

## Why the file analysis is part of the synchronisation

It used to be a task of its own with its own tick box. It did more harm
than good:

  * that task **did not ask about the chosen data source**. When a person had
    "Jellyfin API only" in Data collection and the task stayed on, ffprobe
    started anyway and overwrote the details from Jellyfin - the exact
    opposite of what the user set.
  * and the other way round: with the source 'ffprobe' and the task off, the
    titles of a full synchronisation stayed without any technical data at
    all, because they are no longer taken from Jellyfin.

Two tick boxes thus quietly decided whether the library had data or nothing.
Now there is one tick box ("synchronise the library") and **how** it is done
follows from Data collection. The manual analysis stays where it was - in
Settings by the choice of the source.

## How the scheduling works

There is no cron here. One loop runs in the background, which **once a
minute** looks whether some task is due - and if so, starts it. For tasks
that run once in hours that is plenty, and nothing else has to be installed
for it.

A task can become due in two ways, and each suits something else:

  * **every day at a given time** (by default the library synchronisation, the
    backup) - tasks that should run at night, when nobody watches. Were they
    counted from the last run, every manual start would shift the whole
    schedule and the task would in time "turn" into the afternoon.
  * **every N minutes** (by default newly added titles) - there the exact time
    does not matter, the point is to ask often.

Each task is declared with one of them and carries the other too; since 28. 11.
2026 the administrator chooses per task (`is_daily`, `task_<key>_mode`). The log
rotation and the clearing out stay daily, the notifications every N minutes
(`switchable=False`). A task never runs twice at once: the scheduler and "Run
now" both start it through `run_guarded`.

The daily time is compared in the **local** time: whoever writes 3:30 means
half past three at home, not in UTC.

Each way asks about something else:

  * an interval task looks into `scan_log`, that is "when the task last
    ran" - whether the scheduler started it or a person.
  * a daily task looks at its own stamp `task_<key>_last_auto`, that is
    "when the scheduler last started it". A manual start is not written into
    it on purpose: when a person clicks "run now" at noon, the night run at
    3:30 should still happen.

Both survive a restart - one is in a table, the other in the settings.
"""

from __future__ import annotations

import asyncio
import functools
import glob
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta, UTC
from pathlib import Path
from typing import Any
from collections.abc import Awaitable, Callable, Iterator

from . import accounts, applog, db, formatting, i18n, purge, scanner, schema_names, web_sessions
from .config import BASE_DIR, load_config

log = logging.getLogger("jellyscope.tasks")


class BackupError(i18n.TranslatableError):
    """A backup or a restore that failed for a reason a person can act on (a key and its values)."""


class DamagedDatabase(BackupError):
    """The database file, or the backup of it, is not whole."""


# How often the scheduler wakes up and checks whether something is due.
TICK_SECONDS = 60

# Imports, backups and the clean-up take no task lock (a sync may run beside them), but a backup restored under
# one of them would get its writes, waiting for the database, after the restore. They count themselves here for
# their whole run (data_job), and the restore is refused while the count is not zero. A count, not a flag: two of
# them can run at once.
_data_jobs = 0
_data_jobs_guard = threading.Lock()


@contextmanager
def data_job() -> Iterator[None]:
    """Marks an import, a backup or the clean-up as running for the whole block - an error ends the mark too."""
    global _data_jobs
    with _data_jobs_guard:
        _data_jobs += 1
    try:
        yield
    finally:
        with _data_jobs_guard:
            _data_jobs -= 1


def data_job_running() -> bool:
    """Does an import, a backup or the clean-up run right now (in this process)?"""
    return _data_jobs > 0


@dataclass(frozen=True)
class Task:
    """The description of one scheduled task."""

    key: str                                   # 'sync' / 'recent' / 'backup'
    name: str                                  # what the user is shown
    description: str
    runner: Callable[[], Awaitable[dict[str, Any]]]
    log_kind: str                              # the name it is written under into scan_log

    # The schedule the task is declared with: daily (a key with the time "HH:MM") or an interval (a key with a count
    # of minutes). Since 28. 11. 2026 every task carries both - __post_init__ fills in the other one - and the
    # administrator chooses which holds (is_daily, `task_<key>_mode`); the declared one is the default.
    time_setting: str = ""
    default_time: str = ""
    interval_setting: str = ""
    default_minutes: int = 0
    # Fixed to the declared schedule, no choice on the page: the log rotation (turns the logs after N days) and the
    # clearing out (a backup before it deletes) daily, the notifications (the collector, the space, the summary's hour)
    # every N minutes.
    switchable: bool = True

    # When a manual start behaves differently than the scheduled one (Log
    # rotation: the scheduled one turns the logs only after the set count of
    # days, the manual one at once).
    manual_runner: Callable[[], Awaitable[dict[str, Any]]] | None = None
    # The date of the next real run, when it is not every day (Log rotation).
    next_run: Callable[[], date | None] | None = None

    # Daily until the administrator chooses otherwise: the kind the task was declared with (resolved in __post_init__
    # from the declared schedule; an init field, so dataclasses.replace carries it instead of recomputing it from the
    # time setting __post_init__ filled in - that turned an interval task daily).
    daily_by_default: bool | None = None

    def __post_init__(self) -> None:
        """Fills in the schedule the task was not declared with: an interval task gets a time (03:00), a daily one an
        interval (24 hours) - shown on the page when the administrator switches it."""
        setting = object.__setattr__    # a frozen dataclass
        if self.daily_by_default is None:
            setting(self, "daily_by_default", bool(self.time_setting))
        if not self.time_setting:
            setting(self, "time_setting", f"task_{self.key}_time")
            setting(self, "default_time", "03:00")
        if not self.interval_setting:
            # Not "task_<key>_minutes": db.DROPPED_SETTINGS deletes the backup's old one of that name at every start.
            setting(self, "interval_setting", f"task_{self.key}_interval")
            setting(self, "default_minutes", 24 * 60)

    @property
    def enabled_setting(self) -> str:
        return f"task_{self.key}_enabled"

    @property
    def mode_setting(self) -> str:
        """The chosen schedule: "daily" or "interval"; unstored = the declared one (daily_by_default)."""
        return f"task_{self.key}_mode"


def _recorded(kind: str) -> Callable[[Callable[[], Awaitable[scanner.Outcome]]], Callable[[], Awaitable[dict[str, Any]]]]:
    """A task's work under its record in the task log, see scanner.run_recorded."""
    def wrap(work: Callable[[], Awaitable[scanner.Outcome]]) -> Callable[[], Awaitable[dict[str, Any]]]:
        @functools.wraps(work)
        async def run() -> dict[str, Any]:
            return await scanner.run_recorded(kind, work)
        return run
    return wrap


async def _run_sync() -> dict[str, Any]:
    """The library synchronisation - and with the source 'ffprobe' the measuring right away.

    The order is given: first it must be known that a title exists and where
    its file lies, only then it can be measured. The analysis goes only over
    those that have no data yet (`only_missing`), so after the first run it is
    short - and when there is nothing to measure, it ends with a message and
    does nothing.

    The analysis comes AFTER the synchronisation, not inside it: both take the
    same lock, so inside they would block each other. For the same reason the
    quick synchronisation does it this way too, see scanner.sync_recent().
    """
    result = await scanner.sync_library()

    if result.get("status") != "ok":
        # An unfinished synchronisation (an error, or stopped on request) -
        # measuring an incomplete list makes no sense and with "stopped" it
        # would besides go against what the person wanted.
        return result

    if db.get_setting("tech_source") != "ffprobe":
        return result
    if scanner.stopped_late():
        return {**result, "status": "stopped"}

    tech = await scanner.run_tech_scan(only_missing=True)
    result["tech"] = tech
    if tech.get("ok"):
        log.info("sync: measured %s files", tech["ok"])
    return result


async def _run_recent() -> dict[str, Any]:
    # Expired sign-in sessions go with the most frequent task that is on by default (and at start).
    await asyncio.to_thread(web_sessions.clean_up)
    # The task determines the boundary itself from the last known title -
    # see scanner.sync_recent().
    return await scanner.sync_recent()


async def _run_backup() -> dict[str, Any]:
    return await backup_database()


async def _run_purge() -> dict[str, Any]:
    """The clean-up task (see _purge_run); no restore beside it."""
    with data_job():
        return await _purge_run()


@_recorded("purge")
async def _purge_run() -> scanner.Outcome:
    """Clears out the history older than the set boundary.

    The task runs only when it is on - the scheduler watches that. Still we
    ask here again: `purge.enabled()` is the only gate before deleting data
    and the task can be started by hand with a button too.
    """
    if not purge.enabled():
        return "ok", "Clearing out is switched off, nothing was deleted.", {}

    # A backup only when something will be deleted: copying 5 GB every night
    # for zero deleted rows would be work that protects nobody.
    if (await asyncio.to_thread(purge.overview))["leaving"]:
        backup = await backup_before_delete()
        if backup.get("status") != "ok":
            message = i18n.Message("Nothing is deleted without a backup: {reason}",
                                   reason=backup.get("reason") or i18n.Message("the backup failed"))
            log.warning("clean-up stopped: %s", message)
            return "error", message, {}

    result = await asyncio.to_thread(purge.delete_old)
    deleted = result["deleted"]
    # Days are at least purge.MIN_DAYS (30), so one form of the word serves.
    message = (i18n.Message("Cleared out {n} playbacks older than {days} days.", n=deleted, days=result["days"]) if deleted else
               i18n.Message("Nothing here is older than {days} days.", days=result["days"]))
    return "ok", message, {"total": deleted, "ok": deleted}


@_recorded("updates")
async def _run_updates() -> scanner.Outcome:
    """Asks GitHub whether a newer release came out."""
    from . import updates

    result = await updates.check()
    if result.get("status") == "error":
        return "error", result.get("message") or "The check failed.", {}
    if result.get("is_newer"):
        return "ok", i18n.Message("Version {version} is available.", version=result.get("found_one") or "?"), {}
    return "ok", "You are running the latest release.", {}


def rotation_days() -> int:
    """After how many days the logs turn (Tasks → Logs)."""
    return db.get_int_setting(applog.DAYS_KEY, 1, applog.MAX_DAYS, applog.DEFAULT_DAYS)


def rotation_count() -> int:
    """How many old logs are kept (Tasks → Logs)."""
    return db.get_int_setting(applog.COUNT_KEY, 1, applog.MAX_COUNT,
                              applog.DEFAULT_COUNT)


def _last_rotation() -> date | None:
    try:
        return date.fromisoformat(db.get_setting(applog.LAST_ROTATION_KEY, "").strip())
    except ValueError:
        return None


def next_rotation() -> date | None:
    """When the logs turn next time. None = at the task's nearest time."""
    last = _last_rotation()
    return last + timedelta(days=rotation_days()) if last else None


@_recorded("logrotate")
async def _rotate_logs() -> scanner.Outcome:
    """Turns the application and API logs at once - the manual "Run now" too."""
    count = rotation_count()
    result = await asyncio.to_thread(applog.rotate, count)
    await asyncio.to_thread(db.set_setting, applog.LAST_ROTATION_KEY, date.today().isoformat())
    files = ", ".join(result["rotated"]) or "-"
    message = i18n.Message("Rotated: {files}. {count} old logs are kept.", files=files, count=count)
    if result["errors"]:
        message = i18n.join_messages([message, "; ".join(result["errors"])])
        log.warning("log rotation: %s", "; ".join(result["errors"]))
    log.info("log rotation: %s", files)
    return "error" if result["errors"] and not result["rotated"] else "ok", message, {}


async def _run_logrotate() -> dict[str, Any]:
    """The scheduled rotation: daily at the set time, but it turns only after N days.

    The day is counted by the calendar from the last rotation (a manual one
    too), so it always turns at the task's time - not at the moment somebody
    once clicked.
    """
    upcoming = next_rotation()
    if upcoming is not None and date.today() < upcoming:
        return {"status": "ok", "skipped": True}
    return await _rotate_logs()


@_recorded("notifications")
async def _run_notifications() -> scanner.Outcome:
    """Goes through the watched things and sends what is needed.

    An interval task, not a daily one: when the collector stops collecting, it
    should be known today, not tomorrow morning. All the work and the
    protection against repeating is in notifications.check().
    """
    from . import notifications

    return await notifications.check()


@_recorded("arr")
async def _run_arr() -> scanner.Outcome:
    """Pulls the new history from all connected *Arr apps (arr.registry.synchronize_all - the synchronisation of one
    app is started by the "Sync now" button in Settings → *Arr too)."""
    from .arr import registry  # only here: the apps pull in the httpx client and its settings

    if not registry.connected():
        return "ok", "No *Arr app is connected.", {}
    results = await registry.synchronize_all()
    parts, failed = [], 0
    for app, result in results.items():
        name = registry.APPS[app].name
        if result.get("running"):
            # The "Sync now" button and the task met: it is pulling already.
            parts.append(i18n.Message("{name}: sync already running", name=name))
        elif "error" in result:
            failed += 1
            parts.append(i18n.Message("{name}: error - {error}", name=name, error=result["error"]))
        else:
            parts.append(i18n.Message("{name}: {n} new records", name=name, n=result["new_count"]))
    return ("error" if failed else "ok", i18n.join_messages(parts, "; "),
            {"total": len(results), "ok": len(results) - failed, "failed": failed})


@_recorded("seerr")
async def _run_seerr() -> scanner.Outcome:
    """Pulls all requests from Seerr (seerr.synchronize - the "Sync now" button in Settings → Seerr starts it too)."""
    from . import seerr  # only here: seerr pulls in the httpx client and its settings

    if not seerr.is_connected():
        return "ok", "Seerr is not connected.", {}
    try:
        result = await seerr.synchronize()
    except seerr.SeerrError as error:
        return _unless_running(error, seerr.sync.ALREADY_RUNNING)
    return "ok", i18n.Message("{n} requests added, {total} in Seerr, {deleted} deleted.", n=result["new_count"],
                              total=result["total"], deleted=result["deleted_count"]), {"total": result["total"]}


def _unless_running(error: i18n.TranslatableError, already_running: str) -> scanner.Outcome:
    """A sync that ended with an error - or only met the "Sync now" button, which is pulling already."""
    return "ok" if error.template == already_running else "error", error, {}


@_recorded("music")
async def _run_music() -> scanner.Outcome:
    """Pulls the artists, albums and tracks of Jellyfin's music libraries (music.synchronize)."""
    from . import music  # only here: music pulls in the Jellyfin client

    try:
        result = await music.synchronize()
    except music.MusicError as error:
        return _unless_running(error, music.ALREADY_RUNNING)
    if not result.get("library_count"):
        return "ok", "Jellyfin has no music library.", {}
    return "ok", i18n.Message("Music: new items {n}; read artists {artists}, albums {albums}, tracks {tracks}.",
                              n=result["new_count"], artists=result["artist_count"], albums=result["album_count"],
                              tracks=result["track_count"]), {"total": result["track_count"]}


@_recorded("books")
async def _run_books() -> scanner.Outcome:
    """Pulls the e-books and audiobooks of Jellyfin's books libraries (books.synchronize)."""
    from . import books  # only here: books pulls in the Jellyfin client

    try:
        result = await books.synchronize()
    except books.BooksError as error:
        return _unless_running(error, books.ALREADY_RUNNING)
    if not result.get("library_count"):
        return "ok", "Jellyfin has no books library.", {}
    return ("ok", i18n.Message("Books: new items {n}; read items {items}.", n=result["new_count"], items=result["item_count"]),
            {"total": result["item_count"]})


@_recorded("tidy")
async def _run_tidy() -> scanner.Outcome:
    """Tidying the data in the background: importers.tidy_data() - the button in Settings starts the same function, so
    the manual and the automatic run cannot part ways. Here the result is only translated into a sentence."""
    from . import importers  # only here - importers pull in scanner and tasks

    result = await importers.tidy_data()
    if not result["parts"]:
        return "ok", "There was nothing to tidy, the history is in order.", {}
    message = i18n.join_messages([i18n.Message(template, **values) for template, values in result["parts"]], ", ")
    if result["left"]:
        message = i18n.join_messages([message, i18n.Message("{n} records remain unassigned.", n=result["left"])], ". ")
    return "ok", message, {}


TASKS: dict[str, Task] = {
    task.key: task
    for task in [
        Task(
            key="sync",
            name="Library sync",
            description=(
                "Downloads the list of users, libraries and titles from "
                "Jellyfin. When ffprobe is picked in Data collection, an "
                "analysis of files without technical data follows."
            ),
            time_setting="library_sync_time",
            default_time="03:30",
            runner=_run_sync,
            log_kind="library",
        ),
        Task(
            key="recent",
            name="Recently added titles",
            description=(
                "Downloads only titles that are not in the library yet, by the date of "
                "the last one added. It barely touches Jellyfin, so the full sync can run far "
                "less often. With ffprobe as the data source it also measures the new files "
                "right away, so they do not wait for the next analysis."
            ),
            interval_setting="recent_sync_minutes",
            default_minutes=15,
            runner=_run_recent,
            log_kind="recent",
        ),
        Task(
            key="tidy",
            name="Data tidy-up",
            description=(
                "Puts both the history and the library straight: asks Jellyfin about records that lead nowhere, "
                "links them by name and episode number, merges duplicates, aligns names and brings back from the "
                "archive the episodes that are in the library again (typically after a file was replaced). It "
                "deletes nothing, it only repairs the links."
            ),
            time_setting="task_tidy_time",
            default_time="04:00",
            runner=_run_tidy,
            log_kind="tidy",
        ),
        Task(
            key="notifications",
            name="Notifications",
            description=(
                "Checks that the collector is collecting, that no disk is filling up and that the last backup "
                "was made, and on the chosen day sends the weekly summary. A message goes out on change only. A "
                "watchdog that keeps talking gets muted, and then the message that mattered is missed. Where it "
                "sends and what it watches is in Notifications."
            ),
            interval_setting="notifications_minutes",
            default_minutes=15,
            runner=_run_notifications,
            log_kind="notifications",
            # Every N minutes only (28. 11. 2026, the owner: the weekly summary keeps its own fixed day and time): it
            # watches the collector and the free space, and a run once a day would miss the summary's hour for good.
            switchable=False,
        ),
        Task(
            key="arr",
            name="*Arr sync",
            description=(
                "Downloads new history from Sonarr, Radarr, Lidarr and Readarr: what was grabbed, from where, what was imported into "
                "the library and what was replaced by a better version. From Bazarr the subtitle history, from Prowlarr "
                "the queries to indexers and the grabbed releases. The whole history the first time, then only what is new. "
                "Apps are connected in Settings → *Arr; until one is connected, the task does nothing."
            ),
            interval_setting="arr_sync_minutes",
            default_minutes=60,
            runner=_run_arr,
            log_kind="arr",
        ),
        Task(
            key="seerr",
            name="Seerr sync",
            description=(
                "Downloads all movie and show requests from Seerr: who asked for what and when, how "
                "the request was handled and when the title reached the library. Jellyscope keeps a "
                "request deleted in Seerr. Seerr is connected in Settings → Seerr; until then the task does nothing."
            ),
            interval_setting="seerr_sync_minutes",
            default_minutes=60,
            runner=_run_seerr,
            log_kind="seerr",
        ),
        Task(
            key="music",
            name="Music sync",
            description=(
                "Downloads artists, albums and tracks from Jellyfin's music libraries: format, size, length and "
                "genres. Each run reads only what was added; once a day it goes through everything and notices what "
                "disappeared. Without a music library in Jellyfin it does nothing."
            ),
            interval_setting="music_sync_minutes",
            default_minutes=60,
            runner=_run_music,
            log_kind="music",
        ),
        Task(
            key="books_sync",
            name="Books sync",
            description=(
                "Downloads e-books and audiobooks from Jellyfin's books libraries: author, format, size and "
                "length. Each run reads only what was added; once a day it goes through everything and notices "
                "what disappeared. Without a books library in Jellyfin it does nothing."
            ),
            interval_setting="books_sync_minutes",
            default_minutes=60,
            runner=_run_books,
            log_kind="books",
        ),
        Task(
            key="updates",
            name="Check for updates",
            description=(
                "Asks GitHub whether a newer release is out. It installs nothing, it only tells "
                "you. It is the only connection anywhere other than Jellyfin, which is why it is off "
                "by default."
            ),
            time_setting="task_updates_time",
            default_time="05:00",
            runner=_run_updates,
            log_kind="updates",
        ),
        Task(
            key="purge",
            name="Clearing out the history",
            description=(
                "Deletes playbacks older than the limit that is set. It is off by default and has to be "
                "switched on by hand, together with how much history is kept. Playback that is "
                "running is not deleted, so the collector does not lose a session it has "
                "half-written. A database backup is taken first; without it nothing is deleted."
            ),
            time_setting="task_purge_time",
            default_time="04:45",
            runner=_run_purge,
            log_kind="purge",
            # Daily only (28. 11. 2026, the owner's choice): it makes a full backup before it deletes, and on an
            # interval those would push the kept backups - the safety net - from a week down to hours.
            switchable=False,
        ),
        Task(
            key="logrotate",
            name="Log rotation",
            description=(
                "Puts the application log and the API log aside and starts new ones. How often that "
                "happens and how many old logs stay is under Logs below. Older ones are deleted; until "
                "then they can be downloaded in Settings → Log."
            ),
            time_setting="task_logrotate_time",
            default_time="00:05",
            runner=_run_logrotate,
            manual_runner=_rotate_logs,
            next_run=next_rotation,
            log_kind="logrotate",
            switchable=False,
        ),
        Task(
            key="backup",
            name="Database backup",
            description="Saves a copy of the database into the chosen folder and deletes surplus older backups.",
            time_setting="task_backup_time",
            default_time="04:30",
            runner=_run_backup,
            log_kind="backup",
        ),
    ]
}


# ---------------------------------------------------------------------------
# Database backup
# ---------------------------------------------------------------------------

# A suffix in the name of a backup made before deleting - so it is told apart
# from the night ones in the folder. It stays between "jellyscope-" and ".db",
# so the cleanup and the restore take it like any other.
BACKUP_BEFORE_DELETE = "before-delete"
# The same backup made before 1.9.0: still in the folder, it keeps its own queue too (the night ones must not lose
# their places to it). Known for good - old files stay on the disk.
OLD_BACKUP_BEFORE_DELETE = "pred-mazanim"
# The backup of the current state a restore makes before it overwrites the database.
BACKUP_BEFORE_RESTORE = "before-restore"
# The backup jellyscope.conversion makes before it renames the database: the way back to 1.8.x. Out of the
# usual pruning (backup_keep would push it out in a week), deleted after CONVERSION_BACKUP_DAYS days.
BACKUP_BEFORE_CONVERSION = "before-conversion"
CONVERSION_BACKUP_DAYS = 30


def backup_folder(reason: str = "") -> str:
    """Where backups go. Empty = nowhere (and that is an error for a regular backup).

    The backup before deleting has a fallback folder beside the database:
    deleting must not depend on whether somebody filled in a path - either a
    backup is made, or nothing is deleted.
    """
    target = db.get_setting("backup_path", "").strip()
    if not target and reason:
        target = str(fallback_backup_folder())
    return target


def folder_problem(target: str) -> i18n.Message | None:
    """Why backups cannot go into this folder, or None: it is made as a backup would make it, and a file is tried in it."""
    try:
        Path(target).mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as error:              # ValueError: a zero byte in the text
        return i18n.Message("The folder cannot be created: {error}", error=error)
    try:
        with tempfile.TemporaryFile(dir=target):
            return None
    except OSError as error:
        return i18n.Message("The folder cannot be written to: {error}", error=error)


def fallback_backup_folder() -> Path:
    """Where the backup before deleting goes when no folder is set: data/backups beside the application - or
    data/zalohy, the folder of an installation from before 1.9.0, while it exists."""
    old = BASE_DIR / "data" / "zalohy"
    return old if old.is_dir() else BASE_DIR / "data" / "backups"


def shown_folder(path: Path) -> str:
    """A folder as Settings shows it: relative to the application when it lies in it (data/backups)."""
    try:
        return path.relative_to(BASE_DIR).as_posix()
    except ValueError:
        return str(path)


async def backup_before_delete() -> dict[str, Any]:
    """The backup without which nothing is deleted.

    It is called before the night clearing out and before forgetting a viewer
    by hand. Whoever set the boundary wrong or clicked the wrong name has
    somewhere to go back to. The caller should look at `status`: anything but
    "ok" means do not delete and say why.
    """
    return await backup_database(reason=BACKUP_BEFORE_DELETE)


async def backup_database(reason: str = "") -> dict[str, Any]:
    """Stores a copy of the database into the folder from the settings (see _write_backup); no restore beside it."""
    with data_job():
        return await _write_backup(reason)


async def _write_backup(reason: str) -> dict[str, Any]:
    """Stores a copy of the database into the folder from the settings.

    Each database is backed up by its own tool - SQLite by the built-in
    function `backup()`, PostgreSQL by the program `pg_dump`. Both take a
    consistent snapshot while running, which plain copying of the file cannot.

    `reason` is appended to the file's name (the backup before deleting) and
    allows a fallback folder when none is set - see backup_folder().
    """
    # A backup made for a reason (before deleting, restoring, converting) has a record of its own kind: under
    # "backup" it reset the regular backup's interval. The record comes first, so a backup without a folder leaves a
    # failed one - without it the page said "never" and an interval task tried again every minute.
    scan_id = await asyncio.to_thread(scanner.start_task_log, f"backup-{reason}" if reason else "backup")
    target = backup_folder(reason)
    if not target:
        failure = i18n.Message("No folder for backups is set.")
        await asyncio.to_thread(scanner.finish_task_log, scan_id, "error", message=failure)
        return {"status": "error", "message": failure.translated(), "reason": failure}

    # All the work on the folder in a thread: it may be a share that wakes up for ten seconds or does not answer at
    # all, and on the event loop no page and no snapshot of the collector went through meanwhile.
    def work() -> tuple[Path, int, int]:
        made = make_backup(Path(target), reason)
        return made, made.stat().st_size, _prune_backups(Path(target))

    try:
        destination, size, removed = await asyncio.to_thread(work)
    except Exception as exc:  # noqa: BLE001
        log.exception("the backup failed")
        await asyncio.to_thread(scanner.finish_task_log, scan_id, "error", message=exc)
        failure = i18n.Message("The backup failed: {error}", error=exc)
        return {"status": "error", "message": failure.translated(), "reason": failure}

    written = f"{destination.name} ({size / 1024 / 1024:.1f} MB)"
    await asyncio.to_thread(
        scanner.finish_task_log, scan_id, "done", total=1, ok=1,
        message=(i18n.Message("{file}, older ones deleted: {removed}", file=written, removed=removed) if removed else written))
    return {"status": "ok", "file": str(destination), "size": size, "removed": removed}


def make_backup(folder: Path, reason: str = "") -> Path:
    """One backup of the database into `folder` - checked, whole and its owner's only. Returns the file.

    Each database is backed up its own way: SQLite has backing up built in, PostgreSQL has its own tool pg_dump.
    """
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError("The folder cannot be created: {error}", error=exc) from exc
    config = db.database_config()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    destination = _free_name(folder, f"jellyscope-{stamp}" + (f"-{reason}" if reason else ""),
                             ".sql" if config.is_postgres else ".db")
    _write_whole(lambda path: (_dump_postgres(config, path) if config.is_postgres
                               else _backup_sqlite(config, path, check=reason != BACKUP_BEFORE_RESTORE)), destination)
    return destination


def _free_name(folder: Path, name: str, suffix: str) -> Path:
    """The first free name: name, name-2, name-3… - taken at once by an empty private .partial.

    The stamp has seconds. Two backups in the same second (forgetting twice in a row) would otherwise write into the
    same file - and the first one is exactly the one a person will want to go back to. A backup is the whole database
    (the accounts' password hashes, the apps' keys), so it is born for its owner only. On Windows the folder's rights
    hold.
    """
    number = 1
    while True:
        target = folder / (f"{name}{suffix}" if number == 1 else f"{name}-{number}{suffix}")
        number += 1
        if target.exists():
            continue
        try:
            os.close(os.open(_partial(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            continue
        return target


def _partial(destination: Path) -> Path:
    """The temporary name a backup is written under until it is whole."""
    return destination.with_name(destination.name + ".partial")


def narrow_private_files() -> int:
    """At the start: what holds secrets and exists from before is made its owner's only. Returns how many paths.

    The launchers set umask 077, so whatever the app creates is its owner's only - but an installation from before
    kept its database (the apps' keys and passwords readably, the accounts' password hashes) with its -wal and
    -shm, the logs and the backups readable to every account on the machine (644). Files get 600, their folders in
    data/ 700; a backup folder of the administrator's own outside data/ keeps its rights (it may be shared on
    purpose), its backups are narrowed. Only the rights change - nothing is rewritten, moved or opened; only what
    the process owns; only what really lies in data/ (a folder in it that is a link out is not followed), apart
    from the database and the backup folder set by the administrator; a failure is logged and skipped, the start
    goes on as before. Windows has no such rights - the folder's access holds there.
    """
    if os.name == "nt":
        return 0
    outcomes: list[str] = []
    try:
        data = (BASE_DIR / "data").resolve()
        files, folders, configured = _private_paths(data)
        for path in files + folders:
            outcomes.append(_narrow(path, data, path in configured))
    except Exception as exc:  # noqa: BLE001 - the start must go on whatever happens here
        log.warning("the rights of the data files could not be narrowed: %s", exc)
    if outcomes.count("ignored"):
        log.warning("the file system ignores the rights: %s data files and folders stay readable to other accounts",
                    outcomes.count("ignored"))
    return outcomes.count("narrowed")


def _private_paths(data: Path) -> tuple[list[Path], list[Path], set[Path]]:
    """The files with secrets and the folders in data/ that hold them (narrow_private_files); missing ones too.

    The third: the files set by the administrator (the database, the backups in the backup folder of Settings),
    narrowed also when they lie outside data/.
    """
    files = [BASE_DIR / "data" / "secret_key", BASE_DIR / "data" / "database.json"]
    configured: set[Path] = set()
    database = db.database_config()
    if not database.is_postgres:
        path = BASE_DIR / database.path
        configured |= {path.with_name(path.name + suffix) for suffix in ("", "-wal", "-shm", "-journal")}
    update_backups = BASE_DIR / "data" / "before-update"       # deploy/update.sh's copies of the database
    folders = [BASE_DIR / "data", applog.log_dir(), update_backups]
    files += _entries(applog.log_dir(), "*") + _entries(update_backups, "*")
    target = db.get_setting("backup_path", "").strip()
    for folder in _backup_folders():
        backups = _backup_files(folder)
        if target and folder == Path(target):
            configured |= set(backups)
        else:
            files += backups
        if folder.resolve().is_relative_to(data):
            folders.append(folder)
    return files + sorted(configured), folders, configured


def _backup_folders() -> list[Path]:
    """Every folder with backups: the one set in Settings and the fallback one (the copies made before deleting go there
    while none is set)."""
    return list(dict.fromkeys(Path(folder) for folder in (db.get_setting("backup_path", "").strip(), fallback_backup_folder()) if folder))


def _backup_files(folder: Path) -> list[Path]:
    """The backups in a folder, of either database; none when the folder cannot be read."""
    return _entries(folder, "jellyscope-*.db") + _entries(folder, "jellyscope-*.sql")


def _entries(folder: Path, pattern: str) -> list[Path]:
    """What lies in a folder under a pattern, folders left out; nothing when the folder cannot be read."""
    try:
        return [path for path in folder.glob(pattern) if not path.is_dir()]
    except OSError:
        return []


def _narrow(path: Path, data: Path, configured: bool = False) -> str:
    """Takes the group's and the others' rights off one path the process owns.

    Only a path that really lies in data/ - a configured one anywhere, unless it is itself a link out. Returns
    "narrowed", "ignored" (chmod went through and the rights stayed: a file system without them, CIFS or drvfs)
    or "" (left as it was).
    """
    try:
        if not path.resolve().is_relative_to(data) and (path.is_symlink() or not configured):
            return ""
        found = path.stat()
        if found.st_uid != os.geteuid() or not found.st_mode & 0o077:
            return ""
        path.chmod(found.st_mode & 0o700)
        return "ignored" if path.stat().st_mode & 0o077 else "narrowed"
    except FileNotFoundError:
        return ""
    except (OSError, RuntimeError) as exc:
        log.warning("the rights of %s could not be narrowed: %s", path, exc)
        return ""


def remove_partial_backups() -> int:
    """At the start: deletes the backups a previous process left half-written (*.partial). Returns how many.

    `_write_whole` deletes its temporary file when the write fails, but a process that ends in the middle of it
    (a restart through execv, a stopped container, a crash) gets no exception: the file stayed for good - the size
    of the database each time, seen by neither Settings nor the pruning. Called before anything writes a backup.
    """
    return sum(_deleted(leftover) for folder in _backup_folders() for leftover in _entries(folder, "jellyscope-*.partial"))


def _deleted(backup: Path) -> bool:
    """Deletes a backup's file. Returns whether it worked; a failure is in the log."""
    try:
        backup.unlink()
    except OSError as exc:
        log.warning("backup %s could not be deleted: %s", backup.name, exc)
        return False
    return True


def _write_whole(write: Callable[[Path], None], destination: Path) -> None:
    """Writes a backup by `write` under a temporary name and gives it its own only when it is whole.

    A backup that fails half-way (a full disk, PostgreSQL gone in the middle of the export) must not stay
    with a backup's name: Settings would offer it for a restore and the pruning would count it, pushing
    out the good ones.
    """
    partial = _partial(destination)
    try:
        write(partial)
        partial.replace(destination)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def _backup_sqlite(config: Any, destination: Path, check: bool = True) -> None:
    """A SQLite backup through the built-in function `backup()`. check=False: the state before a restore is kept as it
    is - it is exactly a damaged database a person restores over.

    Not plain copying of the file: when the database is being written to just
    then, a copy of the bytes can catch an unfinished transaction and a damaged
    file comes about. The built-in backup makes a consistent snapshot even
    while running.
    """
    source = sqlite3.connect(BASE_DIR / config.path)
    try:
        target = sqlite3.connect(destination)
        try:
            source.backup(target)
        finally:
            target.close()
        # A page copied is not a page read: a damaged database gives a damaged copy without a word, and in a week the
        # rotation would have only such copies left.
        if check:
            copy = _as_it_lies(destination)
            try:
                damage = _damage(copy)
            finally:
                copy.close()
            if damage:
                raise DamagedDatabase("The database file is damaged: {detail}" if _damage(source) else
                                      "The backup is damaged: {detail}", detail=damage)
    finally:
        source.close()


def _as_it_lies(path: Path) -> sqlite3.Connection:
    """A backup opened as immutable: read-only, without locks and without the journal files a WAL database leaves beside
    it - those need shared memory, which a network share may not have. By an encoded URI: a # or ? in the folder's name
    would end the path."""
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


# What quick_check says of a value that does not fit its column. The file is whole then and the row is copied as it is.
_NOT_DAMAGE = re.compile(r"\S+ value in |CHECK constraint failed in ")


def _damage(conn: sqlite3.Connection) -> str:
    """What SQLite's own check finds broken in a database file (it leaves out the content of the indexes). "" = whole."""
    try:
        found = [str(row[0]) for row in conn.execute("PRAGMA quick_check")]
    except sqlite3.DatabaseError as error:
        if not db.is_damaged(error):
            raise                                # a share that stopped answering says nothing about the file
        found = [str(error)]
    return "; ".join(" ".join(line.split()) for line in found if line != "ok" and not _NOT_DAMAGE.match(line))[:300]


# Where PostgreSQL's client tools lie on the single systems.
#
# On Debian and Ubuntu they can be installed **side by side in more
# versions** and in PATH there is usually the oldest one. Exactly that is why
# it happens that on Ubuntu 20.04 (client 12) a backup of server 17 fails with
# the message "aborting because of server version mismatch": pg_dump can back
# up a server of the same or an older version, never a newer one.
PG_BIN_PATTERNS = (
    "/usr/lib/postgresql/*/bin/pg_dump",     # Debian, Ubuntu
    "/usr/pgsql-*/bin/pg_dump",              # RHEL, Rocky, Alma
    "/opt/homebrew/opt/postgresql@*/bin/pg_dump",
    "/usr/local/opt/postgresql@*/bin/pg_dump",
)


def _tool_version(path: str) -> int:
    """The major version number of pg_dump. Returns 0 when it cannot be found out."""
    try:
        result = subprocess.run([path, "--version"], capture_output=True,
                                timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return 0
    text = result.stdout.decode("utf-8", errors="replace")
    match = re.search(r"(\d+)(?:\.\d+)?", text)
    return int(match.group(1)) if match else 0


def available_pg_dumps(configured_path: str = "") -> list[tuple[int, str]]:
    """All pg_dump there are on the machine - from the newest.

    A path set by hand takes precedence over everything else; whoever fills it
    in knows what they want.
    """
    found: dict[str, int] = {}

    if configured_path:
        path = Path(configured_path)
        if os.path.isdir(path):
            path = path / "pg_dump"
        if os.path.isfile(path):
            return [(_tool_version(str(path)), str(path))]

    on_path = shutil.which("pg_dump")
    if on_path:
        found[on_path] = _tool_version(on_path)

    for pattern in PG_BIN_PATTERNS:
        for hit in glob.glob(pattern):
            if hit not in found and os.access(hit, os.X_OK):
                found[hit] = _tool_version(hit)

    return sorted(((version, path) for path, version in found.items()),
                  reverse=True)


def server_version() -> int:
    """The major version of the PostgreSQL server. 0 = we do not know (or it is SQLite)."""
    try:
        number = db.query_value("SHOW server_version_num", default=0)
        return int(number) // 10000 if number else 0
    except Exception:  # noqa: BLE001
        return 0


def _choose_pg_dump() -> str:
    """Chooses a pg_dump this server can manage - or gives advice."""
    candidates = available_pg_dumps(db.get_setting("pg_dump_path", "").strip())
    server = server_version()

    if not candidates:
        raise BackupError(
            "pg_dump could not be found. It is part of PostgreSQL's client tools - install them, or back up "
            "the database your own way and switch this task off.")

    # The closest that is enough for the server: a newer pg_dump writes what an older server does not know, and the
    # backup could not be put back. When we do not know the server's version, the newest is the best guess.
    enough = [path for version, path in candidates if version >= server]
    if enough:
        return enough[-1] if server else enough[0]

    best, where = candidates[0]
    raise BackupError(
        "The installed pg_dump is version {installed}, but the server has version {server}. pg_dump can back "
        "up only a server of the same or an older version. Install the client {server} - on Debian and "
        "Ubuntu:\n    sudo apt install -y postgresql-client-{server}\n(it needs the PGDG repository: "
        "https://www.postgresql.org/download/)\nInstalled versions: {versions}. The path to the right "
        "pg_dump can also be filled in in Settings → Tasks.",
        installed=best, server=server, versions=", ".join(f"{v} ({c})" for v, c in candidates))


# The tables a backup is made of - all from the schema, in the order they can
# be filled in (the list is in db.TABLES, the database conversion shares it).
# A restore deletes them in the reverse order.
BACKED_UP_TABLES = db.TABLES


def _sql_value(value: Any) -> str:
    """One value written so that PostgreSQL takes it back.

    Strings are closed in apostrophes and an apostrophe inside is doubled -
    that is the standard notation and with the default
    `standard_conforming_strings` (on since version 9.1) it holds for
    backslashes too, which thus stay an ordinary character. Nothing but texts,
    numbers and NULL is in our schema.

    A text with a carriage return goes as an escape string (E'…\r…'): a restore
    that reads the file as text - the one of 1.8.x does - turns a bare \r and
    \r\n into \n (error pages of nginx in the task log end their lines with
    \r\n). In E'' a backslash is an escape, so it is doubled there.
    """
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    # PostgreSQL does not take the NUL character in a text even in a string - we drop it.
    text = str(value).replace("\x00", "")
    if "\r" in text:
        return "E'" + text.replace("\\", "\\\\").replace("'", "''").replace("\r", "\\r") + "'"
    return "'" + text.replace("'", "''") + "'"


def _export_parts(source: Path, size: int = 4_000_000) -> Iterator[str]:
    """An own export in parts of about `size` characters, each of whole statements - all of them run in one
    transaction. As one text and one query it took the application three times its size of memory and the server
    ten times.

    Line ends are read as they are (a text-mode read turns \r into \n - an export of 1.8.x and one before 1.9.0 have
    bare carriage returns in their texts). An older export made on Windows is the exception: text mode wrote every \n
    as \r\n there, inside a text too, so its header line ends with \r\n. It is read with universal newlines - kept as
    it is, every line feed of a text would come back as \r\n. (Our writers write \n on every system now.)

    A statement ends with ";" at the end of a line outside a text; an apostrophe in a text is doubled (_sql_value),
    so outside one their count is even. The schema before the first row goes as one part: its comments have single
    apostrophes.
    """
    with source.open("rb") as file:
        windows = file.readline().endswith(b"\r\n")
    with source.open(encoding="utf-8", newline=None if windows else "") as file:
        part: list[str] = []
        length = quotes = 0
        rows = False
        for line in file:
            rows = rows or line.startswith("INSERT INTO ")
            part.append(line)
            length += len(line)
            quotes += line.count("'") if rows else 0
            if rows and length >= size and quotes % 2 == 0 and line.endswith(";\n"):
                yield "".join(part)
                part, length = [], 0
        yield "".join(part)


def _table_rows(conn: Any, table: str) -> Iterator[dict[str, Any]]:
    """The rows of a table one by one. On PostgreSQL through a server-side cursor in batches: the export used to
    hold each table whole in memory - a big playback table twice (A3-10). Needs the open transaction of the export."""
    if conn.is_postgres:
        from psycopg.rows import dict_row

        with conn._raw.cursor(name=f"jellyscope_backup_{table}", row_factory=dict_row) as cursor:
            cursor.itersize = 2000
            cursor.execute(f"SELECT * FROM {table}")
            yield from cursor
        return
    for row in conn.execute(f"SELECT * FROM {table}"):
        yield dict(row)


def _sequence_id_tables() -> set[str]:
    """The tables whose id comes from a sequence (BIGSERIAL in the PostgreSQL schema)."""
    schema = db.SCHEMA_POSTGRES.read_text(encoding="utf-8")
    return set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \(\s*id\s+BIGSERIAL\b", schema))


def _dump_own(destination: Path) -> None:
    """A PostgreSQL backup by our own means, when pg_dump is not available.

    `pg_dump` is the better tool and stays the first choice. But it cannot
    always be got at: it can back up only a server of the same or an older
    version, and on an older system a newer client may not be installable at
    all - the PGDG repository for Ubuntu 20.04 no longer exists, because that
    version's support ended.

    Refusing to back up in such a situation would be the worst solution.
    Jellyscope knows its tables - it created them itself by `schema.sql` - and
    can export them itself: the schema plus the data as plain INSERTs. The
    result is restored with a simple `psql -f`.

    What this backup **does not contain**: anything someone else added into
    the database (foreign tables, views, functions, permissions). For a
    database Jellyscope uses for itself it is a complete backup; when you have
    something of your own in it too, use pg_dump.

    All tables are read **with one connection in one transaction** with a
    snapshot of the database (REPEATABLE READ) - as pg_dump does. Tables read
    each on its own could part ways when the synchronisation writes something
    between two of them: the backup would hold the old mark "what is counted
    already" (settings) and already new hourly sums of Prowlarr, and after a
    restore the same events would be counted a second time.
    """
    row_total = 0
    with destination.open("w", encoding="utf-8", newline="\n") as out, db.connect() as conn:
        if conn.is_postgres:
            # Must be the transaction's first statement: from the first query on it reads from the snapshot.
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        out.write(
            f"{OWN_BACKUP_MARKS[0]} (own export)\n"
            f"-- created: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S')} UTC\n"
            "--\n"
            "-- Restore:  psql -U <user> -d <database> -f this-file.sql\n"
            "--\n"
            "-- Holds the schema and the data of the tables of Jellyscope. Foreign tables,\n"
            "-- views and permissions are not in it - that is what pg_dump is for.\n\n"
            # Without this it would depend on the settings of the server being
            # restored into. Texts are escaped by doubling the apostrophe (see
            # _sql_value) and that holds only when a backslash is an ordinary
            # character. With `standard_conforming_strings = off` a title's
            # name `\'; DROP TABLE ...` from Jellyfin would end the string and
            # psql would run the rest as a statement. The default has been on
            # since 9.1 - here it is left to us, though, not to the server.
            "SET standard_conforming_strings = on;\n"
            "BEGIN;\n\n"
        )

        # The schema is taken from the same file the database on PostgreSQL is
        # created from, so the backup cannot part ways with the real shape of
        # the tables. Literally, without translating: `dialect.translate()` is
        # for queries with parameters (question marks, per cents), not for a
        # file psql should read.
        #
        # It used to take schema.sql for SQLite here and translate it - but
        # PostgreSQL does not know `AUTOINCREMENT`, so the backup could not be
        # restored at all. It was found out only by a restore on a real server.
        out.write(db.SCHEMA_POSTGRES.read_text(encoding="utf-8"))
        out.write("\n\n")
        # Columns that came only with a migration (db.MIGRATIONS): the schema
        # does not know them and without them the INSERTs below would not go
        # into a clean database. `IF NOT EXISTS`, so a restore into a running
        # database breaks nothing.
        for table, columns in db.MIGRATIONS.items():
            for column, kind in columns.items():
                out.write(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS "
                          f"{column} {kind};\n")
        out.write("\n")

        sequence_tables = _sequence_id_tables()
        # The bin of forgotten viewers is not in the schema, but the restore drops it - without it here a forgotten
        # viewer could not be brought back after a restore (audit 14 Dec 2026, A3-10). Its shape as
        # db._ensure_playback_bin makes it.
        out.write(f"CREATE TABLE IF NOT EXISTS {db.PLAYBACK_BIN} AS SELECT * FROM playback WHERE 1=0;\n"
                  f"ALTER TABLE {db.PLAYBACK_BIN} ADD COLUMN IF NOT EXISTS event_id INTEGER;\n\n")
        for table in (*BACKED_UP_TABLES, db.PLAYBACK_BIN):
            count, columns = 0, None
            for row in _table_rows(conn, table):
                if columns is None:
                    columns = list(row.keys())
                    out.write(f"-- {table}\n")
                values = ", ".join(_sql_value(row[s]) for s in columns)
                out.write(
                    f"INSERT INTO {table} ({', '.join(columns)})"
                    f" VALUES ({values}) ON CONFLICT DO NOTHING;\n"
                )
                count += 1
            if not count:
                continue
            out.write(f"-- {table}: {count} rows\n\n")
            row_total += count
            # The ids went in as they were, and that does not move the sequence behind them (audit 14 Dec 2026,
            # A3-01): without this the first new row after a restore - a play, a task record, an account - got
            # id 1 and ran into an existing one. Only a serial id has a sequence (users.id is Jellyfin's text).
            if table in sequence_tables:
                out.write(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'),"
                          f" (SELECT MAX(id) FROM {table}));\n\n")

        out.write("COMMIT;\n")

    log.info("built-in PostgreSQL backup: %d rows", row_total)


def _dump_postgres(config: Any, destination: Path) -> None:
    """A PostgreSQL backup through `pg_dump`.

    We could write our own copying of the tables, but it would be a worse
    backup than the one the database can do itself - `pg_dump` handles a
    consistent snapshot, the order of dependencies and the indexes. When the
    tool is missing, we say so out loud instead of making an incomplete backup
    and pretending it is done.

    Which pg_dump is used is chosen by `_choose_pg_dump()` - that matters more
    than one would expect, see the comment at PG_BIN_PATTERNS.
    """
    # When no usable pg_dump is found, not backing up at all would be the
    # worst solution - see `_dump_own()`.
    try:
        tool = _choose_pg_dump()
    except RuntimeError as exc:
        log.warning("pg_dump cannot be used (%s), falling back to the built-in export", exc)
        _dump_own(destination)
        return
    _pg_dump(tool, config, destination)


def _client(tool: str, config: Any) -> list[str]:
    """The start of a command of PostgreSQL's client tools (pg_dump, psql) for this database."""
    return [tool, "-h", config.host, "-p", str(config.port), "-U", config.user, "-d", config.database, "--no-password"]


def _client_environment(config: Any) -> dict[str, str]:
    """Its environment: the password goes in a variable, not on the command line - a process's arguments are visible
    to everyone on the machine."""
    return {**os.environ, **({"PGPASSWORD": config.password} if config.password else {})}


# Jellyscope's own tables and views, and every view made over them - the administrator's own, say for Grafana.
_OURS_AND_VIEWS = """
    WITH RECURSIVE ours AS (
        SELECT oid FROM pg_class WHERE relnamespace = current_schema()::regnamespace AND relkind IN ('r', 'p', 'v')
           AND relname = ANY(?)
        UNION
        SELECT r.ev_class FROM ours JOIN pg_depend d ON d.refobjid = ours.oid AND d.refclassid = 'pg_class'::regclass
               AND d.classid = 'pg_rewrite'::regclass JOIN pg_rewrite r ON r.oid = d.objid)
    SELECT n.nspname AS schema_name, c.relname AS name FROM ours JOIN pg_class c ON c.oid = ours.oid
      JOIN pg_namespace n ON n.oid = c.relnamespace ORDER BY 1, 2"""


def _dumped() -> list[str]:
    """The switches that tell pg_dump what belongs into the backup. Another application may live in the same database:
    its tables are not ours to copy, and no restore got past them ("relation already exists"). A view over our tables
    goes with them when the restore drops them, so it is in the backup too."""
    with db.connect() as conn:
        rows = conn.execute(_OURS_AND_VIEWS, (sorted(_jellyscope_tables()),)).fetchall()
    quoted = ['.'.join('"' + str(part).replace('"', '""') + '"' for part in (row["schema_name"], row["name"])) for row in rows]
    return [switch for name in quoted for switch in ("-t", name)]


def _pg_dump(tool: str, config: Any, destination: Path) -> None:
    """Runs pg_dump `tool` into `destination`; an error is a BackupError."""
    # pg_dump opens the file itself (the -f switch), instead of us slipping it
    # our own descriptor through redirecting the output.
    #
    # The redirect was here originally and in some environments failed with
    # "could not write to output file: Bad file descriptor". A process that
    # gets someone else's descriptor may not be able to work with it -
    # especially when the application runs under a service manager that does
    # its own things with the standard outputs. With `-f` pg_dump is
    # responsible for the file and a possible error is its own, understandable
    # ("could not open output file ...: Permission denied").
    result = subprocess.run(
        [*_client(tool, config), *_dumped(), "-f", str(destination)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_client_environment(config),
        timeout=1800,
        check=False,
    )

    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()[:300]
        if detail:
            raise BackupError("pg_dump reported an error: {detail}", detail=detail)
        raise BackupError("pg_dump ended with code {code}.", code=result.returncode)

    # An empty file is worse than none: it would pass for a finished backup.
    if not destination.exists() or destination.stat().st_size == 0:
        raise BackupError("pg_dump ended without an error, but the file is empty.")


def _prune_backups(directory: Path) -> int:
    """Keeps only the last N backups **of each kind**, deletes the older ones.

    Without this the folder with the backups would grow forever, until it
    filled the disk - and a backup that fills the disk does more harm than good.

    There are two kinds and each has its own queue: the regular ones (the
    night task) and those before deleting. A shared queue was a mistake:
    whoever forgets three viewers a day makes three extra backups - and with
    "keep 7" they would push out the night backups, exactly those the backing
    up is for. Each kind protects against something else, so they have no
    room to take from each other.
    """
    keep = db.get_int_setting("backup_keep", 1, 365, 7)
    queues: dict[bool, list[Path]] = {True: [], False: []}
    for file in _backup_files(directory):
        # Only files named the way backups are named: a copy the administrator put aside under a name of their
        # own (or a database called jellyscope-….db in the same folder) is not ours to delete.
        if _BACKUP_NAME.fullmatch(file.name) and BACKUP_BEFORE_CONVERSION not in file.name:   # those: prune_conversion_backups
            queues[BACKUP_BEFORE_DELETE in file.name or OLD_BACKUP_BEFORE_DELETE in file.name].append(file)

    removed = prune_conversion_backups(directory)
    for files in queues.values():
        readable = []
        for file in files:
            try:
                readable.append((file.stat().st_mtime, file))
            except OSError as exc:
                # Vanished since the listing, a link to nothing, a stale share: only this file is skipped - the rest of
                # its queue is pruned all the same, or keep would stop holding for good.
                log.warning("backup %s skipped by the pruning, its time cannot be read: %s", file.name, exc)
        readable.sort(key=lambda pair: pair[0], reverse=True)
        for _, stale in readable[keep:]:
            try:
                stale.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def prune_conversion_backups(*folders: Path) -> int:
    """Deletes the backups before the conversion that are past their days - counted by the date in the name
    (jellyscope-YYYYMMDD-…). Without a folder: in the one set and in the fallback one. Also at the start: the backup
    task is off by default, and with it off the copy (the whole database with its keys) stayed for good."""
    oldest = (date.today() - timedelta(days=CONVERSION_BACKUP_DAYS)).strftime("%Y%m%d")
    return sum(_deleted(file) for folder in folders or _backup_folders() for file in _backup_files(folder)
               if BACKUP_BEFORE_CONVERSION in file.name and _BACKUP_NAME.fullmatch(file.name) and file.name.split("-")[1] < oldest)


def _is_live(path: Path) -> bool:
    """Is it the running database? One called jellyscope-….db in the backup folder would be offered among its backups,
    with a Delete button."""
    config = db.database_config()
    return not config.is_postgres and os.path.realpath(path) == os.path.realpath(BASE_DIR / config.path)


def list_backups() -> list[dict[str, Any]]:
    """The backups lying in the folder now, all of them - so the UI shows that they work. None in the demo (backup_file)."""
    if load_config().demo_mode:
        return []
    found = []
    for path in {path.name: path for folder in reversed(_backup_folders()) for path in _backup_files(folder)}.values():
        if _is_live(path):
            continue
        try:
            found.append((path, path.stat()))
        except OSError:
            continue        # vanished meanwhile, a link to nothing: the others are listed all the same
    return [{"name": path.name, "size_bytes": stat.st_size,
             "created_at": datetime.fromtimestamp(stat.st_mtime, tz=UTC).strftime(db.TIME_FORMAT)}
            for path, stat in sorted(found, key=lambda pair: pair[1].st_mtime, reverse=True)]


def backup_file(name: str) -> Path | None:
    """Translates a backup's name to a file in the folder with the backups.

    The name comes from the browser, so it must not be treated as a path -
    `../../.env` is a "name" too. So only the bare name is taken, it must fit
    the shape backups have, and the result is checked once more against what
    really lies in the folder. The same care as with the log viewer. None in the demo: its visitor is an
    administrator, and a backup holds the visitors' addresses the demo hides everywhere else (audit 14 Dec 2026,
    A9-05) - download, restore and delete all go through here.
    """
    if load_config().demo_mode or name != Path(name).name:
        return None
    if not name.startswith("jellyscope-") or not name.endswith((".db", ".sql")):
        return None
    # os.path, not Path.is_file(): that one raises for a folder that may not be entered or a share that died, and this
    # is the page where the folder is put right (the audit of 22 Dec 2026).
    return next((folder / name for folder in _backup_folders() if os.path.isfile(folder / name) and not _is_live(folder / name)), None)


# By what a backup Jellyscope made itself is told (see `_dump_own`). Such one
# it can restore too; the output of pg_dump not. The first mark is written, the second
# one is that of the backups written before 1.9.0 (in Czech) - they restore as well.
OWN_BACKUP_MARKS = ("-- Jellyscope backup", "-- Záloha Jellyscope")


def _is_own_export(head: str) -> bool:
    """Is the beginning of a .sql backup our own export (either version's header)?"""
    return any(mark in head for mark in OWN_BACKUP_MARKS)


def restore_backup(name: str) -> dict[str, Any]:
    """Restores the database from a backup. Overwrites everything that is in it now.

    Before anything is overwritten, **a backup of the current state** is made.
    A restore is the only operation in the application that can delete
    everything at once - and a person who mixes up a row in the list would
    otherwise lose it.

    What can be restored:

      * **SQLite** - the backup's content goes back into the database by the
        built-in `backup()` (see _restore_sqlite).
      * **PostgreSQL, our own export** - it is plain SQL we wrote ourselves,
        so we can run it too.
      * **PostgreSQL, the output of pg_dump** - that contains COPY blocks and
        other things that cannot be safely "replayed" row by row. That is what
        `psql` is for; when it is at hand, it is used, otherwise we say with
        which command to do it by hand.

    After a restore the application needs a restart: it has settings in memory
    and open connections to the database that no longer hold.
    """
    source = backup_file(name)
    if source is None:
        return {"status": "error", "message": "That backup could not be found."}

    config = db.database_config()
    if config.is_postgres and source.suffix == ".db":
        return {"status": "error",
                "message": "This backup is from SQLite, but the application runs on PostgreSQL."}
    if not config.is_postgres and source.suffix == ".sql":
        return {"status": "error",
                "message": "This backup is from PostgreSQL, but the application runs on SQLite."}

    # A safeguard: what is there now is stored first.
    try:
        safety = make_backup(Path(backup_folder(BACKUP_BEFORE_RESTORE)), BACKUP_BEFORE_RESTORE)
    except Exception as exc:  # noqa: BLE001
        log.exception("the safety backup before restoring could not be made")
        return {"status": "error",
                "message": i18n.translate_with(
                    "The current state could not be backed up first: {error}. So the restore did not start.",
                    None, error=i18n.error_text(exc))}

    # Everybody signs in again after a restore, and an address blocked then and unblocked since must not be refused at
    # it: today's blocks hold.
    try:
        blocks = accounts.stored_blocks()
    except Exception:  # noqa: BLE001 - a damaged database is what people restore over: the backup's blocks hold then
        blocks = None

    try:
        if config.is_postgres:
            _restore_postgres(config, source)
        else:
            _restore_sqlite(config, source)
    except Exception as exc:  # noqa: BLE001
        log.exception("restoring the backup failed")
        return {"status": "error",
                "message": i18n.translate_with(
                    "The restore failed: {error}. The current state stayed backed up in {file}.",
                    None, error=i18n.error_text(exc), file=safety.name)}

    log.info("database restored from backup %s", name)
    # Everybody signs in again - before the restart the page asks for next (web_sessions.reset).
    try:
        web_sessions.reset()
        if blocks is not None:
            accounts.put_blocks_back(blocks)
        scanner.finish_restored_backup()
    except Exception:  # noqa: BLE001 - the backup is restored; a failure here must not hide that
        log.exception("the restored database could not be tidied (sign-in sessions, blocks, the record of the backup)")
    return {"status": "ok", "file": name, "safety": safety.name}


def _restore_sqlite(config: Any, source: Path) -> None:
    """Puts the backup's content back into the database.

    First it is checked that it really is a SQLite database and that our
    tables are in it. Overwriting a running database with a foreign file would
    break the application and it could be put back only by hand.

    Not by copying the file: the collector, the tasks and the web keep their
    own connections meanwhile. A connection open across a copy still holds the
    old journal (WAL) and writes it into the new file when it closes - the
    restore is undone or the file damaged. The built-in `backup()` into the
    live database goes through its locks and its journal like any write: it
    waits for a write under way, and the others see the restored content.
    """
    conn = _as_it_lies(source)
    try:
        # Before anything is overwritten: a file cut off or zeroed on its way opens well and is copied as it is.
        if damage := _damage(conn):
            raise DamagedDatabase("The backup is damaged: {detail}", detail=damage)
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "playback" not in tables or "items" not in tables:
            raise BackupError("There are no Jellyscope tables in the file - it is not its backup.")

        live = sqlite3.connect(BASE_DIR / config.path, timeout=60.0)
        try:
            conn.backup(live)
        finally:
            live.close()
    finally:
        conn.close()


def _jellyscope_tables() -> set[str]:
    """Every table name a release of Jellyscope has had: today's schema and the bin, both names of every entry of the
    rename map (schema_names)."""
    # A TABLE named like the lock view is the bin of 1.8.x (a restored backup of it, before the restart).
    return (set(db.TABLES) | {db.PLAYBACK_BIN, schema_names.LOCK_VIEW} | {t.old for t in schema_names.TABLES}
            | {t.new for t in schema_names.TABLES})


def _jellyscope_drops(conn: Any) -> list[str]:
    """The statements that drop every table of Jellyscope there is - of either names - so a restored backup
    is the only content; the restart after the restore converts it (jellyscope.conversion). Tables of
    anything else stay."""
    from . import conversion          # only here: it needs this module itself

    views = {str(dict(r)["name"]) for r in conn.execute(
        "SELECT table_name AS name FROM information_schema.views WHERE table_schema = current_schema()").fetchall()}
    # The lock view first (schema_names.LOCK_VIEW), when it is a view: a backup of 1.8.x brings a TABLE of its
    # name (dropped with the tables below - a second restore before the restart), and the restart after the
    # restore makes the view again.
    drops = [f"DROP VIEW {schema_names.LOCK_VIEW}"] if schema_names.LOCK_VIEW in views else []
    return drops + [f"DROP TABLE IF EXISTS {table} CASCADE" for table in sorted(conversion._own_tables(conn))]


def _drop_jellyscope_tables(conn: Any) -> None:
    """Drops every table of Jellyscope (_jellyscope_drops) in the connection's transaction."""
    for statement in _jellyscope_drops(conn):
        conn.execute(statement)


def _restore_postgres(config: Any, source: Path) -> None:
    """Replays a backup into PostgreSQL."""
    with source.open(encoding="utf-8", errors="replace") as file:
        head = file.read(200)

    if _is_own_export(head):
        # Our own export is plain SQL we wrote ourselves - we know its shape,
        # so we can run it directly. First every table of Jellyscope goes (of
        # either names - an old backup brings the old ones), in the same
        # transaction as the export: a failure leaves the database as it was.
        if not _tail(source).rstrip().endswith("COMMIT;"):
            # An export cut off half-way (an older version wrote it straight under the final name) holds
            # only part of the tables: replayed, it would drop them all and commit what is there.
            raise BackupError("The backup is incomplete - its writing was cut off before the end")
        with db.connect() as conn:
            _drop_jellyscope_tables(conn)
            # Directly through the driver, not through our wrapper: that one
            # translates every query (question marks to %s, doubles per cents)
            # and the backup's data has both - titles' names with a question
            # mark, texts with per cents. The file is finished SQL without
            # parameters; it should run as it is.
            with conn._raw.cursor() as cursor:
                for part in _export_parts(source):
                    cursor.execute(part)
            # Exports written before 14 Dec 2026 do not move the id sequences (A3-01): the tables were dropped
            # above, so every sequence would start at 1 again under rows that hold higher ids. Of either names: an
            # export of 1.8.x brings zapomenuti, which the conversion renames with its counter as it is (the final
            # review). A table not there is skipped.
            from . import dbmigrate
            dbmigrate._fix_sequences(conn, sorted(_jellyscope_tables()))
        db.close_pool()
        return

    # The output of pg_dump. psql below drops the tables and replays the file in one transaction - a file with no
    # statements (cut off, or only named like a backup) would commit the drops and restore nothing. pg_dump ends its
    # plain output with this line (followed by "\unrestrict ..." since PostgreSQL 17.6), so a file without it is
    # refused before anything is dropped.
    if not _pg_dump_is_whole(source):
        raise BackupError("The backup is incomplete - its writing was cut off before the end")
    tool = _find_psql()
    if not tool:
        raise BackupError(
            "This backup is from pg_dump, and restoring it needs psql, which was not found on this machine. "
            "Restore it by hand:\n    psql -h {host} -p {port} -U {user} -d {database} -f {file}",
            host=config.host, port=config.port, user=config.user, database=config.database, file=source)

    # psql drops the tables and replays the dump in ONE transaction (-1): when it stops on an error, the
    # database is as it was - not empty until somebody notices.
    with db.connect() as conn:
        drops = _jellyscope_drops(conn)

    # The notices of the drops ("drop cascades to...") would fill the message and cut the error itself off.
    code, detail = _psql([*_client(tool, config), "-X", "-q", "-v", "ON_ERROR_STOP=1", "--single-transaction",
                          "-c", "; ".join(["SET client_min_messages = warning", *drops]), "-f", "-"],
                         source, _client_environment(config))
    if code != 0:
        if detail:
            raise BackupError("psql reported an error: {detail}", detail=detail)
        raise BackupError("psql ended with code {code}.", code=code)
    db.close_pool()


def _psql(command: list[str], source: Path, environment: dict[str, str]) -> tuple[int, str]:
    """Runs psql and gives it a pg_dump file. Returns its exit code and the end of what it complained about.

    The dump goes through our hands because pg_dump 17 writes "SET transaction_timeout" for an older server too, and
    that one does not know it: every restore stopped there (the client in our image is 17).
    """
    older_server = 0 < server_version() < 17
    with source.open("rb") as dump, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors, env=environment)
        with suppress(BrokenPipeError):          # psql stopped on an error: its reason is below
            for _ in range(100):                 # the settings are at the top; the rest goes as it is
                line = dump.readline()
                if not (older_server and line.startswith(b"SET transaction_timeout")):
                    process.stdin.write(line)
            shutil.copyfileobj(dump, process.stdin, 1 << 20)
        with suppress(BrokenPipeError):
            process.stdin.close()
        try:
            code = process.wait(timeout=3600)
        finally:
            process.kill()                       # past the hour; nothing happens to one that ended
        errors.seek(0)
        return code, errors.read().decode("utf-8", errors="replace").strip()[-300:]


PG_DUMP_END = "-- PostgreSQL database dump complete"
# A backup's name: the UTC stamp, what it was made before, the number of a second one in the same second.
_BACKUP_NAME = re.compile(r"jellyscope-\d{8}-\d{6}(-[a-z]+-[a-z]+)?(-\d+)?\.(db|sql)")


def _tail(source: Path) -> str:
    """The last 4 KB of a file."""
    with source.open("rb") as file:
        file.seek(0, os.SEEK_END)
        file.seek(max(0, file.tell() - 4096))
        return file.read().decode("utf-8", errors="replace")


def _pg_dump_is_whole(source: Path) -> bool:
    """Whether a pg_dump file reached its end: the closing comment pg_dump writes last, within its final lines."""
    return PG_DUMP_END in _tail(source)


def _find_psql() -> str | None:
    """psql, if it is on the machine - looked for the same way as pg_dump."""
    candidates = [shutil.which("psql")]
    for pattern in PG_BIN_PATTERNS:
        candidates.extend(glob.glob(pattern.replace("pg_dump", "psql")))
    found = [c for c in candidates if c and os.access(c, os.X_OK)]
    if not found:
        return None
    # The newest version - the same thinking as with pg_dump.
    return max(found, key=_tool_version)


def delete_backup(name: str) -> bool:
    """Deletes one backup. Returns whether it worked."""
    path = backup_file(name)
    if path is None or not _deleted(path):
        return False
    log.info("backup deleted: %s", name)
    from . import conversion          # only here: it needs this module itself
    if (conversion.noted_backup() or {}).get("file") == name:
        db.set_setting(conversion.NOTICE_CLOSED_SETTING, "1")
    return True


def free_space(path_text: str) -> int | None:
    """The free space in a folder - worth saying in advance, before a backup fails."""
    try:
        return shutil.disk_usage(path_text).free
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

def is_enabled(task: Task) -> bool:
    return db.get_setting(task.enabled_setting, "0") == "1"


def is_daily(task: Task) -> bool:
    """Does the task run at a time every day (or every N minutes)? The administrator's choice, else as declared."""
    if not task.switchable:
        return task.daily_by_default
    mode = db.get_setting(task.mode_setting, "")
    return mode == "daily" if mode in ("daily", "interval") else task.daily_by_default


def set_mode(task: Task, daily: bool) -> None:
    """Chooses the task's schedule. Switched to daily it counts from now: an old stamp of a scheduled run (the task was
    daily once before) would make it look like a missed night and start it at once - it starts at its time."""
    if not task.switchable:
        return
    was_daily = is_daily(task)
    db.set_setting(task.mode_setting, "daily" if daily else "interval")
    if daily and not was_daily:
        _record_automatic_run(task)


def interval_minutes(task: Task) -> int:
    """The task's interval in minutes, whichever schedule holds (the page shows both)."""
    return db.get_int_setting(task.interval_setting, 0, 10080, task.default_minutes)


def daily_time(task: Task) -> str:
    """The task's time as "HH:MM", whichever schedule holds. Nonsense in the settings is replaced by the default."""
    return valid_time(db.get_setting(task.time_setting, task.default_time),
                      task.default_time)


def valid_time(text: str, fallback: str) -> str:
    """Guards the shape "HH:MM". Nothing else may get into the scheduler."""
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text or ""))
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if 0 <= hour < 24 and 0 <= minute < 60:
            return f"{hour:02d}:{minute:02d}"
    return fallback


def time_choices(task: Task) -> dict[str, Any]:
    """The time split into the hour and the minute - for two fields in the form.

    Why two fields and not `<input type="time">` or two `<select>`s: both open
    their own pop-up window that the browser draws itself. CSS does not reach
    it and the direction it unfolds in is decided by the room on the screen -
    at the bottom row of a table it pops up. Two numbers do not open at all
    and look like the rest of the form.
    """
    hour, minute = daily_time(task).split(":")
    return {"hour": hour, "minute": minute}


def interval_choice(task: Task) -> dict[str, Any]:
    """The interval for the form: whole hours as hours (6 hours, not 360 minutes), anything else in minutes."""
    minutes = interval_minutes(task)
    if minutes >= 60 and minutes % 60 == 0:
        return {"interval": minutes // 60, "unit": "hours"}
    return {"interval": minutes, "unit": "minutes"}


def status(task: Task) -> dict[str, Any]:
    """Everything the Settings page needs to know about a task."""
    last = scanner.last_scan(task.log_kind)
    due_in = _minutes_until_due(task, last)
    row = {
        "task": task,
        "enabled": is_enabled(task),
        "daily": is_daily(task),
        "time": daily_time(task),
        "minutes": interval_minutes(task),
        "last": last,
        "due_in": due_in,
        # For a daily task the time is shown right away instead of "in 12.3 h"
        # - that is the number the person wrote into the settings, so they
        # recognise it.
        "next_is_today": (is_daily(task) and due_in is not None
                          and datetime.now() < _todays_target(task, datetime.now())),
    }
    # An interval of 0 = it never starts by itself (only by hand) - not "at next check".
    row["by_hand_only"] = bool(row["enabled"] and not row["daily"] and not row["minutes"])
    # Both schedules: the page offers the other one too.
    row.update(time_choices(task))
    row.update(interval_choice(task))
    row["switchable"] = task.switchable
    # A task that does not run every day: the date when it really does something.
    upcoming = task.next_run() if task.next_run else None
    row["next_date"] = formatting.day_label(upcoming) if upcoming and upcoming > date.today() else ""
    return row


def all_statuses() -> list[dict[str, Any]]:
    return [status(task) for task in TASKS.values()]


def _local_time(utc_text: str) -> datetime | None:
    """A time from the database (UTC) converted to the local one. None when it cannot be read.

    Times are always stored into the database in UTC - see db.utcnow(). But a
    person enters the daily time of a task in the time they live in, so both
    must meet on one side. We convert to the local one, because "every day at
    3:30" should mean 3:30 on the clock on the wall.
    """
    try:
        naive = datetime.strptime(
            str(utc_text).replace("T", " ")[:19], db.TIME_FORMAT)
    except (TypeError, ValueError):
        return None
    return naive.replace(tzinfo=UTC).astimezone().replace(tzinfo=None)


def _todays_target(task: Task, now: datetime) -> datetime:
    """Today's time of a daily task in the local time."""
    hour, minute = (int(part) for part in daily_time(task).split(":"))
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _minutes_until_due(task: Task, last: dict[str, Any] | None) -> float | None:
    """In how many minutes the task runs. None = never (off)."""
    if not is_enabled(task):
        return None

    if is_daily(task):
        now = datetime.now()
        target = _todays_target(task, now)
        if _daily_task_due(task, now, target):
            return 0.0
        # It ran already (or it is still ahead of us) - until the next time.
        next_time = target if now < target else target + timedelta(days=1)
        return max(0.0, (next_time - now).total_seconds() / 60)

    minutes = interval_minutes(task)
    if minutes <= 0:
        return None
    if last is None:
        return 0.0
    return max(0.0, minutes - _minutes_elapsed(last))


def _minutes_elapsed(last: dict[str, Any]) -> float:
    """How many minutes passed since the last run.

    Counted in UTC, not on the local clock: when the clocks go back, an hour
    repeats, and a run from its first pass would seem to be in the future -
    every interval task would wait about an hour.
    """
    try:
        started = datetime.strptime(str(last["started_at"]).replace("T", " ")[:19], db.TIME_FORMAT)
    except (TypeError, ValueError):
        return 0.0
    minutes = (datetime.now(UTC) - started.replace(tzinfo=UTC)).total_seconds() / 60
    # A run in the future: the clock was ahead then and was put right. Without this the task waited until that time.
    return minutes if minutes > -5 else float("inf")


def last_automatic_run(task: Task) -> datetime | None:
    """When the scheduler last started this task (local time).

    On purpose it does not look into `scan_log`: there are **manual** starts
    there too and the schedule must not follow them. When a person clicks "run
    now" at noon, the night run at 3:30 should still happen - if only because
    the library changes again between noon and morning.
    """
    text = db.get_setting(_last_run_key(task), "")
    last = _local_time(text) if text else None
    # A stamp in the future (the clock was ahead and was put right) would hold the task back until that time: it
    # counts as a run of yesterday.
    now = datetime.now()
    return now - timedelta(days=1) if last and last > now + timedelta(hours=2) else last


def _last_run_key(task: Task) -> str:
    return f"task_{task.key}_last_auto"


def _record_automatic_run(task: Task) -> None:
    """Writes that the task is starting from the scheduler just now.

    It is written BEFORE the start, not after it: a task easily runs ten
    minutes and the scheduler wakes up every minute - were the stamp to come
    only at the end, it would start it again meanwhile.
    """
    db.set_setting(_last_run_key(task), db.utcnow())


def _daily_task_due(task: Task, now: datetime, target: datetime) -> bool:
    """Should the daily task run right now?

    The condition is simple: today's time has come and the scheduler has not
    handled it yet. Thanks to that:
      * a manual start **does not touch** the schedule at all - it neither
        shifts it nor cancels today's run,
      * when the application was not running at 3:30, the task catches up at
        the start instead of skipping the whole day.
    """
    if now < target:
        return False
    last = last_automatic_run(task)
    return last is None or last < target


def _is_due(task: Task) -> bool:
    return _minutes_until_due(task, scanner.last_scan(task.log_kind)) == 0


# The tasks running right now (in this process - the app runs one). The scheduler and "Run now" both start a task
# through run_guarded, so the same task never runs twice at once (28. 11. 2026: "if it runs when it is to start again,
# it must not start again"); different tasks may run side by side as before.
_running: set[str] = set()
# The tasks that do nothing while another one holds the scan's lock (scanner.task_lock).
NEEDS_SCAN_LOCK = frozenset({"sync", "recent"})
# A backup is being restored (restore_alone): no task starts and nobody changes anything until the restart - or until
# the restore failed.
_restoring = False


def restoring() -> bool:
    """Is a backup being restored, or was it a moment ago and the application restarts now?"""
    return _restoring


def anything_running() -> bool:
    """Does something that writes into the database run - a task of any kind, a sync started by its own button, an
    import, a backup? A backup restored under it would get its rows and its marks "read until now": what lies between
    the backup and today would never be downloaded again."""
    from . import books, music, seerr
    from .arr import registry

    return (scanner.is_scan_running() or data_job_running() or bool(_running - OWN_LOOP)
            or any(app.sync_running() for app in registry.APPS.values())
            or seerr.sync_running() or music.sync_running() or books.sync_running())


async def restore_alone(name: str) -> dict[str, Any]:
    """Restores a backup (restore_backup) with nothing else writing beside it: refused while anything runs, and from
    here on no task starts (_tick, run_guarded) and the web takes no changes (web.base.require_admin) - until the
    restart the caller asks for, or until the restore failed."""
    global _restoring
    if anything_running():       # no await between the check and the mark: nothing can slip in between
        return {"status": "busy", "message": "Another task is already running, wait for it to finish."}
    _restoring = True
    result: dict[str, Any] = {}
    try:
        async with scanner.task_lock():
            result = await asyncio.to_thread(restore_backup, name)
    finally:
        _restoring = result.get("status") == "ok"
    return result


def is_running(key: str) -> bool:
    """Does the task run right now?"""
    return key in _running


async def run_guarded(task: Task, runner: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    """Runs the task unless it runs already - then nothing starts. The mark goes with the end, an error included."""
    if task.key in _running or _restoring:     # no await between the check and the mark: nothing can slip in between
        return {"status": "running", "message": "This task is already running."}
    _running.add(task.key)
    try:
        return await runner()
    finally:
        _running.discard(task.key)


async def run_now(key: str) -> dict[str, Any]:
    """A manual start of a task from Settings: at once, beside any other task - but not the same one twice."""
    task = TASKS.get(key)
    if task is None:
        return {"status": "error", "message": "Unknown task."}
    return await run_guarded(task, task.manual_runner or task.runner)


def deferred_compaction_time(now: datetime | None = None) -> datetime | None:
    """When the deferred rewrite of the database is done (local time). None = nothing waits.

    "At night" means the time of the Clearing out history task - even when it
    is off, it has a time set; by default 04:45. The first such time **after**
    the request is taken: whoever clicks at 04:50 does not get the rewrite in
    five minutes, but tomorrow.
    """
    text = purge.compaction_pending()
    if not text:
        return None
    now = now or datetime.now()
    requested = _local_time(text)
    if requested is None:
        # An unreadable value - better to finish it right away than to leave it hanging forever.
        return now
    target = _todays_target(TASKS["purge"], requested)
    if requested >= target:
        target += timedelta(days=1)
    return target


async def _finish_deferred_compaction() -> None:
    """At the time empties the bin and rewrites the database's file.

    The order is the whole point of the pair: as long as the rows are in the
    bin, they are in the database and `VACUUM` would only rearrange them. Only
    here the forgetting really holds - and the rewrite right after makes sure
    not a trace of them is left in the file.
    """
    now = datetime.now()
    target = deferred_compaction_time(now)
    if target is None or now < target:
        return
    log.info("deferred database rewrite: starting")
    await asyncio.to_thread(purge.empty_bin)
    await asyncio.to_thread(purge.finish_deferred_compaction)


# The tasks with a loop of their own, outside the queue (the owner, 14 Dec 2026): the notifications watchdog reports
# a stopped collector or a filling disk, and a long sync with the ffprobe analysis held it up for tens of minutes
# (audit A3-07). Every other task still runs one after another.
OWN_LOOP = frozenset({"notifications"})
START_DELAY_SECONDS = 25        # let the application start


def _start_now(task: Task) -> bool:
    """Is the task to be started now? Notes a daily one's run (and the first acquaintance) on the way.

    A task we know nothing about yet (a fresh installation or a change just deployed) is **not caught up**. We
    only note "we count from now" and the first run comes at its time. Without this, after deploying at half past
    three in the afternoon the night synchronisation started at once: today's time had come and no record of a run
    existed, so it looked like a missed time. Only what we know should have run is caught up - not the first
    acquaintance.
    """
    if is_daily(task) and last_automatic_run(task) is None:
        _record_automatic_run(task)
        log.info("task %s: counting the schedule from now, first run at %s", task.key, daily_time(task))
        return False
    if not _is_due(task):
        return False
    if task.key in NEEDS_SCAN_LOCK and scanner.is_scan_running():
        # An analysis or the download of the map started by hand holds the lock: tried again in a minute. Started now
        # it would end at once as "busy" - and a daily sync would be lost for the day without a word.
        return False
    # A daily one counts as handled also when it is running right now (started by hand) - it runs at its time after
    # all - so it does not start again right after the manual run ends.
    if is_daily(task):
        _record_automatic_run(task)
    if is_running(task.key):
        # Running right now (started by hand): not a second time.
        log.info("task %s is running already, not started again", task.key)
        return False
    return True


async def _tick(own_loop: bool = False) -> None:
    """One pass of the scheduler: the due tasks one after another (each runs to its end before the next), then the
    deferred compaction. A task running right now is not started again (run_guarded). `own_loop`: only the tasks
    of OWN_LOOP (their own loop), otherwise all the others."""
    if _restoring:
        return
    for task in TASKS.values():
        if (task.key in OWN_LOOP) != own_loop:
            continue
        # Whether it is due reads the settings and the task log - in a thread, not on the web's event loop (audit
        # 14 Dec 2026, A3-06): a locked database would make every page wait meanwhile.
        if not await asyncio.to_thread(_start_now, task):
            continue
        log.info("scheduled task: %s", i18n.UiName(task.name))
        try:
            result = await run_guarded(task, task.runner)
        except Exception:  # noqa: BLE001 - one failing task must not hold up the ones after it
            log.exception("task %s failed", task.key)
            continue
        log.info("task %s finished: %s", task.key, result.get("status"))

    # It is not a task - it has no switching on nor a schedule, only a
    # debt after forgetting a viewer by hand that is paid off at night.
    if not own_loop:
        await _finish_deferred_compaction()


async def run_scheduler() -> None:
    """The loop in the background. Once a minute it checks what is due already.

    It must never fail - were it to die, the tasks would quietly stop running
    and nobody would notice. Hence the wide `except`.
    """
    await asyncio.sleep(START_DELAY_SECONDS)
    watchdog = asyncio.create_task(_loop(own_loop=True), name="scheduler-watchdog")
    try:
        await _loop(own_loop=False)
    finally:
        watchdog.cancel()


async def _loop(own_loop: bool) -> None:
    """One loop of the scheduler: the queue of the tasks, or the tasks of OWN_LOOP beside it."""
    while True:
        try:
            await _tick(own_loop)
        except Exception:  # noqa: BLE001
            log.exception("the task scheduler failed")

        await asyncio.sleep(TICK_SECONDS)
