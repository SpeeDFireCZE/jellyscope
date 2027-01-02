# -*- coding: utf-8 -*-
"""The answers of the statistics: findings of the audit of 22 Dec 2026 (A5).

A5-01 the albums of Music read every track of the library once per album on SQLite (the wrong index).
A5-02 a play of something the library no longer has was counted into a series that happens to be called so, whatever
      the record says it is.
A5-03 a viewer's page and a library's Activity told titles by another rule than the Overview.
A5-04 a range that is not over yet was averaged over days that have not come and compared with a whole previous one.
A5-05 SQLite's LIKE and order know only the letters A-Z.
A5-06 the "film" of the year could be a TV channel or a home video.
A5-07 a series renamed in Jellyfin kept its old name in the rankings.
A5-08 links to pages that do not exist: a song, live TV, a viewer known only from an import.
A5-09 a failed season pack was ten failed downloads.
A5-10 gigabytes of 1000 beside gigabytes of 1024.
A5-11 the previous window of a range moved by an hour across a change of the clocks.
A5-12 the peaks by day showed the day after the range.
A5-13 numbers of PostgreSQL as Decimal (hours went out as text).
A5-14 the library's whole history began with the first play.
A5-15 a "²" in a file's name brought a book's page down.
A5-16 a tile counted only plays over a minute.

And what no test noticed when it was broken: the Users table's last play and transcoded hours, a ranking over an empty
library, the first day of the grid of hours, a day of History in UTC, a stream older than the live window, the edges of
the private addresses, the people of one place, the genres beyond the eighth, one episode played three times as a binge,
the batch of the recently added, an import whose grab lies before the period, subtitles without an exact time and a book
only opened.

Run:
    .venv/bin/python tests/test_stats_answers.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "stats-answers.db")
os.environ["SECRET_KEY"] = "stats-answers-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402
from jellyscope import accounts, cards, config, db, formatting, geoip, stats, web  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
db.set_setting("app_timezone", "Europe/Prague")
config.use_time_zone("Europe/Prague")               # as the start of the application does: SQLite's 'localtime' is the process's
on_sqlite = not db.database_config().is_postgres


def insert(table: str, **row: Any) -> None:
    with db.connect() as conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))


# One moment for the whole test: two records made on either side of a full second were 86401 seconds apart, not a day.
NOW = datetime.now(UTC)


def ago(**length: float) -> str:
    return (NOW - timedelta(**length)).strftime(db.TIME_FORMAT)


played = 0


def play(started_at: str, seconds: int, name: str, kind: str = "Movie", item_id: str | None = None, **more: Any) -> None:
    global played
    played += 1
    end = (datetime.strptime(started_at, db.TIME_FORMAT) + timedelta(seconds=seconds)).strftime(db.TIME_FORMAT)
    insert("playback", **{"session_key": f"s{played}", "user_id": "anna", "user_name": "Anna", "item_id": item_id or name.lower(),
                          "item_name": name, "item_type": kind, "started_at": started_at, "last_seen_at": end, "ended_at": end,
                          "watched_seconds": seconds, "is_active": 0, "library_id": "video", **more})


def episode(item_id: str, name: str, series_id: str, series: str, number: int) -> None:
    insert("items", id=item_id, name=name, type="Episode", library_id="video", series_id=series_id, series_name=series,
           parent_index_number=1, index_number=number, is_missing=0)


def clear(*tables: str) -> None:
    with db.connect() as conn:
        for table in tables:
            conn.execute(f"DELETE FROM {table}")


class StoppedClock(datetime):
    """Thursday 10 December 2026, 20:00 in Prague."""
    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        moment = datetime(2026, 12, 10, 19, 0, tzinfo=UTC)
        return moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)


insert("libraries", id="video", name="Video", collection_type="mixed")
insert("libraries", id="music", name="Music", collection_type="music")
insert("users", id="anna", name="Anna")
insert("users", id="ben", name="Ben")

print("--- a ranking over an empty library (the history imported before Jellyfin is connected) ---")
play(ago(days=1), 3600, "Alien", item_id="nobody-knows")
check([t["label"] for t in stats.top_items(30)] == ["Alien"], "nothing has a counterpart yet, so nothing is hidden", stats.top_items(30))
clear("playback")

print("--- A5-02, A5-06, A5-07 what a play belongs to ---")
episode("space-1", "Gravity", "space", "Space", 1)
episode("fargo-1", "The Rooster Prince", "fargo", "Fargo", 1)
insert("items", id="dune", name="Dune", type="Movie", library_id="video", is_missing=0)
for item_id, name, series in (("space-1", "Gravity", "Vesmir"), ("fargo-1", "The Rooster Prince", "Fargo")):
    play(ago(days=1), 1800, name, "Episode", item_id, series_name=series)
play(ago(days=2), 7200, "Gravity", item_id="old-gravity")                              # a film deleted before Jellyscope came
play(ago(days=3), 3600, "Fargo", item_id="old-fargo")
play(ago(days=4), 9000, "Space", "TvChannel", "tv-1")
play(ago(days=5), 3600, "The Rooster Prince", "Episode", "old-alpha", series_name="Alpha")
play(ago(days=6), 3600, "The Rooster Prince", "Episode", "imported")                    # says only that it is an episode
hours = {(t["label"], t["is_series"]): round(t["hours"], 1) for t in stats.user_detail("anna", 30)["top_items"]}
check(hours.get(("Space", True)) == 0.5, "a deleted film called like an episode and a channel called like a series are not the series'", hours)
check(hours.get(("Fargo", True)) == 1.5 and hours.get(("Alpha", True)) == 1.0,
      "an episode goes to the series its record names; only one that names none is told by its name", hours)
check(("Vesmir", True) not in hours, "a series has the library's name, not the one of the day of the play", hours)
this_year = datetime.now(formatting.zone()).year
if stats.has_year("anna", this_year) and datetime.now(UTC).timetuple().tm_yday > 8:
    films = [t["title"] for t in stats.viewer_year("anna", this_year)["top_movies"]]
    check(films == ["Gravity", "Fargo"], "the films of the year are films, a TV channel is none", films)

print("--- A5-03 one rule of what a title is ---")


def titles(rows: list[dict[str, Any]]) -> list[tuple[str, int, str]]:
    """What leads somewhere: the Overview leaves the other titles out."""
    return sorted((row["label"], row["plays"], row["detail_url"]) for row in rows if row["detail_url"])


insert("items", id="dune4k", name="Dune", type="Movie", library_id="video", is_missing=0, main_id="dune")
play(ago(days=1), 3000, "Dune", item_id="dune")
play(ago(days=2), 3000, "Dune", item_id="dune4k")
everybody = titles(stats.top_items(30, 50))
check(("Dune", 2, "/item/dune") in everybody and titles(stats.user_detail("anna", 30)["top_items"]) == everybody
      and titles(stats.library_activity("video", 30)["top_items"]) == everybody,
      "the Overview, a viewer's page and a library's Activity show the same titles", everybody)

print("--- the Users table ---")
clear("playback")
play(ago(days=5), 1800, "Dune", item_id="dune", user_id="gone", user_name="Old Friend")
play(ago(days=5), 1800, "Dune", item_id="dune", user_id=None, user_name="Nobody")
check([(row["id"], row["name"], row["plays"]) for row in stats.user_table(30)] == [("gone", "Old Friend", 1), ("anna", "Anna", 0), ("ben", "Ben", 0)],
      "who is known only from an import is there too, a play without a viewer is nobody's", stats.user_table(30))
clear("playback")
play(ago(days=3), 3600, "Dune", item_id="dune", play_method="Transcode (v:h264 a:direct)")
last = ago(days=1)
play(last, 3600, "Dune", item_id="dune", play_method="DirectPlay")
table = {row["name"]: row for row in stats.user_table(30)}
check((round(table["Anna"]["hours"], 2), round(table["Anna"]["transcoded_hours"], 2), table["Anna"]["last_seen"]) == (2, 1, last),
      "hours, transcoded hours and the last play", table["Anna"])
check(table["Ben"]["plays"] == 0 and table["Ben"]["last_seen"] is None, "a viewer without plays is there too", table["Ben"])
check(all(type(row[key]) in (int, float) for row in table.values() for key in ("hours", "plays", "transcoded_hours")),
      "A5-13 numbers are numbers in both databases", {key: type(value).__name__ for key, value in table["Anna"].items()})
json.dumps(stats.top_users(30))                                                         # a Decimal would raise
insert("seerr_request", id=1, media_type="movie", tmdb_id="", jellyfin_id="dune4k", title="Dune", status=2, media_status=5,
       requester_jellyfin_id="anna", requester_name="Anna", created_at=ago(days=10))
check(stats.seerr_watching(30)["requester"] == 1, "a request that leads to one copy of a film knows the plays of the other", stats.seerr_watching(30))

print("--- A5-05 letters outside A-Z ---")
insert("items", id="zena", name="Žena za pultem", type="Movie", library_id="video", is_missing=0)
insert("items", id="apple", name="apple", type="Movie", library_id="video", is_missing=0)
insert("items", id="zebra", name="Zebra", type="Movie", library_id="video", is_missing=0)
play(ago(hours=5), 3000, "Žena za pultem", item_id="zena")
for text in ("žena", "ŽENA", "Žena", "pult"):
    found = (stats.history_count(search=text), len(stats.library_rows(10, 0, "video", text)))
    check(found == (1, 1), f"History and the library find it by “{text}”", found)
check(stats.history_count(search="100%") == 0, "a % is still a %")
names = [row["name"] for row in stats.library_rows(50, 0, "video", None, "name")]
check(names[0] == "apple" and (not on_sqlite or names.index("Žena za pultem") == names.index("Zebra") + 1), "by name is by the alphabet", names)

print("--- A5-16 a tile counts the plays its page does ---")
play(ago(hours=2), 40, "Dune", item_id="dune")
tile = next(row for row in stats.library_rows(50, 0, "video") if row["id"] == "dune")
check(tile["plays"] == 3 == stats.item_playback_summary("dune")["plays"], "a play of forty seconds is a play in both", tile["plays"])

print("--- A5-08 links ---")
clear("playback")
insert("music_album", id="album", name="Album", library_id="music", missing=0, added_at=ago(days=1))
insert("music_track", id="song", name="Song", album_id="album", library_id="music", missing=0, size_bytes=1)
for item_id, name, kind in (("dune", "Dune", "Movie"), ("song", "Song", "Audio"), ("tv-1", "Nova", "TvChannel"), ("new", "Brand new", "Episode")):
    play(ago(minutes=10), 500, name, kind, item_id, is_active=1)
play(ago(days=2), 7200, "Dune", item_id="dune", user_id="gone", user_name="Old Friend")
accounts.create("admin", "longpassword", is_admin=True)
admin = TestClient(web.app)
admin.post("/login", data={"username": "admin", "password": "longpassword"}, follow_redirects=False)
for page in ("/video/overview?days=30", "/history", "/users/anna?days=30"):
    links = set(re.findall(r'href="(/(?:item|series|users|album)/[^"#?]+)', admin.get(page).text))
    dead = sorted(link for link in links if admin.get(link).status_code != 200)
    check(bool(links) and not dead, f"every title and viewer on {page} leads somewhere", dead)
check("Old Friend" in admin.get("/users/gone?days=30").text, "a viewer known only from an import has a page")

print("--- A5-04, A5-11, A5-12 ranges ---")
clear("playback")
real_datetime = stats.periods.datetime
stats.periods.datetime = StoppedClock
try:
    for offset in range(40):                                                            # three hours every evening since 1 November
        evening = datetime(2026, 11, 1, 16, 0) + timedelta(days=offset)
        play(evening.strftime(db.TIME_FORMAT), 3 * 3600, "Dune", item_id="dune", bitrate=8_000_000)
    december, november = stats.period_between("2026-12-01", "2026-12-31"), stats.period_between("2026-11-01", "2026-11-30")
    rows = stats.comparison(december, november)["groups"][0]["rows"]
    average = next(row for row in rows if abs(row["b"] - 3.0) < 0.01)
    check(2.9 < average["a"] < 3.2, "December so far: the daily average divides by the days that passed", average)
    before = stats.previous_period(december)
    check((before.since_local, before.until_local) == ("2026-10-31 00:00:00", "2026-11-09 20:00:00"),
          "and is compared with as much of the previous days", (before.since_local, before.until_local))
    check(len(stats.chart_days([{"day": "2026-12-02", "plays": 1}], december, ("plays",))) == 10, "no chart draws the future")
    spring = stats.previous_period(stats.period_between("2026-03-30", "2026-04-05"))      # the clocks changed on 29 March
    check((spring.since_local, spring.until_local) == ("2026-03-23 00:00:00", "2026-03-30 00:00:00"),
          "whole days before whole days, across a change of the clocks", (spring.since_local, spring.until_local))
    play("2026-11-20 22:30:00", 5400, "Dune", item_id="dune", bitrate=20_000_000)       # 23:30 - 1:00 in Prague
    peaks = [row["day"] for row in stats.bandwidth_daily_peaks(stats.period_between("2026-11-19", "2026-11-20"))]
    check(peaks == ["2026-11-19", "2026-11-20"], "the peaks of the range's days only", peaks)
    total, viewer = stats.bandwidth_summary(november)["byte_count"], stats.bandwidth_by(november, "user_name")[0]
    check(viewer["byte_count"] == total and viewer["gb"] == round(total / 1024 ** 3, 1), "A5-10 one gigabyte everywhere", viewer)
finally:
    stats.periods.datetime = real_datetime

print("--- the grid of days and hours, the live curve, home and the places ---")
clear("playback")
play("2026-11-16 19:30:00", 1800, "Dune", item_id="dune")                               # a Monday, 20:30 in Prague
grid = stats.hourly_heatmap(stats.period_between("2026-11-16", "2026-11-22"))
check(round(grid[0][20], 2) == 0.5 and round(sum(map(sum, grid)), 2) == 0.5, "Monday is the first row, the hour is the local one", grid[0])
play("2026-11-17 23:30:00", 1800, "Dune", item_id="dune")                               # 0:30 of the 18th in Prague
check((stats.history_count(day="2026-11-17"), stats.history_count(day="2026-11-18")) == (0, 1), "History's day is the local one too")
week = stats.period_between("2026-11-16", "2026-11-22")
play("2026-11-16 19:45:00", 3600, "Alien", item_id="alien", user_id="ben", user_name="Ben")
anna, ben, everybody = (stats.hourly_heatmap(week, who) for who in ("anna", "ben", None))
check((round(anna[0][20], 2), round(anna[2][0], 2), round(sum(map(sum, anna)), 2)) == (0.5, 0.5, 1.0), "one viewer's grid has only their hours", anna)
check((round(ben[0][20], 2), round(sum(map(sum, ben)), 2)) == (1.0, 1.0), "and the other's only theirs", ben)
check(all(abs(anna[d][h] + ben[d][h] - everybody[d][h]) < 1e-9 for d in range(7) for h in range(24)), "together they are everybody's grid")
clear("playback")
play(ago(hours=28), 6 * 3600, "Dune", item_id="dune", bitrate=8_000_000)                # from before the window into it
curve = [point["mbit"] for point in stats.bandwidth_live(None)]
check(curve[0] == 8 and curve[-1] == 0, "what was flowing when the window opens is in the live curve", curve[:3] + curve[-3:])
check([stats.is_home(address) for address in ("172.15.0.1", "172.16.0.1", "172.31.0.1", "172.32.0.1")] == [False, True, True, False],
      "172.16 to 172.31 are private, their neighbours are not")
clear("playback")
play(ago(days=1), 3600, "Dune", item_id="dune", remote_address="89.24.10.7")
play(ago(days=2), 3600, "Dune", item_id="dune", remote_address="89.24.10.8", user_id="ben", user_name="Ben")
real_geoip = geoip.is_available, geoip.lookup
geoip.is_available, geoip.lookup = lambda: True, lambda address: {"lat": 50.1, "lon": 14.4, "city": "Praha", "country": "Czechia", "code": "CZ"}
try:
    place, = stats.places(30)
finally:
    geoip.is_available, geoip.lookup = real_geoip
check((place["people"], place["plays"]) == (2, 2), "two people from two addresses of one place are two", place)

print("--- the longest binge ---")
for hour in (8, 10, 12):                                                                # one episode three times is no binge
    play(f"2025-05-01 {hour:02}:00:00", 1800, "Gravity", "Episode", "space-1", series_name="Space")
for hour, item_id in ((8, "space-1"), (10, "space-2")):
    play(f"2025-05-03 {hour:02}:00:00", 1800, item_id, "Episode", item_id, series_name="Space")
binge = stats.viewer_year("anna", 2025)["binge"]
check(binge is not None and (binge["episodes"], binge["day"]) == (2, "2025-05-03"), "counts different episodes, not plays", binge)

print("--- the genres beyond the eighth ---")
clear("playback")
for number in range(10):
    insert("items", id=f"genre-{number}", name=f"Film {number}", type="Movie", library_id="video", is_missing=0, genres=f"Genre {number}")
    play(ago(days=1), 600 * (number + 1), f"Film {number}", item_id=f"genre-{number}")
genres = stats.watched_genres(30)
check(len(genres) == 9 and round(genres[-1]["hours"], 2) == 0.5 and round(sum(row["percent"] for row in genres)) == 100,
      "eight genres and the rest in one row", genres[-1])

print("--- A5-09 a failed season pack ---")
for number in range(10):
    pack = {"title": "Space", "item_id": number, "title_id": 1, "download_id": "PACK", "indexer": "Indexer"}
    insert("sonarr_event", arr_id=number + 1, event_type="grabbed", happened_at=ago(hours=5), **pack)
    insert("sonarr_event", arr_id=number + 101, event_type="downloadFailed", happened_at=ago(hours=4), **pack)
check((stats.sonarr_failures(7), stats.sonarr_indexer_reliability(7)[0]["failed"]) == (1, 1),
      "ten records of one release are one failed download", stats.sonarr_failures(7))
slow = {"title": "Fargo", "item_id": 50, "title_id": 2, "download_id": "SLOW"}
insert("sonarr_event", arr_id=201, event_type="grabbed", happened_at=ago(days=10), indexer="Slow", **slow)
insert("sonarr_event", arr_id=202, event_type="downloadFolderImported", happened_at=ago(days=2), **slow)
check(stats.sonarr_speed(7)["downloads"]["median"] == 8 * 86400 and stats.sonarr_sources(7)["indexers"][0]["name"] == "Slow",
      "a file grabbed before the period and imported in it has its indexer and its time", stats.sonarr_speed(7)["downloads"])
insert("bazarr_event", fingerprint="first", kind="episode", item_id=1, action=1, language="cs", happened_at=ago(days=20))
insert("bazarr_event", fingerprint="seen", kind="episode", item_id=50, action=1, language="cs", happened_at=ago(days=1), time_exact=0)
insert("bazarr_event", fingerprint="told", kind="episode", item_id=50, action=1, language="en", happened_at=ago(days=1))
check(stats.bazarr_speed(7)["count"] == 1 and stats.bazarr_speed(7)["median"] == 86400,
      "subtitles whose time is only that of the first sight are not timed", stats.bazarr_speed(7))

print("--- A5-14 the library's whole history ---")
clear("playback", "items")
insert("items", id="old", name="Old", type="Movie", library_id="video", is_missing=0, size_bytes=10 ** 10,
       date_created=ago(days=1000).replace(" ", "T") + ".0000000Z")            # as Jellyfin writes it
insert("items", id="fresh", name="Fresh", type="Movie", library_id="video", is_missing=0, size_bytes=10 ** 10, date_created=ago(days=1))
play(ago(hours=1), 3000, "Fresh", item_id="fresh")
whole = cards.growth_data(stats.whole_history_period(), "all")["growth"]
check(whole["enough_data"] and whole["days"] >= 999, "begins with the oldest title, not with the first play", whole)

print("--- recently added: one batch is one day ---")
for item_id, number, days in (("batch-1", 1, 3), ("batch-2", 2, 0), ("batch-3", 3, 0)):
    episode(item_id, f"Part {number}", "batch", "Batch", number)
    with db.connect() as conn:
        conn.execute("UPDATE items SET date_created = ? WHERE id = ?", (ago(days=days, hours=1), item_id))
batch = next(row for row in stats.recently_added(5) if row["title"] == "Batch")["episodes"]
check([row["id"] for row in batch] == ["batch-2", "batch-3"], "an episode added three days before the others is not of their batch", batch)

print("--- A5-15 a book with a superscript in a file's name ---")
for item_id, name in (("part-1", "Part 1²"), ("part-2", "Part 2")):
    insert("book", id=item_id, kind="audiobook", name=name, title="Physics", title_key="physics|", missing=0)
check([f["name"] for f in stats.book_detail("part-1")["files"]] == ["Part 1²", "Part 2"], "its page opens, the files in their order")

for item_id, seconds in (("opened", 10), ("read", 60)):
    insert("book", id=item_id, kind="book", name=item_id, title=item_id, title_key=f"{item_id}|", missing=0)
    play(ago(days=1), seconds, item_id, "Book", item_id)
unread = {work["title"] for work in stats.books_unread()}
check("opened" in unread and "read" not in unread, "a book opened for ten seconds is not read", unread)

print("--- A5-01 the index the albums use ---")
if on_sqlite:
    from jellyscope.stats import music_library  # noqa: E402
    with db.connect() as conn:
        plan = " | ".join(str(dict(row)["detail"]) for row in conn.execute("EXPLAIN QUERY PLAN " + music_library._ALBUMS_SQL.format(where="")))
    check("idx_music_track_album" in plan and "idx_music_track_missing" not in plan, "each album goes to its own tracks", plan)

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
