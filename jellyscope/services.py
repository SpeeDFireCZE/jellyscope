"""The shared core of connections to the applications around Jellyfin (Sonarr, Radarr, Seerr).

All these applications have a REST API with the key in the `X-Api-Key` header
and differ only in the path (`/api/v3/` for *Arr, `/api/v1/` for Seerr) and
the queries. Here is what they have in common - and what is thus fixed in
one place for all of them:

* `ServiceError` - an error with the template and the values apart (like
  `accounts.AccountError`): it can be translated into the language of the
  one who reads it;
* `address()` - checking and completing an address from a form;
* `HttpClient` - one GET with all errors converted to `ServiceError`. The
  key is **only in the header** (addresses are logged, headers are not) and
  never in an error's text, not even when the application itself repeats it
  in the response body. The same holds for a password in the address
  (`http://name:password@server` for a proxy with basic authentication): an
  error's text goes to the page, the state and the log.

The application packages (`arr/`, `seerr/`) derive their own client from
`HttpClient` and their own error from `ServiceError`.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import re
import ssl
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from . import db, demo_switch
from .i18n import TranslatableError
from .jellyfin import QUICK_TIMEOUT
from .images import MAX_BYTES

log = logging.getLogger("jellyscope.arr")

# Long messages (translation keys - each in one string, so test_translations_dictionary finds it).
INVALID_ADDRESS = "The app address is not valid."
NOT_AN_API = "There is no {name} API at this address (404 on {path}). Is the address right, including the path behind a reverse proxy?"
NOT_JSON = "The {name} API is not answering at this address ({path} did not return JSON). Is there a proxy login in front of it?"
UNEXPECTED = "The {name} API is not answering at this address ({path} returned an unexpected answer)."
SIGN_IN_ELSEWHERE = "{name} redirects to another server at this address ({target}). Is there a proxy login in front of it?"
INVALID_KEY = "The API key contains a character that does not belong there (a space, an accented letter or an invisible character). Copy it again."


class ServiceError(TranslatableError):
    """Anything that goes wrong while talking to an application.

    `str(error)` is the English sentence with the values filled in (for the log
    and tests), `error.translated()` the same sentence in the language of the
    one who looks - see i18n.TranslatableError.
    """


def utc_time(text: Any) -> str | None:
    """ISO 8601 from an API (even with the seven decimal places of .NET, with `Z` or an offset)
    -> UTC in db.TIME_FORMAT. Unreadable or empty = None."""
    if not text:
        return None
    try:
        time = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        if time.tzinfo is None:
            time = time.replace(tzinfo=UTC)
        # OverflowError: the default date of .NET (year 1) with a positive offset is before year 1 in UTC.
        time = time.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    # The default date of .NET (year 1) and anything before year 1000 is no date: '%Y' does not pad it, and
    # '1-01-01 00:00:00' could not be read back by the statistics (audit 14 Dec 2026, A8-06).
    if time.year < 1000:
        return None
    return time.strftime(db.TIME_FORMAT)


def key_error(key: str) -> str:
    """Why the key cannot be used (a translation key), or "".

    The key goes into an HTTP header, and that takes only printable ASCII
    characters. An extra character gets into the field easily - an invisible
    space copied from the web, diacritics from a typo - and the httpx library
    fails on it with an exception before anything is sent. It is better to say
    so at the form.
    """
    if key and (not key.isascii() or not key.isprintable() or any(z.isspace() for z in key)):
        return INVALID_KEY
    return ""


# The "sync is already running" error of every application. A task tells by the template that
# it only met the "Sync now" button and does not report it as a failure - so the
# sentence is in one place.
SYNC_ALREADY_RUNNING = "{name} sync is already running."


def service_settings(prefix: str) -> dict[str, Any]:
    """An application's stored settings under the keys `<prefix>_enabled`, `_url` and `_api_key`.

    Without the key - only whether there is one (it is not written into the page).
    """
    return {
        "enabled": db.get_setting(f"{prefix}_enabled", "") == "1",
        "url": db.get_setting(f"{prefix}_url", ""),
        "has_key": bool(db.get_setting(f"{prefix}_api_key", "")),
    }


def is_connected(settings: Mapping[str, Any]) -> bool:
    """A "connected" application is on and has an address and a key. Only that one has a page and only that one is synchronised."""
    return bool(settings["enabled"] and settings["url"] and settings["has_key"])


def save_service_settings(prefix: str, enabled: bool, url: str, key: str,
                          before_write: Callable[[str], None] | None = None) -> str:
    """Stores an application's settings. Returns an error (a sentence, a translation key), or "".

    An empty `key` keeps the stored one - for the same server only (key_refused). Turning on works only with an address
    and a key - an application turned on without them would have no page and
    nobody would know why. A turned-off one is stored without them too and
    keeps its address and key. `before_write` gets the checked address just
    before storing (Seerr forgets by it what it knew about the old server).
    """
    url, error = address(url)
    if error:
        return error
    key = (key or "").strip()
    if key_error(key):
        return key_error(key)
    refused = key_refused(url, key, *db.get_settings_together(f"{prefix}_url", f"{prefix}_api_key"))
    if refused:
        return refused
    if enabled and not url:
        return "The app cannot be enabled without an address."
    if enabled and not (key or service_settings(prefix)["has_key"]):
        return "The app cannot be enabled without an API key."
    if before_write:
        before_write(url)
    # One transaction: a reader (db.get_settings_together) never gets the new address with the old key (A6-01).
    values = {f"{prefix}_enabled": "1" if enabled else "", f"{prefix}_url": url}
    if key:
        values[f"{prefix}_api_key"] = key
    db.set_settings(values)
    return ""


# The live states being loaded right now: {the function that asks: its task} (one_load).
_LOADING: dict[Callable[[], Any], asyncio.Task[Any]] = {}


async def one_load(live_state: Callable[[], Any]) -> Any:
    """The app's live state for everybody who asks for it at this moment: one load, the others wait for its end.

    A live state keeps its answer for a minute, but until the first one comes everybody who asks starts a load of their
    own: thirty questions of a dashboard at once were a hundred and twenty requests to Prowlarr. For the server's event
    loop (the API); the cards, computed in threads, have a lock for the same (cards_base.live)."""
    task = _LOADING.get(live_state)
    if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
        task = _LOADING[live_state] = asyncio.ensure_future(live_state())
    return await asyncio.shield(task)          # whoever gives up waiting does not stop it for the others


def write_state(key: str, result: str, new_count: int, error: Exception | None = None) -> None:
    """Stores the state of the last sync into the setting `key` (JSON).

    The error is stored as a template and values too (ServiceError), so
    `read_state` can show it in the language of the one who looks. Shared by
    the sync of *Arr and of Seerr.
    """
    # The *Arr apps' state (arr_<app>_state, not music, books nor Seerr): a change between working and failing is
    # a webhook event.
    app = key[len("arr_"):-len("_state")] if key.startswith("arr_") and key.endswith("_state") else ""
    previous, now = read_state(key), db.utcnow()
    state = {"at": now, "ok_at": now if result == "ok" else previous["ok_at"], "result": result,
             "new_count": new_count, "error": str(error) if error else "",
             "template": getattr(error, "template", ""), "values": getattr(error, "values", {})}
    db.set_setting(key, json.dumps(state, ensure_ascii=False, default=str))
    if app:
        from .webhooks import sources as webhook_sources     # here: services is loaded by the webhooks themselves

        webhook_sources.arr_sync(app, previous["result"], result, error)


# The live state of an *Arr app (the queue, the calendar, health...) waits at most this long: a page waits for it
# (the user, 23. 11. 2026: a page took 21 s because one answer did not come within 20 s).
LIVE_TIMEOUT = httpx.Timeout(connect=3.0, read=3.0, write=3.0, pool=3.0)
# The counts that change slowly are counted by the sync, in the background - a big library takes long.
COUNT_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)
# The paged lists of Sonarr, Radarr, Lidarr and Readarr whose count is stored: wanted/<name>.
WANTED_COUNTS = ("missing", "cutoff")


def settings_fingerprint(url: str, key: str) -> str:
    """The app's address and a hash of its key: what the stored state belongs to (a change in Settings = another
    app). The key itself is never kept a second time."""
    return url + "|" + hashlib.sha256(key.encode()).hexdigest()


async def count_wanted(prefix: str, client: Any, fingerprint: str) -> dict[str, int | None]:
    """Counts the wanted lists (WANTED_COUNTS) with COUNT_TIMEOUT and stores them with their time.

    Called by the sync of the app, after its history: the pages only read the counts (stored_counts). A count that
    fails keeps the last known one with its time - the sync goes on, a warning goes to the log. Returns what was
    counted now, None for a failed one.
    """
    stored = db.get_json(f"{prefix}_counts", {})
    if stored.get("fingerprint") != fingerprint:
        stored = {"fingerprint": fingerprint}
    counted: dict[str, int | None] = {}
    for name in WANTED_COUNTS:
        try:
            counted[name] = await client.record_count(f"wanted/{name}", timeout=COUNT_TIMEOUT)
        except (httpx.HTTPError, TranslatableError, ValueError) as error:
            counted[name] = None
            log.warning("%s: could not count wanted/%s, the last known count stays: %s",
                        prefix, name, type(error).__name__)
            continue
        stored[name] = {"count": counted[name], "at": db.utcnow()}
    await asyncio.to_thread(db.set_setting, f"{prefix}_counts", json.dumps(stored))
    return counted


def numbers_below_zero(conn: Any, table: str, column: str, numbers: list[int]) -> list[tuple[int, int]]:
    """[(a new number, the old one)] for records whose number the app has given to something else.

    An app installed anew, or restored from its older backup, counts its records and titles from a smaller number
    again. What Jellyscope holds under such a number is another record - often the only copy of it there is - so it
    must not be written over: it gets a number below zero, which no app uses, and stays. The order is kept (the
    statistics sort by the time and the number).
    """
    lowest = min(int(conn.execute(f"SELECT MIN({column}) AS lowest FROM {table}").fetchone()["lowest"] or 0), 0)
    return [(lowest - len(numbers) + n, number) for n, number in enumerate(sorted(numbers))]


def stored_counts(prefix: str, fingerprint: str) -> dict[str, Any]:
    """The stored counts {"missing", "missing_at", "cutoff", "cutoff_at"}; None and "" = not counted yet (for this
    address and key)."""
    stored = db.get_json(f"{prefix}_counts", {})
    same = stored.get("fingerprint") == fingerprint
    result: dict[str, Any] = {}
    for name in WANTED_COUNTS:
        entry = stored.get(name) if same and isinstance(stored.get(name), dict) else {}
        result[name] = integer(entry.get("count"), None)
        result[f"{name}_at"] = str(entry.get("at") or "") if result[name] is not None else ""
    return result


def read_state(key: str) -> dict[str, Any]:
    """The state of the last sync: when (UTC), the result ("ok" / "error" / ""), how many were added, the error
    (translated), and when the last one that worked ended (`ok_at`, "" = none yet)."""
    stored = db.get_json(key, {})
    error = str(stored.get("error") or "")
    if stored.get("template"):
        try:
            error = ServiceError(str(stored["template"]), **(stored.get("values") or {})).translated()
        except (KeyError, IndexError, TypeError, ValueError):
            pass   # the template changed (a new version): the stored text stays as it was
    at, result = str(stored.get("at") or ""), str(stored.get("result") or "")
    return {"at": at, "ok_at": str(stored.get("ok_at") or (at if result == "ok" else "")), "result": result,
            "new_count": integer(stored.get("new_count")), "error": error}


def integer(value: Any, default: int | None = 0) -> int | None:
    """A whole number from an application's answer; nonsense (a text, null, a list) = `default`.

    Another application's answer is an input like any other: `int("abc")`
    would bring down a page or a sync where a sensible default is enough.
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):      # OverflowError: infinity (JSON allows it)
        return default


def as_dict(value: Any) -> dict[str, Any]:
    """An object from an application's answer; nonsense (a text, null, a list) = an empty one, as with `integer`."""
    return value if isinstance(value, dict) else {}


def address(url: str) -> tuple[str, str]:
    """Adjusts an address from a form: returns (address, error).

    Without `http://` it adds it (people write "nas:8989"). A scheme other
    than http(s) it refuses - `ftp://nas` would otherwise be "fixed" to
    `http://ftp://nas`. The path stays as it is: behind a reverse proxy the
    application tends to be at `/sonarr`. An empty address is fine (a
    turned-off application need not have one).
    """
    url = (url or "").strip()
    if not url:
        return "", ""
    if "://" not in url:
        url = "http://" + url
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - only a check: a non-numeric port raises ValueError
    except ValueError:
        return url, INVALID_ADDRESS
    if parts.scheme not in ("http", "https"):
        return url, "The app address must start with http:// or https://."
    if not parts.hostname or any(z.isspace() for z in url):
        return url, INVALID_ADDRESS
    try:
        httpx.URL(url)      # httpx is stricter (IDNA): a soft hyphen in the host name does not pass
    except httpx.InvalidURL:
        return url, INVALID_ADDRESS
    return url, ""


def without_credentials(url: str) -> str:
    """An http(s) address without credentials and without a query, or "" (not an address for a link).

    A password from the address (`http://name:password@server`) does not belong in a link on a page,
    and it must be nothing but http or https - the value may come from another app's answer and
    `javascript:` in a link would be code.
    """
    text = str(url or "").strip()
    if not text or any(char.isspace() or ord(char) < 32 for char in text):
        return ""
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{parts.path.rstrip('/')}"


# A test or a save with the key field left empty, at an address on another server than the saved one (a
# translation key).
KEY_FOR_ANOTHER_SERVER = ("The address leads to another server than the saved one. Fill in the API key again: the saved "
                          "key is sent only to the server it was saved for.")


def same_server(url: str, other: str) -> bool:
    """Do both addresses lead to the same server - the same scheme, host and port? The path may differ.

    An address without a scheme is taken the way address() completes it; a missing port is the scheme's own.
    """
    def server(text: str) -> tuple[str, str, int | None]:
        parts = urlsplit(address(text)[0])
        return parts.scheme, parts.hostname or "", parts.port or {"http": 80, "https": 443}.get(parts.scheme)

    try:
        first = server(url)
        return bool(first[1]) and first == server(other)
    except ValueError:      # a port that is no number
        return False


def key_refused(url: str, typed: str, saved_url: str, saved_key: str) -> str:
    """KEY_FOR_ANOTHER_SERVER when an empty key field would send the saved key to another server, else "".

    The saved key used to go to any address put into the form with the key field left empty: a connection
    test or a save sent from a page of another site on the same machine (a SameSite cookie lets it through),
    or by another administrator, who never sees the key, had the application itself send it there - and
    keep it for that address. Another server needs the key typed again; the same server keeps the saved one
    (the user, 25. 11. 2026). An empty address sends nothing anywhere.
    """
    if (typed or "").strip() or not saved_key or not (url or "").strip() or same_server(url, saved_url):
        return ""
    return KEY_FOR_ANOTHER_SERVER


def draft_key(url: str, draft: Mapping[str, Any]) -> str:
    """The key a connection test left in the draft - only for the server it was typed for (see key_refused)."""
    key = str(draft.get("api_key") or "")
    return key if key and same_server(url, str(draft.get("url") or "")) else ""


# A name without a password counts as a token only from this length (see _secrets_from_address).
SHORTEST_TOKEN = 8
_CREDENTIALS_IN_ADDRESS = re.compile(r"(?<=://)[^/?#\s]*@")


def _secrets_from_address(url: str) -> list[str]:
    """What is secret in the address - as it is written, and decoded too (%40 -> @).

    For `http://name:password@server` the password. For `http://token@server`
    (a name only, without a password) that name: that is how a token is given
    that some proxies authenticate with - but only a long one
    (SHORTEST_TOKEN). A short name without a password is rather a forgotten
    password than a token, and masking it would eat ordinary words and the
    server's name out of the messages (`http://nas@nas`). Likewise a name that
    has a password is not masked. The application or the proxy may repeat the
    credential in an error answer in both forms.
    """
    try:
        parts = urlsplit(url)
        name = parts.username or ""
        secret = parts.password or (name if len(name) >= SHORTEST_TOKEN else "")
    except ValueError:
        return []
    return sorted({secret, unquote(secret)}) if secret else []


def shown_address(url: str) -> str:
    """The address without credentials (`http://name:password@server/…` -> `http://server/…`) - for the log, the
    console (run.py prints it) and an error's text."""
    return _CREDENTIALS_IN_ADDRESS.sub("", url)


def _one_line(text: str) -> str:
    """The body of an error answer as one line of plain text. A proxy in front of the app answers with a page ("<html>…
    502 Bad Gateway …"): its source is not what a person should read, and a line break in it would start a line of its own
    in the log."""
    text = re.sub(r"(?s)<(script|style)\b.*?</\1>|<[^>]*>", " ", text)
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


@functools.cache
def _certificates() -> ssl.SSLContext:
    """What the apps' servers are verified against, read once. httpx reads it for every client anew, for http:// too:
    5 ms of the event loop here and several times that on a small server, with every refresh of the Downloading card."""
    return httpx.create_ssl_context()


class HttpClient:
    """The connection to one application; used as a context manager.

    `url` may have a path behind a reverse proxy too (`http://nas/sonarr`),
    `api` is the application's API path (`/api/v3/`). A derived client sets
    `error_class` to its own error class. `transport` is for tests
    (httpx.MockTransport); without it the demo mode gives the made-up app
    registered under `name` (demo_switch), anywhere else it is the network.
    """

    error_class: type[ServiceError] = ServiceError

    def __init__(self, name: str, url: str, api: str, key: str,
                 transport: httpx.AsyncBaseTransport | None = None,
                 timeout: httpx.Timeout | None = None) -> None:
        self.name = name
        self._api = api
        # The application's address without the API path - for what the
        # application offers outside the API (Seerr's images at /imageproxy/).
        self._root = url.rstrip("/")
        # What must not appear in any error text: the key and the password (or token) from the address.
        # From the longest, so a shorter secret does not break the replacing of a longer one.
        self._secrets = sorted((t for t in {key, *_secrets_from_address(url)} if t), key=len, reverse=True)
        if key_error(key):
            # A key stored before the form guarded it: an error, not a failing page.
            raise self.error_class(INVALID_KEY)
        try:
            self._client = httpx.AsyncClient(
                base_url=url.rstrip("/") + api,
                headers={"X-Api-Key": key, "Accept": "application/json"},
                timeout=timeout or QUICK_TIMEOUT,
                transport=transport if transport is not None else demo_switch.transport(name),
                verify=_certificates(),
            )
        except httpx.InvalidURL:
            # An address stored before address() guarded it: an error, not a failing page.
            raise self.error_class(INVALID_ADDRESS) from None

    def _whole(self, timeout: httpx.Timeout | None) -> asyncio.Timeout:
        """The limit of one answer as a whole: twice the limit of a single read. httpx limits only the pieces - an app
        that sends a byte every two seconds (a remote one behind a slow line) held a page for 38 seconds, and could hold
        the queue of the scheduled tasks for good (the audit of 22 Dec 2026)."""
        read = (timeout or self._client.timeout).read
        return asyncio.timeout(None if read is None else 2 * read)

    async def __aenter__(self) -> HttpClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._client.aclose()

    def _without_key(self, text: str) -> str:
        """A safeguard: should the key or the password from the address appear in a text from
        elsewhere (an error body, a library exception's text, a redirect target), it is replaced with dots."""
        for secret in self._secrets:
            text = text.replace(secret, "•••")
        return text

    async def _get(self, path: str, params: dict[str, Any] | None = None,
                   timeout: httpx.Timeout | None = None) -> Any:
        """One GET. Converts every error to `self.error_class` without the key in the text."""
        return self._content(await self._send(path, params, timeout), path)

    async def _post(self, path: str, body: dict[str, Any],
                    timeout: httpx.Timeout | None = None) -> Any:
        """One POST with a JSON body - handled the same as GET.

        The key goes only in the header, redirects are not followed (the key
        would leave elsewhere) and every error is converted to
        `self.error_class` without the key in the text. Jellyscope sends the
        applications almost nothing: the only command is refreshing the
        downloads in Sonarr and Radarr (`refresh_downloads` of their clients).
        """
        return self._content(await self._send(path, None, timeout, body=body), path)

    async def _json_with_list(self, path: str, fields: tuple[str, ...], params: dict[str, Any] | None = None,
                              timeout: httpx.Timeout | None = None) -> Any:
        """A big answer of which only a few fields of every object are needed.

        For answers the application cannot shorten: all of Radarr's movies with
        the cast and images (tens of MB for a big library), or a queue that
        sends the whole series with every record. Two things differ from `_get`:

        * the JSON is parsed **in a thread**, not in the asyncio loop - else
          the whole web and the collector would stand still for that time;
        * of every object - nested ones too - only `fields` stay. They are
          dropped already while parsing (`object_hook`), so the whole tree of
          the answer is never in memory. What is not in `fields` is not even read.
        """
        response = await self._send(path, params, timeout)
        self._check_status(response, path)
        if not response.content:
            return None
        try:
            return await asyncio.to_thread(
                json.loads, response.content, object_hook=lambda obj: {k: obj[k] for k in fields if k in obj})
        except ValueError:
            raise self.error_class(NOT_JSON, name=self.name, path=path) from None

    async def _list(self, path: str, fields: tuple[str, ...],
                    timeout: httpx.Timeout | None = None,
                    params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """A big list of objects of which only a few fields of each are needed (see _json_with_list)."""
        data = await self._json_with_list(path, fields, params, timeout)
        return [record for record in data if isinstance(record, dict)] if isinstance(data, list) else []

    @asynccontextmanager
    async def _asking(self, path: str, timeout: httpx.Timeout | None = None) -> AsyncIterator[None]:
        """Around one question: the limit of the whole answer, and a connection error converted to `self.error_class`
        without the key in the text."""
        try:
            async with self._whole(timeout):
                yield
        except (httpx.TimeoutException, TimeoutError):
            raise self.error_class("{name} did not answer in time ({path}).", name=self.name, path=path) from None
        except httpx.InvalidURL:
            raise self.error_class(INVALID_ADDRESS) from None
        except httpx.RequestError as error:
            # `from None`: the library's exception carries the request too (with
            # the headers); it does not belong in the chain of errors that may
            # be written into the log.
            raise self.error_class("{name} is not answering: {reason}", name=self.name,
                                   reason=self._without_key(str(error) or error.__class__.__name__)) from None

    async def _send(self, path: str, params: dict[str, Any] | None = None,
                    timeout: httpx.Timeout | None = None, *, body: dict[str, Any] | None = None) -> httpx.Response:
        """Sends a GET (with `body` a POST with a JSON body) and returns the answer."""
        limit = timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT
        async with self._asking(path, timeout):
            if body is None:
                return await self._client.get(path, params=params, timeout=limit)
            return await self._client.post(path, params=params, json=body, timeout=limit)

    def _content(self, response: httpx.Response, path: str) -> Any:
        """The answer's status -> the content, or an error with a clear message."""
        self._check_status(response, path)
        try:
            return response.json() if response.content else None
        except ValueError:
            # Typically a reverse proxy's login page: it answers 200, but HTML.
            raise self.error_class(NOT_JSON, name=self.name, path=path) from None

    def _check_status(self, response: httpx.Response, path: str) -> None:
        """Converts an answer that is not fine (a redirect, 401, 404, an error) to an error with a clear message."""
        if 300 <= response.status_code < 400:
            # A redirect is on purpose not followed: the key in the header would
            # leave to another address. Typically http:// in front of a proxy
            # with TLS -> https://. The message offers the application's address
            # (without the API path) to enter - without credentials: a relative
            # redirect would take them from our address and the message goes to
            # the page and the log.
            target = response.url.join(response.headers.get("location", ""))
            where = self._without_key(str(target.copy_with(userinfo=b"")).split("?")[0].split(self._api)[0].rstrip("/"))
            if target.host != response.url.host:
                # Another server is the sign-in of a proxy (Authelia, Authentik). Its address must not be offered as the
                # app's: a person would type the app's key again and send it there.
                raise self.error_class(SIGN_IN_ELSEWHERE, name=self.name, target=where)
            raise self.error_class("{name} redirects elsewhere at this address. Enter the address {target} directly.",
                                   name=self.name, target=where)
        if response.status_code == 401:
            raise self.error_class("{name} rejected the API key (401).", name=self.name)
        if response.status_code == 403:
            raise self.error_class("{name} denied access (403).", name=self.name)
        if response.status_code == 404:
            raise self.error_class(NOT_AN_API, name=self.name, path=path)
        if response.status_code >= 400:
            # Clean first, cut after: a key split by the boundary of two hundred
            # characters would otherwise not be replaced and its start would leak.
            raise self.error_class("{name} returned error {code} on {path}: {text}", name=self.name,
                                   code=response.status_code, path=path,
                                   text=_one_line(self._without_key(response.text)[:4000])[:200])

    async def _image(self, url: str) -> bytes | None:
        """Downloads an image from the application. None = the application does not have it (404) or it is over the ceiling.

        `url` is a path in the API (`mediacover/8/poster-250.jpg`), or a full
        address on the same application (Seerr's images are outside the API).
        It is downloaded in pieces, so a giant body is never read into memory
        whole - past the ceiling it stops. Redirects are not followed (the key
        in the header would leave elsewhere) and it is an error like any other
        answer except 200 and 404. Whether the body really is an image is
        checked only by whoever stores it (images.save_title) - by the content,
        not by the header.
        """
        path = self._without_key(shown_address(url.split("?")[0]))
        async with self._asking(path), self._client.stream("GET", url, headers={"Accept": "image/*"}) as response:
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                raise self.error_class("{name} returned error {code} on {path}: {text}", name=self.name,
                                       code=response.status_code, path=path, text="")
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > MAX_BYTES:
                    return None
        return bytes(content) or None

    async def _object(self, path: str, params: dict[str, Any] | None = None,
                      timeout: httpx.Timeout | None = None) -> dict[str, Any]:
        """A GET that must return an object (a JSON dictionary). Anything else is an error."""
        response = await self._get(path, params, timeout) or {}
        if not isinstance(response, dict):
            raise self.error_class(UNEXPECTED, name=self.name, path=path)
        return response
