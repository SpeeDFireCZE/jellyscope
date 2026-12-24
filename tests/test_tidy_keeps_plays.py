# -*- coding: utf-8 -*-
r"""The nightly tidy merges what two sources wrote about one viewing, and nothing else (the audit of 22 Dec 2026, A4-01).

Two records of a viewer were one viewing when the title's NAME was the same, the lengths alike and the starts within a day,
with an import on at least one side - nothing asked whether they come from two sources. Of an imported year of music four
songs of five were deleted the first night (a song heard five times a day has five such records), cartoons seen again and
the "Episode 3" of two series seen in one evening with them.

A source has one record of a viewing. Which ones a viewing has is kept with it (playback.merged_keys): otherwise a listen
only one source has would join another one the next night, when that one's record of the source is merged already.

Run:
    .venv/bin/python tests/test_tidy_keeps_plays.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_tidy_keeps_plays.py
"""
from __future__ import annotations

import asyncio
import json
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "tidy-keeps.db")
os.environ["SECRET_KEY"] = "tidy-keeps-plays-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _jellyfin import Jellyfin, episode, film, play, plays, rows  # noqa: E402
from jellyscope import collector, db, importers, scanner  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
DAY = datetime(2026, 2, 1, 10, 0)
Play = tuple[datetime, str, str, int]                          # when it began, the item, its name, how long


def forget() -> None:
    with db.connect() as conn:
        conn.execute("DELETE FROM playback")


def from_pbr(records: list[Play], kind: str = "Movie") -> dict[str, Any]:
    """The file of Playback Reporting: a play's start."""
    head = "rowid\tDateCreated\tUserId\tItemId\tItemType\tItemName\tPlaybackMethod\tClientName\tDeviceName\tPlayDuration\n"
    lines = [f"{item}-{when:%d%H%M}\t{when:%Y-%m-%d %H:%M:%S}\tu1\t{item}\t{kind}\t{name}\tDirectPlay\tApp\tPhone\t{seconds}" for when, item, name, seconds in records]
    result = asyncio.run(importers.import_playback_reporting_tsv((head + "\n".join(lines)).encode()))
    assert result["status"] == "ok", result
    return result


def from_jellystat(records: list[Play], late: int = 34, more: int = 20, series: str = "") -> dict[str, Any]:
    """The same history as Jellystat backs it up: written `late` minutes after the start, a little longer."""
    result = asyncio.run(importers.import_jellystat_json(json.dumps({"jf_playback_activity": [
        {"Id": f"{item}-{when:%d%H%M}", "UserId": "u1", "NowPlayingItemId": item, "NowPlayingItemName": name, "PlaybackDuration": seconds + more,
         **({"SeriesName": series, "EpisodeId": item, "EpisodeName": name} if series else {}),
         "DeviceName": "Phone", "ActivityDateInserted": f"{when + timedelta(minutes=late):%Y-%m-%d %H:%M:%S}"} for when, item, name, seconds in records]}).encode()))
    assert result["status"] == "ok", result
    return result


def nights(count: int = 1) -> dict[str, int]:
    """The plays by item after so many tidies; every one of them must end the same."""
    states = []
    for _ in range(count):
        asyncio.run(importers.tidy_data())
        states.append(plays())
    return states[0] if all(state == states[0] for state in states) else {"every night another": len(states)}


print("--- one source has every viewing once ---")
server = Jellyfin().install()
server.library("shows", "Shows", "tvshows", [episode("crown-3", "ser-crown", "The Crown", 1, 3), episode("dark-3", "ser-dark", "Dark", 1, 3),
                                             episode("dark-2-3", "ser-dark", "Dark", 2, 3), episode("peppa-1", "ser-peppa", "Peppa Pig", 1, 1, "Muddy Puddles")])
asyncio.run(scanner.sync_library())
SONG = [(DAY + timedelta(minutes=90 * n), "song", "Song", 200) for n in range(5)]
from_pbr(SONG, "Audio")
check(nights(2) == {"song": 5}, f"a song heard five times in a day ({plays()})")
forget()
from_pbr([(DAY, "crown-3", "The Crown - s01e03 - Episode 3", 3000), (DAY + timedelta(hours=2), "dark-3", "Dark - s01e03 - Episode 3", 2900),
          (DAY + timedelta(hours=5), "dark-2-3", "Dark - s02e03 - Episode 3", 2950),
          *((DAY + timedelta(hours=3 * n), "peppa-1", "Peppa Pig - s01e01 - Muddy Puddles", 300) for n in range(3))], "Episode")
check(nights(2) == {"crown-3": 1, "dark-3": 1, "dark-2-3": 1, "peppa-1": 3},
      f"the Episode 3 of two series and of two seasons in one day, a cartoon three times ({plays()})")
forget()
from_jellystat([(DAY, "crown-3", "Episode 3", 3000)])
from_pbr([(DAY + timedelta(hours=2), "dark-3", "Dark - s01e03 - Episode 3", 2900)], "Episode")
check(nights() == {"crown-3": 1, "dark-3": 1}, f"nor are two titles of one name one viewing because two sources wrote them ({plays()})")
forget()
from_jellystat([(DAY, "dark-3", "Episode 3", 3000)])
from_pbr([(DAY + timedelta(hours=2), "dark-2-3", "Dark - s02e03 - Episode 3", 2900)], "Episode")
check(nights() == {"dark-3": 1, "dark-2-3": 1}, f"not even of one series ({plays()})")
forget()
play("lost-us", "Pilot", "Episode", "2026-02-01 12:00:00", 2900, series="The Office US", device="Phone")
from_jellystat([(DAY, "lost-uk", "Pilot", 3000)], series="The Office UK")
check(nights() == {"lost-us": 1, "lost-uk": 1}, f"nor when the library has neither of them and only the series differ ({plays()})")

print()
print("--- two sources: every listen finds its counterpart ---")
forget()
BOTH = [(DAY + timedelta(minutes=10 * n), "song", "Song", 200) for n in range(3)] + [(DAY + timedelta(hours=8), "film", "Film", 7200), (DAY + timedelta(days=3), "film", "Film", 7200)]
from_pbr(BOTH)
from_jellystat(BOTH, late=150)
check(plays() == {"song": 6, "film": 4}, f"imported from both ({plays()})")
check(nights(3) == {"song": 3, "film": 2}, f"three listens and two viewings stay ({plays()})")
starts = [row[0] for row in rows("SELECT started_at FROM playback WHERE item_id = 'film' ORDER BY started_at")]
check(starts == ["2026-02-01 18:00:00", "2026-02-04 10:00:00"], f"with the earlier of the two starts ({starts})")
again = from_pbr(BOTH), from_jellystat(BOTH, late=150)
check(plays() == {"song": 3, "film": 2} and sum(result["imported"] for result in again) == 0, f"imported again, nothing comes back ({plays()})")
forget()
MORE = [(DAY + timedelta(minutes=10 * n), "tune", "Tune", 200) for n in range(4)]
from_pbr(MORE)
from_jellystat(MORE[:3], late=64)
check(nights(4) == {"tune": 4}, f"a listen only one source has stays, every night ({plays()})")

print()
print("--- an import over what Jellyscope collected ---")
forget()
play("song", "Song", "Audio", "2026-02-01 10:00:05", 200, device="Phone")
result = from_pbr([(DAY, "song", "Song", 200), (DAY + timedelta(hours=4), "song", "Song", 200)], "Audio")
check((result["imported"], result["known_elsewhere"]) == (1, 1), f"the collected listen is known, the other one is new ({result['imported']}, {result['known_elsewhere']})")
check(nights(2) == {"song": 2}, f"and stays: the source has its record of the first one already ({plays()})")
result = from_pbr([(DAY, "song", "Song", 200), (DAY + timedelta(hours=4), "song", "Song", 200)], "Audio")
check((result["imported"], result["known_elsewhere"], result["duplicate"]) == (0, 1, 1), f"the same file again: {result['imported']} new")
forget()
play("film", "Film", "Movie", "2026-02-01 20:30:00", 7200, device="Phone")
from_pbr([(DAY + timedelta(hours=8), "film", "Film", 7190)])           # 18:00: the plugin on another clock
check(nights() == {"film": 1} and rows("SELECT started_at, session_key FROM playback")[0][0] == "2026-02-01 20:30:00",
      f"our own record stays, with its own start ({rows('SELECT started_at FROM playback')})")

print()
print("--- what plays right now ---")
forget()
clock = [datetime(2026, 2, 2, 20, 0, 0, tzinfo=UTC)]
real_utcnow, db.utcnow = db.utcnow, lambda: clock[0].strftime(db.TIME_FORMAT)


def watch(item: str, minutes: int) -> None:
    for second in range(0, minutes * 60, 10):
        collector._store_sessions([{"Id": "s", "UserId": "u1", "UserName": "Jana", "Client": "TV", "DeviceName": "Phone", "DeviceId": "tv",
                                    "PlayState": {"PositionTicks": second * 10_000_000, "PlayMethod": "DirectPlay"},
                                    "NowPlayingItem": {"Id": item, "Name": item.title(), "Type": "Movie", "RunTimeTicks": 72_000_000_000, "MediaStreams": []}}], 30)
        clock[0] += timedelta(seconds=10)


from_pbr([(DAY + timedelta(hours=11), "dune", "Dune", 2400)])
watch("dune", 41)
asyncio.run(importers.tidy_data())
state = rows("SELECT started_at, is_active FROM playback ORDER BY started_at")
check(state == [("2026-02-01 21:00:00", 0), ("2026-02-02 20:00:00", 1)], f"yesterday's film is not the one of the same length so far ({state})")
collector._store_sessions([], 30)
forget()
watch("heat", 90)
collector._store_sessions([], 30)
with db.connect() as conn:
    conn.execute("UPDATE playback SET merged_keys = 'import:pbr:1:heat'")
clock[0] -= timedelta(minutes=5)                                       # the clock is put back and the film started again
watch("heat", 2)
try:
    asyncio.run(importers.tidy_data())
    error = ""
except Exception as problem:  # noqa: BLE001 - the finding itself
    error = f"{type(problem).__name__}: {str(problem)[:80]}"
state = rows("SELECT is_active, merged_keys FROM playback")
check(state == [(1, "import:pbr:1:heat")] and not error, f"a closed and a running record that overlap merge into one that runs ({state}{error})")
collector._store_sessions([], 30)
db.utcnow = real_utcnow

print()
print("--- what an earlier version deleted comes back with the next import ---")
forget()
from_pbr(SONG, "Audio")
with db.connect() as conn:                                             # the tidy of 1.10.2: one of the day's five stayed, from the first one's start
    conn.execute("DELETE FROM playback WHERE started_at <> '2026-02-01 14:30:00'")
    conn.execute("UPDATE playback SET started_at = '2026-02-01 10:00:00'")
result = from_pbr(SONG, "Audio")
times = [row[0] for row in rows("SELECT started_at FROM playback ORDER BY started_at")]
check(times == [f"{when:%Y-%m-%d %H:%M:%S}" for when, *_ in SONG] and result["imported"] == 4, f"all five, each at its time ({times})")
check(nights(2) == {"song": 5} and from_pbr(SONG, "Audio")["imported"] == 0, "and they stay")
forget()
from_jellystat(SONG)
with db.connect() as conn:
    conn.execute("DELETE FROM playback WHERE started_at <> '2026-02-01 15:04:00'")
    conn.execute("UPDATE playback SET started_at = '2026-02-01 10:34:00'")
check(from_jellystat(SONG)["imported"] == 4 and plays() == {"song": 5}, f"the same from a Jellystat backup ({plays()})")

print()
print("--- imported before the library is known, linked later ---")
forget()
from_jellystat([(DAY, "old-id", "Zvony", 4000)])
from_pbr([(DAY + timedelta(minutes=70), "other-old-id", "Hra o truny - s08e05 - Zvony", 4000)], "Episode")
check(len(nights()) == 2, f"two names, nothing says it is one title ({plays()})")
server.library("got", "Thrones", "tvshows", [episode("zvony", "ser-got", "Hra o truny", 8, 5, "Zvony"), film("other", "Other", "1")])
asyncio.run(scanner.sync_library())
check(nights(2) == {"zvony": 1}, f"with the library it is one, and one viewing ({plays()})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
