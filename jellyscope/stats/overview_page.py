"""The period's summary: the overview, comparing two periods, watching by day, play methods, players, the heatmap.

Part of the statistics package (see jellyscope/stats/__init__.py)."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from .. import db
from ..i18n import translate as _t
from .viewers import top_users
from .kinds import KIND_BOTH, KIND_OTHER, SERIES_TYPES, _kind_condition, watching_only, type_label
from .periods import Period, _bounds, _as_period, length_seconds, local_days, previous_period
from .growth import library_increase
from .network import bandwidth_summary
from .titles import top_items, watched_totals


# ---------------------------------------------------------------------------
# The overview (dashboard)
# ---------------------------------------------------------------------------

def overview(days: int) -> dict[str, Any]:
    """The main numbers of the chosen period (watched_totals) and the share of the time that was transcoded."""
    row = watched_totals(days)
    watched = row["watched_seconds"]
    row["transcode_share"] = (row["transcoded_seconds"] / watched * 100) if watched else 0.0
    return row


def previous_overview(days: int) -> dict[str, Any]:
    """The same numbers for the previous equally long period - for comparing.

    Without this function a stat "142 hours" would say nothing. Beside "+18 % against the previous period" it is
    information.
    """
    return overview(previous_period(days))


# ---------------------------------------------------------------------------
# Two periods side by side
# ---------------------------------------------------------------------------

def _overlap(first: Period, second: Period) -> bool:
    """Do the periods share a piece of time?

    Two overlapping periods are not "August versus December": part of the data is in both columns and the difference
    between them measures nothing. Saying it out loud is more honest than computing it and staying silent.
    """
    return first.since < second.until and second.since < first.until


def _row(label: str, fmt: str, value_a: Any, value_b: Any) -> dict[str, Any]:
    """One row of the comparison table with the difference.

    `relative` (by how many percent) is not computed for percentage values: "from 12 % to 18 %" is +6 PERCENTAGE
    POINTS, not +50 %. The second number is formally right and confusing in practice, so it is not given at all.
    """
    a = float(value_a or 0)
    b = float(value_b or 0)
    return {"label": label, "form": fmt,
            "a": value_a or 0, "b": value_b or 0,
            "difference": a - b,
            "relative": None if fmt == "percent" or not b else (a - b) / b * 100}


def _hours(seconds: Any) -> float:
    return float(seconds or 0) / 3600.0


def _daily_row(first: Period, second: Period, hours_a: float, hours_b: float) -> dict[str, Any]:
    """How much a day it is in both periods."""
    return _row(_t("Daily average"), "hours", hours_a / max(1.0, length_seconds(first) / 86400.0),
                hours_b / max(1.0, length_seconds(second) / 86400.0))


def _method_rows(first: dict[str, Any], second: dict[str, Any]) -> list[dict[str, Any]]:
    """How music and audiobooks were played (music_play_method, books_play_method) in both periods."""
    def share(method: dict[str, Any]) -> float:
        total = method["direct"] + method["transcoded"]
        return method["transcoded"] / total * 100 if total else 0.0

    return [_row(_t("Direct play"), "hours", _hours(first["direct"]), _hours(second["direct"])),
            _row(_t("Transcode"), "hours", _hours(first["transcoded"]), _hours(second["transcoded"])),
            _row(_t("Transcode share"), "percent", share(first), share(second))]


# The delivery method's role -> the label in the table. It sums by ROLE, not by the exact name: imported history
# carries values like "Transcode (v:h264 a:direct)" and with a match on the exact string they would fall through, so
# the transcode from an import would be missing from the comparison.
DELIVERY_ROLES: tuple[tuple[str, str], ...] = (
    ("good", "Direct play"),
    ("info", "Remux (direct stream)"),
    ("serious", "Transcode"),
)


# A period's hours of something with the share of its time: {key: (label, hours, percent)}.
Shares = dict[str, tuple[str, float, float]]


def _share_rows(first: Shares, second: Shares) -> list[dict[str, Any]]:
    """How much was watched in which language, or of which genre - in both periods, the most watched first.

    The rows are the UNION of both periods. A language that is only in one must show - "in December watching in
    Slovak started" is exactly the answer a person looks at the comparison for. With an intersection it would quietly
    drop out of the table.

    Beside the hours goes the share too. With periods of different length the share is the only honest number: a
    year has more hours of anything watched than August, but the ratio of Czech and English does not change by it.
    """
    rows = []
    for key in {**first, **second}:
        label, hours_a, share_a = first.get(key, ("", 0.0, 0.0))
        other_label, hours_b, share_b = second.get(key, ("", 0.0, 0.0))
        rows.append({**_row(label or other_label, "hours", hours_a, hours_b), "share_a": share_a, "share_b": share_b})
    return sorted(rows, key=lambda row: (-max(row["a"], row["b"]), row["label"]))


def _genre_shares(analysis: dict[str, Any], genres: list[dict[str, Any]]) -> Shares:
    """The genres of a period's listening or reading (`analysis` of music or books) as Shares."""
    total = sum(row["watched_seconds"] for row in analysis["rows"]) or 1
    return {row["genre"]: (row["genre"], row["seconds"] / 3600, row["seconds"] / total * 100) for row in genres}


def _language_shares(period: Period) -> Shares:
    # `langstats` only here, not at the top: stats is the lowest floor and is not to tie itself to anything high. It
    # would not make a cycle today, but the order of imports will never have to be solved because of it.
    from .. import langstats

    # No colours: the table has none, and working them out reads the whole history and library.
    return {row["code"]: (str(row["label"] or row["code"]), float(row["hours"] or 0), float(row["percent"] or 0))
            for row in langstats.watched_languages(period, {})["rows"]}


def _side_by_side(first: Period, second: Period, side_a: dict[str, Any], side_b: dict[str, Any],
                  groups: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    """The answer of a comparison - of watching, music and books, one template draws them (_compare.html). A side is the
    charts of its column: the most watched titles (`top`) and the most active people (`users`)."""
    seconds_a, seconds_b = length_seconds(first), length_seconds(second)
    return {"a": {"period": first, "days": seconds_a / 86400.0, **side_a},
            "b": {"period": second, "days": seconds_b / 86400.0, **side_b},
            "groups": groups,
            # A difference of lengths up to one percent is rounding, not a difference.
            "same_length": abs(seconds_a - seconds_b) <= max(seconds_a, seconds_b) * 0.01,
            "overlap": _overlap(first, second), **more}


def comparison(first_spec: Any, second_spec: Any) -> dict[str, Any]:
    """The same statistics for two arbitrary periods, side by side.

    "Against the previous period" the app has known for long, but a person does not choose the previous period - it
    is the window right before the chosen one. It does not answer the question "was August better than December?".

    Two things that are easy to keep quiet about here, and must not be:

    * **Periods of different length.** By the sum the longer period wins almost always. So the daily average is right
      under the sum and the page says the lengths differ.
    * **An overlap.** When the periods share a piece, part of the data is in both columns and the difference measures
      nothing.
    """
    first_period, second_period = _as_period(first_spec), _as_period(second_spec)
    overview_a, overview_b = overview(first_period), overview(second_period)
    network_a, network_b = bandwidth_summary(first_period), bandwidth_summary(second_period)

    def by_role(spec: Any) -> dict[str, float]:
        totals: dict[str, float] = {}
        for row in play_method_breakdown(spec):
            role = str(row.get("role") or "")
            totals[role] = totals.get(role, 0.0) + float(row.get("hours") or 0)
        return totals

    role_a, role_b = by_role(first_period), by_role(second_period)

    groups = [
        {
            "heading": _t("Watching"),
            "rows": [
                _row(_t("Watched"), "hours", overview_a["hours"], overview_b["hours"]),
                _daily_row(first_period, second_period, overview_a["hours"], overview_b["hours"]),
                _row(_t("Plays#starts"), "number",
                     overview_a.get("plays"), overview_b.get("plays")),
                _row(_t("Viewers"), "number",
                     overview_a.get("users"), overview_b.get("users")),
                _row(_t("Distinct titles"), "number",
                     overview_a.get("item_count"), overview_b.get("item_count")),
            ],
        },
        {
            "heading": _t("How the server delivered the content"),
            "rows": [
                _row(_t(label), "hours",
                     role_a.get(role, 0.0), role_b.get(role, 0.0))
                for role, label in DELIVERY_ROLES
            ] + [
                _row(_t("Transcode share"), "percent",
                     overview_a.get("transcode_share"),
                     overview_b.get("transcode_share")),
            ],
        },
        {
            # `area`: a group of another area (access.AREAS) - the page shows it only with that area.
            "heading": _t("Network"), "area": "network",
            "rows": [
                _row(_t("Transferred"), "bytes",
                     network_a.get("byte_count"), network_b.get("byte_count")),
                _row(_t("Peak"), "mbit",
                     network_a.get("peak_mbit"), network_b.get("peak_mbit")),
            ],
        },
    ]

    # The languages have a varying count of rows, so the group is added only when there is something to show - an empty
    # table with a heading claims nobody watched, which is other information than "we do not know the stream's
    # language".
    languages = _share_rows(_language_shares(first_period), _language_shares(second_period))
    if languages:
        groups.append({"heading": _t("Which language was watched in"), "area": "languages",
                       "rows": languages, "with_share": True})

    # The library stands on the daily snapshots, and those start only with the version that can write them. So they
    # are not there for older periods - and instead of a table of zeros it says why. "Nothing was added" and "we do
    # not know" are two different things.
    growth_a, growth_b = library_increase(first_period), library_increase(second_period)
    library_known = bool(growth_a.get("enough_data") and growth_b.get("enough_data"))
    library_backfilled = bool(growth_a.get("backfilled") or growth_b.get("backfilled"))
    if library_known:
        groups.append({
            "heading": _t("Library"), "area": "library",
            "rows": [
                _row(_t("Items added"), "number",
                     growth_a.get("item_count"), growth_b.get("item_count")),
                _row(_t("Data added"), "bytes",
                     growth_a.get("increase"), growth_b.get("increase")),
                _row(_t("Size at the end of the period"), "bytes",
                     growth_a.get("size"), growth_b.get("size")),
            ],
        })

    def side(period: Period) -> dict[str, Any]:
        return {"top": top_items(period, limit=5, kind=KIND_BOTH), "users": top_users(period, limit=5)}

    return _side_by_side(
        first_period, second_period, side(first_period), side(second_period), groups,
        # Is there anything to compare at all? Two empty periods side by side are a table of zeros and it is better to
        # say why.
        has_data=bool((overview_a.get("plays") or 0) or (overview_b.get("plays") or 0)),
        # When we know nothing about the library for some period, the page says so instead of the group quietly missing.
        library_known=library_known,
        # And when a part stands on the backfill from the items' creation dates, it says that too: the backfill
        # describes the past with today's sizes.
        library_backfilled=library_backfilled)


def others_breakdown(days: int) -> list[dict[str, Any]]:
    """What "Other" is made of - by kind, from the largest.

    Without this "Other" is a blind spot in the chart: a person sees hours, but has no way to find out what it was. It
    is used as the label under the chart and in the legend's bubble.
    """
    rows = db.query_all(
        f"""
        SELECT item_type,
               SUM(watched_seconds) / 3600.0 AS hours,
               COUNT(*)                      AS plays
        FROM playback
        WHERE started_at >= ? AND started_at < ?
          AND watched_seconds > 0
          {_kind_condition(KIND_OTHER)}
        GROUP BY item_type
        ORDER BY SUM(watched_seconds) DESC
        """,
        (*_bounds(days),),
    )
    # We merge by the label, not by the raw value: an empty string and NULL are two different groups for SQL, but one
    # and the same thing for a person - a record whose kind we do not know. Without it the unknown-type label would
    # show twice in a row under the chart with different numbers.
    merged: dict[str, dict[str, Any]] = {}
    for r in rows:
        label = type_label(r["item_type"])
        merged_row = merged.setdefault(
            label, {"item_type": r["item_type"], "label": label,
                    "hours": 0.0, "plays": 0})
        merged_row["hours"] += float(r["hours"] or 0)
        merged_row["plays"] += int(r["plays"] or 0)

    for merged_row in merged.values():
        merged_row["hours"] = round(merged_row["hours"], 2)
    return sorted(merged.values(), key=lambda p: (-p["hours"], p["label"]))


def daily_activity_split(days: int) -> list[dict[str, Any]]:
    """Watching by day split into movies and series.

    Returns one row per day with four numbers: hours and plays separately for movies and for series. The template
    makes the sum - if it were sent precomputed, the data would have to be pulled again when switching the filter.

    Why a split by the item's type and not by library: everyone names a library differently ("Movies", "Films",
    "4K"), Jellyfin reports the item's type always the same.
    """
    rows = db.query_all(
        f"""
        SELECT date(started_at, 'localtime') AS day,
               item_type,
               SUM(watched_seconds) / 3600.0 AS hours,
               COUNT(*)                      AS plays
        FROM playback
        WHERE started_at >= ? AND started_at < ?
          AND watched_seconds > 0
          {watching_only()}
        GROUP BY day, item_type
        ORDER BY day
        """,
        (*_bounds(days),),
    )

    # "other" is the third bag for everything that is neither a movie nor an episode: concerts, home videos - and above
    # all imported history we have no item in the library for yet, so we do not know the type.
    #
    # Without it such records got lost completely: the sum was computed as movies + series, so after an import into an
    # empty library the chart stayed empty, although the hours in the summary above it fit.
    kinds = ("movie", "series", "other")
    by_day: dict[str, Counter] = defaultdict(Counter)
    for row in rows:
        kind = ("movie" if row["item_type"] == "Movie"
                else "series" if row["item_type"] in SERIES_TYPES
                else "other")
        by_day[str(row["day"])][f"{kind}_hours"] += float(row["hours"] or 0)
        by_day[str(row["day"])][f"{kind}_plays"] += int(row["plays"] or 0)

    # We draw the whole calendar, so that the chart shows a day when nobody watched too - by the app's clock, as the days
    # of the rows ('localtime' in the query above).
    first_day, last_day = local_days(days)
    calendar = [first_day + timedelta(days=offset)
                for offset in range(max(1, (last_day - first_day).days + 1))]

    result = []
    for day in calendar:
        counted = by_day[day.isoformat()]
        hours = {f"{kind}_hours": round(float(counted[f"{kind}_hours"]), 2) for kind in kinds}
        plays = {f"{kind}_plays": counted[f"{kind}_plays"] for kind in kinds}
        # The sum of all three, so that "Total" in the table matches reality even when we do not know the type.
        result.append({"day": day.isoformat(), **hours, **plays,
                       "hours": round(sum(hours.values()), 2), "plays": sum(plays.values())})
    return result


def play_method_breakdown(days: int) -> list[dict[str, Any]]:
    """How much time played directly and how much had to be transcoded."""
    rows = db.query_all(
        f"""
        SELECT COALESCE(play_method, 'unknown') AS method,
               SUM(watched_seconds) / 3600.0    AS hours
        FROM playback
        WHERE started_at >= ? AND started_at < ?
          AND watched_seconds > 0
          {watching_only()}
        GROUP BY method
        ORDER BY hours DESC, method
        """,
        (*_bounds(days),),
    )
    # The labels go through `_t()`, because they are shown to the user - in the legend as well as right in the chart's
    # bar.
    labels = {
        "DirectPlay": _t("Direct play"),
        "DirectStream": _t("Remux (direct stream)"),
        "Transcode": _t("Transcode"),
        "unknown": _t("Unknown"),
    }
    # The colour by what it costs the server - not by the order in the list. These three values are not arbitrary
    # categories but a scale: direct play is no work, remuxing almost none, a transcode loads the CPU or the graphics
    # card. The chart thus says the same as the badge at a play and the amber piece at the end is a warning.
    # Exactly the same roles the badge at a play carries - see the macro `method_badge`. When they differed (an orange
    # badge, an amber chart), it looked like two different things; yet it is the same value once as a state and once
    # as a share.
    # The role is looked for by the START of the name, not by an exact match. Imported history (Playback Reporting)
    # carries more detailed values - say "Transcode (v:h264 a:direct)" - and with an exact match they would fall into
    # "muted", so they would grey out in the chart although they are a transcode.
    def _role(method: str) -> str:
        m = (method or "").strip().lower()
        if m.startswith("transcode"):
            return "serious"
        if m.startswith("directstream") or m.startswith("remux"):
            return "info"
        if m.startswith("directplay") or m.startswith("direct play"):
            return "good"
        return "muted"

    # Several transcode variants one under another would have one colour and could not be told apart. The first keeps
    # the role's orange - so that one sees at first sight it is a transcode -, the next take colours from the series
    # palette, i.e. the same one "who watches in which language" uses.
    #
    # Shades of one colour were here before and did not work: the parts tend to be a few pixels narrow and three shades
    # of brown blend on such an area.
    MORE_COLOURS = ("var(--series-5)", "var(--series-7)", "var(--series-4)",
                    "var(--series-8)", "var(--series-2)", "var(--series-6)")
    order_count: dict[str, int] = {}
    for row in rows:
        row["label"] = labels.get(row["method"], row["method"])
        row["role"] = _role(row["method"])
        order_count[row["role"]] = order_count.get(row["role"], -1) + 1
        index = order_count[row["role"]]
        if index:
            row["color"] = MORE_COLOURS[(index - 1) % len(MORE_COLOURS)]
        # The split bar chart expects the key "value" - we prepare it here, so that the template does not have to compute
        # anything.
        row["value"] = row["hours"]
    return rows


def client_breakdown(days: int, limit: int = 8) -> list[dict[str, Any]]:
    return db.query_all(
        f"""
        SELECT COALESCE(client, 'unknown') AS label,
               SUM(watched_seconds) / 3600.0 AS hours,
               COUNT(*) AS plays
        FROM playback
        WHERE started_at >= ? AND started_at < ?
          AND watched_seconds > 0
          {watching_only()}
        GROUP BY label
        ORDER BY hours DESC, label
        LIMIT ?
        """,
        (*_bounds(days), limit),
    )


def hourly_heatmap(days: int, user_id: str | None = None) -> list[list[float]]:
    """A grid of 7 days x 24 hours with the count of watched hours, of everybody or of one viewer.

    Returns a list of seven rows (Monday to Sunday), each of 24 values. A play counts whole into the hour it started
    in. A cell links to History (charts.heatmap), whose `weekday` and `hour` (play_history._history_filter) read the
    time the same way - otherwise the list would hold other plays than the ones the person just clicked.
    """
    theirs, params = (" AND user_id = ?", (user_id,)) if user_id else ("", ())
    rows = db.query_all(
        f"""
        SELECT CAST(strftime('%w', started_at, 'localtime') AS INTEGER) AS weekday,
               CAST(strftime('%H', started_at, 'localtime') AS INTEGER) AS hour,
               SUM(watched_seconds) / 3600.0 AS hours
        FROM playback
        WHERE started_at >= ? AND started_at < ?
          AND watched_seconds > 0
          {watching_only()}{theirs}
        GROUP BY weekday, hour
        """,
        (*_bounds(days), *params),
    )

    grid = [[0.0 for _ in range(24)] for _ in range(7)]
    for row in rows:
        # SQLite counts the week from Sunday (0). We want it from Monday.
        weekday = (int(row["weekday"]) + 6) % 7
        grid[weekday][int(row["hour"])] += float(row["hours"] or 0)
    return grid
