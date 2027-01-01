"""The Year in review: a viewer's year and the server's year, the data of the story (web/users.py, year.html).

It is open between two days the administrator sets, in December of its year and in January after it (15 to 31 December
unless they say otherwise; the demo always), and counts the whole year, or what there is of it. Its days, hours and
months are the server's local ones (formatting.zone()); the history is stored in UTC. The watching is the same
as elsewhere - movies and series, music and books apart (their own short numbers) - and so are its titles
(stats.title_key: a series however a play knows it, the copies of a movie as one, a book as its work).

Of the other viewers a viewer's year holds only their place (the top TOP_RANKS) or the share of viewers with less
(the rest) - never both, which would give away how many viewers there are - and the titles the viewer saw first.
Never an id, a name, a picture or the number of viewers.

Part of the package stats (see jellyscope/stats/__init__.py).
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from typing import Any

from .. import db, formatting
from .books_listening import work_key
from .genres import split_genres
from .kinds import only_books, only_music, watching_only
from .periods import Period, _bounds, period_between
from .shared import local_fast
from .titles import RECORD_KIND, TITLE_GROUP_COLUMNS, TITLE_GROUP_KEY, series_by_name, title_key

# The days the review is open unless the administrator sets others, both included: (month, day).
YEAR_OPENS = (12, 15)
YEAR_CLOSES = (12, 31)
MIN_HOURS = 1.0                 # a year with less watching is no year to review (nor to compare with)
TOP_TITLES = 5
TOP_GENRES = 3
MAX_FIRSTS = 3
TOP_RANKS = 5                   # the places told; below them only the share of viewers with less
SAMPLE = 500                    # plays summed first when asking whether a year has MIN_HOURS
WHO_AT_MOST = 3                 # viewers named at the server's favourite device; the rest is a count
POSTER_WIDTH = 300
# The parts of the day by the strongest hour (the hours outside them are the night).
PARTS_OF_DAY = ((5, 11, "morning"), (12, 17, "afternoon"), (18, 21, "evening"))

# One row per play, with the columns title_key() builds a title from; `{who}` narrows it to one viewer.
_ROWS = f"""
    SELECT p.user_id, p.item_id, p.item_name, {RECORD_KIND} AS kind, p.series_name, p.started_at, p.watched_seconds,
           p.device_name, p.client, i.id AS existing_id, i.main_id, i.series_id, i.series_name AS i_series_name,
           i.name AS i_name, i.type AS i_type, i.genres
      FROM playback p
      LEFT JOIN items i ON i.id = p.item_id
     WHERE p.started_at >= ? AND p.started_at < ? AND p.watched_seconds > 0 {watching_only("p.")} {{who}}
     ORDER BY p.started_at, p.id
"""


def available_year(today: date, opens: tuple[int, int] = YEAR_OPENS, closes: tuple[int, int] = YEAR_CLOSES,
                   demo: bool = False) -> int | None:
    """The year whose review is open today, None outside the days from `opens` to `closes` (the demo is always inside)."""
    def place(month: int, day: int) -> tuple[int, int]:
        return month % 12, day                                  # December, January, and every other month behind them
    inside = place(*opens) <= place(today.month, today.day) <= place(*closes)
    return _told_year(today) if demo or inside else None


def _told_year(today: date) -> int:
    """December tells the year that is ending, January the one that has just ended - so a window over New Year goes on
    telling the same one, and the demo does not fall to a year with nothing in it yet."""
    return today.year - (today.month == 1)


def history_for_year(today: date, closes: tuple[int, int]) -> int:
    """How many days of history hold the whole told year until the last day its review is open. A history cleared sooner
    (purge.retention_days) loses the year's first days while it is open - in January one more every night."""
    year = _told_year(today)
    return (date(year + (closes[0] == 1), *closes) - date(year, 1, 1)).days + 1


def year_period(year: int) -> Period:
    """The whole year in the server's local time (1 January 00:00 to 1 January of the next year)."""
    period = period_between(f"{year}-01-01", f"{year}-12-31")
    if period is None:                  # only for a year outside the history's bounds
        raise ValueError(f"no period for the year {year}")
    return period


def _who(user_id: str | None) -> tuple[str, tuple[str, ...]]:
    """The condition narrowing the plays to one viewer (none for the whole server) and its parameter."""
    return (" AND p.user_id = ?", (user_id,)) if user_id else ("", ())


def _seconds(user_id: str | None, year: int) -> float:
    """The seconds watched in the year by the viewer (by every viewer for None)."""
    who, params = _who(user_id)
    return float(db.query_value(
        f"SELECT COALESCE(SUM(p.watched_seconds), 0) FROM playback p WHERE p.started_at >= ? AND p.started_at < ?"
        f" AND p.watched_seconds > 0 {watching_only('p.')} {who}",
        (*_bounds(year_period(year)), *params), default=0) or 0)


def _has_hours(user_id: str | None, year: int) -> bool:
    """At least MIN_HOURS watched in the year - first over SAMPLE plays (on a server in use that is enough), the whole
    sum only when they fall short. False for a year the history cannot hold (a test date far ahead)."""
    try:
        bounds = _bounds(year_period(year))
    except ValueError:
        return False
    who, params = _who(user_id)
    first = float(db.query_value(
        f"SELECT COALESCE(SUM(first_plays.seconds), 0) FROM (SELECT p.watched_seconds AS seconds FROM playback p"
        f" WHERE p.started_at >= ? AND p.started_at < ? AND p.watched_seconds > 0 {watching_only('p.')} {who}"
        f" LIMIT {SAMPLE}) first_plays", (*bounds, *params), default=0) or 0)
    return first >= MIN_HOURS * 3600 or _seconds(user_id, year) >= MIN_HOURS * 3600


def has_year(user_id: str, year: int) -> bool:
    """Did the viewer watch at least MIN_HOURS in the year?"""
    return _has_hours(user_id, year)


def server_has_year(year: int) -> bool:
    """Did the server's viewers watch at least MIN_HOURS in the year? (Not the whole review.)"""
    return _has_hours(None, year)


def _poster_owner(key: str, row: Mapping[str, Any]) -> str | None:
    """Whose poster stands for the title: the series', the main copy's, the item's; None for a play without an item."""
    if key.startswith("series:"):
        return key.removeprefix("series:")
    if row.get("existing_id"):
        return str(row.get("main_id") or row["existing_id"])
    return str(row["item_id"]) if row.get("item_id") else None


def _part_of_day(hour: int) -> str:
    return next((name for start, end, name in PARTS_OF_DAY if start <= hour <= end), "night")


def _best(values: Mapping[Any, float]) -> Any:
    """The key with the most; a tie goes to the smallest key (the earlier hour, month or day)."""
    return min(values, key=lambda key: (-values[key], key)) if values else None


def _summary(rows: list[dict[str, Any]], who: bool = False) -> dict[str, Any]:
    """Everything the story shows of one year's watching (a viewer's or the server's). `who` names the viewers behind
    the first and the last title, the longest binge and the favourite device - for the server's year, its
    administrator's (see _name_who)."""
    by_name = series_by_name(rows)
    zone = formatting.zone()
    by_title: dict[str, float] = defaultdict(float)
    names: dict[str, str] = {}
    owners: dict[str, str | None] = {}
    shows: set[str] = set()                                         # the titles that are series
    films: set[str] = set()                                         # and films: a TV channel or a home video is neither
    genres: dict[str, str] = {}
    episodes: dict[tuple[str, str, str], set[str]] = defaultdict(set)    # (local day, series, viewer) -> episodes played
    hours_of_day: dict[int, float] = defaultdict(float)
    months: dict[int, float] = defaultdict(float)
    devices: dict[str, float] = defaultdict(float)
    clients: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    viewers: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))  # device -> viewer -> seconds
    first = last = None                                     # (title, local time, viewer) of the first and last play
    for row in rows:
        key, name, is_series = title_key(row, by_name)
        if is_series:
            shows.add(key)
        elif (row["i_type"] or row["kind"] or "Movie") == "Movie":
            films.add(key)
        seconds, moment = float(row["watched_seconds"] or 0), local_fast(str(row["started_at"])[:19], zone)
        viewer = row["user_id"] or ""                               # "" = an imported play without a viewer
        by_title[key] += seconds
        names.setdefault(key, name)
        owners.setdefault(key, _poster_owner(key, row))
        if row["genres"] and key not in genres:
            genres[key] = row["genres"]
        if is_series and viewer:                    # without a viewer nobody is known to have watched them in a row
            episodes[(moment.date().isoformat(), key, viewer)].add(str(row["item_id"] or row["item_name"]))
        hours_of_day[moment.hour] += seconds
        months[moment.month] += seconds
        if row["device_name"]:
            devices[row["device_name"]] += seconds
            clients[row["device_name"]][row["client"] or ""] += seconds
            viewers[row["device_name"]][viewer] += seconds
        first, last = first or (key, moment, viewer), (key, moment, viewer)
    total = sum(by_title.values())
    # Films and shows apart: a show adds up the hours of all its episodes and would always win a mixed list.
    binge, binger = _binge(episodes, names)
    summary = {"hours": total / 3600, "plays": len(rows), "titles": len(by_title),
               "top_movies": _top(films, by_title, names, owners), "top_series": _top(shows, by_title, names, owners),
               "genres": _genres(by_title, genres, total),
               "binge": binge, **_when(hours_of_day, months),
               "first": _moment(first, names), "last": _moment(last, names),
               "device": _device(devices, clients)}
    if who:
        _name_who(summary, first, last, viewers, binger)
    return summary


def _top(keys: set[str], by_title: dict[str, float], names: dict[str, str], owners: dict[str, str | None]) -> list[dict[str, Any]]:
    ordered = sorted(keys, key=lambda key: (-by_title[key], names[key].casefold(), key))[:TOP_TITLES]
    return [{"title": names[key], "hours": by_title[key] / 3600,
             "poster": f"/image/{owners[key]}?kind=Primary&w={POSTER_WIDTH}" if owners[key] else None}
            for key in ordered]


def _genres(by_title: dict[str, float], genres: dict[str, str], total: float) -> list[dict[str, Any]]:
    """The top genres with the share of the watched time spent on titles of each (a title counts in each genre)."""
    hours: dict[str, float] = defaultdict(float)
    for key, text in genres.items():
        for genre in split_genres(text):
            hours[genre] += by_title[key]
    ordered = sorted(hours, key=lambda genre: (-hours[genre], genre.casefold()))[:TOP_GENRES]
    return [{"label": genre, "percent": min(100.0, hours[genre] / total * 100) if total else 0.0} for genre in ordered]


def _binge(episodes: dict[tuple[str, str, str], set[str]], names: dict[str, str]) -> tuple[dict[str, Any] | None, str]:
    """The most different episodes of one series on one local day by one viewer - at least two (one episode is no
    binge); a tie goes to the earlier day. Returns it and its viewer.

    By one viewer: on the server two viewers on one series the same day were one binge, made of episodes nobody watched
    in a row (the owner, 21. 12. 2026). Plays without a viewer (imported) make none (_summary): they would be one
    viewer again (the review of 1.10.2).
    """
    counts = {day_series_viewer: len(items) for day_series_viewer, items in episodes.items() if len(items) >= 2}
    best = _best(counts)
    if best is None:
        return None, ""
    day, key, viewer = best
    return {"title": names[key], "episodes": counts[best], "day": day}, viewer


def _when(hours_of_day: dict[int, float], months: dict[int, float]) -> dict[str, Any]:
    hour = _best(hours_of_day)
    return {"peak_hour": hour, "peak": _part_of_day(hour) if hour is not None else None, "peak_month": _best(months)}


def _moment(play: tuple[str, Any, str] | None, names: dict[str, str]) -> dict[str, Any] | None:
    return {"title": names[play[0]], "at": play[1].strftime("%Y-%m-%d %H:%M")} if play else None


def _viewer_names(ids: set[str]) -> dict[str, str]:
    """Viewers' names as the Users page has them; a viewer gone from Jellyfin by the name of their last play. A play
    without a viewer ("") has no name."""
    viewers = sorted(viewer for viewer in ids if viewer)
    names = {row["id"]: row["name"] for row in db.query_all_in("SELECT id, name FROM users WHERE id IN ({})", viewers)
             if row["name"]}
    missing = [viewer for viewer in viewers if viewer not in names]
    for row in db.query_all_in("SELECT user_id, user_name FROM playback WHERE user_id IN ({}) ORDER BY started_at, id",
                               missing):
        if row["user_name"]:
            names[row["user_id"]] = row["user_name"]
    return names


def _name_who(summary: dict[str, Any], first: tuple[str, Any, str] | None, last: tuple[str, Any, str] | None,
              viewers: dict[str, dict[str, float]], binger: str) -> None:
    """Who played the first and the last title and whose the longest binge is (`who`), and who uses the favourite
    device most (`who`: up to WHO_AT_MOST names by hours, `more`: the rest as a count; a viewer without a name is
    one of the rest, not an empty place - the review of 1.10.2) - the administrator may see it (the owner,
    21. 12. 2026). Only in the server's year: a viewer's year holds only their own plays, so it would name nobody but
    them."""
    device = summary["device"]
    on_device = viewers[device["name"]] if device else {}            # viewer -> seconds on the favourite device
    ranked = sorted((viewer for viewer in on_device if viewer), key=lambda viewer: (-on_device[viewer], viewer))
    names = _viewer_names({play[2] for play in (first, last) if play} | set(ranked) | {binger})
    for key, play in (("first", first), ("last", last)):
        if play:
            summary[key]["who"] = names.get(play[2], "")
    if summary["binge"] and binger:
        summary["binge"]["who"] = names.get(binger, "")
    if device:
        device["who"] = [names[viewer] for viewer in ranked if viewer in names][:WHO_AT_MOST]
        device["more"] = len(ranked) - len(device["who"])


def _device(devices: dict[str, float], clients: dict[str, dict[str, float]]) -> dict[str, Any] | None:
    name = _best(devices)
    if name is None:
        return None
    return {"name": name, "client": _best(clients[name]) or "", "hours": devices[name] / 3600}


def _heaviest(seconds: Mapping[str, float], labels: Mapping[str, str]) -> dict[str, Any] | None:
    """The hours of all and the label of the most played key that has one; None when nothing was played."""
    total = sum(seconds.values())
    if not total:
        return None
    best = _best({key: value for key, value in seconds.items() if labels.get(key)})
    return {"hours": total / 3600, "name": labels[best] if best is not None else ""}


def _music(user_id: str | None, year: int) -> dict[str, Any] | None:
    """The music of the year: the hours and the most played artist."""
    who, params = _who(user_id)
    rows = db.query_all(
        f"SELECT COALESCE(t.artist, '') AS artist, SUM(p.watched_seconds) AS seconds FROM playback p"
        f" LEFT JOIN music_track t ON t.id = p.item_id WHERE p.started_at >= ? AND p.started_at < ?"
        f" AND p.watched_seconds > 0 {only_music('p.')} {who} GROUP BY COALESCE(t.artist, '')",
        (*_bounds(year_period(year)), *params))
    seconds: dict[str, float] = defaultdict(float)
    for row in rows:
        seconds[str(row["artist"] or "")] += float(row["seconds"] or 0)
    found = _heaviest(seconds, {artist: artist for artist in seconds})
    return {"hours": found["hours"], "artist": found["name"]} if found else None


def _books(user_id: str | None, year: int) -> dict[str, Any] | None:
    """The books of the year: the hours and the most read work - the parts of an audiobook are one work
    (books_listening.work_key), named by the work's title; a book the sync does not know yet is its own work."""
    who, params = _who(user_id)
    rows = db.query_all(
        f"SELECT MAX(p.item_id) AS item_id, MAX(p.item_name) AS item_name, MAX(p.item_type) AS item_type,"
        f" MAX(b.kind) AS kind, MAX(b.title_key) AS title_key, MAX(b.title) AS title,"
        f" SUM(p.watched_seconds) AS seconds FROM playback p LEFT JOIN book b ON b.id = p.item_id"
        f" WHERE p.started_at >= ? AND p.started_at < ? AND p.watched_seconds > 0 {only_books('p.')} {who}"
        f" GROUP BY COALESCE(p.item_id, p.item_name)",
        (*_bounds(year_period(year)), *params))
    seconds: dict[str, float] = defaultdict(float)
    labels: dict[str, str] = {}
    for row in rows:
        key = work_key(row["kind"] or row["item_type"], row["title_key"],
                       row["item_id"] or f"name:{row['item_name'] or ''}")
        seconds[key] += float(row["seconds"] or 0)
        if not labels.get(key):
            labels[key] = str(row["title"] or row["item_name"] or "")
    found = _heaviest(seconds, labels)
    return {"hours": found["hours"], "title": found["name"]} if found else None


def _last_year(user_id: str | None, year: int) -> float | None:
    """Last year's hours - None under MIN_HOURS (two minutes would make "89900 % more than last year")."""
    seconds = _seconds(user_id, year - 1)
    return seconds / 3600 if seconds >= MIN_HOURS * 3600 else None


def _standing(user_id: str, year: int) -> tuple[int | None, int | None]:
    """(the place, the share of the others who watched less) - never both.

    The top TOP_RANKS learn their place (a tie shares it), the others the share, in the tens strictly below it
    ("more than 40 %" for exactly a half, None for 10 % and less). A place with a share would tell how many viewers
    there are ("2nd, more than 50 %" = three of them). Plays without a viewer (imported) are nobody's."""
    rows = db.query_all(
        f"SELECT p.user_id, SUM(p.watched_seconds) AS seconds FROM playback p WHERE p.started_at >= ?"
        f" AND p.started_at < ? AND p.watched_seconds > 0 AND p.user_id IS NOT NULL AND p.user_id <> ''"
        f" {watching_only('p.')} GROUP BY p.user_id",
        _bounds(year_period(year)))
    totals = {str(row["user_id"]): float(row["seconds"] or 0) for row in rows}
    own = totals.pop(str(user_id), 0.0)
    rank = 1 + sum(1 for seconds in totals.values() if seconds > own)
    if rank <= TOP_RANKS:
        return rank, None
    below = sum(1 for seconds in totals.values() if seconds < own)
    tens = -(-10 * below // len(totals)) - 1        # whole tens strictly below the share: 5 of 10 -> 4
    return None, (tens * 10 if tens > 0 else None)


def _firsts(user_id: str, year: int) -> list[str]:
    """The titles the viewer started first of all viewers this year and somebody else watched too - the newest
    first."""
    rows = db.query_all(
        f"""SELECT p.user_id, MIN(p.started_at) AS started_at, {TITLE_GROUP_COLUMNS}
              FROM playback p LEFT JOIN items i ON i.id = p.item_id
             WHERE p.started_at >= ? AND p.started_at < ? AND p.watched_seconds > 0
               AND p.user_id IS NOT NULL AND p.user_id <> '' {watching_only('p.')}
             GROUP BY p.user_id, {TITLE_GROUP_KEY}""",
        _bounds(year_period(year)))
    by_name = series_by_name(rows)
    earliest: dict[str, dict[str, str]] = defaultdict(dict)     # title -> viewer -> their first start
    names: dict[str, str] = {}
    for row in rows:
        key, name, _is_series = title_key(row, by_name)
        viewer, started = str(row["user_id"]), str(row["started_at"])
        if viewer not in earliest[key] or started < earliest[key][viewer]:
            earliest[key][viewer] = started
        names.setdefault(key, name)
    own = str(user_id)
    firsts: list[tuple[str, str]] = []
    for key, starts in earliest.items():
        others = [started for viewer, started in starts.items() if viewer != own]
        if own in starts and others and starts[own] < min(others):
            firsts.append((starts[own], key))
    return [names[key] for _started, key in sorted(firsts, reverse=True)[:MAX_FIRSTS]]


def year_subject(user_id: str) -> dict[str, Any]:
    """Whose year it is: the viewer's row `{"id", "name", "is_administrator", "is_disabled"}` - the columns tell the
    page's anonymiser it is a viewer (access._is_viewer), so an account with names hidden gets "Viewer N"."""
    row = db.query_one("SELECT id, name, is_administrator, is_disabled FROM users WHERE id = ?", (user_id,))
    if row:
        return dict(row)
    name = db.query_value("SELECT user_name FROM playback WHERE user_id = ? ORDER BY started_at DESC LIMIT 1",
                          (user_id,), default=None)
    return {"id": user_id, "name": name or "", "is_administrator": 0, "is_disabled": 0}


def viewer_year(user_id: str, year: int) -> dict[str, Any]:
    """A viewer's year: the summary of their watching, music and books, last year's hours, their place or share and
    the titles they saw first."""
    rows = db.query_all(_ROWS.format(who="AND p.user_id = ?"), (*_bounds(year_period(year)), user_id))
    rank, above = _standing(user_id, year)
    return {**_summary(rows), "music": _music(user_id, year), "books": _books(user_id, year),
            "last_year_hours": _last_year(user_id, year), "rank": rank, "above_percent": above,
            "firsts": _firsts(user_id, year)}


def server_year(year: int) -> dict[str, Any]:
    """The server's year: the same summary over every viewer, with no place nor firsts. It is its administrator's, so
    it names who played the first and the last title, whose the longest binge is and who uses the favourite device
    most - nothing else."""
    rows = db.query_all(_ROWS.format(who=""), _bounds(year_period(year)))
    return {**_summary(rows, who=True), "music": _music(None, year), "books": _books(None, year),
            "last_year_hours": _last_year(None, year)}
