"""Notifications: when something goes wrong, the application is to have somebody to tell.

Jellyscope is passive - you open it when something interests you. But the
collector asks Jellyfin every few seconds, and when its token expires or the
server's address changes, the application runs on, the pages look normal and
the history QUIETLY stops. You find out three weeks later by a hole in the
chart - and the hole is mostly forever by then: plays can be imported from
Playback Reporting, but the track's language and the bitrate are not in it.

**What this module cannot do:** tell that Jellyscope is not running. When the
container falls, nobody is there to send a message. "Is the application
running at all" belongs in Uptime Kuma or a similar watcher, not here.

So only the things where a message really says something:

* `collector` - runs, but does not collect,
* `space` - a disk is running out, each disk by itself,
* `backup` - the last backup failed,
* `summary` - a weekly overview; the only one that is no failure.

On purpose there is NO "a new version is out" here. It is in the interface,
a task watches it, and as a message it is exactly the kind of noise for which
a person stops reading the channel - and then misses the first item.

Every message is sent ONLY ON A CHANGE of the state. Were it to come on every
run of the task, the watcher would be an alarm clock every ten minutes and it
would be turned off the very first day.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from datetime import datetime, timedelta, UTC
from typing import Any

from . import db, formatting, i18n
from .i18n import translate as _t


def _ts(text: str) -> str:
    """A translation into the server's language - for everything that is sent or stored.

    Notifications reach people outside the application and the language of one
    account (My account) means nothing for them. Were a message put together in
    the language of whoever just clicked "Try", it would leave differently
    than the night's one. The same for the preview of the default wording in
    Settings: it is to show what is really sent. Only a message shown on the
    page stays in the account's language (`_t`).
    """
    return i18n.translate(text, i18n.server_language())

log = logging.getLogger(__name__)

# The channels that can send. The order is the order in the settings.
CHANNELS: tuple[str, ...] = ("smtp", "discord", "telegram")

# What the channels are called in messages. "smtp" is a protocol's name, not
# something a person would look for in the settings - there it is "E-mail".
NAMES: dict[str, str] = {"smtp": "E-mail", "discord": "Discord",
                         "telegram": "Telegram"}

# The events that can be notified about. Each can be turned off apart.
EVENTS: tuple[str, ...] = ("collector", "space", "backup", "summary")

# How many minutes without a successful query already mean "does not collect".
# The collector asks by seconds, so half an hour is certainty, not impatience -
# short network outages would otherwise send a message every time.
DEFAULT_QUIET_MINUTES = 30

DEFAULT_SPACE_DAYS = 14


# ---------------------------------------------------------------------------
# The messages' texts
# ---------------------------------------------------------------------------
#
# Every message has a subject and a text. Both have a default form and the
# admin can rewrite it in Settings - an empty field means the default. The
# default texts go through translation only at the moment of sending, not when
# stored: whoever did not rewrite them gets them in the language the
# application has set right then.
#
# A failure and its end are TWO different messages. On recovery "zase to běží"
# used to be sent with the failure's name as the text - a person got
# "Jellyscope: zase to běží / sběrač nesbírá" and read it as another alarm.

class Message:
    def __init__(self, key: str, name: str, subject: str, text: str,
                 variables: tuple[tuple[str, str, str], ...] = ()) -> None:
        self.key = key                # e.g. "collector_down"
        self.name = name              # the label in Settings
        self.subject = subject        # the default subject (translated when it is sent)
        self.text = text              # the default text
        self.variables = variables    # (name, what it fills in, an example) - see below


# The variables of a message's own wording: (name, what it fills in, an example).
#
# The names are English, not Czech: an own text then holds the same in every
# interface language and there is nothing to translate. The description and the
# example are translated in the Settings window. Every message has its own -
# `{threshold}` is the collector's quiet in minutes, for space the bound in days.
COLLECTOR_VARIABLES: tuple[tuple[str, str, str], ...] = (
    ("detail", "The whole sentence saying why the collector is not collecting: the error text, or how many minutes it has been silent.",
     "the last successful request to Jellyfin was 35 minutes ago"),
    ("minutes", "How many minutes the collector has brought nothing.", "35"),
    ("threshold", "The collector silence from the settings (minutes): nothing is reported sooner.", "30"),
    ("error", "The error text the collector reports (– when there is none).", "Jellyfin is not answering (timeout)"),
)
SPACE_VARIABLES: tuple[tuple[str, str, str], ...] = (
    ("detail", "The whole sentence saying in how many days space runs out and on which disk.",
     "at the current pace disk “Films” runs out of space in 12 days"),
    ("disk", "The disk the message is about (its name from the Disks card).", "Movies"),
    ("days", "In how many days space runs out (– when the disk is not filling).", "12"),
    ("free", "How much is free on that disk now.", "480 GB"),
    ("per_day", "How much the disk fills up per day.", "5.0 GB"),
    ("threshold", "The threshold from the settings: report when space runs out sooner than in this many days.", "14"),
)
BACKUP_VARIABLES: tuple[tuple[str, str, str], ...] = (
    ("detail", "The whole text: why the backup failed and when the last good one was made.",
     "No space left on device. The last good backup is from 23.12.2026 03:30."),
    ("error", "Why the backup failed.", "No space left on device"),
    ("last", "When the last good backup was made (– when there is none).", "23.12.2026 03:30"),
)


MESSAGES: tuple[Message, ...] = (
    Message("collector_down", "Collector not collecting",
            "Jellyscope: the collector is not collecting",
            "The collector is running but gets nothing from Jellyfin: {detail}",
            COLLECTOR_VARIABLES),
    Message("collector_back", "Collector collecting again",
            "Jellyscope: the collector is collecting again",
            "The collector is back and history is being recorded again."),
    Message("space_low", "Running out of space",
            "Jellyscope: running out of space",
            "{detail}",
            SPACE_VARIABLES),
    Message("space_ok", "Enough space again",
            "Jellyscope: enough space again",
            "The disk-full forecast is back above the threshold you set.",
            tuple(p for p in SPACE_VARIABLES if p[0] in ("disk", "days", "free"))),
    Message("backup_failed", "Backup failed",
            "Jellyscope: the backup failed",
            "The database was not backed up: {detail}",
            BACKUP_VARIABLES),
    Message("backup_ok", "Backups working again",
            "Jellyscope: backups work again",
            "The database was backed up again."),
    Message("summary", "Weekly summary",
            "Jellyscope: weekly summary",
            ""),
)

MESSAGES_BY_KEY = {m.key: m for m in MESSAGES}

# The ceiling of an own text's length. A message is a notice, not a letter.
MAX_TEXT_LENGTH = 500


def text_key(message: str, part: str) -> str:
    """The name of the setting with one message's own subject / text."""
    return f"notify_text_{message}_{part}"


def message_text(message_key: str, **values: Any) -> tuple[str, str]:
    """A message's subject and text - own, or default - with the values filled in.

    Only what the message knows is filled in (see *_VARIABLES). Were the admin
    to write curly brackets into the text for something else, `str.format`
    would fail - and that on sending an alarm, so at the worst moment. So it is
    replaced one by one and anything unknown stays as it is.
    """
    message = MESSAGES_BY_KEY[message_key]
    subject = db.get_setting(text_key(message_key, "subject"), "").strip() \
        or _ts(message.subject)
    text = db.get_setting(text_key(message_key, "body"), "").strip() \
        or (_ts(message.text) if message.text else "")
    for name, value in values.items():
        subject = subject.replace("{" + name + "}", str(value))
        text = text.replace("{" + name + "}", str(value))
    # The subject is one line. E-mail refuses a header with a line break (and
    # the alarm would not be sent), and `{detail}` - the collector's error text -
    # may well contain one. More lines would moreover be an opportunity to slip
    # another header into the message.
    subject = " ".join(subject.split())
    return subject, text


def texts_for_settings() -> list[dict[str, Any]]:
    """Messages for the Settings page: what is own and what would apply."""
    return [{
        "key": m.key,
        "name": m.name,
        "subject": db.get_setting(text_key(m.key, "subject"), ""),
        "text": db.get_setting(text_key(m.key, "body"), ""),
        "subject_default": _ts(m.subject),
        "text_default": _ts(m.text) if m.text else "",
        "has_text": bool(m.text),
        "variables": [{"name": name, "description": description, "example": example}
                     for name, description, example in m.variables],
    } for m in MESSAGES]


def setting_key(channel: str, name: str) -> str:
    """The name of the setting of one channel field."""
    return f"notify_{channel}_{name}"


def event_key(event: str) -> str:
    return f"notify_event_{event}"


def _state_key(event: str) -> str:
    """Where it is remembered how it ended last time - for reporting on a CHANGE."""
    return f"notify_state_{event}"


# Fields that must not get into a template nor into the log.
SECRET_KEYS = tuple(setting_key(channel, name) for channel, name in
                    (("smtp", "password"), ("discord", "webhook"), ("telegram", "token")))


def channel_enabled(channel: str) -> bool:
    return db.get_setting(setting_key(channel, "enabled"), "") == "1"


def _non_empty(channel: str, *fields: str) -> bool:
    return all(db.get_setting(setting_key(channel, name), "").strip() for name in fields)


def channel_configured(channel: str) -> bool:
    """Does the channel have filled in everything without which nothing can be sent?"""
    if channel == "smtp":
        return _non_empty("smtp", "host", "recipient")
    if channel == "discord":
        return _non_empty("discord", "webhook")
    if channel == "telegram":
        return _non_empty("telegram", "token", "chat")
    return False


def enabled_channels() -> list[str]:
    return [k for k in CHANNELS if channel_enabled(k) and channel_configured(k)]


def event_enabled(event: str) -> bool:
    return db.get_setting(event_key(event), "") == "1"


# Set once an SMTP set up before the certificate check was given "do not verify" (convert_smtp_verification).
SMTP_VERIFY_CONVERSION_KEY = "conversion_smtp_verify"


def convert_smtp_verification() -> bool:
    """One-off at start: an SMTP set up before the mail certificate was checked keeps sending without the check.

    Until 25. 11. 2026 the certificate of the mail server was not verified, so a home server with a self-signed
    one worked. Verifying from the upgrade on would silence its alarms without a word - so an installation with
    an SMTP host keeps "do not verify" (the settings say so) and the admin decides. A new installation, or SMTP
    filled in later, verifies. Once per database: after it the mark is set. True = "do not verify" was stored.
    """
    if db.get_setting(SMTP_VERIFY_CONVERSION_KEY, ""):
        return False
    stored = False
    verify_key = setting_key("smtp", "verify")
    if db.get_setting(setting_key("smtp", "host"), "").strip() and not db.get_setting(verify_key, ""):
        db.set_setting(verify_key, "0")
        stored = True
    db.set_setting(SMTP_VERIFY_CONVERSION_KEY, "1")
    return stored


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

def _raise_for_status(response: Any) -> None:
    """`raise_for_status` without the address in the error's text.

    httpx writes the address in as it normalised it (the host in lower case, without `:443`, an invisible
    character copied along percent-encoded), so masking by the stored value (`without_secrets`) missed it - and
    with Discord the address is the secret, with Telegram the token is in it. The status is enough to tell why.
    A redirect is a failure too: it is not followed, so the message went nowhere and used to count as sent.
    """
    import httpx

    if not response.is_success:
        raise httpx.HTTPStatusError(f"{response.status_code} {response.reason_phrase}",
                                    request=response.request, response=response)


async def _send_discord(subject: str, text: str) -> None:
    import httpx

    webhook = db.get_setting(setting_key("discord", "webhook"), "").strip()
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(webhook, json={
            "content": f"**{subject}**\n{text}",
            # Titles' names from the library go into the message. A movie named
            # "@everyone" would otherwise ping the whole channel - and it is a
            # file's name, not an instruction. Without this field Discord
            # processes mentions.
            "allowed_mentions": {"parse": []},
        })
        _raise_for_status(response)


async def _send_telegram(subject: str, text: str) -> None:
    import httpx

    token = db.get_setting(setting_key("telegram", "token"), "").strip()
    chat = db.get_setting(setting_key("telegram", "chat"), "").strip()
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": f"{subject}\n\n{text}"})
        _raise_for_status(response)


# What a refused certificate of the mail server says - the checkbox by its name in the settings.
CERTIFICATE_ERROR = ("The mail server's certificate could not be verified ({error}). If the server uses a "
                     "self-signed certificate, untick “verify the server's certificate” in the e-mail settings.")


def _tls_context() -> Any:
    """The TLS context of the mail connection: the certificate and the host name checked, unless switched off.

    smtplib without a context of its own checks neither - whoever sits on the way offers their own certificate
    and gets the login with the mailbox's password. A home mail server with a self-signed certificate is let
    through only when the admin unticks the check in the settings.
    """
    import ssl

    context = ssl.create_default_context()
    if db.get_setting(setting_key("smtp", "verify"), "1") == "0":
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def _send_smtp_blocking(subject: str, text: str) -> None:
    """A function of its own, because smtplib is blocking - see _send_smtp()."""
    import smtplib
    import ssl
    from email.message import EmailMessage
    from email.utils import formatdate, make_msgid, parseaddr

    host = db.get_setting(setting_key("smtp", "host"), "").strip()
    port = db.get_int_setting(setting_key("smtp", "port"), 1, 65535, 587)
    user = db.get_setting(setting_key("smtp", "user"), "").strip()
    password = db.get_setting(setting_key("smtp", "password"), "")
    sender = db.get_setting(setting_key("smtp", "sender"), "").strip() or user
    recipient = db.get_setting(setting_key("smtp", "recipient"), "").strip()
    tls = db.get_setting(setting_key("smtp", "tls"), "1") == "1"

    email = EmailMessage()
    email["Subject"] = subject
    email["From"] = sender or recipient
    email["To"] = recipient
    # Neither smtplib nor the message adds these two, and not every server does: without them a mail is refused or
    # taken for spam, and a reader shows no date. The id takes the sender's domain, not this machine's name.
    email["Date"] = formatdate(localtime=True)
    email["Message-ID"] = make_msgid(domain=parseaddr(email["From"])[1].rpartition("@")[2] or "jellyscope")
    email.set_content(text)

    try:
        # Port 465 is SMTPS (encrypted from the first byte), 587 is STARTTLS (an
        # unencrypted connection that is upgraded). Mixing them up means the
        # connection just hangs quietly until the timeout.
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=20, context=_tls_context()) as connection:
                if user:
                    connection.login(user, password)
                connection.send_message(email)
            return

        with smtplib.SMTP(host, port, timeout=20) as connection:
            if tls:
                connection.starttls(context=_tls_context())
            if user:
                connection.login(user, password)
            connection.send_message(email)
    except ssl.SSLCertVerificationError as error:
        # The error names the checkbox: a home server's own certificate is the usual cause.
        raise i18n.TranslatableError(CERTIFICATE_ERROR,
                                     error=getattr(error, "verify_message", None) or str(error)) from error


async def _send_smtp(subject: str, text: str) -> None:
    # smtplib is blocking and waiting for a foreign server takes time - in a
    # thread, so the whole server does not stop.
    await asyncio.to_thread(_send_smtp_blocking, subject, text)


SENDERS = {
    "smtp": _send_smtp,
    "discord": _send_discord,
    "telegram": _send_telegram,
}


def without_secrets(text: str) -> str:
    """Strikes everything that is a credential out of a text.

    An error from the HTTP client carries the WHOLE address in it - and with
    Telegram the bot's token is in the address, with Discord the webhook's
    address is itself the secret. That message is moreover stored and **shown
    in the settings**, so the token would shine on the screen.

    It is masked by the stored values, not by a pattern: a pattern would always
    miss something with names that change between services.
    """
    for secret_key in SECRET_KEYS:
        value = db.get_setting(secret_key, "").strip()
        # Short values are not masked: replacing three characters would make a
        # riddle of the message and would not help to keep it secret anyway.
        if len(value) >= 8:
            text = text.replace(value, "…")
        # A webhook is a whole address; in a message it tends to be without the scheme too.
        if value.startswith("https://") and len(value) > 16:
            text = text.replace(value[8:], "…")
    return text


async def send(subject: str, text: str,
               only_channel: str | None = None) -> list[dict[str, Any]]:
    """Sends a message through all enabled channels. Returns the result for each.

    A failure of one channel does not bring down the others: when SMTP does not
    work, the message is still to reach Discord. The error is returned as text,
    because the settings are to show WHY it did not work - "it failed" is of
    no use.
    """
    channels = [only_channel] if only_channel else enabled_channels()
    results: list[dict[str, Any]] = []
    for channel in channels:
        if channel not in SENDERS:
            continue
        try:
            await SENDERS[channel](subject, text)
            results.append({"channel": channel, "ok": True, "error": ""})
        except Exception as error:            # noqa: BLE001 - the network fails in various ways
            # The error's text goes through masking: the HTTP client puts the whole
            # address into it, and in it is Telegram's token and Discord's whole webhook.
            description = without_secrets(str(error))
            log.warning("could not send a notification through %s: %s: %s",
                        channel, type(error).__name__, description)
            # The log file is English; the error the settings show is in the server's language (a
            # refused mail certificate names the checkbox by the name the page gives it).
            results.append({"channel": channel, "ok": False,
                            "error": without_secrets(i18n.error_text(error, i18n.server_language()))})

    if results:
        await asyncio.to_thread(db.set_settings, {
            "notify_last_send": db.utcnow(),
            "notify_last_error": "; ".join(f"{v['channel']}: {v['error']}" for v in results if not v["ok"])})
    return results


# ---------------------------------------------------------------------------
# What we watch
# ---------------------------------------------------------------------------

# When the collector first reported an error without ever having brought
# anything before (a fresh installation with a wrong key). Otherwise the quiet
# is measured from the last successful query.
ERROR_SINCE_KEY = "notify_collector_error_since"


def _time(text: str) -> datetime | None:
    try:
        return datetime.strptime(text.strip(), db.TIME_FORMAT)
    except ValueError:
        return None


def collector_state() -> dict[str, Any]:
    """Does the collector not collect? {"bad", "reason", "values": {minutes, threshold, error}}; bad None = not known yet.

    It is a failure when the collector brought nothing for longer than the set
    quiet - **even when it reports an error**. An error by itself is no
    failure: Jellyfin restarts, the network drops for a while, and the very
    next query passes. The error used to be reported at once and the quiet
    applied only to a collector silent without an error. The quiet is measured
    from the last successful query; when there was none, from the moment the
    error first appeared.

    After a start the silence before it says nothing about Jellyfin: the server was off, or the app was being
    updated. Until this process has tried for the whole set quiet without an answer, it is not known whether
    anything is wrong (None: neither an alarm nor "collecting again") - a server switched off for the night used to
    send both every morning, whenever Jellyfin started slower than Jellyscope.
    """
    from . import collector

    quiet = db.get_int_setting("notify_quiet_minutes", 5, 1440, DEFAULT_QUIET_MINUTES)
    all_fine = {"bad": False, "reason": "", "values": {"minutes": "–", "threshold": str(quiet), "error": "–"}}
    status = db.get_setting(collector.STATUS_KEY, "unknown")
    if status == "demo":
        return all_fine            # the demo mode collects nothing on purpose

    now = datetime.now(UTC).replace(tzinfo=None)
    # The stored error (a key and its values) in the server's language, like the rest of a notification.
    error = collector.error_text(i18n.server_language()).strip() if status == "error" else ""
    if error:
        error_since = _time(db.get_setting(ERROR_SINCE_KEY, ""))
        if error_since is None:
            error_since = now
            db.set_setting(ERROR_SINCE_KEY, now.strftime(db.TIME_FORMAT))
    else:
        error_since = None
        if db.get_setting(ERROR_SINCE_KEY, ""):
            db.set_setting(ERROR_SINCE_KEY, "")

    since = _time(db.get_setting(collector.LAST_POLL_KEY, "")) or error_since
    if since is None:
        # Never anything yet and not even an error - that is no failure, that is a fresh installation.
        return all_fine
    minutes = int((now - since).total_seconds() / 60)
    values = {"minutes": str(minutes), "threshold": str(quiet), "error": error or "–"}
    began = collector.started_at
    if began is not None and since < began and now - began < timedelta(minutes=quiet):
        return {"bad": None, "reason": "", "values": values}
    if minutes < quiet:
        return {"bad": False, "reason": "", "values": values}
    reason = error or _ts("the last successful request to Jellyfin was {minutes} minutes ago").format(minutes=minutes)
    return {"bad": True, "reason": reason, "values": values}


def space_state() -> list[dict[str, Any]]:
    """What the space watch knows of every disk, the soonest full first: {key, disk, days, free_bytes, per_day}. `days`
    None = it does not fill, or its free space is unknown.

    The pace is the one the forecast comes from: for a disk Jellyfin reports space about, the loss of free space,
    otherwise the growth of its files. Without the disks' snapshots (an old Jellyfin) the whole library is one disk.
    """
    from . import stats

    with stats.disk_growth_memo():
        disks = stats.disk_forecasts(90)
        if disks is None:
            growth = stats.library_growth(90)
            disks = [{"key": "library", "name": "", "free": growth.get("free_space"), "daily": growth.get("daily"),
                      "days_left": growth.get("days_left")}]
    return [{"key": str(disk["key"]), "disk": str(disk["name"] or ""),
             "days": None if disk["days_left"] is None else int(disk["days_left"]),
             "free_bytes": disk["free"], "per_day": disk["daily"]} for disk in disks]


def _space_days() -> int:
    """The limit from the settings: speak up below so many days until a disk is full."""
    return db.get_int_setting("notify_space_days", 1, 365, DEFAULT_SPACE_DAYS)


# A disk that was told about counts as running out until its forecast is this many times the limit: near the limit the
# forecast goes to and fro from day to day, and every crossing used to be a message.
SPACE_MARGIN = 1.5


def disks_running_out(told: Mapping[str, Any] | None = None, disks: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Every disk of `disks` (space_state() when not given) whose space runs out within the limit from the settings.

    `told` = the disks told about already: {key: the free space they had then}. Such a disk stays here until its
    forecast is well past the limit (SPACE_MARGIN). Without a forecast it does not fill any more - because there is
    room again, or because it is full to the brim: only more free space than then is room.
    """
    told = told or {}
    limit = _space_days()
    found = []
    for disk in space_state() if disks is None else disks:
        known = disk["key"] in told
        if disk["days"] is None:
            low = known and (disk["free_bytes"] or 0) <= (told[disk["key"]] or 0)
        else:
            low = disk["days"] <= (limit * SPACE_MARGIN if known else limit)
        if low:
            found.append(disk)
    return found


def _space_values(disk: dict[str, Any]) -> dict[str, str]:
    """The message's variables (SPACE_VARIABLES) of one disk of space_state(), already as text."""
    days, free, per_day = disk["days"], disk["free_bytes"], disk["per_day"]
    detail = ""
    if days is not None:
        # The disk by its name - otherwise it would be searched for.
        detail = _ts("at the current rate the disk “{disk}” will run out of space in {days} days" if disk["disk"] else
                     "at the current rate the space runs out in {days} days").format(disk=disk["disk"], days=days)
    return {"detail": detail, "disk": disk["disk"], "days": "–" if days is None else str(days),
            "free": "–" if free is None else formatting.bytes_human(free),
            "per_day": formatting.bytes_human(per_day) if per_day and per_day > 0 else "–",
            "threshold": str(_space_days())}


def backup_state() -> dict[str, Any]:
    """How the last backup ended, as collector_state() tells of the collector; bad None = none has ended yet.

    The runs of the backup task (at its hour or by its button). A copy made before deleting, restoring or converting is
    recorded under a kind of its own, and the page that asked for it says how it went.
    """
    language = i18n.server_language()
    ended = db.query_one("SELECT status, message, message_values FROM scan_log"
                         " WHERE kind = 'backup' AND status IN ('done', 'error') ORDER BY id DESC LIMIT 1")
    good = db.query_value("SELECT finished_at FROM scan_log WHERE kind = 'backup' AND status = 'done' ORDER BY id DESC LIMIT 1")
    when = formatting.datetime_human(good, language) if good else "–"
    failed = bool(ended) and ended["status"] == "error"
    error = i18n.stored_text(ended["message"], ended["message_values"], language).strip() if failed else ""
    known = _ts("The last good backup is from {last}.").format(last=when) if good else _ts("There is no good backup yet.")
    return {"bad": failed if ended else None, "reason": f"{error or '–'}{'' if error.endswith('.') else '.'} {known}",
            "values": {"error": error or "–", "last": when}}


def summary_values() -> dict[str, Any]:
    """The numbers of the weekly overview: hours watched, plays, viewers, the three most watched titles and the three
    most active users. The notification writes them as text (_weekly_summary), a webhook sends them as they are."""
    from . import stats

    # The week since the previous summary - 7 x 24 hours back from now, not the statistics' "last 7 days" (whole
    # calendar days, stats.period_of_days): sent on Monday at nine it would leave out last Monday from nine to
    # midnight, which the previous summary did not have yet either.
    week = stats.Period(since=(datetime.now(UTC) - timedelta(days=7)).strftime(db.TIME_FORMAT),
                        until=stats.END_OF_TIME, days=7)
    overview_data = stats.overview(week)
    return {"watched_hours": float(overview_data.get("watched_seconds") or 0) / 3600.0,
            "plays": int(overview_data.get("plays") or 0), "viewers": int(overview_data.get("users") or 0),
            "top_titles": [{"title": t["label"], "hours": t["hours"]} for t in stats.top_items(week, limit=3)],
            "top_users": [{"user": u["label"], "hours": u["hours"]} for u in stats.top_users(week, limit=3)]}


def _weekly_summary() -> str:
    """The text of the weekly overview."""
    values = summary_values()
    lines = [
        f"{_ts('Watched')}: {formatting.hours_human(values['watched_hours'])}",
        f"{_ts('Plays#starts')}: {formatting.number(values['plays'])}",
        f"{_ts('Viewers')}: {formatting.number(values['viewers'])}",
    ]
    if values["top_titles"]:
        lines.append("")
        lines.append(_ts("Most watched titles") + ":")
        lines += [f"  {t['title']} - {formatting.hours_human(t['hours'])}" for t in values["top_titles"]]
    if values["top_users"]:
        lines.append("")
        lines.append(_ts("Most active users") + ":")
        lines += [f"  {u['user']} - {formatting.hours_human(u['hours'])}" for u in values["top_users"]]
    return "\n".join(lines)


def _delivered(results: list[dict[str, Any]]) -> bool:
    """Did at least one channel take the message? (send() returns a result per channel.)"""
    return any(result.get("ok") for result in results)


def _told_disks(disks: list[dict[str, Any]]) -> dict[str, Any]:
    """The disks a message was sent about and none about their room since: {key: the free space they had then}.

    Up to 1.10.2 one word stood for all the disks: "bad" told of the one that fills first.
    """
    if db.get_setting(_state_key("space"), "") == "bad":
        return {disk["key"]: disk["free_bytes"] for disk in disks[:1] if disk["days"] is not None}
    return db.get_json(_state_key("space"), {})


async def _report_space() -> list[str]:
    """A message for every disk that began to run out and for every one that has room again: "sent" or "failed" each.

    One state for all the disks said nothing of a second one while the first was low - and a disk full for good kept
    every other silent. As in _report_change, what was told is stored only once a channel took the message.
    """
    def look() -> tuple[list[dict[str, Any]], dict[str, Any], set[str]]:
        disks = space_state()
        told = _told_disks(disks)
        return disks, told, {disk["key"] for disk in disks_running_out(told, disks)}

    disks, told, low = await asyncio.to_thread(look)
    outcomes = []
    for disk in disks:
        key = disk["key"]
        if (key in low) == (key in told):
            continue
        subject, text = message_text("space_low" if key in low else "space_ok", **_space_values(disk))
        if not _delivered(await send(subject, text)):
            outcomes.append("failed")
            continue
        if key in low:
            told[key] = disk["free_bytes"]
        else:
            del told[key]
        await asyncio.to_thread(db.set_setting, _state_key("space"), json.dumps(told))
        outcomes.append("sent")
    return outcomes


async def _report_change(event: str, state: dict[str, Any], failure: str, recovery: str) -> str:
    """Sends a message about what fails and gets fixed as one thing - the collector, the backup (`state` = collector_state(),
    backup_state()) - only when it CHANGED. Returns "" (no change, or not known yet), "sent" or "failed".

    The new state is stored only once a channel took the message: the outage that stops the
    collector often stops the sending too, and the alarm would be lost for good. Until then the
    next run tries again.

    That it got fixed is told too - without it a person does not know whether they are to go and
    deal with something - by a message of its own (see MESSAGES).
    """
    current = "bad" if state["bad"] else "ok"
    if state["bad"] is None or (db.get_setting(_state_key(event), "") or "ok") == current:
        return ""
    subject, text = message_text(failure if state["bad"] else recovery, detail=state["reason"], **state["values"])
    if not _delivered(await send(subject, text)):
        return "failed"
    await asyncio.to_thread(db.set_setting, _state_key(event), current)
    return "sent"


# How late the summary may still go: the task runs every few minutes, so one planned for 23:55 is looked for only after
# midnight, and a server that was off at the set hour sends it when it is on again.
SUMMARY_LATE = timedelta(days=1)


def summary_due(now: datetime, sent_key: str = "notify_summary_sent") -> bool:
    """Did the set day and hour come (at most SUMMARY_LATE ago) - and was it not sent since? `sent_key` remembers the day
    it went: the notifications' own, the webhooks theirs (webhooks/watch.py)."""
    weekday = db.get_int_setting("notify_summary_day", 0, 6, 0)     # 0 = Monday
    time_text = db.get_setting("notify_summary_time", "09:00").strip() or "09:00"
    try:
        hour, minute = (int(c) for c in time_text.split(":", 1))
    except ValueError:
        hour, minute = 9, 0

    planned = now.replace(hour=hour, minute=minute, second=0, microsecond=0) - timedelta(days=(now.weekday() - weekday) % 7)
    if planned > now:
        planned -= timedelta(days=7)
    # Once a week, not on every run of the task for the rest of the day.
    return now - planned < SUMMARY_LATE and db.get_setting(sent_key, "").strip() < planned.date().isoformat()


async def check(now: datetime | None = None) -> tuple[str, Any, dict[str, int]]:
    """Goes through the watched things and sends what is needed. Run by the task: returns its scanner.Outcome."""
    if not enabled_channels():
        return "ok", "No channel is set up.", {}

    now = now or datetime.now()
    outcomes: dict[str, list[str]] = {"sent": [], "failed": []}

    for event, look, failure, recovery in (("collector", collector_state, "collector_down", "collector_back"),
                                           ("backup", backup_state, "backup_failed", "backup_ok")):
        outcome = await _report_change(event, await asyncio.to_thread(look), failure, recovery) if event_enabled(event) else ""
        if outcome:
            outcomes[outcome].append(event)

    if event_enabled("space"):
        for outcome in dict.fromkeys(await _report_space()):
            outcomes[outcome].append("space")

    if event_enabled("summary") and summary_due(now):
        subject, _text = message_text("summary")
        # Marked as sent only once a channel took it - otherwise a later run that day tries again.
        if _delivered(await send(subject, await asyncio.to_thread(_weekly_summary))):
            await asyncio.to_thread(db.set_setting, "notify_summary_sent", now.date().isoformat())
            outcomes["sent"].append("summary")
        else:
            outcomes["failed"].append("summary")

    sent, failed = outcomes["sent"], outcomes["failed"]
    if not sent and not failed:
        return "ok", "Nothing new to report.", {}
    return "error" if failed else "ok", i18n.join_messages(
        ([i18n.Message("Sent: {what}", what=", ".join(sent))] if sent else [])
        + ([i18n.Message("Sending failed: {what}", what=", ".join(failed))] if failed else []), ". "), {}


async def send_test(channel: str) -> dict[str, Any]:
    """A test message from the button in the settings.

    Without it the SMTP settings are checked only by something going wrong -
    and that is exactly the moment when it already has to work.
    """
    if not channel_configured(channel):
        return {"ok": False, "error": _t("The channel is not filled in.")}
    results = await send(
        _ts("Jellyscope: test message"),
        _ts("If you are reading this, notifications work."), only_channel=channel)
    return results[0] if results else {"ok": False, "error": "?"}


def state() -> dict[str, Any]:
    """What the Settings page needs about notifications."""
    return {
        "channels": [{"key": k,
                    "enabled": channel_enabled(k),
                    "configured": channel_configured(k)} for k in CHANNELS],
        "events": [{"key": u, "enabled": event_enabled(u)} for u in EVENTS],
        "last_sent": db.get_setting("notify_last_send", ""),
        "last_error": db.get_setting("notify_last_error", ""),
        "quiet_minutes": db.get_int_setting("notify_quiet_minutes", 5, 1440,
                                          DEFAULT_QUIET_MINUTES),
        "space_days": _space_days(),
        "summary_day": db.get_int_setting("notify_summary_day", 0, 6, 0),
        "summary_time": db.get_setting("notify_summary_time", "09:00") or "09:00",
        "messages": texts_for_settings(),
    }
