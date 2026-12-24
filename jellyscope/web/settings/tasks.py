"""Synchronisation, stopping, the technical scan, scheduled tasks and the log.

A part of the subpackage web/settings (see jellyscope/web/settings/__init__.py)."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from starlette.datastructures import FormData
from typing import Any

from ... import applog, conversion, db, i18n, purge, scanner, stats, tasks
from ..base import _clamp, _flash, _task_running, require_admin, sent_form, spawn
from .common import time_from_form

router = APIRouter()


@router.post("/settings/sync")
async def settings_sync(request: Request, account: dict[str, Any] = Depends(require_admin)):
    """Starts the library synchronisation in the background.

    It is not run right in this function - with a large library the browser
    would wait for the response for minutes and it would look frozen.
    The task is fired off and the answer comes at once.
    """
    if not _task_running(request):
        spawn(scanner.sync_library(), "library sync")
        _flash(request, "Library sync started.", "info")
        # `wait=task` lets the page wait and refreshes it when done -
        # otherwise a person looks at "running" with no idea when it is finished.
        return RedirectResponse("/settings?section=jellyfin&wait=task",
                                status_code=303)
    return RedirectResponse("/settings?section=jellyfin", status_code=303)


@router.post("/settings/stop")
async def settings_stop(
    request: Request,
    back: str = Form("tasks"),
    account: dict[str, Any] = Depends(require_admin),
):
    """Asks the running task to end.

    The task is not interrupted in the middle of work - it finishes the item in hand and only
    then ends. Hence nothing is waited for here either: only the instruction is passed on.
    """
    if scanner.request_stop():
        _flash(
            request,
            "The stop request has been passed on. The task will finish the item it is on and stop. The page "
            "then refreshes itself.",
            "info",
        )
    else:
        _flash(request, "No task is running right now.", "warning")

    section = back if back in ("tasks", "jellyfin", "data") else "tasks"
    # `wait=task` tells the page to wait and refresh itself once
    # the task really ends. So the user need not guess when it is time.
    wait = "&wait=task" if scanner.stop_requested() else ""
    return RedirectResponse(f"/settings?section={section}{wait}", status_code=303)


@router.post("/settings/scan")
async def settings_scan(
    request: Request,
    mode: str = Form("missing"),
    library_id: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """Starts the technical analysis of files through ffprobe.

    `library_id` is sent by the button right at the note on a library's detail -
    then only that library is analysed and the person comes back to it.
    """
    # Where to return after starting. Only the id of a library that really exists;
    # a foreign value from the form must not get into the redirect's address.
    # Without a library back among Tasks - that is where the buttons are.
    back_url = "/settings?section=tasks"
    if library_id and await asyncio.to_thread(stats.library, library_id):
        back_url = f"/library/{library_id}"
    else:
        library_id = ""

    if db.get_setting("tech_source") != "ffprobe":
        _flash(
            request,
            "The technical data source is set to Jellyfin. "
            "Switch it to ffprobe and save the settings.",
            "warning",
        )
        return RedirectResponse(back_url, status_code=303)

    if not _task_running(request):
        spawn(scanner.run_tech_scan(only_missing=(mode == "missing"), library_id=library_id or None), "file analysis")
        _flash(request, "File analysis started.", "info")
        separator = "&" if "?" in back_url else "?"
        return RedirectResponse(f"{back_url}{separator}wait=task", status_code=303)

    return RedirectResponse(back_url, status_code=303)


@router.post("/settings/conversion-notice/close")
def conversion_notice_close(account: dict[str, Any] = Depends(require_admin)):
    """Closes the stripe about the backup before the conversion (the backup itself stays its 30 days)."""
    db.set_setting(conversion.NOTICE_CLOSED_SETTING, "1")
    return RedirectResponse("/settings?section=tasks", status_code=303)


def _schedule(task: tasks.Task, form: FormData) -> dict[str, str]:
    """A task's time and interval - both are on the page - as settings."""
    hour, minute = (str(form.get(f"time_{task.key}_{part}", "")) for part in "hm")
    values = {task.time_setting: time_from_form(hour, minute, tasks.daily_time(task), task.default_time)}
    minutes = _interval_from_form(task, form)
    if minutes is not None:
        values[task.interval_setting] = str(minutes)
    return values


def _interval_from_form(task: tasks.Task, form: FormData) -> int | None:
    """The interval in minutes from the number and its unit (minutes, hours), at most a week; no limit below
    (28. 11. 2026: "leave the intervals without a limit"). None = keep the saved one - a cleared or nonsense field.
    A page opened before this version sends `minutes_<key>`."""
    raw = str(form.get(f"interval_{task.key}", form.get(f"minutes_{task.key}", ""))).strip()
    try:
        number = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return None
    per_unit = 60 if form.get(f"unit_{task.key}") == "hours" else 1
    return max(0, min(10080, number * per_unit))


@router.post("/settings/tasks")
def tasks_save(request: Request, form: FormData = Depends(sent_form), account: dict[str, Any] = Depends(require_admin)):
    """Saves the settings of all tasks at once.

    A tick box is sent only when ticked, so a task of the page is told by its other fields. What the page did not
    have is left alone: a task that came with an upgrade while the page was open, pg_dump's path (PostgreSQL only).
    """
    def number(field: str, minimum: int, maximum: int, saved: int) -> str:
        # A cleared or missing number keeps the saved one, never the default: with the clean-up on, 365 in place of ten
        # years deleted the older history the next night, and 7 pruned the kept backups at the next run.
        return _clamp(str(form.get(field, "")), minimum, maximum, saved)

    on_page = [task for task in tasks.TASKS.values()
               if any(field in form for field in (f"enabled_{task.key}", f"time_{task.key}_h", f"interval_{task.key}", f"minutes_{task.key}"))]
    values: dict[str, str] = {}
    for task in on_page:
        values |= {task.enabled_setting: "1" if form.get(f"enabled_{task.key}") else "0", **_schedule(task, form)}
    # How much history is kept is saved even when purging is off - once it is switched on, the number the person saw on
    # the page is to hold.
    values |= {purge.RETENTION_KEY: number("history_retention_days", purge.MIN_DAYS, purge.MAX_DAYS, purge.retention_days()),
               "backup_keep": number("backup_keep", 1, 365, db.get_int_setting("backup_keep", 1, 365, 7)),
               applog.DAYS_KEY: number("logrotate_days", 1, applog.MAX_DAYS, tasks.rotation_days()),
               applog.COUNT_KEY: number("logrotate_count", 1, applog.MAX_COUNT, tasks.rotation_count())}
    values |= {field: str(form[field]).strip() for field in ("backup_path", "pg_dump_path") if field in form}
    folder = values.get("backup_path", "")
    problem = tasks.folder_problem(folder) if folder and folder != db.get_setting("backup_path", "") else None
    if problem:
        del values["backup_path"]
    db.set_settings(values)
    for task in on_page:
        mode = form.get(f"mode_{task.key}")
        if mode in ("daily", "interval") and mode != db.get_setting(task.mode_setting, ""):
            tasks.set_mode(task, mode == "daily")
    applog.set_count(tasks.rotation_count())

    if problem:
        _flash(request, "The backup folder was not changed, {folder} cannot be used: {reason}. The other settings are saved.",
               "error", folder=folder, reason=problem.translated())
    else:
        _flash(request, "Task settings saved.", "success")
    return RedirectResponse("/settings?section=tasks", status_code=303)


@router.get("/settings/log/download")
def log_download(file: str = "",
                 account: dict[str, Any] = Depends(require_admin)):
    """Downloads a log - a rotated backup too, until the rotation deletes it.

    The name is checked against the log folder (applog.downloadable), otherwise any
    file could be downloaded through the address. Secret values are replaced
    with asterisks the same as in the listing on the page.
    """
    path = applog.downloadable(file)
    if path is None:
        raise HTTPException(status_code=404, detail="There is no such log here.")
    return StreamingResponse(
        applog.masked_lines(path), media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{path.name}"',
                 "Cache-Control": "no-store"})


@router.post("/settings/tasks/run")
async def tasks_run(
    request: Request,
    key: str = Form(...),
    account: dict[str, Any] = Depends(require_admin),
):
    """Running a task by hand.

    The task is fired off in the background and the answer comes at once - with a large
    library the browser would otherwise wait for minutes and it would look frozen.
    """
    task = tasks.TASKS.get(key)
    if task is None:
        _flash(request, "Unknown task.", "error")
    elif scanner.is_scan_running() and key in ("sync", "recent", "tech"):
        # "recent" used to be missing here, so it could be started alongside a scan -
        # and the second task then only hit the lock and ended silently.
        _flash(request, "Another task is already running, wait for it to finish.", "warning")
    elif tasks.is_running(key):
        # The same task runs already (the scheduler's run, or a click before): it does not start a second time.
        _flash(request, "{task}: {state}", "warning",
               task=i18n.translate(task.name), state=i18n.translate("is already running."))
    else:
        spawn(tasks.run_now(key), f"task {key}")
        # The task's name is a constant of tasks.py: it is translated like the rest of the message.
        _flash(request, "{task}: {state}", "info",
               task=i18n.translate(task.name),
               state=i18n.translate("started."))
        # The page waits and refreshes itself when done - the same as
        # with the library synchronisation.
        return RedirectResponse("/settings?section=tasks&wait=task", status_code=303)

    return RedirectResponse("/settings?section=tasks", status_code=303)
