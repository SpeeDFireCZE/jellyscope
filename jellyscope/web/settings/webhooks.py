"""Webhooks: saving, deleting and testing them (jellyscope/webhooks/).

A part of the subpackage web/settings (see jellyscope/web/settings/__init__.py). The administrator's only; the demo
stops every form already (web.demo_mode_middleware). Every answer goes back to the section, the result as a toast.
Saving, deleting and forgetting are plain `def`: they write to the database and run in a thread, so a locked
database does not stop the application's event loop.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from ...webhooks import delivery, store
from ..base import _flash, require_admin

router = APIRouter()
SECTION = "/settings?section=webhooks"


def _id(text: str) -> int | None:
    return int(text) if text.strip().isdigit() else None


@router.post("/settings/webhooks/save")
def settings_webhook_save(
    request: Request,
    webhook_id: str = Form(""),
    name: str = Form(""),
    url: str = Form(""),
    token: str = Form(""),
    events: list[str] = Form([]),
    enabled: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """A new webhook (empty id) or a change of one. An empty token keeps the saved one for the same server."""
    error = store.save_webhook(_id(webhook_id), name, url, token, events, bool(enabled))
    if error:
        _flash(request, error, "error")
    else:
        _flash(request, "Webhook saved.", "success")
    return RedirectResponse(SECTION, status_code=303)


@router.post("/settings/webhooks/delete")
def settings_webhook_delete(
    request: Request,
    webhook_id: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    number = _id(webhook_id)
    if number is not None:
        store.delete_webhook(number)
        _flash(request, "Webhook deleted.", "success")
    return RedirectResponse(SECTION, status_code=303)


@router.post("/settings/webhooks/forget-token")
def settings_webhook_forget_token(
    request: Request,
    webhook_id: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """The webhook sends no token any more."""
    number = _id(webhook_id)
    if number is not None:
        store.forget_token(number)
        _flash(request, "Token forgotten.", "success")
    return RedirectResponse(SECTION, status_code=303)


@router.post("/settings/webhooks/test")
async def settings_webhook_test(
    request: Request,
    webhook_id: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """The test event to one webhook at once; the toast says whether it arrived."""
    number = _id(webhook_id)
    result = await delivery.send_test(number) if number is not None else None
    if result is None or result.get("error") == store.NOT_FOUND:
        _flash(request, store.NOT_FOUND, "error")
    elif result.get("ok"):
        _flash(request, "Test message sent.", "success")
    else:
        _flash(request, "Could not send: {error}", "error", error=result.get("error") or "?")
    return RedirectResponse(SECTION, status_code=303)
