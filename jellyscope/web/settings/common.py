"""The shared helpers of Settings: the database draft, the upload limit, time zones, odds and ends.

A part of the subpackage web/settings (see jellyscope/web/settings/__init__.py)."""
from __future__ import annotations

import time
from collections.abc import Callable
from fastapi import Request, UploadFile
from fastapi.responses import RedirectResponse
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ... import db, i18n, importers, jellyfin, scanner, services, tasks
from ...i18n import translate as _t
from ..base import BACK_TO_IMPORT, CAPACITY_UNITS, _backup_failed, _clamp, _flash, _import_message, log, on_loop


# The draft of the database settings.
#
# "Test connection", and Save while its window asks whether to copy the data, save nothing - after them the
# page loads again and the form would go back to what is saved. So you fill in
# the server, the port, the user and the password, test the connection, it says "works"
# - and the form is empty again and switched to SQLite. Hence the values being
# entered are held for a while.
#
# Why in memory and not in the session: the session here is a **signed cookie**, that is
# something the browser carries along and that can be read. A database password does
# not belong there. Here it stays in the process's memory and is gone after a restart.
_DB_DRAFT: dict[tuple[int, str], tuple[float, Any]] = {}

# The limit of an uploaded file when importing history.
#
# It has to agree with the limit of the reverse proxy - that refuses before the app
# does and the message then comes from nginx, not from us. The configuration examples
# in the deploy/ folder have the same value; test_deploy.py guards it.
#
# 200 MB leaves a reserve: a file this size is over a million rows of
# history, which no household collects. And all of it is read into memory,
# so a higher limit would do more harm than good on a small server.
MAX_UPLOAD_MB = 200


_DRAFT_TTL_SECONDS = 900.0   # a quarter of an hour


# The offer of time zones. The whole list has over six hundred items, so only
# those people really use are offered - any can be typed in.
COMMON_ZONES = (
    "Europe/Prague", "Europe/Bratislava", "Europe/Vienna", "Europe/Berlin",
    "Europe/Warsaw", "Europe/London", "Europe/Madrid", "Europe/Rome",
    "Europe/Kyiv", "Europe/Moscow", "UTC",
    "America/New_York", "America/Chicago", "America/Denver",
    "America/Los_Angeles", "America/Sao_Paulo",
    "Asia/Tokyo", "Asia/Shanghai", "Asia/Kolkata", "Asia/Dubai",
    "Australia/Sydney", "Pacific/Auckland",
)


async def _load_backup(request: Request, file: UploadFile) -> bytes | None:
    """The content of the uploaded file, or None and a message why it cannot be done.

    Both places a backup is uploaded to (Playback Reporting and Jellystat)
    checked the same the same way: an empty file and the size limit.

    It is read in pieces and **the limit holds while reading**, not only after. The
    file used to be read whole and only then measured - but the limit is here exactly
    because of memory, so it asked only at the moment the memory was spent already.
    A gigabyte file thus brought the app down before it could say it is
    too large.
    """
    limit = MAX_UPLOAD_MB * 1024 * 1024
    raw = bytearray()
    while True:
        piece = await file.read(1024 * 1024)
        if not piece:
            break
        raw.extend(piece)
        if len(raw) > limit:
            _flash(request, "The file is larger than {n} MB.", "error", n=MAX_UPLOAD_MB)
            return None
    if not raw:
        _flash(request, "The file is empty.", "error")
        return None
    return bytes(raw)

def _draft_save(account: dict[str, Any], name: str, value: Any) -> None:
    _DB_DRAFT[(int(account["id"]), name)] = (time.monotonic(), value)


def _draft_read(account: dict[str, Any], name: str) -> Any:
    """The draft, unless it expired already."""
    key = (int(account["id"]), name)
    record = _DB_DRAFT.get(key)
    if record is None:
        return None
    saved_at, value = record
    if time.monotonic() - saved_at > _DRAFT_TTL_SECONDS:
        _DB_DRAFT.pop(key, None)
        return None
    return value


def _draft_clear(account: dict[str, Any], name: str) -> None:
    _DB_DRAFT.pop((int(account["id"]), name), None)


def _zone_exists(name: str) -> bool:
    """Does Python know such a zone? An empty name means "by the system"."""
    if not name:
        return True
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):    # OSError: a name too long for a file name
        return False
    return True


# The last counting of _tidy_counts: (the data it was made over, the counts).
_COUNTED: tuple[Any, dict[str, Any]] = (None, {})


def _tidy_counts() -> dict[str, Any]:
    """How many records of the history "Data tidy-up" has something to do with.

    It shows in two places (Tasks and History import) and the same every
    time - hence one function. Otherwise a new count would be added in two
    places and one would be forgotten sooner or later.

    Counted anew only when the data have changed: a play or a title came or went, a task ended, the history was
    rewritten. Over 200 000 plays it takes five seconds, and every save on the page draws it again.
    """
    global _COUNTED
    data = (*(db.query_one("SELECT (SELECT COUNT(*) FROM playback) AS plays, (SELECT MAX(id) FROM playback) AS last_play,"
                           " (SELECT COUNT(*) FROM items) AS titles, (SELECT COUNT(*) FROM items WHERE is_missing = 1) AS missing") or {}).values(),
            scanner.tasks_version(), db.get_setting(db.PLAYS_REWRITTEN_KEY, ""))
    if _COUNTED[0] != data:
        _COUNTED = (data, _count_for_tidying())
    return _COUNTED[1]


def _count_for_tidying() -> dict[str, Any]:
    return {
        "duplicate_rows": importers.duplicate_playback_count(),
        "orphan_rows": importers.orphan_playback_count(),
        "orphan_items": importers.orphan_items_count(),
        "stale_name_rows": importers.stale_name_rows(),
        "import_duplicate_rows": importers.import_duplicate_count(),
        # The archive has a part of the card of its own: tidying straightens it too, and
        # without numbers it looked as if it did not deal with it.
        "archive": scanner.archive_overview(),
    }


async def _import_from_file(request: Request, file: UploadFile,
                            min_seconds: str, run_import: Any,
                            template: str) -> RedirectResponse:
    """An import from an uploaded backup - the procedure shared by both sources.

    Playback Reporting and Jellystat differ only in which function reads the
    data and what is then written into the message. The rest - loading the file, the
    size limit, the minimal length, the way back to Import - is the
    same, and when it was written out twice, it changed in only one place
    every time.
    """
    raw = await _load_backup(request, file)
    if raw is None:
        return RedirectResponse(BACK_TO_IMPORT, status_code=303)

    with tasks.data_job():       # no backup is restored under an import
        result = await run_import(raw, min_seconds=int(_clamp(min_seconds, 0, 3600, 60)))
    _import_message(request, result, template)
    return RedirectResponse(BACK_TO_IMPORT, status_code=303)


# The warning after an address change of an app with downloaded data (a translation key - one string).
ADDRESS_CHANGE = "The {name} address changed and the downloaded history is from the old address. If it is another instance, use Delete downloaded data, otherwise the two histories mix."


def save_or_test(request: Request, account: dict[str, Any], app: Any, prefix: str, section: str, *,
                 enabled: str, url: str, api_key: str, action: str, name: Callable[[], str], record_count: Callable[[], int],
                 own: dict[str, Any] | None = None, own_error: str = "", afterwards: Callable[[], Any] = lambda: None) -> RedirectResponse:
    """Saves or tests the connection of an *Arr app or of Seerr - by the button the form was sent with.

    Both buttons are in the same form, so the test works with what is
    filled in, not with what is saved (the same as with Jellyfin). After the test
    what was filled in is held as a draft: the form is drawn again with it
    and the key that was tried holds for the following Save too - it does not go
    back into the page, so a person would otherwise have to type it again.

    `prefix` starts the app's settings and names its draft. `name` gives what the messages call it (asked when they are
    written: a test may have just found out which app answers), `own` are its own settings as typed, for the draft,
    `own_error` is what is wrong with them (the connection is not saved then either) and `afterwards` runs after a test
    and after a save that succeeded.
    """
    back = RedirectResponse(f"/settings?section={section}", status_code=303)
    key = api_key.strip() or services.draft_key(url, _draft_read(account, prefix) or {})
    # A key that does not pass the check (a character outside ASCII) is not put into the
    # draft: otherwise the next Test or Save with an empty field would try it again
    # instead of the saved one and the administrator would get the same error until the draft expires.
    filled = {"enabled": enabled == "1", "url": url.strip(), "api_key": "" if services.key_error(key) else key}
    with_own = {**filled, **(own or {})}
    saved_url = app.stored_settings()["url"]

    if action == "test":
        _draft_save(account, prefix, with_own)
        saved_key = db.get_setting(f"{prefix}_api_key", "")
        # The saved key goes only to its own server (a Save is refused the same way, by save_settings).
        refused = services.key_refused(url, key, saved_url, saved_key)
        if refused:
            _flash(request, refused, "error")
            return back
        ok, text = on_loop(app.check_connection, url, key or saved_key)
        if ok:
            _flash(request, "Connection works: {name} {version}", "success", name=name(), version=text)
        else:
            _flash(request, "The connection failed: {reason}", "error", reason=text)
        afterwards()
        return back

    error = own_error or app.save_settings(enabled == "1", url, key)
    if error:
        # A failed save must not throw away what the person filled in. Without an error of their own the app's own
        # settings are saved already: the form shows the saved ones.
        _draft_save(account, prefix, with_own if own_error else filled)
        _flash(request, error, "error")
        return back
    _draft_clear(account, prefix)
    _flash(request, "{name} settings saved.", "success", name=name())
    afterwards()
    # Another address and downloaded data: it may be another instance (HD and 4K,
    # a reinstall). Its record ids start from 1 again and an upsert would silently
    # mix both histories. It must not delete by itself (it may be just a new name
    # of the same machine) - it only says so.
    if saved_url and app.stored_settings()["url"].rstrip("/") != saved_url.rstrip("/") and record_count():
        _flash(request, ADDRESS_CHANGE, "warning", name=name())
    return back


async def sync_now(request: Request, app: Any, name: str, connected: bool) -> dict[str, Any] | None:
    """Synchronises an *Arr app or Seerr at once. The caller says how it ended; None = it did not, and why is said here.

    It runs within the request (not in the background), so that the result shows right
    in the message. With a home library it is a few seconds; the first synchronisation
    of a huge history may take longer - then the task does it for the person.
    """
    if not connected:
        _flash(request, "Enable the app and save its address and API key first.", "error")
        return None
    try:
        return await app.synchronize()
    except services.ServiceError as error:
        _flash(request, "Sync failed: {reason}", "error", reason=error.translated())
    except Exception as error:   # noqa: BLE001 - the error is shown, the page must not fall
        log.exception("%s sync failed", name)
        _flash(request, "Sync failed: {reason}", "error", reason=i18n.error_text(error))
    return None


async def delete_downloaded(request: Request, app: Any, name: str, section: str) -> RedirectResponse:
    """Deletes what was downloaded from an *Arr app or from Seerr - after a database backup, not without it, and never
    during a synchronisation."""
    back = RedirectResponse(f"/settings?section={section}", status_code=303)
    if app.sync_running():
        _flash(request, "{name} sync is running right now, the downloaded data cannot be deleted yet. Try again in a moment.",
               "error", name=name)
        return back
    if _backup_failed(request, await tasks.backup_before_delete(),
                      "The downloaded data was not deleted because the backup before it failed: {reason}"):
        return back
    try:
        count = await app.delete_downloaded_data()      # in a thread, under the synchronisation lock
    except services.ServiceError as error:      # a synchronisation started during the backup
        _flash(request, error.translated(), "error")
        return back
    _flash(request, "Deleted {n} downloaded records from {name}.", "success", n=count, name=name)
    return back


def time_from_form(hour: str, minute: str, saved: str, default: str) -> str:
    """"HH:MM" from the form's two fields.

    `_clamp` guards the range and pads with a zero (typed "3" and "5" is "03:05"), `valid_time` is the last safeguard:
    what still would not fit the shape is saved as the default, not as a broken schedule. A cleared or nonsense field
    keeps the saved part (zero would silently turn it into midnight).
    """
    saved_hour, saved_minute = saved.split(":")
    return tasks.valid_time(f"{int(_clamp(hour, 0, 23, int(saved_hour))):02d}:{int(_clamp(minute, 0, 59, int(saved_minute))):02d}", default)


def _weekdays() -> list[tuple[int, str]]:
    """(number, name) for the day choice - Monday is zero, as in Python."""
    names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    return [(number, _t(name)) for number, name in enumerate(names)]


def _capacity_for_form() -> dict[str, Any]:
    """The capacity entered by hand back into the field - in the unit the person chose."""
    size = db.get_int_setting(scanner.CAPACITY_KEY, 0, 10 ** 18, 0)
    unit = db.get_setting("library_capacity_unit", "GB")
    if unit not in CAPACITY_UNITS:
        # Older settings did not know the unit - with large values
        # terabytes read better.
        unit = "TB" if size >= 1024 ** 4 else "GB"
    return {"capacity_amount": size // CAPACITY_UNITS[unit],
            "capacity_unit_name": unit}


def _generation_mismatch(chosen: str = "") -> bool:
    """Does the server report another generation than the one chosen by hand (saved, or `chosen` in a draft)?"""
    chosen = chosen or db.get_setting(jellyfin.GENERATION_KEY, "auto")
    detected = db.get_setting(jellyfin.VERSION_KEY, "")
    if chosen not in ("12", "10") or not detected:
        return False
    return jellyfin.server_version(detected)[0] != int(chosen)

