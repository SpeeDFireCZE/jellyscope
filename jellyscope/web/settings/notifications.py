"""Notifications: channels, events, texts, the test message.

A part of the subpackage web/settings (see jellyscope/web/settings/__init__.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData
from typing import Any

from ... import db, i18n, notifications, tasks
from ..base import _clamp, _flash, require_admin, sent_form
from .common import time_from_form

router = APIRouter()


def _switch(ticked: str) -> str:
    return "1" if ticked else "0"


def _typed(field: str, value: str) -> dict[str, str]:
    """A secret only when something was typed: the saved one is not written into the form (db.SECRET_SETTINGS), so an
    empty field means "leave as it was"."""
    return {field: value.strip()} if value.strip() else {}


@router.post("/settings/notifications")
def settings_notifications(
    request: Request,
    smtp_enabled: str = Form(""),
    smtp_host: str = Form(""),
    smtp_port: str = Form(""),
    smtp_user: str = Form(""),
    smtp_password: str = Form(""),
    smtp_from: str = Form(""),
    smtp_to: str = Form(""),
    smtp_tls: str = Form(""),
    smtp_verify: str = Form(""),
    discord_enabled: str = Form(""),
    discord_webhook: str = Form(""),
    telegram_enabled: str = Form(""),
    telegram_token: str = Form(""),
    telegram_chat: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """The settings of the channels notifications go through."""
    # A cleared or missing number keeps the saved one (FastAPI gives it the parameter's default).
    port = _clamp(smtp_port, 1, 65535, db.get_int_setting(notifications.setting_key("smtp", "port"), 1, 65535, 587))
    channels = {
        "smtp": {"enabled": _switch(smtp_enabled), "host": smtp_host.strip(), "port": port, "user": smtp_user.strip(),
                 "sender": smtp_from.strip(), "recipient": smtp_to.strip(), "tls": _switch(smtp_tls),
                 "verify": _switch(smtp_verify), **_typed("password", smtp_password)},
        "discord": {"enabled": _switch(discord_enabled), **_typed("webhook", discord_webhook)},
        "telegram": {"enabled": _switch(telegram_enabled), "chat": telegram_chat.strip(), **_typed("token", telegram_token)},
    }
    # The saved password goes only to the server it was saved for, and only encrypted and checked if it was so (audit
    # 14 Dec 2026, A5-01 - the rule of the keys, services.key_refused): an empty field with another host, or with
    # encryption or the certificate check switched off, would have sent it there at the next test or alarm. The mail
    # server stays as it was then; what else was typed is saved.
    refused = _smtp_password_refused(smtp_host, smtp_port, smtp_password, smtp_tls, smtp_verify)
    if refused:
        for field in ("host", "port", "tls", "verify", "user", "sender"):       # the login belongs to its server
            del channels["smtp"][field]
    db.set_settings({notifications.setting_key(channel, field): value
                     for channel, fields in channels.items() for field, value in fields.items()})
    if refused:
        _flash(request, SMTP_PASSWORD_FOR_ANOTHER_SERVER, "error")
        return RedirectResponse("/settings?section=notifications", status_code=303)

    # A channel switched on with values not filled in is a silent trap: the settings are
    # saved, nothing reports an error - and a person relies on notifications that never
    # come. It is said at once, not only at the first alarm.
    unfinished = [k for k in notifications.CHANNELS
                  if notifications.channel_enabled(k)
                  and not notifications.channel_configured(k)]
    if unfinished:
        _flash(request,
               "Channels saved, but these are switched on and not filled in: "
               "{channels}. Until you do, nothing is sent through them.", "warning",
               channels=", ".join(notifications.NAMES.get(k, k) for k in unfinished))
    else:
        _flash(request, "Channels saved.", "success")
    return RedirectResponse("/settings?section=notifications", status_code=303)


# The stored secrets a "Forget" button removes: the button's value -> the channel, its field and the message.
FORGETTABLE_SECRETS: dict[str, tuple[str, str, str]] = {
    "smtp_password": ("smtp", "password", "Stored e-mail password forgotten."),
    "discord_webhook": ("discord", "webhook", "Stored Discord webhook forgotten."),
    "telegram_token": ("telegram", "token", "Stored Telegram bot token forgotten."),
}


@router.post("/settings/notifications/forget")
def settings_notification_forget(
    request: Request,
    secret: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """Forgets one stored secret of a channel: the SMTP password, the Discord webhook or the Telegram token.

    An empty field keeps the stored value (see _typed), so without this a leaked webhook or a password
    no longer wanted stayed in the settings and in every backup. The name is compared against a fixed list -
    nothing else from the form may get to a setting.
    """
    if secret not in FORGETTABLE_SECRETS:
        _flash(request, "Unknown field.", "error")
        return RedirectResponse("/settings?section=notifications", status_code=303)
    channel, field, message = FORGETTABLE_SECRETS[secret]
    db.set_setting(notifications.setting_key(channel, field), "")
    _flash(request, message, "success")
    return RedirectResponse("/settings?section=notifications", status_code=303)


@router.post("/settings/notifications/events")
def settings_notification_events(
    request: Request,
    event_collector: str = Form(""),
    event_free_space: str = Form(""),
    event_backup: str = Form(""),
    event_summary: str = Form(""),
    silence_minutes: str = Form(""),
    free_space_days: str = Form(""),
    summary_day: str = Form(""),
    summary_hour: str = Form(""),
    summary_minute: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """What to notify of and when."""
    # A cleared or missing number keeps the saved one, never the default - as the tasks' intervals do.
    def number(key: str, text: str, minimum: int, maximum: int, default: int) -> str:
        return _clamp(text, minimum, maximum, db.get_int_setting(key, minimum, maximum, default))

    saved_time = tasks.valid_time(db.get_setting("notify_summary_time", "09:00"), "09:00")
    db.set_settings({
        notifications.event_key("collector"): _switch(event_collector),
        notifications.event_key("space"): _switch(event_free_space),
        notifications.event_key("backup"): _switch(event_backup),
        notifications.event_key("summary"): _switch(event_summary),
        "notify_quiet_minutes": number("notify_quiet_minutes", silence_minutes, 5, 1440, notifications.DEFAULT_QUIET_MINUTES),
        "notify_space_days": number("notify_space_days", free_space_days, 1, 365, notifications.DEFAULT_SPACE_DAYS),
        "notify_summary_day": number("notify_summary_day", summary_day, 0, 6, 0),
        "notify_summary_time": time_from_form(summary_hour, summary_minute, saved_time, "09:00"),
    })
    _flash(request, "Saved.", "success")
    return RedirectResponse("/settings?section=notifications", status_code=303)


@router.post("/settings/notifications/texts")
def settings_notification_texts(
    request: Request,
    form: FormData = Depends(sent_form),
    account: dict[str, Any] = Depends(require_admin),
):
    """Custom wording of the messages. An empty field = the default text.

    It is read from the form directly, because messages keep coming and each has two
    fields; signing for all of them separately means forgetting one.
    A text equal to the default is saved as empty - otherwise the old one would
    stay after a change of the app's language, though nobody rewrote it.
    """
    wording = {}
    for message in notifications.MESSAGES:
        # The field text_<message>_subject / _text, the stored part subject / body.
        for field, part, default in (("subject", "subject", message.subject), ("text", "body", message.text)):
            if part == "body" and not message.text:
                continue
            value = str(form.get(f"text_{message.key}_{field}") or "").strip()
            value = value[:notifications.MAX_TEXT_LENGTH]
            if value in (default, i18n.translate(default)):
                value = ""
            wording[notifications.text_key(message.key, part)] = value
    db.set_settings(wording)
    _flash(request, "Message wording saved. An empty field means the default wording.",
           "success")
    return RedirectResponse("/settings?section=notifications#texts", status_code=303)


SMTP_PASSWORD_FOR_ANOTHER_SERVER = ("The e-mail server was not changed, the rest is saved. To change the server or its "
                                    "encryption, fill in the password again: the saved one is sent only to the server it "
                                    "was saved for, encrypted as it was.")


def _smtp_password_refused(host: str, port: str, typed: str, tls: str, verify: str) -> bool:
    """Would an empty password field send the saved SMTP password to another server, unencrypted, or to any server
    that answers TLS (the certificate check switched off)? (A5-01) Spaces are an empty field: saving strips them and
    keeps the saved password (the final review of 14 Dec 2026). Without a server nothing is sent anywhere."""
    key = notifications.setting_key
    if (typed or "").strip() or not host.strip() or not db.get_setting(key("smtp", "password"), ""):
        return False
    saved_host = db.get_setting(key("smtp", "host"), "").strip().lower()
    saved_port = db.get_int_setting(key("smtp", "port"), 1, 65535, 587)
    new_port = int(_clamp(port, 1, 65535, saved_port))
    other_server = (host.strip().lower(), new_port) != (saved_host, saved_port)
    encryption_off = db.get_setting(key("smtp", "tls"), "") == "1" and not tls
    check_off = db.get_setting(key("smtp", "verify"), "1") != "0" and not verify
    return other_server or encryption_off or check_off


@router.post("/settings/notifications/test")
async def settings_notification_test(
    request: Request,
    channel: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    """A test message through one channel.

    The channel is compared against a fixed list - nothing else may get from
    the form into sending.
    """
    if channel not in notifications.CHANNELS:
        _flash(request, "Unknown channel.", "error")
        return RedirectResponse("/settings?section=notifications", status_code=303)

    result = await notifications.send_test(channel)
    if result.get("ok"):
        _flash(request, "Test message sent.", "success")
    else:
        _flash(request, "Could not send: {error}", "error",
               error=result.get("error") or "?")
    return RedirectResponse("/settings?section=notifications", status_code=303)
