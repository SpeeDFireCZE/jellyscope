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
real_utcnow, db.utcnow = db.utcnow, lambda: "2026-12-18 21:30:00"
body = delivery.payload("arr.health.problem", {"app": "sonarr"})
db.utcnow = real_utcnow
message = json.loads(body)
number = message.pop("id", "")
check(message == {"event": "arr.health.problem", "time": "2026-12-18T21:30:00Z", "schema": 1,
                  "source": {"app": "jellyscope", "version": __version__}, "data": {"app": "sonarr"}},
      "the message as the spec gives it", body.decode())
check(len(number) == 32 and json.loads(delivery.payload("arr.health.problem", {})).get("id") != number,
      "every message has an id of its own", number)

# --- one try -----------------------------------------------------------------------------------------------------------------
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


def deliver(transport, hook=None) -> dict:
    delivery.TRANSPORT = transport
    return asyncio.run(delivery.deliver(hook or HOOK, "arr.health.problem", b"{}"))


transport, seen = answering(503)
result = deliver(transport)
check(not result["ok"] and result["status"] == 503 and len(seen) == 1, "deliver() (the Try button): one try only", f"{result}")
check(seen[0].headers.get("Authorization") == "Bearer tok-123456", "the token goes along")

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
        return await asyncio.wait_for(delivery.deliver(HOOK, "arr.health.problem", b"{}"), 5)
    delivery.TRANSPORT = transport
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

# --- the retries -------------------------------------------------------------------------------------------------------------
# The time runs a thousand times faster here: a second of the delivery is a millisecond.
import time  # noqa: E402

delivery.SLEEP, delivery.CLOCK = (lambda seconds: asyncio.sleep(seconds / 1000)), (lambda: time.monotonic() * 1000)
one = next(w for w in store.list_webhooks() if w["name"] == "One")
store.save_webhook(one["id"], "One", "", "", ["playback.started", "library.added"], True)
Tries = list[tuple[float, str, dict]]


def tries_at_one(respond, emit, seconds: float = 200) -> Tries:
    """What webhook One got within `seconds`: (when, the event, the message); `respond(event, how many so far)` = the answer."""
    tries: Tries = []
    started = delivery.CLOCK()

    async def handler(request: httpx.Request) -> httpx.Response:
        message = json.loads(request.content)
        if request.url.host != "one.example":
            return httpx.Response(204)
        tries.append((delivery.CLOCK() - started, message["event"], message))
        return httpx.Response(respond(message["event"], len(tries)))

    async def run() -> None:
        runner = asyncio.create_task(delivery.run_forever())
        await asyncio.sleep(0.01)
        emit()
        await delivery.SLEEP(seconds)
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)

    delivery.TRANSPORT = httpx.MockTransport(handler)
    asyncio.run(run())
    return tries


tries = tries_at_one(lambda event, n: 200 if n == 3 else 503, lambda: delivery.emit("playback.started", {"n": 1}))
gaps = [int(b[0] - a[0]) for a, b in zip(tries, tries[1:])]
check(len(tries) == 3 and gaps[0] >= 10 and gaps[1] >= 50, "503, 503, 200: delivered on the third try, after 10 and 50 s",
      f"{gaps}")
check(len({message["id"] for _, _, message in tries}) == 1 and delivery.recent(one["id"])[0]["ok"],
      "a repeated try has the id of the first one", repr(delivery.recent(one["id"])[:1]))
check(len(tries_at_one(lambda event, n: 503, lambda: delivery.emit("playback.started", {}))) == 3, "three failures: given up")
check(len(tries_at_one(lambda event, n: 400, lambda: delivery.emit("playback.started", {}))) == 1, "a 400 is not tried again")
check(len(tries_at_one(lambda event, n: 429 if n == 1 else 200, lambda: delivery.emit("playback.started", {}))) == 2,
      "a 429 is tried again")


def two_kinds() -> None:
    for n in (1, 2):
        delivery.emit("library.added", {"n": n})
    delivery.emit("playback.started", {"n": 3})


# One automation of the receiver answers 500: its two messages held the queue for two minutes and the playback behind
# them was dropped (the audit of 22 Dec 2026, A1-17).
tries = tries_at_one(lambda event, n: 500 if event == "library.added" else 204, two_kinds)
order = [event for _, event, _ in tries]
check(order[:3] == ["library.added", "library.added", "playback.started"],
      "a message that fails holds back nobody: the ones behind it go before its next try", f"{order}")
check(order.count("library.added") == 6 and order.count("playback.started") == 1, "and it has its three tries all the same")

clock = [0.0]


def slow(event: str, n: int) -> int:
    """Takes 40 seconds with each message - by the delivery's clock, whatever the speed of this machine."""
    clock[0] += 40
    return 204


def five() -> None:
    for n in range(1, 6):
        delivery.emit("playback.started", {"n": n})


delivery.CLOCK = lambda: clock[0]
tries = tries_at_one(slow, five)
check([message["data"]["n"] for _, _, message in tries] == [1, 2, 3],
      "behind a slow receiver a message older than MAX_AGE is dropped, not sent late", f"{[(int(w), m['data']['n']) for w, _, m in tries]}")
dropped = [line for line in delivery.recent(one["id"]) if "dropped" in line["error"]]
check(len(dropped) == 2 and not dropped[0]["ok"], "the drop shows in the recent deliveries", repr(dropped[:1]))


def switched_off(status: int):
    """The administrator switches the webhook off while its first message is on the way."""
    def respond(event: str, n: int) -> int:
        store.save_webhook(one["id"], "One", "", "", ["playback.started"], False)
        return status
    return respond


delivery.CLOCK = time.monotonic
check(len(tries_at_one(switched_off(204), five)) == 1, "a webhook switched off meanwhile gets nothing more of its queue")
store.save_webhook(one["id"], "One", "", "", ["playback.started"], True)
check(len(tries_at_one(switched_off(503), lambda: delivery.emit("playback.started", {}))) == 1, "nor the next try of a failed message")
store.save_webhook(one["id"], "One", "", "", ["playback.started"], True)

delivery.SLEEP, delivery.CLOCK = asyncio.sleep, time.monotonic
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
        delivery._put(delivery._Message(webhook, "playback.started", delivery.payload("playback.started", {"n": n}), delivery.CLOCK()))
    for _ in range(200):
        if len(seen_n) >= delivery.MAX_QUEUE:
            break
        await asyncio.sleep(0.01)
    seen_n.append(-1)
    other = store.subscribers("library.added")[0]
    delivery._put(delivery._Message(other, "library.added", delivery.payload("library.added", {"n": 999}), delivery.CLOCK()))
    store.delete_webhook(other["id"])
    await asyncio.sleep(0.2)
    runner.cancel()


asyncio.run(flood_then_delete())
check(seen_n[:-1] == list(range(5, delivery.MAX_QUEUE + 5)) and seen_n[-1] == -1,
      "a full queue drops its oldest messages", f"{seen_n[:3]}... {len(seen_n)}")
check(999 not in seen_n, "a webhook deleted meanwhile gets nothing of its queue")

# --- the application has threads for a dead name server too ---------------------------------------------------------------
# Finding an address waits in the thread pool of asyncio.to_thread - on a small server 5 to 8 threads. With a dead name
# server the webhooks took them all and the collector's write waited 13 s (the audit of 22 Dec 2026, A1-18).
from jellyscope.web.start import lifespan  # noqa: E402


async def many_blocked() -> float:
    async with lifespan(None):
        blocked = [asyncio.create_task(asyncio.to_thread(time.sleep, 1.0)) for _ in range(store.MAX_WEBHOOKS)]
        await asyncio.sleep(0.1)
        started = time.monotonic()
        await asyncio.to_thread(lambda: None)
        waited = time.monotonic() - started
        await asyncio.gather(*blocked)
        return waited


waited = asyncio.run(many_blocked())
check(waited < 0.5, "every webhook waiting for a name server leaves a thread for the collector", f"{waited:.2f} s")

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
