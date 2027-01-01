"""The data of the Year in review (jellyscope/stats/year.py): a viewer's year and the server's year.

The server's time zone is Europe/Prague and the history is stored in UTC, so the year, its days and hours are the
local ones. Of the other viewers a viewer's year holds only a rank, a share and "first" - no id, name or count.

Run: .venv/bin/python tests/test_year_stats.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "year.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import db, stats  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
db.set_setting("app_timezone", "Europe/Prague")
PRAGUE = ZoneInfo("Europe/Prague")
ITEMS = {  # id: (name, type, series id, series name, genres)
    "dune": ("Dune", "Movie", None, None, "Sci-Fi|Adventure"),
    "amelie": ("Amelie", "Movie", None, None, "Comedy|Romance"),
    "heat": ("Heat", "Movie", None, None, "Crime"),
    **{f"sev{n}": (f"Episode {n}", "Episode", "sev", "Severance", "Drama|Sci-Fi") for n in range(1, 6)},
    **{f"dark{n}": (f"Episode {n}", "Episode", "dark", "Dark", "Mystery") for n in range(1, 3)},
    "book": ("Hobbit", "Book", None, None, None),
}
USERS = {"u-a": "Adam", "u-b": "Beata", "u-c": "Cyril", "u-d": "Dita"}
plays: list[tuple] = []


def play(user: str, item: str, local: str, hours: float, device: str = "TV") -> None:
    name, kind, _series, series_name, _genres = ITEMS[item]
    started = datetime.strptime(local, "%Y-%m-%d %H:%M").replace(tzinfo=PRAGUE).astimezone(UTC)
    text = started.strftime(db.TIME_FORMAT)
    plays.append((f"y-{len(plays)}", user, USERS[user], item, name, kind, series_name, "Jellyfin Web", device, "DirectPlay",
                  text, text, int(hours * 3600)))


INSERT = ("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, series_name, client,"
          " device_name, play_method, started_at, last_seen_at, watched_seconds, paused_seconds, is_paused, is_active)"
          " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0)")

# Adam: 10 hours in 2026.
play("u-a", "amelie", "2026-01-02 08:00", 0.5, device="Phone")
play("u-a", "dune", "2026-02-03 20:00", 2)
play("u-a", "dune", "2026-02-10 21:00", 2.75)
for number, moment in enumerate(("21:00", "22:00", "22:45", "23:30"), 1):
    play("u-a", f"sev{number}", f"2026-03-10 {moment}", 0.75)
play("u-a", "sev5", "2026-03-11 22:00", 0.75)
play("u-a", "heat", "2026-12-31 23:30", 1)               # 22:30 UTC: still 2026
play("u-a", "heat", "2027-01-01 00:30", 1)               # 23:30 UTC on 31 Dec: already 2027
play("u-a", "dune", "2025-06-01 20:00", 3)               # last year
# Beata: 6 hours; she saw Dune before Adam, Severance after him; she reads.
play("u-b", "dune", "2026-02-01 20:00", 1)
play("u-b", "sev1", "2026-03-12 20:00", 1)
play("u-b", "dark1", "2026-04-01 20:00", 2)
play("u-b", "dark2", "2026-04-02 20:00", 2)
play("u-b", "book", "2026-05-01 20:00", 3)
# Cyril: 2 hours; he saw Heat long before Adam. Dita: half an hour.
play("u-c", "heat", "2026-06-01 20:00", 2)
play("u-d", "amelie", "2026-07-01 20:00", 0.5)

with db.connect() as conn:
    for item_id, (name, kind, series, series_name, genres) in ITEMS.items():
        conn.execute("INSERT INTO items (id, name, type, series_id, series_name, genres) VALUES (?, ?, ?, ?, ?, ?)",
                     (item_id, name, kind, series, series_name, genres))
    for user_id, name in USERS.items():
        conn.execute("INSERT INTO users (id, name) VALUES (?, ?)", (user_id, name))
    conn.executemany(INSERT, plays)
    conn.commit()

print("--- when ---")



def opened(opens: tuple[int, int], closes: tuple[int, int]) -> dict[int, list[str]]:
    """The days of a year and a bit on which a review is open: {the year it tells: [its first day, its last day]}."""
    found: dict[int, list[str]] = {}
    for n in range(500):
        day = date(2026, 11, 1) + timedelta(days=n)
        year = stats.available_year(day, opens, closes)
        if year is not None:
            found.setdefault(year, [day.isoformat(), ""])[1] = day.isoformat()
    return found


check(opened(stats.YEAR_OPENS, stats.YEAR_CLOSES) == {2026: ["2026-12-15", "2026-12-31"], 2027: ["2027-12-15", "2027-12-31"]},
      "the usual days: 15 to 31 December", opened(stats.YEAR_OPENS, stats.YEAR_CLOSES))
check(opened((12, 15), (1, 10)) == {2026: ["2026-12-15", "2027-01-10"], 2027: ["2027-12-15", "2028-01-10"]},
      "over New Year: January still tells the year that has just ended", opened((12, 15), (1, 10)))
check(opened((1, 1), (1, 31)) == {2026: ["2027-01-01", "2027-01-31"], 2027: ["2028-01-01", "2028-01-31"]} and opened((12, 1), (1, 31))[2026] == ["2026-12-01", "2027-01-31"],
      "January alone, and the longest there is", [opened((1, 1), (1, 31)), opened((12, 1), (1, 31))])
check(opened((12, 24), (12, 24)) == {2026: ["2026-12-24", "2026-12-24"], 2027: ["2027-12-24", "2027-12-24"]}, "a single day")
check([stats.history_for_year(*one) for one in ((date(2026, 12, 20), (12, 31)), (date(2026, 12, 20), (1, 6)), (date(2027, 1, 3), (1, 6)), (date(2027, 6, 1), (1, 31)),
                                                 (date(2028, 12, 1), (12, 31)), (date(2028, 12, 1), (1, 6)))] == [365, 371, 371, 396, 366, 372],
      "how many days of history hold the whole year until the last day it is open, a leap year too")
check([stats.available_year(day, demo=True) for day in (date(2026, 6, 1), date(2026, 12, 31), date(2027, 1, 2), date(2027, 2, 1))] == [2026, 2026, 2026, 2027],
      "the demo has one always: in January the year before, the new one has nothing yet")
check(stats.has_year("u-c", 2026) and not stats.has_year("u-d", 2026) and not stats.has_year("u-x", 2026),
      "a year needs at least an hour")

print("--- Adam's year ---")
adam = stats.viewer_year("u-a", 2026)
check(round(adam["hours"], 2) == 10.0 and adam["plays"] == 9 and adam["titles"] == 4,
      "hours, plays and titles of the local year (the play at 00:30 on 1 January is next year's)",
      f"{adam['hours']} {adam['plays']} {adam['titles']}")
check([t["title"] for t in adam.get("top_movies", [])] == ["Dune", "Heat", "Amelie"] and adam.get("top_movies", [{}])[0].get("poster")
      and [t["title"] for t in adam.get("top_series", [])] == ["Severance"] and "/image/sev" in str(adam.get("top_series", [{}])[0].get("poster")),
      "the top films and the top shows apart (a show's many episodes would always win), a show as a whole, with posters",
      repr(adam.get("top_movies"))[:160] + " | " + repr(adam.get("top_series"))[:120])
check("top" not in adam, "no mixed top list any more")
check([g["label"] for g in adam["genres"]] == ["Sci-Fi", "Adventure", "Drama"], "the top three genres",
      repr(adam["genres"]))
check(adam["binge"] == {"title": "Severance", "episodes": 4, "day": "2026-03-10"}, "the longest binge (a local day)",
      repr(adam["binge"]))
check(adam["peak_hour"] == 21 and adam["peak"] == "evening" and adam["peak_month"] == 2,
      "the strongest hour and month", f"{adam['peak_hour']} {adam['peak']} {adam['peak_month']}")
check(adam["first"]["title"] == "Amelie" and adam["last"]["title"] == "Heat" and adam["last"]["at"].startswith("2026-12-31 23:30"),
      "the first and the last title of the year, in local time", f"{adam['first']} {adam['last']}")
check(adam["device"]["name"] == "TV" and adam["device"]["client"] == "Jellyfin Web", "the favourite device",
      repr(adam["device"]))
check(adam["rank"] == 1 and adam["above_percent"] is None, "the most active: the place, no share beside it",
      f"{adam['rank']} {adam['above_percent']}")
check(adam["firsts"] == ["Severance", "Amelie"],
      "first to watch: titles somebody else watched later (Dune and Heat others saw first), the newest first",
      repr(adam["firsts"]))
check(adam["last_year_hours"] == 3.0 and adam["music"] is None and adam["books"] is None,
      "last year's hours; no music, no books", f"{adam['last_year_hours']} {adam['music']} {adam['books']}")
check(not any(word in json.dumps(adam) for word in ("u-b", "u-c", "u-d", "Beata", "Cyril", "Dita")),
      "nothing of the other viewers but rank, share and 'first'")

print("--- the others ---")
beata, cyril = stats.viewer_year("u-b", 2026), stats.viewer_year("u-c", 2026)
check((beata["rank"], beata["above_percent"], cyril["rank"], cyril["above_percent"]) == (2, None, 3, None),
      "ranks among all viewers of the year (Dita's half hour counts), the top five without a share",
      f"{beata['rank']} {beata['above_percent']} {cyril['rank']} {cyril['above_percent']}")
check(beata["books"] == {"hours": 3.0, "title": "Hobbit"} and round(beata["hours"], 2) == 6.0,
      "books apart from the watching", repr(beata["books"]))
check(cyril["binge"] is None and cyril["last_year_hours"] is None and cyril["firsts"] == ["Heat"]
      and beata["firsts"] == ["Dune"], "a viewer with little: no binge, no last year; Cyril saw Heat first",
      f"{cyril['binge']} {cyril['last_year_hours']} {cyril['firsts']} {beata['firsts']}")
dita = stats.viewer_year("u-d", 2026)
check(dita["rank"] == 4 and dita["above_percent"] is None and dita["firsts"] == [],
      "the last viewer: no share to boast of", f"{dita['rank']} {dita['above_percent']}")

print("--- the server's year ---")
server = stats.server_year(2026)
check(round(server["hours"], 2) == 18.5 and "rank" not in server and "firsts" not in server
      and server.get("top_movies", [{}])[0].get("title") == "Dune", "the server's year: all viewers, no rank and no firsts",
      f"{server['hours']} {sorted(server)}")
# The administrator sees who played the first and the last title, who uses the favourite device most and whose the
# longest binge is (the owner, 21. 12. 2026) - names there and nowhere else; a viewer's own year names nobody.
NAMING_PARTS = ("first", "last", "device", "binge")
check(server["first"].get("who") == "Adam" and server["last"].get("who") == "Adam",
      "the server's year names who played the first and the last title", f"{server['first']} {server['last']}")
check(server["device"].get("who") == ["Adam", "Beata", "Cyril"] and server["device"].get("more") == 1,
      "and who uses the favourite device most, the rest as a count", repr(server["device"]))
check(server["binge"].get("who") == "Adam", "and whose the longest binge is", repr(server["binge"]))
rest = {key: value for key, value in server.items() if key not in NAMING_PARTS}
kept = [{k: v for k, v in server[key].items() if k != "who"} for key in NAMING_PARTS]
check(not any(name in json.dumps([rest, kept]) for name in USERS.values()), "no viewer's name anywhere else in it")
adam_year = stats.viewer_year("u-a", 2026)
check(all("who" not in (adam_year[key] or {}) for key in NAMING_PARTS),
      "a viewer's own year names nobody", f"{adam_year['first']} {adam_year['device']}")

print("--- books without a name ---")
# A book play may come without a name (NULL) or with an empty one: SQL groups the two apart, the year must still
# count both (they once fell on one key and one overwrote the other).
with db.connect() as conn:
    conn.executemany(INSERT, [
        ("nameless-1", "u-e", "Ema", "book-x", None, "AudioBook", None, "Web", "Phone", "DirectPlay",
         "2026-08-01 18:00:00", "2026-08-01 18:00:00", 3600),
        ("nameless-2", "u-e", "Ema", "book-y", "", "AudioBook", None, "Web", "Phone", "DirectPlay",
         "2026-08-02 18:00:00", "2026-08-02 18:00:00", 1800),
        ("nameless-3", "u-e", "Ema", "book", "Hobbit", "Book", None, "Web", "Phone", "DirectPlay",
         "2026-08-03 18:00:00", "2026-08-03 18:00:00", 900)])
    conn.commit()
ema_books = stats.viewer_year("u-e", 2026)["books"]
check(ema_books == {"hours": 1.75, "title": "Hobbit"}, "a book without a name still counts its hours", repr(ema_books))

print("--- titles as the rest of the app sees them ---")
# A series known by its id and by its name only (an episode the library no longer has), plays without an item's id
# and two copies of one movie: the Year makes the same titles of them as the overview's ranking (stats.title_key).


def utc(local: str) -> str:
    moment = datetime.strptime(local, "%Y-%m-%d %H:%M").replace(tzinfo=PRAGUE).astimezone(UTC)
    return moment.strftime(db.TIME_FORMAT)


def raw(key: str, user: str | None, item_id: str | None, name: str, kind: str, series: str | None, local: str,
        hours: float) -> tuple:
    return (key, user, user, item_id, name, kind, series, "Web", "TV", "DirectPlay", utc(local), utc(local),
            int(hours * 3600))


with db.connect() as conn:
    conn.execute("INSERT INTO items (id, name, type, main_id, genres) VALUES ('heat-copy', 'Heat', 'Movie', 'heat', 'Crime')")
    conn.executemany(INSERT, [
        raw("t-1", "u-t", "sev1", "Episode 1", "Episode", "Severance", "2023-03-01 20:00", 1),
        raw("t-2", "u-t", "gone-ep", "Episode 9", "Episode", "Severance", "2023-03-01 21:00", 1),
        raw("t-3", "u-t", None, "Alien", "Movie", None, "2023-04-01 20:00", 2),
        raw("t-4", "u-t", None, "Brazil", "Movie", None, "2023-04-02 20:00", 2),
        raw("t-5", "u-t", "heat", "Heat", "Movie", None, "2023-05-01 20:00", 1),
        raw("t-6", "u-t", "heat-copy", "Heat", "Movie", None, "2023-05-02 20:00", 1)])
    conn.commit()
tom = stats.viewer_year("u-t", 2023)
check({t["title"]: round(t["hours"], 2) for t in tom.get("top_movies", []) + tom.get("top_series", [])} == {"Alien": 2, "Brazil": 2, "Heat": 2, "Severance": 2}
      and tom["titles"] == 4, "one series, two nameless movies apart, two copies of a movie as one",
      f"{[(t['title'], t['hours']) for t in tom.get('top_movies', []) + tom.get('top_series', [])]} titles={tom['titles']}")
check(tom["binge"] == {"title": "Severance", "episodes": 2, "day": "2023-03-01"},
      "the binge counts the episodes of the series however a play knows it", repr(tom["binge"]))
check(next((t["poster"] for t in tom.get("top_movies", []) if t["title"] == "Alien"), "missing") is None
      and "/image/heat?" in str(next((t["poster"] for t in tom.get("top_movies", []) if t["title"] == "Heat"), "")),
      "no poster for a play without an item, the main copy's for the copies",
      repr([(t["title"], t["poster"]) for t in tom.get("top_movies", [])]))

print("--- the standing tells no number of viewers ---")
# Eleven viewers in 2024 with 11, 10 ... 1 hours and a play without a viewer (imported) of 50 hours. The top five
# learn their place, the others the share of viewers below them - never both: a place with a share would tell the
# number of viewers ("2nd, more than 50 %" = three).
with db.connect() as conn:
    conn.executemany(INSERT, [raw(f"s-{n}", f"v{n:02d}", "dune", "Dune", "Movie", None, f"2024-06-{n:02d} 20:00", 12 - n)
                              for n in range(1, 12)]
                     + [raw("s-null", None, "heat", "Heat", "Movie", None, "2024-01-02 20:00", 50),
                        raw("s-am-null", None, "amelie", "Amelie", "Movie", None, "2024-01-01 20:00", 0.5),
                        raw("s-am-2", "v02", "amelie", "Amelie", "Movie", None, "2024-02-01 20:00", 0.5),
                        raw("s-am-3", "v03", "amelie", "Amelie", "Movie", None, "2024-03-01 20:00", 0.5)])
    conn.commit()
standing = {n: stats.viewer_year(f"v{n:02d}", 2024) for n in range(1, 12)}
check([(standing[n]["rank"], standing[n]["above_percent"]) for n in (1, 2, 5)] == [(1, None), (2, None), (5, None)],
      "a play without a viewer is nobody: the first is first; the top five get their place only",
      repr([(standing[n]["rank"], standing[n]["above_percent"]) for n in (1, 2, 5)]))
check([(standing[n]["rank"], standing[n]["above_percent"]) for n in (6, 7, 10, 11)]
      == [(None, 40), (None, 30), (None, None), (None, None)],
      "the others get only the share, and 'more than' holds: 5 of 10 below is more than 40 %, not 50 %",
      repr([(standing[n]["rank"], standing[n]["above_percent"]) for n in (6, 7, 10, 11)]))
check(not any(year["rank"] and year["above_percent"] for year in standing.values()), "never a place with a share")
check("Amelie" in standing[2]["firsts"], "a play without a viewer does not take the first start from anybody",
      repr(standing[2]["firsts"]))

print("--- books by the work, a tiny last year ---")
with db.connect() as conn:
    for book_id, kind, name, title, key in (
            ("hob-1", "audiobook", "The Hobbit - 1", "The Hobbit", "the hobbit|tolkien"),
            ("hob-2", "audiobook", "The Hobbit - 2", "The Hobbit", "the hobbit|tolkien"),
            ("hob-3", "audiobook", "The Hobbit - 3", "The Hobbit", "the hobbit|tolkien"),
            ("short", "book", "Short Story", "Short Story", "short story|x")):
        conn.execute("INSERT INTO book (id, kind, name, title, author, title_key) VALUES (?, ?, ?, ?, 'Tolkien', ?)",
                     (book_id, kind, name, title, key))
    conn.executemany(INSERT, [raw(f"w-{n}", "u-w", f"hob-{n}", f"The Hobbit - {n}", "AudioBook", None,
                                  f"2026-09-0{n} 20:00", 1) for n in (1, 2, 3)]
                     + [raw("w-short", "u-w", "short", "Short Story", "Book", None, "2026-09-05 20:00", 1.5),
                        raw("w-last", "u-w", "dune", "Dune", "Movie", None, "2025-03-01 20:00", 2 / 60)])
    conn.commit()
walt = stats.viewer_year("u-w", 2026)
check(walt["books"] == {"hours": 4.5, "title": "The Hobbit"}, "the most read book is the work, not its biggest part",
      repr(walt["books"]))
check(walt["last_year_hours"] is None, "two minutes last year are no year to compare with", repr(walt["last_year_hours"]))

print("--- a big history ---")
big = [(f"big-{n}", "u-big", "Big", "dune", "Dune", "Movie", None, "Web", "TV", "DirectPlay",
        f"2026-{1 + n % 12:02d}-{1 + n % 28:02d} {n % 24:02d}:00:00", f"2026-{1 + n % 12:02d}-{1 + n % 28:02d} {n % 24:02d}:00:00",
        1800) for n in range(30_000)]
with db.connect() as conn:
    conn.executemany(INSERT, big)
    conn.commit()
started = time.monotonic()
big_year = stats.viewer_year("u-big", 2026)
elapsed = time.monotonic() - started
check(big_year["plays"] == 30_000 and elapsed < 2.0, "30 000 plays in under 2 s", f"{elapsed:.2f} s")

print("--- the server's longest binge is one viewer's ---")
# Two viewers on the same series the same day were one "binge" of the server: Xena's three episodes and Yan's two
# made five nobody watched in a row. Now it is per viewer, and the administrator sees whose it is (the owner,
# 21. 12. 2026).
with db.connect() as conn:
    conn.execute("INSERT INTO users (id, name) VALUES ('u-x', 'Xena'), ('u-y', 'Yan')")
    conn.executemany(INSERT, [raw(f"b-{n}", "u-x", f"sev{n}", f"Episode {n}", "Episode", "Severance", f"2022-05-01 {18 + n}:00", 0.75)
                              for n in (1, 2, 3)]
                     + [raw(f"b-{n}", "u-y", f"sev{n}", f"Episode {n}", "Episode", "Severance", f"2022-05-01 {14 + n}:00", 0.75)
                        for n in (4, 5)])
    conn.commit()
binge = stats.server_year(2022)["binge"]
check(binge == {"title": "Severance", "episodes": 3, "day": "2022-05-01", "who": "Xena"},
      "the server's longest binge is one viewer's, and names them", repr(binge))
check("who" not in (stats.viewer_year("u-x", 2022)["binge"] or {}), "a viewer's own binge names nobody")

print("--- a play without a viewer in the server's year ---")
# Imported plays may come without a viewer. Naming the viewers compared such a play's missing viewer with the others
# and the server's year crashed (found while adding the names, 21. 12. 2026). Nobody is named for it.
try:
    server_2024 = stats.server_year(2024)
except TypeError as error:
    server_2024 = {"first": {"error": str(error)}, "device": {}}
check(server_2024["first"].get("who") == "" and server_2024["device"].get("who") == ["v01", "v02", "v03"]
      and server_2024["device"].get("more") == 8, "a play without a viewer names nobody and breaks nothing",
      f"{server_2024['first']} {server_2024['device']}")

print("--- plays without a viewer make no binge ---")
# Imported plays without a viewer were one viewer "": the episodes of one series different people played on one day
# added up to a binge nobody watched (the review of 1.10.2). A binge is one viewer's, so such plays make none.
with db.connect() as conn:
    conn.executemany(INSERT, [raw(f"x-{n}", None, f"sev{n}", f"Episode {n}", "Episode", "Severance", f"2020-03-05 {18 + n}:00",
                                  0.75) for n in (1, 2, 3)]
                     + [raw(f"x-{n}", "u-y", f"sev{n}", f"Episode {n}", "Episode", "Severance", f"2020-04-01 {16 + n}:00", 0.75)
                        for n in (4, 5)])
    conn.commit()
binge_2020 = stats.server_year(2020)["binge"]
check(binge_2020 == {"title": "Severance", "episodes": 2, "day": "2020-04-01", "who": "Yan"},
      "plays without a viewer make no binge: the longest is Yan's two episodes", repr(binge_2020))

print("--- a viewer without a name is counted, not listed ---")
# A viewer with no row in users and no name on their plays left an empty place: "Mostly used by X, , Yan" (the review of
# 1.10.2). The favourite device names the viewers who have a name, by hours, and counts the others with the rest.
nameless = list(raw("n-1", "u-nameless", "dune", "Dune", "Movie", None, "2021-02-01 20:00", 9))
nameless[2] = ""                                                                    # no user_name
with db.connect() as conn:
    conn.executemany(INSERT, [tuple(nameless)] + [raw(f"n-{n}", f"w{n}", "dune", "Dune", "Movie", None,
                                                      f"2021-02-0{n} 20:00", 6 - n) for n in (2, 3, 4, 5)])
    conn.commit()
device_2021 = stats.server_year(2021)["device"]
check(device_2021.get("who") == ["w2", "w3", "w4"] and device_2021.get("more") == 2,
      "the favourite device lists only viewers with a name and counts the nameless one with the rest", repr(device_2021))
# A viewer gone from Jellyfin is named after their last play; two plays in the same second go by their order in the
# table, the same on SQLite and PostgreSQL (the review of 1.10.2).
gone = [list(raw(f"g-{n}", "u-gone", "dune", "Dune", "Movie", None, "2019-03-01 20:00", 1)) for n in (1, 2)]
gone[0][2], gone[1][2] = "Old name", "New name"
with db.connect() as conn:
    conn.executemany(INSERT, [tuple(row) for row in gone])
    conn.commit()
first_2019 = stats.server_year(2019)["first"]
check(first_2019.get("who") == "New name", "a gone viewer goes by the name of their last play, ties by the table's order",
      repr(first_2019))

print("--- a viewer's year is theirs ---")
# The owner asked whether any part of a viewer's year counts the whole server (21. 12. 2026). Another viewer's plays
# - more hours, an earlier first and a later last title, a longer binge of the same series the same day, music and
# books - may change only the parts that compare with the others: the place or share and the titles seen first.
adam_before = stats.viewer_year("u-a", 2026)
zora = ([raw(f"z-{n}", "u-z", "dune", "Dune", "Movie", None, f"2026-0{1 + n % 8}-0{1 + n % 9} 1{n % 10}:00", 3)
         for n in range(12)]
        + [raw(f"z-sev{n}", "u-z", f"sev{n}", f"Episode {n}", "Episode", "Severance", f"2026-03-10 0{n}:00", 0.75)
           for n in (1, 2, 3, 4, 5)]
        + [raw("z-first", "u-z", "heat", "Heat", "Movie", None, "2026-01-01 00:30", 1),
           raw("z-last", "u-z", "amelie", "Amelie", "Movie", None, "2026-12-31 23:50", 0.2),
           raw("z-song", "u-z", None, "A song", "Audio", None, "2026-05-05 10:00", 4),
           raw("z-book", "u-z", None, "A book", "Book", None, "2026-05-06 10:00", 4)])
with db.connect() as conn:
    conn.executemany(INSERT, zora)
    conn.commit()
adam_after = stats.viewer_year("u-a", 2026)
own_parts = sorted(key for key in adam_before if key not in ("rank", "above_percent", "firsts"))
changed = [key for key in own_parts if adam_before[key] != adam_after[key]]
check(not changed and adam_before["rank"] and adam_after["rank"] == adam_before["rank"] + 1,       # Zora watched more
      "a viewer's year counts only their own plays: another viewer moves only their place",
      f"changed: {changed}; rank {adam_before['rank']} -> {adam_after['rank']}; checked {own_parts}")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
