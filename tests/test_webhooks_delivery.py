"""Webhooks: the delivery (jellyscope/webhooks/delivery.py) - the message, the signature, the short retry,
no redirects, the recent deliveries, emit from a thread, the demo.

Run: .venv/bin/python tests/test_webhooks_delivery.py
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402

from jellyscope import __version__, config, db  # noqa: E402
from jellyscope.webhooks import delivery, store  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()

# --- the message and the signature ------------------------------------------------------------------------------------
expected = "sha256=" + hmac.new(b"k", b'{"a":1}', hashlib.sha256).hexdigest()
check(delivery.sign(b'{"a":1}', "k") == expected, "the signature is HMAC-SHA256 of the body with the token")
with_token = delivery.headers("arr.health.problem", b"{}", "k")
check(with_token.get("Authorization") == "Bearer k" and with_token.get("X-Jellyscope-Signature") == delivery.sign(b"{}", "k")
      and with_token.get("X-Jellyscope-Event") == "arr.health.problem"
      and with_token.get("Content-Type") == "application/json"
      and with_token.get("User-Agent") == f"Jellyscope/{__version__}", "the headers with a token", repr(with_token))
without = delivery.headers("arr.health.problem", b"{}", "")
check("Authorization" not in without and "X-Jellyscope-Signature" not in without, "no token: neither Bearer nor signature")
body = delivery.payload("arr.health.problem", {"app": "sonarr"}, now=datetime(2026, 12, 18, 21, 30, tzinfo=UTC))
check(json.loads(body) == {"event": "arr.health.problem", "time": "2026-12-18T21:30:00Z", "schema": 1,
                           "source": {"app": "jellyscope", "version": __version__}, "data": {"app": "sonarr"}},
      "the message as the spec gives it", body.decode())

# --- the retry ---------------------------------------------------------------------------------------------------------
waits: list[float] = []


async def fake_sleep(seconds: float) -> None:
    waits.append(seconds)


delivery.SLEEP = fake_sleep
HOOK = {"id": 1, "name": "Flowyard", "url": "https://flow.example/webhook/secret-path", "token": "tok-123456"}


def answering(*statuses: int, location: str = ""):
    """A transport answering the statuses in turn; returns it and the list of requests it saw."""
    seen: list[httpx.Request] = []
    queue = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        status = queue.pop(0) if queue else statuses[-1]
        return httpx.Response(status, headers={"Location": location} if location else {})
    return httpx.MockTransport(handler), seen


def deliver(transport, retry: bool = True, hook=None) -> dict:
    waits.clear()
    return asyncio.run(delivery.deliver(hook or HOOK, "arr.health.problem", b"{}", retry=retry, transport=transport))


transport, seen = answering(503, 503, 200)
result = deliver(transport)
check(result["ok"] and len(seen) == 3 and waits == [10, 50], "503, 503, 200: delivered on the third try",
      f"{result} {len(seen)} {waits}")
check(seen[0].headers.get("Authorization") == "Bearer tok-123456", "the token goes along")
transport, seen = answering(503)
result = deliver(transport)
check(not result["ok"] and len(seen) == 3 and result["status"] == 503, "three failures: given up", f"{result}")
transport, seen = answering(400)
check(not deliver(transport)["ok"] and len(seen) == 1, "a 400 is not tried again")
transport, seen = answering(429, 200)
check(deliver(transport)["ok"] and len(seen) == 2, "a 429 is tried again")
transport, seen = answering(503)
check(not deliver(transport, retry=False)["ok"] and len(seen) == 1, "retry=False: one try only")

transport, seen = answering(302, location="https://evil.example/steal")
result = deliver(transport)
check(not result["ok"] and seen and all(r.url.host == "flow.example" for r in seen),
      "a redirect is not followed - the token never leaves for another host", f"{[str(r.url) for r in seen]}")

records: list[str] = []


class Keep(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        records.append(record.getMessage())


logging.getLogger(delivery.__name__).addHandler(Keep())


def timing_out(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


class Endless(httpx.AsyncByteStream):
    """A receiver's answer that never ends (or a compressed bomb): reading it would never finish."""

    async def __aiter__(self):
        while True:
            await asyncio.sleep(0.01)
            yield b"x" * 65536


def endless_answer(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, stream=Endless())


async def never_answers(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(3600)
    return httpx.Response(200)


def bounded(transport) -> dict | None:
    """One delivery, given five seconds at most (None when it did not finish in them)."""
    async def run() -> dict:
        return await asyncio.wait_for(delivery.deliver(HOOK, "arr.health.problem", b"{}", retry=False,
                                                       transport=transport), 5)
    try:
        return asyncio.run(run())
    except TimeoutError:
        return None


# The security review before 1.10.0: the answer's body is never read, and one try has TIMEOUT seconds as a whole.
answered = bounded(httpx.MockTransport(endless_answer))
check(answered is not None and answered["ok"] and answered["status"] == 200,
      "an answer without end is not read: only its status counts", repr(answered))
saved_timeout, delivery.TIMEOUT = delivery.TIMEOUT, 0.3
silent = bounded(httpx.MockTransport(never_answers))
delivery.TIMEOUT = saved_timeout
check(silent is not None and not silent["ok"] and silent["status"] is None,
      "a receiver that never answers ends the try after TIMEOUT", repr(silent))

result = deliver(httpx.MockTransport(timing_out))
check(not result["ok"] and result["error"] and result["status"] is None, "a timeout is a failure with its error", f"{result}")
logged = " ".join(records)
check("flow.example" in logged and "arr.health.problem" in logged, "the log names the host and the event", logged[:200])
check("tok-123456" not in logged and "secret-path" not in logged, "the log carries neither the token nor the path")

# --- the recent deliveries -------------------------------------------------------------------------------------------
transport, _ = answering(200)
for _ in range(25):
    deliver(transport, hook=dict(HOOK, id=7))
recent = delivery.recent(7)
check(len(recent) == 20 and recent[0]["ok"] and recent[0]["event"] == "arr.health.problem" and recent[0]["status"] == 200,
      "the last 20 deliveries, the newest first", f"{len(recent)}")
check(delivery.recent(999) == [], "a webhook without deliveries has an empty list")

# --- emit -----------------------------------------------------------------------------------------------------------------
delivery.emit("arr.health.problem", {"app": "sonarr"})          # no loop runs: nothing happens, nothing raised
check(True, "emit without a running loop raises nothing")

store.save_webhook(None, "One", "https://one.example/hook", "", ["playback.started"], True)
store.save_webhook(None, "Two", "https://two.example/hook", "", ["playback.started", "library.added"], True)
store.save_webhook(None, "Other", "https://other.example/hook", "", ["library.added"], True)
got: list[tuple[str, dict]] = []


def receiver(request: httpx.Request) -> httpx.Response:
    got.append((request.url.host, json.loads(request.content)))
    return httpx.Response(204)


delivery.TRANSPORT = httpx.MockTransport(receiver)


async def emitted_from_a_thread() -> None:
    runner = asyncio.create_task(delivery.run_forever())
    await asyncio.sleep(0.05)
    thread = threading.Thread(target=delivery.emit, args=("playback.started", {"user": "Adam"}))
    thread.start()
    thread.join()
    for _ in range(100):
        if len(got) >= 2:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)
    runner.cancel()


asyncio.run(emitted_from_a_thread())
hosts = sorted(host for host, _ in got)
check(hosts == ["one.example", "two.example"], "emit from a thread reaches every subscriber once, nobody else",
      f"{hosts}")
check(all(message["event"] == "playback.started" and message["data"] == {"user": "Adam"} for _, message in got),
      "they get the event and its data")

# --- a receiver that is down: what waits behind it gets old and is dropped, the queue has a ceiling (review I1) ---
clock = [0.0]
delivery.CLOCK = lambda: clock[0]


async def advancing_sleep(seconds: float) -> None:
    clock[0] += seconds


delivery.SLEEP = advancing_sleep
hits: list[str] = []


def always_down(request: httpx.Request) -> httpx.Response:
    if request.url.host == "one.example":
        hits.append(json.loads(request.content)["data"]["n"])
    return httpx.Response(503)


delivery.TRANSPORT = httpx.MockTransport(always_down)
one = next(w for w in store.list_webhooks() if w["name"] == "One")


async def backlog() -> None:
    runner = asyncio.create_task(delivery.run_forever())
    await asyncio.sleep(0.02)
    for n in (1, 2, 3):
        delivery.emit("playback.started", {"n": n})
    for _ in range(200):
        await asyncio.sleep(0.01)
    runner.cancel()


asyncio.run(backlog())
check(hits.count(1) == 3 and hits.count(2) == 3 and 3 not in hits,
      "behind a receiver that is down, a message older than MAX_AGE is dropped, not sent late", f"{hits}")
dropped = [line for line in delivery.recent(one["id"]) if "dropped" in line["error"]]
check(len(dropped) >= 1 and not dropped[0]["ok"], "the drop shows in the recent deliveries", repr(dropped[:1]))

delivery.SLEEP, delivery.CLOCK = fake_sleep, __import__("time").monotonic
seen_n: list[int] = []


def counting(request: httpx.Request) -> httpx.Response:
    seen_n.append(json.loads(request.content)["data"]["n"])
    return httpx.Response(204)


delivery.TRANSPORT = httpx.MockTransport(counting)


async def flood_then_delete() -> None:
    runner = asyncio.create_task(delivery.run_forever())
    await asyncio.sleep(0.02)
    webhook = store.subscribers("playback.started")[0]
    for n in range(delivery.MAX_QUEUE + 5):
        delivery._enqueue(webhook, "playback.started", delivery.payload("playback.started", {"n": n}))
    for _ in range(200):
        if len(seen_n) >= delivery.MAX_QUEUE:
            break
        await asyncio.sleep(0.01)
    seen_n.append(-1)
    other = store.subscribers("library.added")[0]
    delivery._enqueue(other, "library.added", delivery.payload("library.added", {"n": 999}))
    store.delete_webhook(other["id"])
    await asyncio.sleep(0.2)
    runner.cancel()


asyncio.run(flood_then_delete())
check(seen_n[:-1] == list(range(5, delivery.MAX_QUEUE + 5)) and seen_n[-1] == -1,
      "a full queue drops its oldest messages", f"{seen_n[:3]}... {len(seen_n)}")
check(999 not in seen_n, "a webhook deleted meanwhile gets nothing of its queue")

got.clear()
os.environ["JELLYSCOPE_DEMO"] = "1"
config.load_config(reload=True)


async def emitted_in_demo() -> None:
    runner = asyncio.create_task(delivery.run_forever())
    await asyncio.sleep(0.05)
    delivery.emit("playback.started", {"user": "Adam"})
    await asyncio.sleep(0.2)
    runner.cancel()


asyncio.run(emitted_in_demo())
check(got == [], "the demo sends nothing")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
