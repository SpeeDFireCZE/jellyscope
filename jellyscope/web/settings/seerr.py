"""Settings → Seerr: saving, the connection test, synchronisation and deleting the saved requests.

A part of the subpackage web/settings (see jellyscope/web/settings/__init__.py).
What is saved and how is in the package jellyscope/seerr/ - here are only the routes; what happens
to the form is shared with the *Arr apps (common.py).
The section stands in Settings right after Jellyfin (Seerr does not belong to *Arr).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from ... import seerr
from ..base import _flash, on_loop, require_admin
from .common import delete_downloaded, save_or_test, sync_now

router = APIRouter()


@router.post("/settings/seerr")
def settings_seerr(
    request: Request,
    enabled: str = Form(""),
    url: str = Form(""),
    api_key: str = Form(""),
    action: str = Form("save"),
    account: dict[str, Any] = Depends(require_admin),
):
    """Saves or tests Seerr - by the button the form was sent with.

    Both are also the moment to find out whether Seerr hands out images ("Enable
    Image Caching") - whoever has just switched the option on in Seerr reaches for the test
    first. The saved Seerr is asked (only that one has requests and posters).
    """
    return save_or_test(request, account, seerr, "seerr", "seerr", enabled=enabled, url=url, api_key=api_key, action=action,
                        name=lambda: seerr.NAME, record_count=seerr.request_count, afterwards=lambda: on_loop(seerr.check_images))


@router.post("/settings/seerr/sync")
async def settings_seerr_sync(request: Request, account: dict[str, Any] = Depends(require_admin)):
    """Synchronise now: downloads the requests at once."""
    result = await sync_now(request, seerr, seerr.NAME, seerr.is_connected())
    if result is not None:
        _flash(request, "{n} requests added, {total} in Seerr, {deleted} deleted.", "success",
               n=result["new_count"], total=result["total"], deleted=result["deleted_count"])
    return RedirectResponse("/settings?section=seerr", status_code=303)


@router.post("/settings/seerr/delete")
async def settings_seerr_delete(request: Request, account: dict[str, Any] = Depends(require_admin)):
    """Deletes the saved requests - after a database backup, not without it; never during a synchronisation."""
    return await delete_downloaded(request, seerr, seerr.NAME, "seerr")
