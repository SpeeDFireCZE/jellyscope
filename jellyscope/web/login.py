"""The first run, sign-in and sign-out.

A part of the web package (see jellyscope/web/__init__.py)."""
from __future__ import annotations

import asyncio
import secrets
import time
from contextvars import ContextVar
from typing import Any, NamedTuple

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .. import access, accounts, collector, db, i18n, navigation
from ..jellyfin import JellyfinClient, JellyfinError, QUICK_TIMEOUT
from . import demo_sign_in
from .base import (HeldSecretsFull, _flash, config, current_account, end_session, forget_secret, hold_secret,
                   log, peek_secret, sign_in_page, start_session, templates)

router = APIRouter()

# Jellyfin forgets a Quick Connect code after ten minutes; the status ends then, whatever it answers.
QUICK_CODE_LIFETIME = 600
# The status asks Jellyfin at most once a second per code (the page asks every two seconds), so a
# replayed cookie cannot relay requests to Jellyfin as fast as it likes. The handle of a code -> when it last asked.
QUICK_POLL_SECONDS = 1.0
_quick_polls: dict[str, float] = {}


# ---------------------------------------------------------------------------
# Sign-in
#
# The whole app is behind the sign-in - without an account you get nowhere but
# the sign-in page. The accounts are in the table `accounts` and are managed
# in Settings; they have nothing in common with Jellyfin's users.
# ---------------------------------------------------------------------------

# ---- the first run -----------------------------------------------------

def _setup_context(**extra: Any) -> dict[str, Any]:
    """The data for the opening screen. The language is chosen here already."""
    # `ui_languages` is a global variable of the templates already (see i18n.register),
    # so it is not passed here - otherwise two lists of languages would exist
    # in time and one of them would grow old.
    return {
        "error": None,
        "ui_language": i18n.current_language(),
        **extra,
    }


@router.get("/setup", response_class=HTMLResponse)
def setup_form(request: Request):
    if accounts.any_exists():
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(request, "setup.html", _setup_context())


@router.post("/setup")
def setup_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    password_again: str = Form(""),
    ui_language: str = Form(i18n.DEFAULT_LANGUAGE),
):
    # Were somebody to send the form a second time, accounts exist already - nobody
    # smuggles a second "first administrator" through here, nor at the same moment (accounts.create).
    if accounts.any_exists():
        return RedirectResponse("/login", status_code=303)

    # A fixed list - nothing else gets into the settings from the form.
    if ui_language not in i18n.LANGUAGES:
        ui_language = i18n.DEFAULT_LANGUAGE

    try:
        account_id = accounts.create(username, password, password_again, is_admin=True, first=True)
    except accounts.AlreadySetUp:
        return RedirectResponse("/login", status_code=303)
    except accounts.AccountError as exc:
        # The language is saved even on an error. Whoever switched to English and
        # got the password wrong is to get an English message - not a Czech page again.
        db.set_setting("ui_language", ui_language)
        # The message is translated EXPLICITLY into the form's language. The saved
        # setting cannot be relied on: at the very first run it still holds the
        # default and the error would come in it, even though the person has just
        # chosen another language.
        return templates.TemplateResponse(
            request, "setup.html",
            _setup_context(error=exc.translated(ui_language), username=username,
                           ui_language=ui_language),
            status_code=400,
        )

    db.set_setting("ui_language", ui_language)
    start_session(request, accounts.get(account_id) or {"id": account_id})
    _flash(request, i18n.translate("Account created. Welcome to Jellyscope.", ui_language),
           "success", translated=True)
    return RedirectResponse("/settings", status_code=303)


# ---- sign-in and sign-out ----------------------------------------------

@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if not accounts.any_exists():
        return RedirectResponse("/setup", status_code=303)
    if current_account(request) is not None:
        return RedirectResponse("/", status_code=303)
    return sign_in_page(request)


# A refusal takes at least this long, whatever happened behind it. A wrong password of a local account costs the hash,
# any other name only Jellyfin's answer, a blocked name nothing: the time of the answer told which names have a local
# account (the audit of 22 Dec 2026, A2-15).
REFUSED_AFTER = 1.0


def _refusal_takes() -> float:
    """REFUSED_AFTER, more (up to five seconds) on a machine where the hash itself takes that long. 0 = off (tests)."""
    return max(REFUSED_AFTER, min(5.0, 1.25 * accounts.hash_seconds())) if REFUSED_AFTER else 0.0


# Tries at the Jellyfin door still waiting for Jellyfin, by name (casefold) - for its lockout edge. The event loop
# only, no lock needed.
_in_flight: dict[str, int] = {}
# Was a password really checked in this sign-in (by Jellyfin or the local hash)? Only such a failure costs a trusted
# browser its trust - not Jellyfin being down, its lockout edge or the address's brake (the review of the brakes,
# 14 Dec 2026). Per request: a context variable, set False by login_submit.
_password_checked: ContextVar[bool] = ContextVar("password_checked", default=False)


async def _sign_in_through_jellyfin(name: str, password: str, trusted: bool = False) -> dict[str, Any] | None:
    """Tries the name and the password against Jellyfin. None = not signed in.

    A second way in, not a replacement: the local accounts stay, because when
    Jellyfin is off or its address changed, one has to get in all the same.
    Hence it is tried only after them.

    JellyfinError when Jellyfin did not answer: nobody checked the password, so it is no wrong one (login_submit).

    An empty password is refused before Jellyfin is asked. Jellyfin lets a user without a
    password in with an empty one, and the question comes from this server's address, so
    Jellyfin's limits on remote access do not hold here: a profile without a password would
    open Jellyscope to anybody who knows its name. Such a user signs in with a code.
    """
    url, api_key = db.jellyfin_connection()
    if not access.login_enabled() or not password or not url or not api_key:
        return None
    if not trusted and accounts.name_blocked("jellyfin", name):
        log.warning("sign-in through Jellyfin refused here: too many wrong passwords for one name")
        return None

    # Never the wrong password that would make Jellyfin lock the account (its own limit and the failures so far, the
    # owner's decision of 14 Dec 2026): not even a right one is sent then - Quick Connect still is. Tries for the
    # name still under way count too: two at the same moment both read the failures before either was sent, and
    # the account got locked (the review of the brakes). The name's try is taken only after that check - a try
    # refused at the edge is no wrong password - and given back when Jellyfin did not answer.
    flight = name.strip().casefold()
    _in_flight[flight] = _in_flight.get(flight, 0) + 1
    state, took, details = "unknown", False, None
    try:
        async with JellyfinClient(url, api_key, timeout=QUICK_TIMEOUT) as jf:
            state = await jf.lockout_state(name, pending=_in_flight[flight] - 1)
            if state != "edge":
                # A real Jellyfin user's name is never pushed out of the brake's store - known from Jellyfin, or from
                # the synchronised users when Jellyfin gives no list (the review of the brakes).
                known = state == "open" or (state == "unknown" and await asyncio.to_thread(accounts.synced_jellyfin_user, name))
                took = trusted or accounts.take_name_try("jellyfin", name, known=known)
                if took:
                    details = await jf.verify_login(name, password)
                    _password_checked.set(True)
    except JellyfinError:
        if took and not trusted:
            accounts.give_back_name_try("jellyfin", name)
        raise
    finally:
        _in_flight[flight] -= 1
        if not _in_flight[flight]:
            del _in_flight[flight]
    if state == "edge":
        accounts.note_jellyfin_limit(name)
        log.warning("sign-in through Jellyfin refused here: one more wrong password would lock the account %s",
                    name.strip()[:accounts.NAME_SHOWN])
        return None
    if not took:
        log.warning("sign-in through Jellyfin refused here: too many wrong passwords for one name")
        return None

    if details is None:
        accounts.tell_name_block("jellyfin", name)
        return None
    accounts.forget_name_tries("jellyfin", name)
    if details["is_disabled"]:
        log.warning("account %s is disabled in Jellyfin, not letting it in",
                    details["name"])
        return None
    return await asyncio.to_thread(accounts.from_jellyfin, details)


async def _sign_in_locally(name: str, password: str, own_name: str, trusted: bool = False) -> dict[str, Any] | None:
    """A local account's password. The name has a brake of its own (accounts.take_name_try, blocks of at most 15
    minutes) against guessing from many addresses - not for a browser that signed in to it before (`trusted`). The
    demo's public account in the demo never comes here (demo_sign_in). The brake is keyed by the account's own
    name (`own_name`, _identity): the database finds "ADMİN" as admin too."""
    if not trusted and not accounts.take_name_try("local", own_name):
        log.warning("sign-in refused here: too many wrong passwords for one local account")
        return None
    # In a thread: the hash takes a quarter of a second and would hold up every other request.
    account = await asyncio.to_thread(accounts.authenticate, name, password)
    _password_checked.set(True)
    if account is not None:
        accounts.forget_name_tries("local", own_name)
    else:
        accounts.tell_name_block("local", own_name)
    return account


# A browser that signed in to a name before is trusted for it (OWASP's device cookies, the review of the brakes,
# 14 Dec 2026): the name's brake does not hold it back, so a stranger chaining the short blocks of a local
# administrator cannot keep the administrator out. A signed cookie with a random id and the names' fingerprints;
# DEVICE_FAILURES wrong passwords from it end its trust for that name (counted here, by its id - a copy of the
# cookie replays nothing). The address's brake holds for it as for anybody.
DEVICE_COOKIE = "jellyscope_device"
DEVICE_DAYS = 180
DEVICE_NAMES = 10
DEVICE_FAILURES = 5
DEVICE_FAILURES_KEPT = 5000
_device_failures: dict[str, int] = {}


def _device_signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret_key, salt="jellyscope-device-trust")


def _device(request: Request) -> dict[str, Any] | None:
    """The browser's device cookie, checked - None when it has none or a forged or expired one."""
    raw = request.cookies.get(DEVICE_COOKIE)
    if not raw or len(raw) > 4096:
        return None
    try:
        data = _device_signer().loads(raw, max_age=DEVICE_DAYS * 86400)
    except BadSignature:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("n"), str) or not isinstance(data.get("k"), list):
        return None
    return data


def _failure_mark(device: dict[str, Any], key: str) -> str:
    """Where the device's wrong passwords for a name are counted: by its random id, so a copy of the cookie shares
    them."""
    return f"{device['n']}:{key}"


def _device_trusts(request: Request, door: str, identity: str) -> bool:
    device = _device(request)
    if device is None:
        return False
    key = accounts.name_key(door, identity)
    return key in device["k"] and _device_failures.get(_failure_mark(device, key), 0) < DEVICE_FAILURES


def _device_failed(request: Request, door: str, identity: str) -> None:
    device = _device(request)
    if device is None:
        return
    mark = _failure_mark(device, accounts.name_key(door, identity))
    _device_failures[mark] = _device_failures.pop(mark, 0) + 1
    while len(_device_failures) > DEVICE_FAILURES_KEPT:
        del _device_failures[next(iter(_device_failures))]


def _trust_device(request: Request, response: Response, door: str, identity: str) -> None:
    """After a right password (or Quick Connect): the browser is trusted for the name."""
    device = _device(request) or {"n": secrets.token_hex(16), "k": []}
    key = accounts.name_key(door, identity)
    _device_failures.pop(_failure_mark(device, key), None)
    names = [k for k in device["k"] if isinstance(k, str) and k != key][-(DEVICE_NAMES - 1):] + [key]
    response.set_cookie(DEVICE_COOKIE, _device_signer().dumps({"n": device["n"], "k": names}),
                        max_age=DEVICE_DAYS * 86400, httponly=True, samesite="lax", secure=config.secure_cookies,
                        path="/")


def _identity(door: str, username: str) -> str:
    """The name the brakes and the device cookie know a sign-in by: a local account's own name, the typed one at the
    Jellyfin door (compared like Jellyfin compares names)."""
    if door == "local":
        account_row = accounts.get_by_name(username)
        return str(account_row["username"]) if account_row else username
    return username


def _brake_name(door: str, username: str) -> str:
    """The name the brake counts an attempt under: with the door the server picked (login_submit). An account from
    Jellyfin and a name Jellyfin does not know go to the other door than a local one - a success at one door must
    not forget the guesses at the other."""
    return f"{door}:{username}"


class _Attempt(NamedTuple):
    """One sign-in before its password is checked (_begin)."""
    address: str
    remaining: int = 0          # the address is blocked: seconds left, -1 for good; nothing else was looked at then
    clean: bool = True
    door: str = ""
    identity: str = ""
    trusted: bool = False
    block: dict[str, Any] | None = None        # the block this attempt has just started


def _begin(request: Request, username: str, password: str) -> _Attempt:
    """The brake, the door and the count - everything before the password is checked. In a thread: the look-ups may
    wait for the database, and on the event loop everybody would wait with them.

    One attempt at a time (accounts.attempts_lock) from looking for a block to counting this attempt, so requests sent
    at once cannot all pass while the first ones wait for the answer. A success forgets the attempt again.
    """
    address = _client_address(request)
    with accounts.attempts_lock:
        remaining = accounts.block_remaining(address)
        if remaining:
            return _Attempt(address, remaining)
        # One Sign in button (27. 11. 2026): the server picks the door by the name. A local account with a
        # password is checked here only - its password never leaves for Jellyfin and a wrong one is a refusal;
        # any other name goes to Jellyfin (when signing in through it is on). A form from before sends a
        # `method` of its own; it is not read.
        # A NUL character is no name and no password - PostgreSQL refuses it in a query, which was a 500.
        clean = "\x00" not in username and "\x00" not in password
        door = "local" if clean and accounts.has_local_password(username) else "jellyfin"
        identity = _identity(door, username) if clean else ""
        # A browser that signed in to this name before (the device cookie): the name's brake does not hold it back.
        trusted = clean and _device_trusts(request, door, identity)
        block = accounts.begin_attempt(address, _brake_name(door, username))
    return _Attempt(address, 0, clean, door, identity, trusted, block)


def _refusal_text() -> str:
    """What a refused sign-in says. It never says whether the name or the password was wrong: the list of accounts
    could be found out that way. With Jellyfin down it says so whatever the name - told only to the names of
    Jellyfin's door it would tell which names are local - or right passwords were typed again and again."""
    text = i18n.translate("Wrong username or password.")
    if access.login_enabled() and db.get_setting(collector.STATUS_KEY, "") == "error":
        text += " " + i18n.translate("Jellyfin does not answer right now, so its accounts cannot sign in. Try again in a moment.")
    return text


@router.post("/login")
async def login_submit(
    request: Request, username: str = Form(""), password: str = Form(""),
):
    # The brake against guessing passwords. The key is the address the attempt came
    # from: by the name alone somebody else's account could easily be locked and its
    # owner pushed out. Each name has a brake of its own beside it, against guessing
    # from many addresses - short for a local account (at most 15 minutes), see
    # accounts.take_name_try (the owner's decision of 14 Dec 2026). The demo's public account has none in the demo.
    if config.demo_mode and await asyncio.to_thread(demo_sign_in.is_public_demo, username):
        return await demo_sign_in.sign_in(request, username, password)
    began = time.monotonic()
    attempt = await asyncio.to_thread(_begin, request, username, password)
    if attempt.remaining:
        return sign_in_page(request, _block_message(attempt.remaining), 429, username)
    address, door, identity, block = attempt.address, attempt.door, attempt.identity, attempt.block

    _password_checked.set(False)
    account, unanswered = None, False
    if block is None and attempt.clean:
        try:
            account = await (_sign_in_through_jellyfin(username, password, attempt.trusted) if door == "jellyfin"
                             else _sign_in_locally(username, password, identity, attempt.trusted))
        except JellyfinError as error:
            log.warning("could not verify the Jellyfin sign-in: %s", error)
            unanswered = True
    if account is None:
        if attempt.trusted and _password_checked.get():
            _device_failed(request, door, identity)
        if unanswered:
            # Nobody checked the password. Counted as a wrong one, an evening without Jellyfin ended with the household's
            # address blocked for good - for the local administrator too (the audit of 22 Dec 2026, A2-04).
            accounts.give_back_attempt(address, _brake_name(door, username))
        else:
            block = block or await asyncio.to_thread(accounts.attempt_failed, address)
        await asyncio.sleep(max(0.0, began + _refusal_takes() - time.monotonic()))
        if block:
            log.warning("sign-in from %s blocked (level %s, %s)", address,
                        block["level"],
                        "permanent" if block["permanent"] else f"{block['seconds']} s")
            return sign_in_page(request, _block_message(-1 if block["permanent"] else block["seconds"]), 429, username)
        # The door from a fixed pair, not the form's text, and no name: a password typed
        # into the name field must not end up in the log.
        log.warning("sign-in failed from %s (%s)", address, door)
        return sign_in_page(request, _refusal_text(), 401, username)

    accounts.forget_failures(address, _brake_name(door, username))

    await asyncio.to_thread(start_session, request, account)
    # The same rule as `/`, the logo and signing in with a code: never "you may not".
    response = RedirectResponse(await asyncio.to_thread(navigation.default_page_url, account), status_code=303)
    _trust_device(request, response, door, identity)
    return response


def _begin_code(address: str) -> tuple[int, dict[str, Any] | None]:
    """The start of a code counted as an attempt: (seconds left of a block, the block it has just started). See _begin."""
    with accounts.attempts_lock:
        remaining = accounts.block_remaining(address)
        return remaining, None if remaining else accounts.count_failure(address)


@router.post("/login/quick")
async def login_quick(request: Request):
    """Starts signing in with a code. No password is entered anywhere.

    The secret the sign-in is finished with stays **in the server's memory**
    (base.hold_secret) - the session cookie carries only a handle to it, as the
    cookie is signed, not encrypted. Only a six-digit code goes to the browser,
    and that by itself lets nobody in anywhere - until a person confirms it in
    their Jellyfin where they are signed in already, it is just a number.
    """
    if current_account(request) is not None:
        return RedirectResponse("/", status_code=303)
    if not access.login_enabled():
        return _login_error(request, "Signing in through Jellyfin is not switched on.")

    # The same brake as with a password. Without it an address blocked for guessing
    # passwords would pass through this second gate - and anybody could keep
    # creating codes in Jellyfin. Every start counts as an attempt: a code nobody
    # confirms is an unfinished attempt. A successful sign-in with a code forgets
    # these starts, not the wrong passwords (see login_quick_status). Eight codes
    # a minute from one address is not a person who wants to sign in.
    address = _client_address(request)
    remaining, block = await asyncio.to_thread(_begin_code, address)
    if remaining:
        return sign_in_page(request, _block_message(remaining), 429)
    if block:
        log.warning("sign-in with a code from %s blocked (level %s)",
                    address, block["level"])
        return sign_in_page(request, _block_message(-1 if block["permanent"] else block["seconds"]), 429)

    url, api_key = db.jellyfin_connection()
    if not url or not api_key:
        return _login_error(request, "Jellyfin is not set up.")

    try:
        async with JellyfinClient(url, api_key, timeout=QUICK_TIMEOUT) as jf:
            if not await jf.quick_connect_enabled():
                return _login_error(
                    request,
                    "Quick Connect is switched off on the Jellyfin "
                    "server. It is enabled in its Dashboard.")
            started = await jf.quick_connect_start()
    except JellyfinError as error:
        log.warning("could not start quick connect: %s", error)
        accounts.give_back_attempt(address)         # no code came of it
        return _login_error(request, "Jellyfin did not answer. Try again in a moment.")

    if not started:
        return _login_error(request, "Quick Connect could not be started.")

    # The secret goes neither into the page nor into the readable cookie: whoever has it signs in with it. It waits
    # in the server's memory as long as Jellyfin keeps the code; the session carries its handle. A code started
    # before in this browser ends.
    forget_secret(request.session.get("quick_handle"))
    try:
        request.session["quick_handle"] = hold_secret(started["secret"], QUICK_CODE_LIFETIME, kind="quick")
    except HeldSecretsFull:
        # The memory of codes in progress is full (a flood of starts): refused, nothing else is dropped (A1-02).
        log.warning("quick connect not started: too many codes in progress")
        return _login_error(request, "Too many sign-ins with a code are in progress. Try again in a moment.")
    request.session["quick_started"] = int(time.time())
    return templates.TemplateResponse(
        request, "login_quick.html", {"code_value": started["code"]})


@router.get("/login/quick/status")
async def login_quick_status(request: Request, response: Response):
    """Asks Jellyfin whether somebody confirmed the code already.

    The page asks here every second. The answer is poor on purpose - only
    "not yet" or "done": more would tell what accounts there are on the
    server.
    """
    # An unknown handle (the app restarted, the code ended) ends the code like any other end: it starts again.
    handle = request.session.get("quick_handle")
    secret = peek_secret(handle) or ""
    if not secret or not access.login_enabled():
        return _end_quick(request)
    started = request.session.get("quick_started")
    if not isinstance(started, int) or time.time() - started > QUICK_CODE_LIFETIME:
        return _end_quick(request)
    if not _may_ask_jellyfin(handle):
        return {"done": False}

    url, api_key = db.jellyfin_connection()
    try:
        async with JellyfinClient(url, api_key, timeout=QUICK_TIMEOUT) as jf:
            confirmed = await jf.quick_connect_confirmed(secret)
            if confirmed is None:
                return _end_quick(request)
            if not confirmed:
                return {"done": False}
            details = await jf.quick_connect_finish(secret)
    except JellyfinError as error:
        log.warning("quick connect: the status request failed: %s", error)
        return {"done": False}

    if not details or details.get("is_disabled"):
        return _end_quick(request)

    forget_secret(handle)     # a copy of the cookie signs nobody in again
    # The real person: the name's brake at the password door starts afresh, the browser is trusted for the name.
    name = str(details.get("name") or "")
    accounts.forget_name_tries("jellyfin", name)
    account = await asyncio.to_thread(accounts.from_jellyfin, details)
    await asyncio.to_thread(start_session, request, account)
    accounts.forget_failures(_client_address(request))     # the starts of codes, not wrong passwords
    _trust_device(request, response, "jellyfin", name)
    log.info("signed in through Quick Connect: %s", details.get("name"))
    return {"done": True}


def _end_quick(request: Request) -> dict[str, bool]:
    """The code is no longer valid: the secret leaves the server's memory, its handle the session, and the page says so.

    An old copy of the cookie carries the handle only, and that leads nowhere now.
    """
    forget_secret(request.session.pop("quick_handle", None))
    request.session.pop("quick_started", None)
    return {"done": False, "end": True}


def _may_ask_jellyfin(handle: str) -> bool:
    """May the status ask Jellyfin about this code now? At most once in QUICK_POLL_SECONDS."""
    now = time.monotonic()
    if now - _quick_polls.get(handle, now - QUICK_POLL_SECONDS) < QUICK_POLL_SECONDS:
        return False
    _quick_polls.pop(handle, None)
    _quick_polls[handle] = now
    while len(_quick_polls) > 1000:        # the oldest codes first, so memory stays small
        del _quick_polls[next(iter(_quick_polls))]
    return True


def _login_error(request: Request, message: str):
    """The sign-in page with an explanation why it did not work."""
    return sign_in_page(request, i18n.translate(message), 400)


@router.post("/logout")
def logout(request: Request):
    end_session(request)
    return RedirectResponse("/login", status_code=303)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _block_message(remaining: int) -> str:
    """The text at a blocked sign-in.

    On purpose it does not say which block in a row it is nor after how many
    attempts it comes - those details help only whoever guesses.

    It is translated here, not in the template: the time goes into the sentence only
    after the translation, otherwise the finished sentence could not be found in the
    dictionary.
    """
    if remaining < 0:
        return i18n.translate("Signing in from this address is blocked. "
                              "An administrator can lift it in Settings.")
    minutes = remaining // 60
    if minutes >= 1:
        return i18n.translate("Too many attempts. Try again in {n} min.").format(n=minutes)
    return i18n.translate("Too many attempts. Try again in {n} s.").format(
        n=max(1, remaining))


def _client_address(request: Request) -> str:
    """Where the request came from. The key of the sign-in brake and the IP in the
    record of API key usage.

    The address is taken from `request.client` and nowhere else is looked at -
    although it used to be the other way round here.

    Behind a reverse proxy **uvicorn itself** fills in the real address: in
    run.py it is started with `proxy_headers` and with the list of trusted proxies
    (FORWARDED_ALLOW_IPS). It reads the header `X-Forwarded-For` only when
    somebody from that list sent it.

    Originally there was a second, own version of the same here - only it asked just
    "is a proxy set at all?" and then trusted the header from anybody. Whoever
    reached the app directly (HOST=0.0.0.0 with no proxy in front) sent
    `X-Forwarded-For` themselves and looked like somebody else at every password
    attempt - the brake against guessing passwords stopped holding.
    """
    return request.client.host if request.client else "?"
