"""Settings → *Arr: saving, the connection test, synchronisation and deleting downloaded data.

A part of the subpackage web/settings (see jellyscope/web/settings/__init__.py).
The routes are the same for all the apps of the *Arr page: what each can do and where it
saves is told by the list of apps (jellyscope/arr/registry.py), what happens to the form
is shared with Seerr (common.py).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from ... import app_links
from ...arr import registry
from ..base import _flash, require_admin
from .common import delete_downloaded, save_or_test, sync_now

router = APIRouter()


def _app(key: str) -> registry.App:
    if key not in registry.APPS:
        raise HTTPException(status_code=404)
    return registry.APPS[key]


@router.post("/settings/arr/{app}")
def settings_arr(
    request: Request,
    app: str,
    enabled: str = Form(""),
    url: str = Form(""),
    api_key: str = Form(""),
    action: str = Form("save"),
    # Prowlarr's measuring of the indexers' status in the background: the switch, its interval and the mark that the
    # form has them (an unticked box sends nothing, the same as a form without the fields - another app's, a tab
    # opened before).
    watch: str = Form(""),
    watch_interval: str = Form(""),
    watch_field: str = Form(""),
    # The address for the browser (Sonarr and Radarr), again with the mark that the form has it.
    web: str = Form(""),
    web_field: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """Saves or tests one app - by the button the form was sent with.

    An app with settings of its own (Prowlarr's measuring) saves them with Save, whatever the connection's result:
    they do not depend on it. A cleared interval keeps the saved one. The test keeps them in the draft as typed.
    """
    chosen = _app(app)
    own: dict[str, Any] = {}
    own_error = ""
    if watch_field and chosen.save_watch_settings:
        own["watch"] = {"enabled": watch == "1", "interval": watch_interval.strip()}
        if action != "test":
            chosen.save_watch_settings(watch == "1", watch_interval)
    if web_field and app in app_links.WITH_WEB_ADDRESS:
        own["web"] = web.strip()
        web_url, own_error = app_links.checked_web_address(web)
        if action != "test" and not own_error:
            app_links.save_web_address(app, web_url)
    return save_or_test(request, account, chosen, f"arr_{app}", "arr", enabled=enabled, url=url, api_key=api_key, action=action,
                        name=chosen.shown_name, record_count=chosen.event_count, own=own,
                        own_error=own_error)


@router.post("/settings/arr/{app}/sync")
async def settings_arr_sync(request: Request, app: str, account: dict[str, Any] = Depends(require_admin)):
    """Synchronise now: downloads the new history of one app at once."""
    chosen = _app(app)
    name = chosen.shown_name()
    result = await sync_now(request, chosen, name, app in registry.connected())
    if result is not None:
        _flash(request, "{name}: {n} history records added.", "success", name=name, n=result["new_count"])
    return RedirectResponse("/settings?section=arr", status_code=303)


@router.post("/settings/arr/{app}/delete")
async def settings_arr_delete(request: Request, app: str, account: dict[str, Any] = Depends(require_admin)):
    """Deletes the downloaded history of one app - after a database backup, not without it."""
    chosen = _app(app)
    return await delete_downloaded(request, chosen, chosen.shown_name(), "arr")
