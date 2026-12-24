# -*- coding: utf-8 -*-
r"""What the collector makes of the snapshots of Jellyfin's sessions (the audit of 22 Dec 2026).

* A4-04: a song heard again within half an hour was one play of twice the length, a playlist three times round a third
  of its plays, a song on repeat one play of half an hour; the same with a cartoon of four minutes.
* A4-12: one session with an odd value (any account of Jellyfin may describe what it plays) stopped the recording of
  everybody's plays for as long as it lasted.
* A4-23: asked every 2 s, a slow Jellyfin cost two fifths of the watched time; a TV switched off was watched for up to
  ten minutes more; another address of Jellyfin was asked only after up to 60 polls. A player that is silent by its nature
  (it tells only the start and the end of a song, or speaks every four minutes) did not die, and its songs count.

Run:
    .venv/bin/python tests/test_collector_plays.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_collector_plays.py
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "collector-plays.db")
os.environ["SECRET_KEY"] = "collector-plays-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://old.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _jellyfin import plays, rows  # noqa: E402
from jellyscope import collector, db  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
clock = [datetime(2026, 12, 1, 18, 0, 0, tzinfo=UTC)]
real_utcnow = db.utcnow
db.utcnow = lambda: clock[0].strftime(db.TIME_FORMAT)


def session(item: str, position: float = 0, length: int = 7200, kind: str = "Movie", user: str = "u1", paused: bool = False,
            check_in: datetime | None = None, **more: Any) -> dict[str, Any]:
    return {"Id": f"session-{user}", "UserId": user, "UserName": user, "Client": "Finamp", "DeviceName": "Phone", "DeviceId": f"device-{user}",
            "LastPlaybackCheckIn": (check_in or clock[0]).strftime("%Y-%m-%dT%H:%M:%S.0000000Z"),
            "NowPlayingItem": {"Id": item, "Name": item, "Type": kind, "RunTimeTicks": length * 10_000_000, "MediaStreams": []},
            "PlayState": {"PositionTicks": int(position * 10_000_000), "IsPaused": paused, "PlayMethod": "DirectPlay"}, **more}


def snapshot(*sessions: Any, longest: int = 30) -> None:
    collector._store_sessions(list(sessions), longest)


def forget() -> None:
    """Everything has ended and no play is left."""
    snapshot()
    with db.connect() as conn:
        conn.execute("DELETE FROM playback")
    clock[0] += timedelta(hours=2)


def listen(item: str, length: int = 210, kind: str = "Audio", start: int = 0, end: int = 0, every: int = 10) -> None:
    """A title from `start` to its end, with a snapshot every 10 s."""
    for second in range(start, end or length, every):
        snapshot(session(item, second, length, kind))
        clock[0] += timedelta(seconds=every)


def watched(item: str) -> int:
    return int(db.query_value("SELECT SUM(watched_seconds) FROM playback WHERE item_id = ?", (item,)) or 0)


print("--- a short title heard or watched again ---")
for song in ("one", "two", "one"):
    listen(song)
snapshot()
check(plays() == {"one": 2, "two": 1}, f"a song, another one and the first again: it has two plays ({plays()})")
check(380 <= watched("one") <= 430, f"of its length each ({watched('one')} s together)")
forget()
for _ in range(3):
    for n in range(5):
        listen(f"song-{n}", 200)
snapshot()
check(set(plays().values()) == {3} and len(plays()) == 5, f"a playlist of five songs three times round ({plays()})")
forget()
told: list[tuple[str, int]] = []
real_stopped, real_started, real_any = collector.webhook_sources.playback_stopped, collector.webhook_sources.playback_started, collector.webhook_store.any_subscriber
collector.webhook_store.any_subscriber = lambda events: True
collector.webhook_sources.playback_stopped = lambda closed: told.extend(("stopped", row["id"]) for row in closed)
collector.webhook_sources.playback_started = lambda playback_id, *_: told.append(("started", playback_id))
for _ in range(4):
    listen("loop")
snapshot()
collector.webhook_sources.playback_stopped, collector.webhook_sources.playback_started, collector.webhook_store.any_subscriber = real_stopped, real_started, real_any
ids = [row[0] for row in rows("SELECT id FROM playback ORDER BY id")]
check(len(ids) == 4, f"one song on repeat in one session is as many plays as times it was heard ({len(ids)})")
check(told == [("started", ids[0])] + [e for old, new in zip(ids, ids[1:]) for e in (("stopped", old), ("started", new))] + [("stopped", ids[-1])],
      f"and the webhooks hear of every end and start ({told})")
forget()
for _ in range(3):
    listen("cartoon", 240, "Episode")
    snapshot()
    clock[0] += timedelta(seconds=20)
check(plays() == {"cartoon": 3}, f"a cartoon of four minutes started three times ({plays()})")
forget()
listen("song", 210, end=60)
snapshot()
clock[0] += timedelta(minutes=2)
listen("song", 210, start=60)
snapshot()
check(plays() == {"song": 1}, f"a song paused at a minute and heard to its end is one play ({plays()})")
forget()
listen("film", 5400, "Movie", end=5100, every=30)
listen("film", 5400, "Movie", start=4200, every=30)        # back from the credits to a scene
listen("film", 5400, "Movie", start=600, end=900, every=30)     # and to one near its beginning
snapshot()
check(plays() == {"film": 1}, f"jumping about in a film is no new viewing ({plays()})")
forget()

print()
print("--- one odd session costs only itself ---")


class Log(logging.Handler):
    lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


logging.getLogger("jellyscope.collector").addHandler(Log())
logging.getLogger("jellyscope.collector").setLevel(logging.INFO)
WIDE = {"Id": "x", "Name": "x", "Type": "Movie", "RunTimeTicks": 1, "MediaStreams": [{"Type": "Video", "Width": 2 ** 40, "Height": 5}]}
ODD: dict[str, Any] = {
    "a NUL character in the title": session("x", NowPlayingItem={"Id": "x", "Name": "Fi\x00lm", "Type": "Movie"}, user="odd"),
    "a NUL in the device's name": session("x", user="odd", DeviceName="TV\x00"),
    "transcode reasons as a number": session("x", user="odd", TranscodingInfo={"TranscodeReasons": 1024}),
    "transcode reasons with numbers": session("x", user="odd", TranscodingInfo={"TranscodeReasons": [1, 2]}),
    "a stream's index as a text": session("x", user="odd", PlayState={"AudioStreamIndex": "1"}),
    "a width out of range": session("x", user="odd", NowPlayingItem=WIDE),
    "a position beyond 64 bits": session("x", user="odd", PlayState={"PositionTicks": 2 ** 70}),
    "a null among the sessions": None,
    "a text for what plays": session("x", user="odd", NowPlayingItem="x"),
}


def polls(*sessions: Any, times: int = 3) -> str:
    """The same snapshot at the next polls; the error that ended them."""
    try:
        for _ in range(times):
            snapshot(*sessions)
            clock[0] += timedelta(seconds=10)
    except Exception as problem:  # noqa: BLE001 - the finding itself
        return f"; {type(problem).__name__}: {str(problem)[:80]}"
    return ""


for name, odd in ODD.items():
    forget()
    error = polls(session("dune", user="jana"), odd, session("heat", user="petr"))
    check(watched("dune") == 20 and watched("heat") == 20, f"{name}: the others go on ({watched('dune')} s, {watched('heat')} s{error})")
Log.lines.clear()
forget()
polls(ODD["a position beyond 64 bits"])
check(sum("could not be recorded" in line for line in Log.lines) == 1, f"the log says it once, not at every poll ({Log.lines})")
snapshot()
polls(ODD["a position beyond 64 bits"], times=1)
check(sum("could not be recorded" in line for line in Log.lines) == 2, "and again when it comes again")
forget()
snapshot(session("x", NowPlayingItem={"Id": "x", "Name": "x" * 5_000_000, "Type": "Movie"}))
check(db.query_value("SELECT LENGTH(item_name) FROM playback") == 500, "a title of 5 MB is cut")
forget()
snapshot(session("dune", 600))
snapshot()
snapshot(session("dune", 610, Client="c" * 5000, DeviceName="d" * 5000, DeviceId="i" * 5000))
row = db.query_one("SELECT COUNT(*) AS plays, MAX(LENGTH(client)) AS client, MAX(LENGTH(device_name)) AS device, MAX(LENGTH(device_id)) AS id FROM playback")
check(tuple(row.values()) == (1, 500, 500, 500), f"and so are the names of the device a paused play goes on with ({dict(row)})")
forget()
real_create = collector._create_session


def locked(*_args: Any, **_kwargs: Any) -> int:
    raise type("OperationalError", (Exception,), {})("the database is locked")


collector._create_session = locked
try:
    snapshot(session("dune"))
    raised = False
except Exception:  # noqa: BLE001
    raised = True
collector._create_session = real_create
check(raised, "an error of the database itself is no odd session: the poll fails and is repeated")

print()
print("--- how long somebody watched ---")
for interval, answer in ((2, 5), (2, 8), (5, 20), (10, 15)):
    forget()
    began = clock[0]
    while (clock[0] - began).total_seconds() < 3600:
        clock[0] += timedelta(seconds=answer)                       # Jellyfin prepares the answer
        snapshot(session("film", (clock[0] - began).total_seconds()), longest=max(interval * 3, getattr(collector, "SHORTEST_CUT_SECONDS", 0)))
        clock[0] += timedelta(seconds=interval)
    check(watched("film") > 3500, f"asked every {interval} s, an answer takes {answer}: an hour is an hour ({watched('film')} s)")
forget()
snapshot(session("film", 0))
clock[0] += timedelta(hours=1)                      # Jellyscope was off, or Jellyfin did not answer
snapshot(session("film", 3600))
check(watched("film") == 30, f"of an hour nobody measured three polls count ({watched('film')} s)")
for minutes, expected, label in ((10, 1, "goes on in it"), (20, 2, "is another play")):
    forget()
    snapshot(session("film", 0))
    clock[0] += timedelta(minutes=minutes)
    snapshot(session("film", 60, Id="another-session"))
    check(plays() == {"film": expected}, f"the same film in another session {minutes} minutes after the last word of the first {label} ({plays()})")
forget()
for second in range(0, 1200, 10):
    snapshot(session("episode", second))
    clock[0] += timedelta(seconds=10)
died = clock[0]
for second in range(1200, 1740, 10):        # the TV is off; Jellyfin moves the position by itself for nine minutes more, then ends the play
    snapshot(session("episode", second, check_in=died))
    clock[0] += timedelta(seconds=10)
snapshot()
check(1190 <= watched("episode") <= 1230, f"twenty minutes and the TV switched off are twenty minutes ({watched('episode')} s)")
forget()
for second in range(0, 1200, 10):           # a player that speaks once in a minute
    snapshot(session("episode", second, check_in=clock[0] - timedelta(seconds=second % 60)))
    clock[0] += timedelta(seconds=10)
snapshot()
check(1190 <= watched("episode") <= 1200, f"a player that speaks once a minute and stops loses nothing ({watched('episode')} s)")
forget()
for every, length, label in ((10_000, 290, "a player that tells only the start and the end has its songs of five minutes"),
                             (255, 1270, "one that speaks every four minutes and something, stopped just before its next word, loses nothing")):
    began = clock[0]
    for second in range(0, length, 10):
        snapshot(session("song", second, 1500, "Audio", check_in=began + timedelta(seconds=second // every * every)))
        clock[0] += timedelta(seconds=10)
    snapshot()
    check(watched("song") == length - 10, f"{label} ({watched('song')} s of {length})")
    forget()
word = clock[0]                             # the first one, paused for half a minute: it tells the pause and its end, nothing else
for second in range(0, 400, 10):
    paused = 60 <= second < 90
    word = clock[0] if second in (60, 90) else word
    snapshot(session("song", second, 1500, "Audio", paused=paused, check_in=word))
    clock[0] += timedelta(seconds=10)
snapshot()
check(watched("song") == 360, f"nor does a pause make it a player that speaks ({watched('song')} s of 360)")
forget()
word = clock[0]                             # it tells a seek too: the word changes and nothing is paused
for second in range(0, 500, 10):
    word = clock[0] if second in (40, 120) else word
    snapshot(session("song", second, 1500, "Audio", check_in=word))
    clock[0] += timedelta(seconds=10)
snapshot()
check(watched("song") == 490, f"nor do two seeks ({watched('song')} s of 500)")
forget()

print()
print("--- another address of Jellyfin is asked right away ---")
db.utcnow = real_utcnow
asked: list[str] = []


class Client:
    def __init__(self, url: str, key: str, **_: Any) -> None:
        self.url = url

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(self, *_: Any) -> bool:
        return False

    async def sessions(self) -> list[dict[str, Any]]:
        asked.append(self.url)
        if len(asked) == 3:
            db.set_setting("jellyfin_url", "http://new.test")
        return []


class Quick:
    """asyncio for the collector, without the waiting; it ends after 100 polls."""

    to_thread, CancelledError = staticmethod(asyncio.to_thread), asyncio.CancelledError

    @staticmethod
    async def sleep(_seconds: float) -> None:
        if len(asked) > 100:
            raise asyncio.CancelledError
        await asyncio.sleep(0)


collector.JellyfinClient, collector.asyncio = Client, Quick
try:
    asyncio.run(collector.run_forever())
except asyncio.CancelledError:
    pass
collector.asyncio = asyncio
first = next((n for n, url in enumerate(asked, 1) if "new" in url), 0)
check(first == 4, f"saved during the third poll, asked in the fourth (asked in {first or 'none'} of {len(asked)})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
