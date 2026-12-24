"""Webhooks: a playback's start and end (jellyscope/collector.py -> webhooks/sources.py) - their order in one
snapshot, across a restart of Jellyscope, and that the end says the same as the start.

Run: .venv/bin/python tests/test_webhooks_playback.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "playback.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import collector, db, webhooks  # noqa: E402
from jellyscope.webhooks import catalog, delivery, store  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
store.save_webhook(None, "All", "https://all.example/hook", "", list(catalog.EVENTS), True)
sent: list[tuple[str, dict[str, Any]]] = []


def keep(event: str, data: dict[str, Any]) -> None:
    sent.append((event, data))


webhooks.emit = keep
delivery.emit = keep


def session(session_id: str, item: dict[str, Any], device: str = "TV", position: int = 600_000_000) -> dict[str, Any]:
    return {"Id": session_id, "UserId": "u1", "UserName": "Eva", "DeviceName": device, "DeviceId": f"{device}-id",
            "Client": f"{device} app", "RemoteEndPoint": "192.168.1.5",
            "PlayState": {"PlayMethod": "DirectPlay", "IsPaused": False, "PositionTicks": position},
            "NowPlayingItem": item}


def snapshot(*sessions: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """One poll of the collector; returns what it sent."""
    sent.clear()
    collector._store_sessions(list(sessions), 300)
    return list(sent)


def names(messages: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [f"{event.removeprefix('playback.')} {data['item']['name']}" for event, data in messages]


def restart() -> None:
    """The collector's start after the application stopped in the middle (run_forever does this first)."""
    collector.close_orphans()


movie = {"Id": "film-1", "Name": "Dune", "Type": "Movie", "RunTimeTicks": 60_000_000_000}
first = {"Id": "ep-1", "Name": "Pilot", "Type": "Episode", "SeriesName": "Severance", "ParentIndexNumber": 1,
         "IndexNumber": 1, "RunTimeTicks": 30_000_000_000}
second = {**first, "Id": "ep-2", "Name": "Half Loop", "IndexNumber": 2}

print("--- the next episode ---")
# Autoplay goes on with the next episode in the same session: "stopped" after "started" left an automation (lights off
# on a start, on again at an end) with the lights on for the whole second episode (the audit of 22 Dec 2026, A1-01).
snapshot(session("tv", first))
moved = snapshot(session("tv", second))
check(names(moved) == ["stopped Pilot", "started Half Loop"], "the end of one comes before the start of the next",
      repr(names(moved)))
snapshot()

print("--- a restart of Jellyscope ---")
# An update from the application restarts it: what goes on was announced again and what ended meanwhile never ended
# (A1-02).
snapshot(session("tv", movie), session("phone", first, "Phone"))
restart()
after = snapshot(session("tv", movie))
check(names(after) == ["stopped Pilot"], "what plays on is no news, what ended meanwhile gets its end", repr(names(after)))
check(names(snapshot(session("tv", movie))) == [], "and only once")
ended = snapshot()
check(names(ended) == ["stopped Dune"], "the one that went on ends as usual", repr(names(ended)))

snapshot(session("tv", movie))
restart()
real_close = collector._close_vanished
collector._close_vanished = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("database is locked"))
try:
    snapshot()
except RuntimeError:
    pass
finally:
    collector._close_vanished = real_close
check(names(snapshot()) == ["stopped Dune"], "a first snapshot that could not be written loses no end")

snapshot(session("tv", movie))
with db.connect() as conn:
    old = (datetime.now(UTC) - timedelta(hours=3)).strftime(db.TIME_FORMAT)
    conn.execute("UPDATE playback SET last_seen_at = ? WHERE is_active = 1", (old,))
    conn.commit()
restart()
check(names(snapshot()) == [], "an end from hours ago (the server was off, an old backup restored) is no news")


async def stop_the_collector() -> None:
    """run_forever() with one playback running, then cancelled as at the application's shutdown."""
    async def poll(client: Any, max_gap_seconds: int) -> dict[str, int]:
        return collector._store_sessions([session("tv", movie)], max_gap_seconds)

    real_poll, collector.poll_once = collector.poll_once, poll
    task = asyncio.create_task(collector.run_forever())
    for _ in range(50):
        await asyncio.sleep(0.05)
        if db.query_value("SELECT COUNT(*) FROM playback WHERE is_active = 1"):
            break
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    collector.poll_once = real_poll


asyncio.run(stop_the_collector())
restart()
check(names(snapshot()) == ["stopped Dune"], "a playback running at the shutdown still gets its end after the start")

print("--- the end says what the start said ---")
# Paused on the TV and gone on with on the phone: started said Phone, stopped said TV (A1-11).
start = snapshot(session("tv", movie))[0][1]
snapshot()
moved = snapshot(session("phone-2", movie, "Phone"))
running = db.query_one("SELECT device_name, client, session_key FROM playback WHERE is_active = 1")
end = snapshot()[0][1]
check(names(moved) == ["started Dune"] and moved[0][1]["resumed"] is True and moved[0][1]["device"] == "Phone",
      "a playback that goes on elsewhere starts there", repr(moved))
check(end["device"] == "Phone" and end["client"] == "Phone app", "and ends there", repr(end))
check(running["device_name"] == "Phone" and running["client"] == "Phone app",
      "Now playing shows the device that plays now", repr(running))
check(isinstance(start.get("playback_id"), int) and start["playback_id"] == moved[0][1].get("playback_id") == end.get("playback_id"),
      "one id joins the starts and the end of a playback", f"{start.get('playback_id')} {end.get('playback_id')}")

snapshot(session("tv", movie))
with db.connect() as conn:
    conn.execute("UPDATE playback SET watched_seconds = 1234 WHERE is_active = 1")
    conn.commit()
check(snapshot()[0][1]["watched_seconds"] == 1234, "the end says how long it was watched")

# Jellyfin gives a song its disc and track where an episode has its season and number.
song = {"Id": "song-1", "Name": "Teardrop", "Type": "Audio", "ParentIndexNumber": 1, "IndexNumber": 11,
        "AlbumArtist": "Massive Attack", "Album": "Mezzanine", "RunTimeTicks": 3_300_000_000}
start = snapshot(session("tv", song))[0][1]
end = snapshot()[0][1]
check(start["item"]["season"] is None and start["item"]["episode"] is None, "a song has no season and episode",
      repr(start["item"]))
check(start["item"]["series"] == "Massive Attack", "its artist stands where library.added has it", repr(start["item"]))
check(end["item"] == start["item"], "the end of a song says the same", repr(end["item"]))

# An episode Jellyscope has not synced yet is in no table: its end had no season and number.
start = snapshot(session("tv", second))[0][1]
end = snapshot()[0][1]
check(start["item"]["season"] == 1 and start["item"]["episode"] == 2 and end["item"] == start["item"],
      "the end of an episode not synced yet has its season and number", repr(end["item"]))

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
