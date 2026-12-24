"""What the administrator does with the archive: assigning a title to another one, merging the whole archive into another
library, deleting.

A part of the web package (see jellyscope/web/__init__.py). The archive itself is shown by web/library.py (a library's
Media tab, an item's page). Nothing in it changes by itself; whatever cannot be taken back asks first and makes a backup
of the database - when the backup fails, nothing is changed.
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.datastructures import FormData

from .. import i18n, scanner, stats, tasks
from .base import _backup_failed, _flash, _task_running, on_loop, require_admin, sent_form

router = APIRouter()

NOT_DELETED = "Nothing was deleted because the backup failed first: {reason}"
NOT_MOVED = "Nothing was moved because the backup failed first: {reason}"


@router.post("/item/{item_id}/delete")
def item_delete(
    request: Request,
    item_id: str,
    account: dict[str, Any] = Depends(require_admin),
):
    """Irreversibly deletes an archived item with its history.

    Only for the administrator and only by hand. Nothing is ever deleted
    automatically - an item that vanishes from Jellyfin is only archived. When
    Jellyfin drops out for a while, the history would otherwise be lost over a
    temporary outage.

    A backup before deleting, the same as with forgetting a viewer: whoever clicked
    the wrong title has something to come back from. When the backup fails,
    nothing is deleted.
    """
    back = RedirectResponse(f"/item/{item_id}", status_code=303)
    # Only a title from the archive. A title that is in the library would lose
    # its history and the next synchronisation would create it again empty.
    item = stats.item(item_id)
    if item is None or not item.get("is_missing"):
        _flash(request, "The item does not exist." if item is None
               else "Only a title from the archive can be deleted.", "error")
        return back
    if _backup_failed(request, on_loop(tasks.backup_before_delete), NOT_DELETED):
        return back

    result = stats.delete_item(item_id)
    if result.get("status") != "ok":
        _flash(request, result.get("message", "Deleting failed."), "error")
        return back

    name = result["name"]
    if result.get("series_name"):
        name = f"{result['series_name']} - {name}"
    _flash(
        request,
        "Deleted: {name} (and {n} records from the history).",
        "success",
        name=name, n=result["plays"],
    )
    return RedirectResponse("/library", status_code=303)


@router.get("/archive/search")
def archive_search(q: str = "", account: dict[str, Any] = Depends(require_admin)):
    """Live titles for choosing the target of an assignment - JSON for the window in the browser.

    Only for the administrator, the same as the assignment itself. Only what the
    window shows is returned: the id, the label, the library and the file's name (not
    the whole path - that tells more about the server's disk than the choice needs).
    """
    return JSONResponse(stats.find_existing(q))


@router.post("/item/{item_id}/assign")
def item_assign(
    request: Request,
    item_id: str,
    target: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """The history of an archived item moves to the chosen title, the item vanishes."""
    back = RedirectResponse(f"/item/{item_id}", status_code=303)
    try:
        stats.check_assignment(item_id, target)
        if _backup_failed(request, on_loop(tasks.backup_before_delete), NOT_MOVED):
            return back
        result = stats.assign_to_other(item_id, target)
    except stats.AssignmentError as error:
        _flash(request, str(error), "error")
        return back
    _flash(request, "Assigned: {old} → {new} ({n} playbacks). The archived item is deleted.",
           "success", old=result["z"], new=result["to"], n=result["playbacks"])
    return RedirectResponse(f"/item/{result['new_id']}", status_code=303)


@router.post("/library/{library_id}/archive/assign")
def archive_assign(
    request: Request,
    library_id: str,
    form: FormData = Depends(sent_form),
    account: dict[str, Any] = Depends(require_admin),
):
    """Assigning in bulk from the archive window.

    The form carries the fields `target_<id of the archived item>`. An empty field =
    that item is left alone. One backup for the whole batch, not for every
    row - and a check of all pairs before it, so that a typo in one does not
    cause a needless backup.
    """
    pairs: list[tuple[str, str]] = []
    for key, value in form.multi_items():
        if not key.startswith("target_") or not str(value).strip():
            continue
        pairs.append((key[len("target_"):], str(value).strip()))
    back = _to_archive(library_id)
    # It changes only after the summary is confirmed. The button "Yes, assign" is
    # the only one that sends this field - sending another way (Enter in the
    # form, a page without the script) changes nothing.
    if form.get("confirmed") != "1":
        _flash(request, "Nothing changed. The assignment happens only after the summary is confirmed.",
               "info")
        return back
    if not pairs:
        _flash(request, "Nothing assigned: no title had a target chosen.", "info")
        return back

    errors: list[str] = []
    valid: list[tuple[str, str]] = []
    for old, new in pairs:
        try:
            stats.check_assignment(old, new)
            valid.append((old, new))
        except stats.AssignmentError as error:
            errors.append(str(error))
    if not valid:
        _flash(request, "Nothing was assigned: {reason}", "error", reason=errors[0])
        return back
    if _backup_failed(request, on_loop(tasks.backup_before_delete), NOT_MOVED):
        return back

    titles = plays = 0
    for old, new in valid:
        try:
            result = stats.assign_to_other(old, new)
        except stats.AssignmentError as error:
            errors.append(str(error))
            continue
        titles += 1
        plays += result["playbacks"]
    _flash(request, "Titles assigned: {t}, playbacks moved: {n}. The archived items are deleted.",
           "success" if not errors else "warning", t=titles, n=plays)
    return back


def _to_archive(library_id: str) -> RedirectResponse:
    return RedirectResponse(f"/library/{library_id}?tab=media&archived=1", status_code=303)


def _counted(result: dict[str, Any]) -> dict[str, str]:
    """The files and the playbacks of a result in words, for a sentence: "80 files", "40 playbacks"."""
    return {"files": i18n.translate_plural("{n} files", result["files"]), "plays": i18n.translate_plural("{n} playbacks", result["plays"])}


@router.post("/library/{library_id}/archive/merge")
async def archive_merge(request: Request, library_id: str, target: str = Form(""), account: dict[str, Any] = Depends(require_admin)):
    """Merges the archive into another library: every title that is there too, at once (stats.merge_archive_into).

    The rest stays in the archive for assigning by hand. When nothing stays and the library is no longer in Jellyfin,
    it is gone from the Library page too - so that is where the answer leads.
    """
    back = _to_archive(library_id)
    if _task_running(request):
        return back
    # The same question as the window's, before the backup: an older page, a second click.
    if target not in {found["id"] for found in await asyncio.to_thread(stats.merge_targets, library_id)}:
        _flash(request, "Nothing was merged: no title of this archive is in that library.", "info")
        return back
    if _backup_failed(request, await tasks.backup_before_delete(), NOT_MOVED):
        return back
    library, into = await asyncio.to_thread(stats.library, library_id), await asyncio.to_thread(stats.library, target)
    try:
        async with scanner.task_lock():             # no sync moves the titles meanwhile
            result = await asyncio.to_thread(stats.merge_archive_into, library_id, target)
    except stats.AssignmentError as error:
        _flash(request, str(error), "error")
        return back
    # One message: what moved, and what comes next.
    said = [i18n.translate_with("Merged into {library}: {files}, {plays}.", None, library=into["name"] if into else "?", **_counted(result))]
    if result["left"]:
        said.append(i18n.translate_with("The rest has no counterpart there ({files}): assign it to other titles by hand, or delete it.", None,
                                        files=i18n.translate_plural("{n} files", result["left"])))
    elif await asyncio.to_thread(stats.left_in, library_id) == {"files": 0, "plays": 0}:
        said.append(i18n.translate_with("Now nothing is left in {library}, so it is no longer shown.", None, library=library["name"] if library else "?"))
        back = RedirectResponse("/library", status_code=303)
    _flash(request, " ".join(said), "success", translated=True)
    return back


@router.post("/library/{library_id}/archive/delete")
def archive_delete(
    request: Request,
    library_id: str,
    form: FormData = Depends(sent_form),
    account: dict[str, Any] = Depends(require_admin),
):
    """Deleting in bulk from the archive window - titles with their history.

    The form carries the field `delete` with the id of every ticked item. Only
    what really is in this library's archive is deleted (see
    `stats.only_archived`). One backup for the whole batch, and only when there is
    something to delete.
    """
    back = _to_archive(library_id)
    # Deleting happens only after confirming. The button "Yes, delete" is the only
    # one that sends this field.
    if form.get("confirmed") != "1":
        _flash(request, "Nothing was deleted. The deletion happens only after it is confirmed.", "info")
        return back
    chosen = [str(h) for h in form.getlist("delete")]
    if not stats.only_archived(chosen, library_id):
        _flash(request, "Nothing was deleted: no archived item was selected.", "info")
        return back
    if _backup_failed(request, on_loop(tasks.backup_before_delete), NOT_DELETED):
        return back

    result = stats.delete_from_archive(chosen, library_id)
    _flash(request, "Deleted from the archive. Titles: {t}, history records: {n}.", "success",
           t=result["title_count"], n=result["playbacks"])
    return back


@router.post("/library/{library_id}/delete")
async def removed_library_delete(request: Request, library_id: str, account: dict[str, Any] = Depends(require_admin)):
    """Deletes a library that is no longer in Jellyfin with its whole history (stats.delete_removed_library)."""
    back = RedirectResponse("/library", status_code=303)
    if _task_running(request):
        return back
    if await asyncio.to_thread(stats.left_in, library_id) is None:
        _flash(request, "Nothing was deleted: the library is in Jellyfin, or nobody knows it.", "info")
        return back
    if _backup_failed(request, await tasks.backup_before_delete(), NOT_DELETED):
        return back
    try:
        async with scanner.task_lock():
            result = await asyncio.to_thread(stats.delete_removed_library, library_id)
    except stats.AssignmentError as error:
        _flash(request, str(error), "error")
        return back
    _flash(request, "{library} deleted: {files}, {plays}.", "success", library=result["name"], **_counted(result))
    return back
