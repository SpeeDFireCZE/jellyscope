"""The base of the web: what every page needs.

Templates, putting the context together, flash messages, the sign-in guard and
helpers around the period. It lives here, and not in `__init__.py`, for a single
reason: the routes are split into several files and all of them need these. Were
they to stay with the routes, the modules would have to import each other.

Nothing here knows `app`. That is on purpose - the base must not depend on how the
application is put together, otherwise it could not be used from elsewhere.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Coroutine
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlencode

import anyio.from_thread
from fastapi import HTTPException, Request, Response
from fastapi.templating import Jinja2Templates
from starlette.datastructures import FormData
from starlette.middleware.sessions import Session

from .. import (access, accounts, cards, cards_base, collector, conversion, db, detailed_map, formatting, i18n,
                navigation, scanner, seasonal, seerr, stats, tasks, updates, web_sessions)
from ..arr import registry
from ..config import load_config


log = logging.getLogger("jellyscope.web")


# Background tasks started from a request (spawn). The loop holds a task only by a weak reference: one nobody
# else holds could be collected in the middle of its work.
_BACKGROUND: set[asyncio.Task[Any]] = set()


async def sent_form(request: Request) -> FormData:
    """The form as it came, read for a plain route (Depends). A cleared field is in it as "" - a parameter Form() gives
    it the default, the same as a field the form does not have at all."""
    return await request.form()


def on_loop(work: Callable[..., Coroutine[Any, Any, Any]], *args: Any) -> Any:
    """Runs an async function on the server's loop from a plain route and waits for it (a backup, a connection test).

    A plain route (`def`) runs in a worker thread, so what it asks the database stops nobody else - an async one asked it
    on the loop, and a locked database stopped every page meanwhile.
    """
    return anyio.from_thread.run(work, *args)


def spawn(work: Coroutine[Any, Any, Any], name: str) -> asyncio.Task[Any]:
    """Start a background task from a request - in the server's language, held until it ends, its failure logged.

    The task log and the notifications it writes are read by everybody, so it runs without the language of
    whoever clicked (i18n.without_account_language). An error escaping it goes into the log; otherwise only
    "Task exception was never retrieved" would say so, once the task was collected.
    """
    task = asyncio.create_task(i18n.without_account_language(work), name=name)
    _BACKGROUND.add(task)
    task.add_done_callback(_background_done)
    return task


def _background_done(task: asyncio.Task[Any]) -> None:
    _BACKGROUND.discard(task)
    if not task.cancelled() and task.exception() is not None:
        log.error("background task %s failed", task.get_name(), exc_info=task.exception())


# PROJECT_DIR is the root of the project (where run.py and the data folder are),
# PACKAGE_DIR is the package jellyscope/ (templates, static). They are not the same
# and are easy to mix up - hence different names instead of one BASE_DIR. This
# file lies one folder deeper (web/), hence parent twice.
PACKAGE_DIR = Path(__file__).resolve().parent.parent


TEMPLATES_DIR = PACKAGE_DIR / "templates"


config = load_config()


templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def asked_by_the_page(request: Request) -> bool:
    """Is this a request the page sends by itself - its scripts', the clock's /health, a picture - not a page a person
    opens? Such an answer must not touch the session cookie: the browser keeps the one that came last, and this one may
    have left before another tab got a newer one. (Only /health/session does, once a day.)"""
    return ("x-requested-with" in request.headers or request.url.path == "/health"
            or request.headers.get("accept", "").startswith("image/"))


def _drop_session(request: Request) -> None:
    """The sign-in in the cookie holds no more. It is forgotten with a page a person opens only, and the sign-in page they
    land on says so (sign_in_page)."""
    if asked_by_the_page(request):
        request.scope["session"] = Session()        # nothing is sent back
        return
    request.session.clear()
    if request.method in ("GET", "HEAD"):
        _flash(request, "Your sign-in has expired")
    elif not request.url.path.startswith("/login"):
        # A form sent after the end: what was typed is gone, so nobody should think it was saved.
        _flash(request, "Your sign-in has expired - nothing was saved.")


def current_account(request: Request) -> dict[str, Any] | None:
    """Who is signed in. Returns None when nobody.

    The cookie holds the account's ID and the token of its session (signed, so it cannot
    be forged). The session holds only while its record on the server exists (web_sessions):
    signing out deletes it, so a copy of the cookie made before opens nothing. Everything else
    is rather read from the database - when somebody took the account's rights away
    meanwhile, it shows at once, not only after signing out.
    """
    account_id = request.session.get("account_id")
    if not account_id:
        return None

    # One query per request, not two: account_middleware wants the account and so does
    # require_login. The session's fingerprint is part of the key: after a password
    # change within the same request the account is read again.
    token = request.session.get(web_sessions.COOKIE_KEY)
    key = (account_id, request.session.get("fingerprint"), token)
    stored = getattr(request.state, "request_account", None)
    if stored is not None and stored[0] == key:
        return stored[1]

    # The record and the account in one lookup.
    account = web_sessions.account_of(token)
    if account is None or str(account["id"]) != str(account_id):
        # No live record: signed out (maybe in another copy of this cookie), unused for too long, over the limit
        # since the sign-in, the account deleted - or a cookie from before the records, which signs in once more.
        _drop_session(request)
        account = None
    elif request.session.get("fingerprint") != accounts.session_fingerprint(account):
        # The password changed since the sign-in (by the owner, or by the administrator).
        # A session that does not know about it ends - otherwise a stolen cookie would
        # stay valid and changing the password would solve nothing. A session without a
        # fingerprint (from before this check) ends too: after an update everybody
        # signs in once.
        web_sessions.end(token, best_effort=True)
        _drop_session(request)
        account = None
    elif accounts.disabled_in_jellyfin(account) or access.viewer_shut_out(account):
        # Disabled in Jellyfin since the sign-in (the sign-in would refuse them now), or sign-in through
        # Jellyfin switched off since a viewer signed in: every session of the account ends.
        web_sessions.end_all(account["id"], best_effort=True)
        _drop_session(request)
        account = None
    request.state.request_account = (key, account)
    return account


def start_session(request: Request, account: dict[str, Any]) -> None:
    """Writes the sign-in into the session - one place for the password, the code and the first account.

    The old session is thrown away, its record too: it prevents an attack where somebody slips
    you their session ID before you sign in and then "rides along" in it. The new one gets a
    record of its own (web_sessions). And the password's fingerprint must not be missing -
    current_account() ends a session without it at once, so a path that forgot it would
    silently sign the person out. Only for somebody who has just proved who they are: the days of the limit begin here
    (web_sessions.limit_days).
    """
    web_sessions.end(request.session.get(web_sessions.COOKIE_KEY))
    request.session.clear()
    request.session["account_id"] = account["id"]
    request.session["fingerprint"] = accounts.session_fingerprint(account)
    request.session[web_sessions.COOKIE_KEY] = web_sessions.create(account["id"])


def end_session(request: Request) -> None:
    """Signs out: the session's record goes, so every copy of the cookie stops opening the account."""
    web_sessions.end(request.session.get(web_sessions.COOKIE_KEY))
    request.session.clear()


# ---- secrets that must not travel in the session cookie ------------------
#
# The session cookie is Starlette's: signed, so nobody forges it, but not encrypted - whoever sees it (the person
# at the browser, a proxy that logs the headers, a listener on a plain-http network) reads what is in it. Two values
# must outlive one request and still never be readable there: the secret of a Quick Connect code (whoever has it
# fetches the sign-in from Jellyfin, web/login.py) and a freshly made API key (shown once, see _new_key).
#
# Such a value waits in the memory of the app's one process under a random handle with a time limit; only the handle
# goes into the session. Nothing of it is written to the database, a file or the log, and a restart forgets it all:
# a code sign-in in progress has to be started again, a fresh key not shown yet is not shown (its row says to make a
# new one). The memory has a ceiling for each kind (audit 14 Dec 2026, A1-02): the two shared one, the oldest dropped
# first, and anonymous Quick Connect starts pushed out an administrator's fresh key. A full Quick Connect store
# refuses a new start (HeldSecretsFull: "try again in a moment"); keys - each needs a signed-in account - drop
# their own oldest.
HELD_SECRETS_MAX = 1000
# handle -> (the value, the time.monotonic() it expires at, the kind); the oldest first (the order of insertion).
_held_secrets: dict[str, tuple[str, float, str]] = {}
_held_lock = threading.Lock()            # the routes run on the event loop and in the thread pool alike


class HeldSecretsFull(RuntimeError):
    """The store has no room for another Quick Connect secret - the start is refused, nothing else is dropped."""


def hold_secret(value: str, lifetime: float, kind: str = "key") -> str:
    """Keeps the value for `lifetime` seconds. Returns the handle that goes into the session in its place.

    `kind`: "quick" (a Quick Connect secret - refused when its kind is full) or "key" (a fresh API key)."""
    handle = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _held_lock:
        for expired in [h for h, (_, until, _kind) in _held_secrets.items() if until <= now]:
            del _held_secrets[expired]
        same = [h for h, (_, _until, other) in _held_secrets.items() if other == kind]
        if len(same) >= HELD_SECRETS_MAX:
            if kind == "quick":
                raise HeldSecretsFull()
            for oldest in same[:len(same) - HELD_SECRETS_MAX + 1]:
                del _held_secrets[oldest]
        _held_secrets[handle] = (value, now + lifetime, kind)
    return handle


def peek_secret(handle: Any) -> str | None:
    """The value under the handle, kept for the next time. None = unknown, expired or forgotten (a restart)."""
    if not isinstance(handle, str):
        return None
    with _held_lock:
        entry = _held_secrets.get(handle)
        if entry is not None and entry[1] <= time.monotonic():
            del _held_secrets[handle]
            entry = None
    return entry[0] if entry else None


def take_secret(handle: Any) -> str | None:
    """The value under the handle, read once: it is forgotten at the same time. None as with peek_secret."""
    if not isinstance(handle, str):
        return None
    with _held_lock:
        entry = _held_secrets.pop(handle, None)
    return entry[0] if entry and entry[1] > time.monotonic() else None


def forget_secret(handle: Any) -> None:
    """Drops the value under the handle (a code that ended); an unknown handle is no error."""
    if isinstance(handle, str):
        with _held_lock:
            _held_secrets.pop(handle, None)


class StaleForm(Exception):
    """A form of a page older than the upgrade: an old field name, a button that is no more (web/legacy.py answers)."""


def sign_in_page(request: Request, error: str | None = None, status: int = 200, username: str = "") -> Response:
    """The sign-in page, with what went wrong (web/login.py and the demo's web/demo_sign_in.py).

    It takes the word a dropped sign-in left (_drop_session) - with a page a person opens, not with a request a page sends by
    itself. A page with the word is not kept by the browser: Back would say "expired" to somebody signed in again."""
    flash = None if asked_by_the_page(request) else request.session.pop("flash", None)
    response = templates.TemplateResponse(
        request, "login.html", {"error": error, "username": username, "jellyfin_login": access.login_enabled(), "flash": flash},
        status_code=status)
    return _no_cache(response) if flash else response


def require_login(request: Request) -> dict[str, Any]:
    """The guard in front of every page. Returns the signed-in account."""
    account = current_account(request)
    if account is None:
        # /setup on the very first run - no account exists yet.
        raise HTTPException(status_code=307, headers={"Location": "/login" if accounts.any_exists() else "/setup"})
    _markers_at_start(request, account)
    if request.method == "GET" and not asked_by_the_page(request):
        _renew_cookie(request)
    return account


def _renew_cookie(request: Request) -> None:
    """The cookie lives as long as the record on the server: sent again once a day, with a page a person opens or to one that
    stands open and asks for it (/health/session, web/status.py).

    SessionMiddleware sends it only with a changed session, so whoever only looked was signed out two weeks after the
    last change of it, though they came every day (the audit of 22 Dec 2026).
    """
    today = date.today().isoformat()
    if request.session.get("renewed") != today:
        request.session["renewed"] = today


def check_id(value: str) -> None:
    """Accept an id from the address only in the checked shape (ASCII letters and digits, dash, underscore), like /image/.

    A Jellyfin id is a hexadecimal GUID, so nothing valid is lost - anything else (a dot, a space, a non-ASCII
    character) is a 404 before the database is asked. Shared by the pages of an artist, an album and a book.
    """
    if not value or not all(c.isascii() and (c.isalnum() or c in "-_") for c in value):
        raise HTTPException(status_code=404)


def require_content(section_key: str) -> Callable[[Request], None]:
    """A router dependency of a section (web/video/, web/music/): signed in first, then 404 without content.

    A section Jellyfin has no content for is not in the menu (navigation.menu) and none of its
    pages exist - one guard on the section's router covers every page, a new one included. A
    detail page other pages link to (an artist) stays outside it, like an album in the Library.
    """
    def guard(request: Request) -> None:
        require_login(request)
        navigation.require(section_key)
    return guard


# The rule lives in access.py, where the API keys share it too; from here it is
# only exposed under the name the web takes it by.
own_viewer = access.own_viewer


def require_admin(request: Request) -> dict[str, Any]:
    """The guard for what only the administrator may do. Nothing is changed while a backup is being restored: it would
    be lost with the old state, or land in the restored one (tasks.restore_alone)."""
    account = require_login(request)
    if not account["is_admin"]:
        raise HTTPException(status_code=403, detail="Only an administrator may do this.")
    if request.method != "GET" and tasks.restoring():
        raise HTTPException(status_code=503, detail="A backup is being restored. As soon as it is done, the application restarts.")
    return account


def _quick_periods() -> list[tuple[str, str, str]]:
    """The offer for the custom period window - (label, since, until) as the fields write dates.

    They are no further buttons of the switch but values to fill the fields with:
    a month and a year are questions asked often, and working out the date of the
    first day of last month in one's head is a nuisance.
    """
    today = date.today()
    last_of_previous = today.replace(day=1) - timedelta(days=1)
    return [(label, formatting.date_human(since), formatting.date_human(until)) for label, since, until in (
        ("this month", today.replace(day=1), today),
        ("last month", last_of_previous.replace(day=1), last_of_previous),
        ("this year", today.replace(month=1, day=1), today))]


def _period_for_template(value: Any) -> dict[str, Any]:
    """What the switch at the top of the page needs to know about the period.

    The template then need not care whether it got a number or a pair of dates -
    it gets both prepared.
    """
    if isinstance(value, stats.Period):
        # The local bounds, not those of the query: in UTC another day would sit at midnight.
        since = (value.since_local or value.since)[:10]
        until = _last_day(value.until_local or value.until)
        return {"days": None, "since": since, "until": until,
                # The form gets the date the way a person writes it.
                "since_text": formatting.date_human(since), "until_text": formatting.date_human(until),
                # A selection dragged in a chart can be a part of a day. The form
                # cannot express it (it has calendars), but the page has to say
                # it - otherwise the selection "from 21:30 to 23:45" looks like a
                # whole day and the numbers under it make no sense.
                "since_label": _period_label(value, value.since_local, since),
                "until_label": _period_label(value, value.until_local, until),
                "own": True,
                "whole_history": value.whole_history,
                "whole_day": value.whole_day,
                "query": _period_query(value, since, until)}
    return {"days": int(value), "since": "", "until": "",
            "since_text": "", "until_text": "",
            "since_label": "", "until_label": "",
            "own": False, "whole_history": False, "whole_day": True,
            "query": urlencode({"days": int(value)})}


def _period_query(period: stats.Period, since: str, until: str) -> str:
    """The page's period as address parameters, for the requests the page sends by itself.

    A card switched in place, a window loaded on a click and the live flow on Network ask
    with it (base.html `data-period`): without it they took the period from the session,
    which another tab may have changed meanwhile - the card then showed a year under a
    switch saying a week. The same shapes the session keeps (web/periods.py).
    """
    if period.whole_history:
        return urlencode({"days": 0})
    if period.whole_day:
        return urlencode({"since": since, "until": until})
    return urlencode({"since": (period.since_local or period.since)[:16], "until": (period.until_local or period.until)[:16]})


def _period_label(period: stats.Period, local: str, day: str) -> str:
    """A date for a person, with the time only for a span selected in a chart.

    For whole days the time is not written - "20.8.2026 00:00" tells nobody anything.
    For an exact span it is, because without it the selection "from 21:30 to 23:45"
    looks like a whole day and the numbers under it make no sense.
    """
    if period.whole_day or not local:
        return formatting.date_human(day)
    return f"{formatting.date_human(local)} {local[11:16]}"


def _last_day(until: str) -> str:
    """The day that still belongs to the period.

    The upper bound is exclusive, so one steps back from it - but by a SECOND, not
    by a day. For a whole day both come out the same (midnight minus a day and
    minus a second both fall on the day before), for a span selected in a chart
    no longer: an end at 23:45 still belongs to the same day, while minus a day
    would show yesterday.
    """
    try:
        return (datetime.strptime(until, db.TIME_FORMAT)
                - timedelta(seconds=1)).strftime("%Y-%m-%d")
    except ValueError:
        return until[:10]


# The bounds of the limits of long lists. Zero would mean "hide even a single
# stream", which is pointless; above fifty the card takes the screen anyway.
# The value itself is in the settings - see _limits().
LIMIT_MIN = 1


LIMIT_MAX = 50


# How zooming the map is controlled. The wheel is more comfortable, but the page
# stops scrolling above the map - a trap for some, a habit for others. Hence a
# choice, not a decision made for the user.
ZOOM_MODES = ("click", "wheel")

# What is under the dots on the map. "drawn" is the outline of the continents
# (offline), "osm" tiles from OpenStreetMap - the browser downloads those from the
# internet, so it is the administrator's choice and off by default. See web.csp().
MAP_BASEMAPS = ("drawn", "osm")


# The skins of the app. "new" are Jellyfin's colours, "classic" the original
# blue on a neutral background - see the end of style.css.
SKINS = ("new", "classic")


def _skin() -> str:
    """The chosen skin. Anything other than a known name is the new one."""
    value = db.get_setting("ui_skin", "new")
    return value if value in SKINS else "new"


# Do the cards of an open page refresh by themselves once their data change (the markers in /health, web/status.py)?
# Settings → Interface → Refreshing cards; on unless switched off. Off = only the cards that always did (Now playing,
# Recently added, Downloading, Flowing right now).
SELF_REFRESH_KEY = "ui_self_refresh"


def _self_refresh() -> bool:
    """Do the cards refresh by themselves? Only an explicit "0" says no."""
    return db.get_setting(SELF_REFRESH_KEY, "1") != "0"


# The markers of the cards' sources (/health and the page itself, see change_markers): here and not with /health
# (web/status.py), because the sign-in guard takes them for a page before it computes its data (require_login).
#
# The areas of the cards over plays. A viewer from Jellyfin who sees none of them follows only their own plays
# (see _plays_viewer).
_PLAYS_AREAS = frozenset(card.area for card in cards.ALL_CARDS if cards_base.PLAYS in card.sources)


def _opaque(*parts: Any) -> str:
    """A short fingerprint of the values. The page only compares it with the previous one; the values themselves
    (how many play right now) are not everybody's business."""
    return hashlib.blake2s("|".join(map(str, parts)).encode("utf-8"), digest_size=6).hexdigest()


def _plays_viewer(account: dict[str, Any] | None) -> str | None:
    """Whose plays the account's marker follows: "" = everybody's, otherwise the viewer's own; None = nobody's.

    A viewer from Jellyfin who sees no card over the others' plays would otherwise learn from a marker that moves
    every minute that somebody else is watching right now - and that is the business of "Now playing". The same
    for an account that sees no card over plays and not History (a reader of only the *Arr apps, Seerr's requests
    or the library): none of its pages shows a play, so its marker stands still.
    """
    if any(access.account_sees(account, area) for area in _PLAYS_AREAS):
        return ""
    viewer = access.own_viewer(account)
    if viewer:
        return viewer
    return "" if access.sees_history(account) else None


def change_markers(account: dict[str, Any] | None, versions: dict[str, str] | None = None) -> dict[str, str]:
    """A marker for every source of the cards that has one (cards_base.SOURCES but "live"): an open page compares
    them with the previous answer and redraws only the cards over a source that moved.

    All from the database (several processes of the app answer the same) and nothing is written - the browser
    asks every ten seconds (/health, web/status.py). `versions` = scanner.versions() when the caller has them
    already. A page carries them too, as they were before it computed its data (_markers_at_start).

    * plays - a play started or ended, while something plays (not paused) once a minute, and plays deleted or
      rewritten (stats.plays_state); always the same for an account no page of which shows plays (_plays_viewer);
    * library - the library's version (a finished library sync, the number of titles);
    * arr, seerr, music, books - the task's last finished run, and the apps' state of their last sync: "Sync now"
      in Settings writes no run into the tasks' log, only that state - the same every sync writes, so both move
      the marker (and so does deleting the downloaded data, which clears it); arr also an app's own marker (Prowlarr's
      measuring in the background stored a change of the indexers' status).
    """
    versions = versions or scanner.versions()
    viewer = _plays_viewer(account)
    plays = stats.plays_state(viewer) if viewer is not None else None
    return {
        "plays": _opaque(plays["last_id"], plays["active"], plays["minute"], plays["rewritten"]) if plays else "",
        "library": versions["library"],
        "arr": _opaque(versions["arr"], *(app.sync_state()["at"] for app in registry.APPS.values()),
                       *(app.marker() for app in registry.APPS.values() if app.marker)),
        "seerr": _opaque(versions["seerr"], seerr.sync_state()["at"]),
        "music": _opaque(versions["music"]),
        "books": _opaque(versions["books"]),
    }


def _markers_at_start(request: Request, account: dict[str, Any]) -> None:
    """The markers for the page about to be drawn, taken before its data are computed (from require_login, which
    runs before the route): the page carries them (base.html, data-markers) and the browser compares its first
    question with them. Taken from the first answer instead, a change while the page computed its data - a task
    finishing during a slow *Arr page - or before the first question would be lost.

    Only for a page a person opens (a GET without the "X-Requested-With" of the page's own requests) and with
    Refreshing cards on; once per request (a section's guard asks require_login too).
    """
    if (request.method == "GET" and "x-requested-with" not in request.headers
            and getattr(request.state, "page_markers", None) is None and _self_refresh()):
        request.state.page_markers = change_markers(account)


# Long tables with a row count of their own in Settings → Interface → Long lists:
# {whose tables: (the settings key, the default count, the default count on a phone)}. The
# phone's key is the same with the suffix `_mobile`. Read from here (`_limits`) and saved
# (web/settings/interface.py); the templates ask by name (the macros row_class
# and whole_table_button, `where="arr"`). Another group of tables = a row here,
# a field in the form and a parameter in the saving route.
TABLE_LIMITS: dict[str, tuple[str, int, int]] = {
    "insights": ("ui_max_rows", 10, 5),
    "arr": ("ui_max_rows_arr", 10, 5),
    "seerr": ("ui_max_rows_seerr", 10, 5),
    "music": ("ui_max_rows_music", 10, 5),
}


# Every limit of a long list: (the settings key, the default count, the default on a phone - its key has the suffix
# `_mobile`). The streams and the viewers of a card, then the tables above. Less fits on a phone: a stream's card
# takes the whole width there, and under ten viewers' bars the legend and the table would start past the second screen.
STREAMS_LIMIT, VIEWERS_LIMIT = ("ui_max_streams", 10, 3), ("ui_max_viewers", 10, 5)
LIMITS = (STREAMS_LIMIT, VIEWERS_LIMIT, *TABLE_LIMITS.values())


def _limits() -> dict[str, Any]:
    """How many items a card lists straight away before it hides the rest in a window.

    Read from the settings, not from a constant: how many streams fit on the
    screen knows whoever looks at it - two for somebody, ten for somebody else.
    Changed in Settings → Interface.
    """
    def pair(key: str, default: int, default_mobile: int) -> tuple[int, int]:
        return (db.get_int_setting(key, minimum=LIMIT_MIN, maximum=LIMIT_MAX, fallback=default),
                db.get_int_setting(key + "_mobile", minimum=LIMIT_MIN, maximum=LIMIT_MAX, fallback=default_mobile))

    # CSS decides which one applies, not the server - it does not know what the person looks at, so it sends both.
    streams, people = pair(*STREAMS_LIMIT), pair(*VIEWERS_LIMIT)
    return {"stream_limit": streams[0], "stream_limit_mobile": streams[1],
            "people_limit": people[0], "people_limit_mobile": people[1],
            "table_limits": {where: pair(*row) for where, row in TABLE_LIMITS.items()}}


# The context keys that are documentation (names and types of API fields), not data
# about viewers - anonymising does not touch them (see _context).
NOT_ANONYMISED = ("api_guide_fields",)


def _map_basemap() -> str:
    """What is under the dots on the map - the drawn map, or OpenStreetMap."""
    basemap = (db.get_setting("ui_map_base", "drawn") or "").strip()
    return basemap if basemap in MAP_BASEMAPS else "drawn"


# Where the browser takes the map's tiles from when the administrator switches the OSM basemap on.
OSM_TILES = "https://tile.openstreetmap.org"


def csp(osm: bool = False, nonce: str | None = None) -> str:
    """The security header Content-Security-Policy.

    One place, so that the rules do not drift from what the pages really do.
    All images go through /image (not even data: needs allowing) - with a single
    exception: the map's tiles from OpenStreetMap, and those only when the
    administrator switched them on. The basemap off = the header as always.

    `nonce` lets an inline script with this one-time code through - only for the
    waiting room before a restart (settings._waiting_page), which cannot
    do without it. The route leaves it in `request.state.csp_nonce`.
    """
    return "; ".join((
        "default-src 'self'",
        f"img-src 'self' {OSM_TILES}" if osm else "img-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        f"script-src 'self' 'nonce-{nonce}'" if nonce else "script-src 'self'",
        "connect-src 'self'",
        "form-action 'self'",
        "frame-ancestors 'self'",
        "base-uri 'self'",
        # No <object>, <embed> or applets - the app does not use them.
        "object-src 'none'",
    ))


def _zoom_mode() -> str:
    """What zooms the map - the wheel, or clicking."""
    mode = (db.get_setting("ui_map_zoom", "click") or "").strip()
    return mode if mode in ZOOM_MODES else "click"


def _linked_note(result: dict[str, Any]) -> str:
    """The sentence about the items found afterwards - for the message after an import.

    An import does not send a tmdb ID, so the items are looked up only after it.
    When something was matched, the user is to know: otherwise it would be unclear
    why the numbers in the library changed after the import.
    """
    linked = result.get("linked") or {}
    if not linked.get("rows"):
        return ""
    parts = []
    if linked.get("by_tmdb"):
        parts.append(i18n.translate("{n} by tmdb ID").format(n=linked["by_tmdb"]))
    if linked.get("by_episode"):
        parts.append(i18n.translate("{n} by episode number")
                     .format(n=linked["by_episode"]))
    if linked.get("by_name"):
        parts.append(i18n.translate("{n} by name").format(n=linked["by_name"]))
    return " " + i18n.translate_plural("Matched {what} ({n} records).", linked["rows"], what=", ".join(parts))


# Where a person comes back to after an import. All four routes of the Import
# section aim here, so the address is in one place.
BACK_TO_IMPORT = "/settings?section=import"


def _import_message(request: Request, result: dict[str, Any],
                    template: str) -> None:
    """The result of an import into a flash message. The same for all three sources.

    Only the first sentence differs (`template`); what follows - the items found
    afterwards, the records known from elsewhere, the repaired episodes - holds for
    all the same. These were three nearly identical pieces of code and twice a new
    sentence was added to only one of them.
    """
    if result.get("status") != "ok":
        _flash(request, result.get("message", "Import failed."), "error")
        return

    # Every sentence is a count with its forms (translate_with / translate_plural); the whole is a
    # finished text, so _flash does not look it up again.
    _flash(
        request,
        i18n.translate_with(template, None, n=result["imported"], found=result["found"],
                            duplicates=result["duplicate"])
        + _fixed_note(result) + _known_note(result) + _linked_note(result),
        "success", translated=True,
    )


def _sentence(result: dict[str, Any], key: str, template: str) -> str:
    """The sentence for one number of an import's result - or nothing when it is zero.

    Zero is left out on purpose: "0 records moved" is a sentence nobody needs to
    read, and the message after an import has enough of them as it is.
    """
    count = result.get(key) or 0
    if not count:
        return ""
    return " " + i18n.translate_plural(template, count)


def _fixed_note(result: dict[str, Any]) -> str:
    """The sentence about the records a repeated import straightened.

    Older imports from Jellystat took the series' id for an episode (see
    importers.import_jellystat_json), so the whole history of a series hung on one
    identifier. When the same backup is uploaded again, it is repaired in place -
    and this is the only place where a person learns of it.
    """
    return _sentence(result, "repaired",
                     "{n} older records were moved from the series to a specific episode.")


def _known_note(result: dict[str, Any]) -> str:
    """The sentence about the records that were in the database already from another source.

    Without it an import from a second tool would look as if it "found next to
    nothing". Yet it found nothing **new** - and that is good, exactly why nothing
    was doubled.
    """
    return _sentence(result, "known_elsewhere",
                     "{n} records were already in the database from another source (the "
                     "collector or a second import), so nothing was duplicated.")


def _flash(request: Request, message: str, level: str = "info", *, translated: bool = False,
           **values: Any) -> None:
    """Saves a message that shows on the next page.

    The translation is done **here** already, not in the template. The reason: the
    message is saved into the session and shows only on the next page - were somebody
    to switch the language meanwhile, it would show in the old one. Translating it
    at the moment it arose is unambiguous.

    Messages with a number or a name are passed as **a template and the values
    separately**:

        _flash(request, "Imported {n} records.", "success", n=42)

    The template is translated first, only then the values are put into it. The other
    way round does not work: a finished sentence with a number inside is not in the
    translation dictionary and never will be - and exactly that way all the messages
    after an import and after a task finished used to stay Czech, even with an
    English interface.

    When putting the values in fails (the template has another placeholder than the
    values that come), an untranslated sentence is shown rather than failing - a
    message about a task's result must not bring the page down.

    `translated=True`: the message is a finished sentence in a language chosen by the caller
    (the newly chosen language after saving it). It is not looked up again - a finished
    English sentence is a key itself and would be translated back into the old language.
    """
    try:
        # A count picks its form by `n` (translate_with); a finished sentence is only filled in.
        text = (message.format(**values) if values else message) if translated \
            else i18n.translate_with(message, None, **values)
    except (KeyError, IndexError, ValueError):
        # The rescue has to be utterly dumb: the raw template is returned.
        # Trying to fill it in again here would fail on the same thing -
        # and bring the page down over a message about a result. The log gets the names
        # of the values, not what they hold: a value can be a text from another service.
        log.warning("could not fill message %r with values %r",
                    message, sorted(values))
        text = message
    request.session["flash"] = {"message": text, "level": level}


def _task_running(request: Request) -> bool:
    """Says that another task runs - for what cannot go beside one: it is not started, and nobody waits for the end."""
    if not scanner.is_scan_running():
        return False
    _flash(request, "Another task is already running, wait for it to finish.", "warning")
    return True


def _backup_failed(request: Request, backup: dict[str, Any], message: str) -> bool:
    """Says why nothing was done when the backup right before it failed (tasks.backup_before_delete): what cannot be taken
    back does not go on without one."""
    if backup.get("status") == "ok":
        return False
    _flash(request, message, "error", reason=backup.get("message") or "?")
    return True


def _may_open_for(account: dict[str, Any] | None):
    """A function for the template: may this account open this address?

    The same rule the middleware lets pages through by (access.may_open), so a
    link is drawn only where it really leads. The template asks at every row of a
    table, so the list of allowed addresses is computed once per request (and only
    when needed), not at every link.
    """
    who = access.role(account)
    if who in ("", access.ADMIN):
        return lambda path: True
    allowed = functools.cache(lambda: access.allowed_paths(who, account))
    return functools.cache(lambda path: access.may_open(account, path, allowed()))


def sees_for(account: dict[str, Any] | None):
    """A function for the template: does this account see an area of the permission tree?

    See access.account_sees. Remembered for one request: the route, the panel
    and the template ask about the same area several times.
    """
    return functools.cache(lambda area: access.account_sees(account, area))


def account_image_tag(account: dict[str, Any] | None) -> str:
    """The tag of the account's profile image from Jellyfin, or empty.

    Only an account from Jellyfin (a local one has no image) and only when the
    synchronisation found it at the viewer. The tag is hex from Jellyfin - but it
    goes into an address, so to be safe only letters and digits are kept.
    """
    viewer = str((account or {}).get("jellyfin_user_id") or "")
    # Jellyfin sends the same id once with dashes, once without (see
    # accounts.bare_id) - so the cleaned one is compared. The table `users`
    # is small (one row per viewer), walking all of it costs nothing.
    bare = accounts.bare_id(viewer)
    if not bare:
        return ""
    try:
        row = db.query_one(
            "SELECT image_tag FROM users"
            " WHERE REPLACE(LOWER(id), '-', '') = ? AND image_tag IS NOT NULL",
            (bare,))
    except Exception:  # noqa: BLE001 - the image is cosmetic, the page does not fall over it
        # Say a restored old backup without the column - until the restart (migration)
        # the letter stays.
        log.warning("profile picture tag cannot be read", exc_info=True)
        return ""
    tag = str((row or {}).get("image_tag") or "")
    return "".join(c for c in tag if c.isalnum())[:64]


def account_image_url(account: dict[str, Any] | None) -> str:
    """The address of the account's own image with its tag (a new image = a new address)."""
    tag = account_image_tag(account)
    return f"/account/image?v={tag}" if tag else ""


@contextmanager
def session_untouched(request: Request) -> Iterator[None]:
    """For a request the page sends by itself again and again: what the code reads or writes in the session goes to a
    copy, and the browser's cookie is not sent back (audit 14 Dec 2026, A7-01).

    The session lives in the signed cookie and the browser keeps the one that came last: a self-refreshing card
    answered with the session as it was when its request started, and so undid what another tab changed meanwhile.
    """
    real = request.scope["session"]
    request.scope["session"] = Session(dict(real))
    try:
        yield
    finally:
        request.scope["session"] = real


# The administrator's switch of the Year in review (Settings -> Interface): on by default, only "0" is off.
YEAR_REVIEW_KEY = "ui_year_review"


def year_review_enabled() -> bool:
    """Is the Year in review switched on? Off, there is no year to open, no button and no window inviting to it."""
    return (db.get_setting(YEAR_REVIEW_KEY, "1") or "1").strip() != "0"


# From which day to which it is open every year ("MM-DD", both included): in December and January only.
YEAR_REVIEW_FROM, YEAR_REVIEW_TO = "ui_year_review_from", "ui_year_review_to"
SEASON_DAY = re.compile(r"(12|01)-(0[1-9]|[12]\d|3[01])")


def year_review_days() -> tuple[tuple[int, int], tuple[int, int]]:
    """The first and the last day, (month, day), the Year in review is open (Settings -> Interface). What is no day of
    December or January counts as the usual one."""
    def day(text: str, usual: tuple[int, int]) -> tuple[int, int]:
        return (int(text[:2]), int(text[3:])) if SEASON_DAY.fullmatch(text) else usual
    opens, closes = db.get_settings_together(YEAR_REVIEW_FROM, YEAR_REVIEW_TO)
    return day(opens, stats.YEAR_OPENS), day(closes, stats.YEAR_CLOSES)


def review_year() -> int | None:
    """The year whose Year in review is open today (stats.available_year) - none when the administrator switched it off."""
    return stats.available_year(seasonal.today(), *year_review_days(), demo=config.demo_mode) if year_review_enabled() else None


# The session's note that an account without a Year in review was asked about it (see year_greeting): the year and
# when. A session lasts weeks, so it asks again after YEAR_ASK_AGAIN seconds - the hours may still come.
YEAR_ASKED_KEY = "year_greeting_asked"
YEAR_ASK_AGAIN = 3600


def year_greeted(account: dict[str, Any] | None, year: int) -> bool:
    """The account met its Year in review of `year` - offered in the window, or opened by itself. False when the
    mark could not be written now (another writer held the database)."""
    if not account or not account.get("id") or account.get("year_greeted") == str(year):
        return True
    return accounts.set_year_greeted(int(account["id"]), year)


def year_greeting(request: Request, account: dict[str, Any] | None) -> dict[str, Any] | None:
    """The window "Your year in review is here" (templates/_year_greeting.html): {year, url, server} or None.

    On the first whole page in the Year's window, once a year for an account - kept with the account, so another
    device does not ask again, and a session signed in before the window opened is asked as well. The own Year of whoever
    has one, the server's for an administrator without one; a local reader has neither and is not even asked. A
    page's own request (a partial) and a page the browser only fetches ahead (Sec-Purpose: prefetch) do not use it
    up; an account with no Year yet is asked again after an hour (YEAR_ASK_AGAIN). The mark is a write on the side:
    when the database is busy the window waits for the next page.
    """
    year = review_year()
    person = access.own_person(account)
    if (not year or not account or not account.get("id") or account.get("year_greeted") == str(year)
            or not (person or account.get("is_admin")) or "x-requested-with" in request.headers
            or request.headers.get("sec-purpose", "").startswith("prefetch") or _asked_lately(request, year)):
        return None
    if person and stats.has_year(person, year):
        greeting = {"year": year, "url": f"/users/{person}/year/{year}", "server": False}
    elif account.get("is_admin") and stats.server_has_year(year):
        greeting = {"year": year, "url": f"/year/{year}", "server": True}
    else:
        request.session[YEAR_ASKED_KEY] = {"year": year, "at": int(time.time())}
        return None
    return greeting if year_greeted(account, year) else None


def _asked_lately(request: Request, year: int) -> bool:
    """Was the session asked about the Year in review of `year` within the last YEAR_ASK_AGAIN seconds?"""
    asked = request.session.get(YEAR_ASKED_KEY)
    return (isinstance(asked, dict) and asked.get("year") == year
            and time.time() - float(asked.get("at") or 0) < YEAR_ASK_AGAIN)


def _context(request: Request, account: dict[str, Any] | None = None,
             **extra: Any) -> dict[str, Any]:
    """The data shared by every page (the collector's state, flash messages, who is signed in)."""
    # A page with statistics sends `days` - either a number, or a custom
    # period. The switch at the top needs both in the same shape, so it is
    # prepared here and not in every route separately.
    if "days" in extra:
        extra.setdefault("period", _period_for_template(extra["days"]))

    sees = sees_for(account)
    may_open = _may_open_for(account)
    base = {
        "collector_status": db.get_setting(collector.STATUS_KEY, "unknown"),
        # The stripe about the backup before the conversion to English names - for the administrator only.
        "conversion_notice": conversion.noted_backup() if account and account.get("is_admin") else None,
        # In the reader's language, and only the administrator's: it can carry an internal address, a path in
        # Jellyfin's API, a piece of a proxy's error page. The others see only that the collector failed.
        "collector_error": collector.error_text() if account and account.get("is_admin") else "",
        "last_poll": db.get_setting(collector.LAST_POLL_KEY, ""),
        # A request the page sends by itself (a partial, X-Requested-With) leaves a waiting message for the page it
        # was meant for - it used to use it up (audit 14 Dec 2026, A7-01).
        "flash": None if "x-requested-with" in request.headers else request.session.pop("flash", None),
        # The number of running plays in the left panel - it says who watches what right
        # now, so only with the right "Now playing" (0 = the row is not written).
        "active_count": stats.active_session_count() if sees("now_playing") else 0,
        "account": account,
        # By this the templates hide what is about other people.
        # `is_admin` is only a shortcut - `own_viewer` decides, that is whether
        # the account is tied to one viewer.
        "own_viewer": own_viewer(account),
        "is_admin": bool(account and account.get("is_admin")),
        # The profile image from Jellyfin in the My account button, or empty
        # (a letter). See web.my_account.my_image(). A function, not a value: the
        # query to the database runs only when a template really draws the button -
        # not for partials refreshed every few seconds.
        "account_image": functools.cache(lambda: account_image_url(account)),
        # The window with the Year in review (templates/_year_greeting.html). A function, not a value: only a whole
        # page that draws the window asks - and so uses it up (year_greeting).
        "year_greeting": functools.cache(lambda: year_greeting(request, account)),
        # The menu is drawn only from what the person may open - the same
        # question `account_middleware` in web/__init__.py asks, with the rights
        # of one account too. A link with "you have no access here" behind it
        # is worse than none.
        "may_open": may_open,
        # The menu of this account on this page (jellyscope/navigation.py) and the title of the
        # open page for the burger button. A function, not a value: the menu is computed only
        # when a page draws it, not for partials that refresh themselves.
        "menu": functools.cache(lambda: navigation.menu(account, request.url.path, may_open)),
        "menu_title": navigation.current_title,
        # The same for content from another area and areas without an address (sees_for).
        "sees": sees,
        # The language the page is drawn in (the account's own choice, otherwise
        # the server's), and separately the server's language for Settings -> General.
        # Were the server language choice pre-filled with the first, an administrator
        # with English of their own would set it for everybody with one save.
        "ui_language": i18n.current_language(),
        "server_language": i18n.server_language(),
        # Today, for the date fields.
        "today_text": formatting.date_human(date.today()),
        # The three most common answers to "which period". A click fills the
        # fields with them, it does not send the form - so that the choice shows.
        "quick_periods": _quick_periods(),
        # `?wait=restart` / `?wait=task` in the address tells the page to wait
        # and refresh itself once there is something to show. A route sets it by
        # a redirect (see /settings/restart and /settings/stop); a fixed list of
        # values, so that nothing else can be smuggled into the page from the address.
        "wait_for": (request.query_params.get("wait")
                     if request.query_params.get("wait") in ("restart", "task")
                     else None),
        # How many tasks had finished at the moment of rendering. The page compares
        # it with /health and by a change knows that one finished meanwhile.
        #
        # It has to be in the HTML, not from the first query to /health: a task
        # that finishes between rendering the page and the first query would
        # otherwise fall through and nothing would refresh.
        "tasks_version": scanner.tasks_version(),
        # When the process that rendered this page started. For the same
        # reason as `tasks_version` a line above: the waiting room after a
        # restart needs to know WHAT it waits from, and must not find out by
        # the first query to /health. A restart comes within a second, so
        # that first answer may already belong to the new process - the waiting
        # room would write it down as the starting state and wait for a change
        # that never comes.
        "running_since": int(STARTED_AT),
        # The version shows in the footer of every page - it is the first thing
        # anybody asks about when a bug is reported.
        "version_info": updates.state(),
        # The limits for long lists - see _limits().
        **_limits(),
        "limit_min": LIMIT_MIN,
        "limit_max": LIMIT_MAX,
        # What zooms the map on the Network page - see _zoom_mode().
        "map_zoom": _zoom_mode(),
        "map_basemap": _map_basemap(),
        # Is the detailed map downloaded (in a shape this version can read)? From
        # the settings, not by a query to the table. The tag goes into the tiles' address.
        "detailed_map": detailed_map.state()["valid"],
        "detailed_map_tag": detailed_map.state()["fingerprint"],
        # The skin - see SKINS and the end of style.css. It is put into <html>
        # on the server already, not by JavaScript: otherwise the page would
        # flash in one skin for a moment and switch to the other.
        "ui_skin": _skin(),
        "ui_exact_time": formatting.exact_time(),
        "ui_dates_by_language": formatting.dates_by_language(),
        # Do the cards refresh by themselves? (Settings → Interface.) And the markers the page starts from,
        # taken before its data (_markers_at_start; none for a page not opened through the sign-in guard).
        "ui_self_refresh": _self_refresh(),
        "page_markers": getattr(request.state, "page_markers", None),
        # Seasonal decoration switched on by the administrator? (Interface and My account.)
        "ui_events": seasonal.enabled(),
        # The Year in review switched on? (Settings -> Interface.)
        "ui_year_review": year_review_enabled(),
        # Switched on in the settings? The switch in Interface needs this.
        "ui_dashboard": cards.is_enabled(),
        # The name of the dashboard for everyone (the menu, the permission tree, Settings).
        "dashboard_name": cards.dashboard_name(),
        # Has the account a My dashboard with at least one card? A function, not a value:
        # the query runs only when the card on My account is drawn (the menu asks
        # by itself, navigation.menu).
        "has_my_dashboard": functools.cache(lambda: bool(
            account and cards.load_layout(account["id"]))),
    }
    base.update(extra)
    # The description of API fields (`{"device": "text", "user_id": "text"}`) is
    # documentation, not data about viewers - anonymising would turn the type into
    # "Device ?" and the guide would lose the field's type. It goes around it.
    documentation = {key: base.pop(key) for key in NOT_ANONYMISED if key in base}
    # Only at the very end: what is hidden is hidden in EVERYTHING that goes to
    # the template - including what a route added through `extra`. One place
    # for all pages: were it handled in the templates, forgetting one would be
    # enough - and that would be the very one somebody opens.
    return {**access.anonymise_for(base, account), **documentation}


# What the capacity of the storage is entered in. The key is what stands in the choice.
CAPACITY_UNITS = {"GB": 1024 ** 3, "TB": 1024 ** 4}


def _clamp(raw: str, minimum: int, maximum: int, fallback: int) -> str:
    try:
        value = int(float(raw))
    except (TypeError, ValueError, OverflowError):    # OverflowError: 1e400, inf
        value = fallback
    return str(max(minimum, min(maximum, value)))


# How long a freshly made API key waits in the server's memory for the page after the redirect.
NEW_KEY_SECONDS = 300


def _hold_new_key(request: Request, key: str, made: dict[str, Any]) -> None:
    """Puts a freshly made API key aside for the page after the redirect (see _new_key).

    Into the server's memory (hold_secret), not into the address and not into the cookie: the address shows in the
    proxy's log and in the browser's history, the cookie is signed, not encrypted. The session gets the key's id and
    a handle.
    """
    request.session[key] = {"id": made["id"], "handle": hold_secret(made["token"], NEW_KEY_SECONDS)}


def _new_key(request: Request, key: str) -> dict[str, Any] | None:
    """A freshly made API key - once, and thrown away at once.

    The session holds {"id", "handle"} (_hold_new_key): the key itself is taken out of the server's memory, which
    forgets it. By the id the key shows whole in the row of its key (the macro key_cell); when the memory lost it
    (a restart, a page that came too late), {"id", "token": None} - the row says to make a new key. A session of
    an older version held the key itself ({"id", "token"}): it is shown once too. Anything else - say a session
    from the time when only a text was there - is thrown away.
    """
    fresh = request.session.pop(key, None)
    if not isinstance(fresh, dict) or not fresh.get("id"):
        return None
    if fresh.get("handle"):
        return {"id": fresh["id"], "token": take_secret(fresh["handle"])}
    if isinstance(fresh.get("token"), str) and fresh["token"]:
        return {"id": fresh["id"], "token": fresh["token"]}
    return None


def _no_cache(response: Response) -> Response:
    """A page the browser must not keep: with a whole API key in it, or the word that a sign-in has expired.

    Without it the Back button would return it from the cache (bfcache) with the
    key, even after signing out on a shared computer. The key is to show only
    once, the word only until the person signs in.
    """
    response.headers["Cache-Control"] = "no-store"
    return response


def poster_response(poster: tuple[bytes, str] | None) -> Response:
    """A provisional poster (content, media type) of an *Arr app or of Seerr; None = there is none.

    Then it is a 404 without details and without saving in the browser: the image is to
    show as soon as the app has it (or once "Enable Image Caching" is switched on in Seerr),
    not only when its cache expires. A poster is `private` - it is behind the sign-in - and
    kept for a day, not for a week as with /image/: it has no tag in its address that would
    change with the image.
    """
    if poster is None:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    content, media_type = poster
    return Response(content, media_type=media_type, headers={"Cache-Control": "private, max-age=86400"})


def _no_store_signed_in(request: Request, response: Response) -> Response:
    """A page or data of a signed-in session is not kept either (the last step of web.security_headers).

    On a shared computer the Back button after signing out would show it again from the browser's
    memory - the history with names and addresses, the accounts in Settings. Only HTML and JSON of a
    session with an account: the app's files (/static), the images and the sign-in page stay as they
    were, and a route that sets its own header keeps it. And the answers of the API: a proxy that stores
    everything would hand one key's answer to whoever asks next.
    """
    kind, path = response.headers.get("content-type", ""), request.url.path
    if (((request.scope.get("session") or {}).get("account_id") or path.startswith("/api/")) and not path.startswith("/static/")
            and kind.startswith(("text/html", "application/json"))):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def _form_number(text: Any) -> int:
    """A positive whole number from a form or an address; nonsense = 0.

    Above the database's integer (2**63 - 1) too: SQLite would not take it as a parameter at all.
    """
    try:
        number = int(str(text).strip())
    except (TypeError, ValueError):
        return 0
    return number if 0 < number < 2 ** 63 else 0


# When this process started. After a restart the value differs - and that is
# the only reliable way to tell from the browser that a new instance runs
# already. Waiting for "stops answering and starts again" is not enough: a restart
# takes a moment and a query need not hit that gap at all.
STARTED_AT = time.time()


SETTINGS_SECTIONS = [
    ("jellyfin", "Jellyfin"),
    ("seerr", "Seerr"),          # requests
    ("arr", "*Arr"),             # Sonarr, Radarr - the connected apps are together, right under Jellyfin
    ("data", "Data collection"),
    ("tasks", "Tasks and backups"),
    ("notifications", "Notifications"),
    ("webhooks", "Webhooks"),     # events for automations (jellyscope/webhooks/)
    ("import", "History import"),
    ("database", "Database"),
    ("accounts", "Accounts"),
    ("api", "API"),
    ("blocks", "Blocked logins"),
    ("log", "Log"),
    ("interface", "Interface"),   # the look of the pages
    ("general", "General"),
]
