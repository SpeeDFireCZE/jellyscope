"""The stored webhooks: name, address, token, chosen events, switched on (the table `webhooks`).

The token is a secret like the keys of the *Arr apps: it is never written into a page (the list carries only
whether there is one), it is masked in the log (applog._secrets) and it goes only to the server it was saved for -
an empty token field with an address of another server is refused (services.key_refused). The list of subscribers is
kept in memory: every event asks it, so it is read from the database once and again after every change.
"""
from __future__ import annotations

import threading
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from .. import db, services
from .catalog import EVENTS

MAX_WEBHOOKS = 20
MAX_URL = 2048
MAX_NAME = 100

NAME_MISSING = "Fill in the webhook's name (at most 100 characters)."
URL_WRONG = "The webhook's address must start with http:// or https://, have a host and at most 2048 characters."
TOKEN_FOR_ANOTHER_SERVER = ("The address leads to another server than the saved one. Fill in the token again: the saved "
                            "token is sent only to the server it was saved for.")
TOKEN_FOR_ANOTHER_ADDRESS = ("The address changed. Fill in the token again: the saved token is sent only to the address it "
                             "was saved for.")
TOO_MANY = "There can be at most 20 webhooks."
TOKEN_WRONG = "The token may hold only visible ASCII characters without spaces, at most 512 of them."
CREDENTIALS_AND_TOKEN = ("An address with a name and password cannot have a token as well: the name and password "
                         "would be sent instead of it. Use one of the two.")
MAX_TOKEN = 512
NOT_FOUND = "The webhook no longer exists."

_COLUMNS = "id, name, url, token, events, enabled, created_at"
_cache: list[dict[str, Any]] | None = None
_cache_lock = threading.Lock()


def host_of(url: str) -> str:
    """The host of an address, without credentials, port or path; "" for a wrong one."""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _url_error(url: str) -> str:
    """The check of the apps' addresses (a real port, no space, a host httpx takes), only the scheme must be written:
    an address with a path is not completed by a guess."""
    wrong = not url.lower().startswith(("http://", "https://")) or len(url) > MAX_URL or services.address(url)[1]
    return URL_WRONG if wrong else ""


def _token_error(token: str, url: str) -> str:
    """A header value is visible ASCII: anything else breaks the request - and the error would carry the token into
    the page and the log. A name and password in the address make httpx send Basic instead of the Bearer token."""
    if token and (len(token) > MAX_TOKEN or not all("!" <= character <= "~" for character in token)):
        return TOKEN_WRONG
    if token and (urlsplit(url).username or urlsplit(url).password):
        return CREDENTIALS_AND_TOKEN
    return ""


def _row(record: dict[str, Any]) -> dict[str, Any]:
    events = [event for event in str(record.get("events") or "").split(",") if event in EVENTS]
    return {"id": int(record["id"]), "name": str(record["name"]), "url": str(record["url"]),
            "token": str(record.get("token") or ""), "events": events, "enabled": bool(record.get("enabled")),
            "created_at": str(record.get("created_at") or "")}


def _read() -> list[dict[str, Any]]:
    return [_row(r) for r in db.query_all(f"SELECT {_COLUMNS} FROM webhooks ORDER BY id")]


def _all() -> list[dict[str, Any]]:
    """Every webhook whole (token included), from memory. It is read at the start (web/start.py) and by whoever changes
    it: the questions come from the event loop too, which must not wait for the database."""
    global _cache
    with _cache_lock:
        if _cache is None:
            _cache = _read()
        return [dict(w, events=list(w["events"])) for w in _cache]


def _write(sql: str, params: tuple[Any, ...]) -> None:
    """One change of the table, the list in memory with it."""
    global _cache
    with _cache_lock:
        with db.connect() as conn:
            conn.execute(sql, params)
        _cache = None
        _cache = _read()


def list_webhooks() -> list[dict[str, Any]]:
    """The webhooks for a page: without the token and the whole address, only the host and whether a token exists."""
    return [{"id": w["id"], "name": w["name"], "host": host_of(w["url"]), "events": w["events"],
             "enabled": w["enabled"], "has_token": bool(w["token"]), "created_at": w["created_at"]} for w in _all()]


def get_webhook(webhook_id: int) -> dict[str, Any] | None:
    """One webhook whole, token included - for the delivery only, never for a page."""
    return next((w for w in _all() if w["id"] == webhook_id), None)


def save_webhook(webhook_id: int | None, name: str, url: str, token: str, events: list[str], enabled: bool) -> str:
    """Adds (webhook_id None) or changes a webhook. Returns an error (an English translation key), or "".

    An empty token keeps the saved one - only for the same server; an empty address keeps the saved address.
    Unknown events are left out.
    """
    name, url, token = (name or "").strip(), (url or "").strip(), (token or "").strip()
    saved = get_webhook(webhook_id) if webhook_id is not None else None
    if webhook_id is not None and saved is None:
        return NOT_FOUND
    # The address is never written into the page either (its path may be a secret): an empty field keeps it.
    url = url or (saved["url"] if saved else "")
    if not name or len(name) > MAX_NAME:
        return NAME_MISSING
    if error := _url_error(url) or _token_error(token or (saved["token"] if saved else ""), url):
        return error
    wanted = set(events)
    chosen = ",".join(event for event in EVENTS if event in wanted)
    switched_on = 1 if enabled else 0
    if saved is None:
        if len(_all()) >= MAX_WEBHOOKS:
            return TOO_MANY
        _write("INSERT INTO webhooks (name, url, token, events, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?)",
               (name, url, token, chosen, switched_on, db.utcnow()))
        return ""
    # Only the very same address keeps the saved token: another path on the same server may be another receiver
    # (Make, Zapier, a shared n8n or Flowyard - one host, a path for each), whom the token was never meant for.
    if not token and saved["token"] and url != saved["url"]:
        if services.key_refused(url, token, saved["url"], saved["token"]):
            return TOKEN_FOR_ANOTHER_SERVER
        return TOKEN_FOR_ANOTHER_ADDRESS
    _write("UPDATE webhooks SET name = ?, url = ?, token = ?, events = ?, enabled = ? WHERE id = ?",
           (name, url, token or saved["token"], chosen, switched_on, saved["id"]))
    return ""


def forget_token(webhook_id: int) -> None:
    """The webhook sends no token from now on (an empty field keeps it, so forgetting is its own action)."""
    _write("UPDATE webhooks SET token = '' WHERE id = ?", (webhook_id,))


def delete_webhook(webhook_id: int) -> None:
    _write("DELETE FROM webhooks WHERE id = ?", (webhook_id,))


def subscribers(event: str) -> list[dict[str, Any]]:
    """The switched-on webhooks that chose the event: id, name, url, token. The test event has none."""
    return [{"id": w["id"], "name": w["name"], "url": w["url"], "token": w["token"]}
            for w in _all() if w["enabled"] and event in w["events"]]


def any_subscriber(events: Iterable[str]) -> bool:
    """Does a switched-on webhook want one of the events?"""
    wanted = set(events)
    return any(w["enabled"] and wanted.intersection(w["events"]) for w in _all())


def tokens() -> list[str]:
    """Every saved token - the log masks them."""
    return [w["token"] for w in _all() if w["token"]]
