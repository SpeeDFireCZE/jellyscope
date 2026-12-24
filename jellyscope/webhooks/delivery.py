"""Sending the events: at once, signed, with a short retry - no queue in the database (the owner, 18 Dec 2026).

An event is news about now. One that could not be delivered within a minute is dropped and logged: an hour-old
"playback started" or "Sonarr reports a problem" would set an automation off about something no longer true.

`emit()` is called from anywhere - the web's event loop or a thread of a sync - and never waits nor raises. It
hands the message to the loop of `run_forever()` (started with the application); every webhook has its own queue
and worker, so one webhook gets its messages in the order they came while the webhooks do not wait for each other.
A message that failed comes back to the end of the queue for its next try: the ones behind it do not wait for it.
A redirect is never followed: the token would go to another server.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple

import httpx

from .. import __version__, db
from ..config import load_config
from . import store
from .catalog import TEST_EVENT

log = logging.getLogger(__name__)

RETRY_DELAYS = (10, 50)          # seconds before the second and the third try
TIMEOUT = 10                     # seconds for one try
RECENT = 20                      # deliveries kept per webhook for Settings
MAX_AGE = 90                     # seconds: a message waiting longer behind a receiver that is down is dropped
MAX_QUEUE = 100                  # messages waiting for one webhook; a full queue drops its oldest
SCHEMA = 1                       # the version of the message's shape

# Seams for the tests: the wait between tries, the transport and the clock.
SLEEP: Callable[[float], Awaitable[None]] = asyncio.sleep
TRANSPORT: httpx.AsyncBaseTransport | None = None
CLOCK: Callable[[], float] = time.monotonic


class _Message(NamedTuple):
    """One event on its way to one webhook - `webhook` as it was saved when the event came."""
    webhook: dict[str, Any]
    event: str
    body: bytes
    queued_at: float
    tried: int = 0


_loop: asyncio.AbstractEventLoop | None = None
_queues: dict[int, asyncio.Queue[_Message]] = {}
_workers: dict[int, asyncio.Task[None]] = {}
_retries: set[asyncio.Task[None]] = set()        # the failed messages waiting for their next try
_recent: dict[int, deque[dict[str, Any]]] = {}


def iso(text: Any) -> str | None:
    """A UTC time as the database writes it, in the form every time of a message has."""
    return str(text).replace(" ", "T") + "Z" if text else None


def payload(event: str, data: dict[str, Any]) -> bytes:
    """The message: its id (the same in a repeated try, so a receiver knows it), the event, its time in UTC, the
    version of the shape, who sends it, the data."""
    message = {"id": uuid.uuid4().hex, "event": event, "time": iso(db.utcnow()), "schema": SCHEMA,
               "source": {"app": "jellyscope", "version": __version__}, "data": data}
    return json.dumps(message, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")


def sign(body: bytes, token: str) -> str:
    """The signature of the body for a receiver that cannot check a Bearer token."""
    return "sha256=" + hmac.new(token.encode("utf-8"), body, hashlib.sha256).hexdigest()


def headers(event: str, body: bytes, token: str) -> dict[str, str]:
    values = {"Content-Type": "application/json", "User-Agent": f"Jellyscope/{__version__}",
              "X-Jellyscope-Event": event}
    if token:
        values["Authorization"] = f"Bearer {token}"
        values["X-Jellyscope-Signature"] = sign(body, token)
    return values


def _error_text(error: Exception, webhook: dict[str, Any]) -> str:
    """The error without the webhook's address (its path may be a secret, as Flowyard's is)."""
    text = str(error).replace(webhook["url"], store.host_of(webhook["url"]))
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


async def _attempt(webhook: dict[str, Any], event: str, body: bytes) -> tuple[dict[str, Any], bool]:
    """One try: (the result, whether another try makes sense).

    Only the answer's status counts, its body is never read: a receiver could answer without end or with a compressed
    bomb. And the whole try has TIMEOUT seconds - httpx's timeout counts each read on its own, so a byte now and then
    would hold it for ever."""
    try:
        async with asyncio.timeout(TIMEOUT), \
                httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, transport=TRANSPORT) as client, \
                client.stream("POST", webhook["url"], content=body,
                              headers=headers(event, body, webhook["token"])) as response:
            status = response.status_code
    except (httpx.HTTPError, TimeoutError) as error:
        return {"ok": False, "status": None, "error": _error_text(error, webhook)}, True
    except Exception as error:  # noqa: BLE001 - a wrong address and the like: no use trying again
        return {"ok": False, "status": None, "error": _error_text(error, webhook)}, False
    if 200 <= status < 300:
        return {"ok": True, "status": status, "error": ""}, False
    again = status >= 500 or status == 429 or 300 <= status < 400
    return {"ok": False, "status": status, "error": f"HTTP {status}"}, again


def _note(webhook_id: int, event: str, result: dict[str, Any]) -> None:
    kept = _recent.setdefault(webhook_id, deque(maxlen=RECENT))
    kept.append({"time": db.utcnow(), "event": event, **result})


def _finished(webhook: dict[str, Any], event: str, result: dict[str, Any]) -> None:
    """The last try's result into the recent deliveries; a failure into the log, with the host and the event only."""
    _note(webhook["id"], event, result)
    if not result["ok"]:
        log.warning("webhook to %s: %s not delivered (%s)", store.host_of(webhook["url"]), event, result["error"])


async def deliver(webhook: dict[str, Any], event: str, body: bytes) -> dict[str, Any]:
    """Sends one message to one webhook in one try: {"ok", "status", "error"}."""
    result, _ = await _attempt(webhook, event, body)
    _finished(webhook, event, result)
    return result


def recent(webhook_id: int) -> list[dict[str, Any]]:
    """The last deliveries to the webhook, the newest first: time, event, ok, status, error."""
    return list(reversed(_recent.get(webhook_id, ())))


async def send_test(webhook_id: int) -> dict[str, Any]:
    """The Test button: the test event at once, one try, whatever events the webhook chose."""
    webhook = store.get_webhook(webhook_id)
    if webhook is None:
        return {"ok": False, "status": None, "error": store.NOT_FOUND}
    return await deliver(webhook, TEST_EVENT, payload(TEST_EVENT, {"webhook": webhook["name"]}))


def _dropped(message: _Message, why: str) -> None:
    _note(message.webhook["id"], message.event, {"ok": False, "status": None, "error": f"dropped: {why}"})
    log.warning("webhook to %s: %s dropped (%s)", store.host_of(message.webhook["url"]), message.event, f"dropped: {why}")


async def _work(webhook_id: int) -> None:
    """One webhook's messages in order. Each goes to the webhook as it is saved now - a deleted, switched-off or
    unsubscribed one gets nothing more - and one that waited longer than MAX_AGE behind a receiver that is down is
    dropped: an event is news about now."""
    queue = _queues[webhook_id]
    while True:
        message = await queue.get()
        try:
            current = store.get_webhook(webhook_id)
            if current is None or not current["enabled"] or message.event not in current["events"]:
                continue
            if CLOCK() - message.queued_at > MAX_AGE:
                _dropped(message, f"waited over {MAX_AGE} s")
                continue
            result, again = await _attempt(current, message.event, message.body)
            if again and message.tried < len(RETRY_DELAYS):
                retry = asyncio.get_running_loop().create_task(_come_back(message))
                _retries.add(retry)
                retry.add_done_callback(_retries.discard)
            else:
                _finished(current, message.event, result)
        except Exception:  # noqa: BLE001 - the worker must not die of one message
            log.exception("webhook to %s: delivering %s failed", store.host_of(message.webhook["url"]), message.event)


async def _come_back(message: _Message) -> None:
    """A failed message waits for its next try aside. Waiting in the queue, one automation of the receiver answering
    500 cost the others their messages (the audit of 22 Dec 2026)."""
    await SLEEP(RETRY_DELAYS[message.tried])
    _put(message._replace(tried=message.tried + 1))


def _put(message: _Message) -> None:
    """On the loop: the message into its webhook's queue (a full one drops its oldest), the worker started when it is
    not running."""
    webhook_id = message.webhook["id"]
    queue = _queues.setdefault(webhook_id, asyncio.Queue(maxsize=MAX_QUEUE))
    if queue.full():
        _dropped(queue.get_nowait(), f"over {MAX_QUEUE} messages waiting")
    queue.put_nowait(message)
    worker = _workers.get(webhook_id)
    if worker is None or worker.done():
        _workers[webhook_id] = asyncio.get_running_loop().create_task(_work(webhook_id), name=f"webhook-{webhook_id}")


def emit(event: str, data: dict[str, Any]) -> None:
    """Hands an event to every switched-on webhook that chose it. Never waits nor raises; nothing in the demo, without
    a subscriber or without the running delivery loop (a script, a test)."""
    try:
        loop = _loop
        if loop is None or loop.is_closed() or load_config().demo_mode:
            return
        webhooks = store.subscribers(event)
        if not webhooks:
            return
        body = payload(event, data)
        for webhook in webhooks:
            loop.call_soon_threadsafe(_put, _Message(webhook, event, body, CLOCK()))
    except Exception:  # noqa: BLE001 - an event must never break the place it comes from
        log.exception("webhook event %s was not handed over", event)


async def run_forever() -> None:
    """The delivery loop for the whole time the application runs (web/start.py): it lends emit() its event loop and
    ends the workers when cancelled."""
    global _loop
    _loop = asyncio.get_running_loop()
    try:
        await asyncio.Event().wait()
    finally:
        _loop = None
        for task in (*_workers.values(), *_retries):
            task.cancel()
        _workers.clear()
        _queues.clear()
