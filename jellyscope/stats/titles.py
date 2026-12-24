"""Grouping plays into titles (a series, a movie) and the most watched titles.

Part of the statistics package (see jellyscope/stats/__init__.py)."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .. import db
from .kinds import KIND_BOTH, KIND_MOVIE, KIND_SERIES, SERIES_TYPES, watching_only
from .periods import _bounds, transcode_condition


# An episode's name as the Playback Reporting plugin and some clients write it: "Series - s01e01 - Episode name".
# Such a record has neither `series_name` nor an item in the library, so the series can be told only from here -
# and without it the overviews broke it up into single episodes.
# The series ends in a visible character (the name is stripped): `.+?` tried every length against a long run of
# spaces (seconds for one name), `.*?\S` skips the lengths that end in a space.
_SERIES_FROM_NAME = re.compile(r"^(?P<series>.*?\S)\s*[-–]\s*s\d{1,3}e\d{1,4}\b", re.I)


def series_from_name(name: Any) -> str | None:
    """Pulls the series' name out of "Series - s01e01 - Episode"."""
    if not name:
        return None
    match = _SERIES_FROM_NAME.match(str(name).strip())
    if not match:
        return None
    series_name = match.group("series").strip(" -–")
    return series_name or None


def _episodes_by_name(names: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """Episode names from the library -> the id of the series they belong to.

    It serves one thing only: a history record that carries just the episode's name ("The Bells") and whose item
    the library no longer leads to can be put under the series the episode belongs to ("Game of Thrones").
    Without it the overview made a title of its own of it - a movie that does not exist.

    **Only unambiguous matches.** Episode names repeat between series ("Pilot", "Part 1"); with such a name we
    rather do not guess, because wrongly assigned history is worse than history we know is set aside.

    The keys have the prefix `episode:` so that they do not mix with series names - a series and its episode can have
    the same name. `names` = _series_names(), for the label.
    """
    by_name: dict[str, set[str]] = {}
    for row in db.query_all(
        "SELECT name, series_id FROM items WHERE series_id IS NOT NULL"
        "  AND name IS NOT NULL AND name != ''"
    ):
        name = str(row["name"]).strip().lower()
        by_name.setdefault(name, set()).add(str(row["series_id"]))
    return {f"episode:{name}": (series_id, names.get(series_id, "?"))
            for name, (series_id, *others) in by_name.items() if not others}


def _series_names() -> dict[str, str]:
    """A series' id -> its name. For the row's label."""
    return {str(r["series_id"]): str(r["name"]) for r in db.query_all(
        "SELECT series_id, MAX(series_name) AS name FROM items"
        " WHERE series_id IS NOT NULL AND series_name IS NOT NULL"
        " GROUP BY series_id")}


def extra_copies(bounds: tuple[Any, Any], condition: str, params: tuple[Any, ...] = (),
                 group_by: str | None = None) -> Any:
    """By how much `COUNT(DISTINCT item_id)` over plays overcounts titles because of movie copies.

    A movie twice in one library is one title (scanner/copies.py), but a play carries the item's id: who played
    both copies saw one title, not two. So the summaries count items as before (one pass over the plays' index,
    without joining the items) and this function says how much to subtract. It goes from the items that have
    copies - there are few - to their plays.

    `bounds` is the period's (since, until). `condition` with `params` is the rest of the filter of the summary the
    surplus is subtracted from - whole and the same as there (`p.watched_seconds > 0 AND p.user_id = ?`), the
    play has the alias `p`. CROSS JOIN, because SQLite keeps the order of the tables then: left to itself it went from
    the period's plays to their items, and a year of a busy server took longer than the summary itself.

    With `group_by` (an expression over the play) it returns a dict {value: surplus}, otherwise a number. The caller
    writes both in the code, nothing comes here from the user.
    """
    rows = db.query_all(
        f"""
        SELECT {group_by + " AS key," if group_by else ""}
               COUNT(DISTINCT p.item_id) - COUNT(DISTINCT COALESCE(i.main_id, i.id)) AS extra
          FROM items i
         CROSS JOIN playback p
         WHERE p.item_id = i.id
           AND i.id IN (SELECT id FROM items WHERE main_id IS NOT NULL UNION SELECT main_id FROM items WHERE main_id IS NOT NULL)
           AND p.started_at >= ? AND p.started_at < ? AND {condition}{watching_only("p.")}
        {"GROUP BY " + group_by if group_by else ""}
        """,  # nosec B608 - `group_by` and `condition` are the caller's constants
        (*bounds, *params))
    if group_by:
        return {r["key"]: int(r["extra"] or 0) for r in rows}
    return int(rows[0]["extra"] or 0) if rows else 0


def watched_totals(days: Any, where: str = "", params: tuple[Any, ...] = ()) -> dict[str, Any]:
    """The sums of the period's plays that meet `where` (as in titles_watched): the plays, the watched time (in seconds and
    in hours), the transcoded seconds, the viewers and the different titles - a movie's copy is one title (extra_copies)."""
    row = db.query_one(
        f"""
        SELECT COUNT(*)                            AS plays,
               COALESCE(SUM(p.watched_seconds), 0) AS watched_seconds,
               COUNT(DISTINCT p.user_id)           AS users,
               COUNT(DISTINCT p.item_id)           AS item_count,
               COALESCE(SUM(CASE WHEN {transcode_condition("p.play_method")}
                                 THEN p.watched_seconds ELSE 0 END), 0) AS transcoded_seconds
          FROM playback p
         WHERE p.started_at >= ? AND p.started_at < ?
           AND p.watched_seconds > 0
           {watching_only("p.")}{where}
        """,  # nosec B608 - `where` is the caller's constant
        (*_bounds(days), *params)) or {}
    row["hours"] = float(row["watched_seconds"]) / 3600.0
    row["item_count"] -= extra_copies(_bounds(days), "p.watched_seconds > 0" + where, params)
    return row


def title_key(row: Mapping[str, Any],
              by_name: Mapping[str, Any] | None = None) -> tuple[str, str, bool]:
    """Which group a history row belongs to: (key, label, is it a series).

    The order goes from the most reliable data to the weakest:

      1. `series_id` from the library - the only thing that does not depend on how a record was once filled in,
      2. the series' name (from the record or from the item),
      3. the series' name parsed from "Series - s01e01 - Episode",
      4. the episode of that name the library knows (see `_episodes_by_name()`),
      5. the item itself - a movie, or an episode whose series we know nothing about. A movie that is twice in
         one library has the main one's id on the secondary copy (`main_id`, scanner/copies.py): both copies
         thus fall into one group and the ranking shows one title with the plays summed.

    Points 3 and 4 are here because imported history says nothing about the series. Playback Reporting stores
    the name as "Blue - s01e17 - Calypso"; other sources only "The Bells". The overview then showed five rows of
    their own instead of one "Blue", or the episode "The Bells" as a movie beside "Game of Thrones".

    The label is the library's name where it has one, as everywhere in the library: the history keeps the name of
    the day of the play, and a series renamed in Jellyfin was called by the old one for as long as its old plays count.
    """
    by_name = by_name or {}
    if row.get("series_id"):
        return (f"series:{row['series_id']}",
                str(row.get("i_series_name") or row.get("series_name")
                    or series_from_name(row.get("item_name")) or row.get("i_name") or "?"),
                True)

    # A movie that is twice in one library carries the main copy's id; a play without any id only its name.
    item = row.get("main_id") or row.get("item_id") or row.get("existing_id") or row.get("item_name") or "?"
    itself = (f"item:{item}", str(row.get("i_name") or row.get("item_name") or "?"), False)
    if not _needs_name(row):
        return itself

    def series(series_id: str, name: Any) -> tuple[str, str, bool]:
        return f"series:{series_id}", str(by_name.get(f"series:{series_id}") or name).strip(), True

    # Below this line everything is guesswork from the name. The series the record itself names comes first: an episode
    # of another series may be called the same.
    series_name = (row.get("series_name") or row.get("i_series_name")
                   or series_from_name(row.get("item_name")))
    if series_name:
        normalized = str(series_name).strip().lower()
        # When we know the same series in the library, we use its id - otherwise it would break into two rows: one
        # made of imported history (where only the name is) and the other of our own collecting (where the id is
        # too). Exactly that showed in the overview.
        if by_name.get(normalized):
            return series(by_name[normalized], series_name)

        # A key from the name is weaker than from the id, but it still merges what belongs together. It compares
        # in lower case - "Blue" and "blue" are the same.
        return (f"name:{normalized}", str(series_name).strip(), True)

    # Then an episode of that name the library knows with its series: the record knows nothing about it and it cannot
    # be told from the name ("The Bells"). Without this the overview made a title of its own of it beside the series it
    # belongs to. See `_episodes_by_name()`.
    own_name = str(row.get("item_name") or "").strip().lower()
    from_library = by_name.get("episode:" + own_name)
    if from_library:
        return series(*from_library)

    # And one more possibility: the record's name is the series' name right away. It happens with imported history
    # that does not remember the episode, or when Jellyfin records a play at the level of the series.
    if by_name.get(own_name):
        return series(by_name[own_name], row["item_name"])
    return itself


def _needs_name(row: Mapping[str, Any]) -> bool:
    """Can only its name tell which title the play was of? No when the library knows it: by its series, or as something
    that is no episode (an episode without `series_id` is the exception - there guessing helps, we have no other way to
    assign it to the series). And no when the record itself says it is none: a film deleted years ago (an import), a TV
    channel, a home video.

    Without this barrier a movie that had the same name as an episode of another series (or as the series itself) fell
    into its group - named after that other title, the hours of both in it.
    """
    if row.get("series_id"):
        return False
    if row.get("existing_id"):
        return str(row.get("i_type") or "") == "Episode"
    return bool(row.get("series_name")) or str(row.get("kind") or "") in ("", *SERIES_TYPES)


# The columns `title_key()` builds the group from. Both queries below use them (the most watched titles and the
# transcoded files), so it is better to have them in one place than in two copies that drift apart over time.
#
# It groups by TITLE_GROUP_KEY, not by a bare `p.item_id`: a record without an item's id does not normally occur in
# Jellyscope, but if one turned up, all such rows would fall into one group and a title made of several different
# movies would come to be.
#
# RECORD_KIND is what the record says it is; NULL when nobody said it: Jellystat's backup has no kinds, its import takes
# for a film whatever names no series (importers/linking._orphan_records decides the same).
TITLE_GROUP_KEY = "COALESCE(p.item_id, p.item_name)"
RECORD_KIND = "CASE WHEN p.session_key LIKE 'import:jst:%' THEN NULL ELSE p.item_type END"
TITLE_GROUP_COLUMNS = f"""
        MAX({RECORD_KIND})         AS kind,
        MAX(p.item_id)             AS item_id,
        MAX(p.item_name)           AS item_name,
        MAX(p.series_name)         AS series_name,
        MAX(i.id)                  AS existing_id,
        MAX(i.main_id)           AS main_id,
        MAX(i.series_id)           AS series_id,
        MAX(i.series_name)         AS i_series_name,
        MAX(i.name)                AS i_name,
        MAX(i.type)                AS i_type,
        MAX(i.is_missing)          AS is_missing
"""


def series_by_name(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The map title_key() puts a record under its series by: a series' name -> its id, "episode:<name>" -> (the
    series' id, its name), "series:<id>" -> the library's name of it. Built from the rows first, then from the library
    (the Year in review uses it too).

    Empty when no row needs it (_needs_name): mostly everything played is in the library, and reading the name of its
    every episode took half of the time of the ranking on the Overview."""
    if not any(_needs_name(row) for row in rows):
        return {}
    # First we go through the rows and remember which series name belongs to which id. Only then the groups are
    # built - otherwise the same series would split by whether the record knows the id. (Each episode once: a year's
    # plays repeat it many times.)
    by_name: dict[str, Any] = {}
    for series_id, *names, item_name in dict.fromkeys(
            (str(row["series_id"]), row.get("series_name"), row.get("i_series_name"), row.get("item_name"))
            for row in rows if row.get("series_id")):
        for name in (*names, series_from_name(item_name)):
            if name:
                by_name.setdefault(str(name).strip().lower(), series_id)

    # We add the names from the library, not only from the result's rows: a series of which only an orphaned record
    # is in the period would otherwise be missing from the map and would have nothing to be assigned to.
    library = _series_names()
    for series_id, name in library.items():
        by_name.setdefault(name.strip().lower(), series_id)
        by_name[f"series:{series_id}"] = name

    # And the episode names. It solves the case where a record carries only the episode's name ("The Bells") and
    # nothing leads to the item any more - the overview would otherwise make a "movie" of its own of it beside the
    # series it belongs to.
    by_name.update(_episodes_by_name(library))
    return by_name


def _merge_titles(rows: list[dict[str, Any]], kind: str, limit: int,
                  values: dict[str, str],
                  carry: tuple[str, ...] = (),
                  hide_unsorted: bool = False,
                  copies_apart: bool = False) -> list[dict[str, Any]]:
    """Puts the rows for single items together into titles (a series = one row).

    `values` says which columns are to be summed - for the most watched titles the hours and the plays, for the
    transcoded ones the count of transcodes.

    `carry` are columns that are not summed but copied from the group's strongest episode - the codec, the
    resolution, the transcode reason. For a series they are practically the same for all episodes, so averaging
    them would bring nothing.

    `hide_unsorted` leaves out titles nothing leads to in the library **nor in the archive**. They are leftovers of
    the history whose subject cannot be found out: the record carries only "Episode 6" and every series in the
    library has such an episode, so there is no unambiguous match. Assigning them blindly would mean crediting the
    watching to someone else's series.

    In the ranking of the most watched such a row says nothing - it cannot be clicked and poses as a movie that
    does not exist. How many there were is returned in `_hidden`, so that the page can say it out loud; the watched
    time is not lost anywhere by it, History keeps showing it.

    `copies_apart` keeps every copy of a movie as a row of its own with its own link (otherwise a movie twice in one
    library is one title, see title_key). For lists that talk about files - which one is transcoded, which one is
    in poor quality: there that file is to show.

    It merges in Python, not in SQL: the group's key can fall back to parsing the name ("Series - s01e01 -
    Episode") and that cannot be written understandably in SQL in either of the two databases.
    """
    by_name = series_by_name(rows)
    groups: dict[str, dict[str, Any]] = {}

    for row in rows:
        if copies_apart and row.get("main_id"):
            row = {**row, "main_id": None}
        key, label, is_series = title_key(row, by_name)

        if kind == KIND_MOVIE and is_series:
            continue
        if kind == KIND_SERIES and not is_series:
            continue

        group = groups.get(key)
        if group is None:
            group = {"group_key": key, "label": label, "is_series": is_series,
                     "_representatives": [], "_strongest": (-1.0, {})}
            for target in values:
                group[target] = 0.0
            groups[key] = group
        elif is_series and len(label) < len(group["label"]):
            # The shorter label is the more general one ("Blue" vs. "Blue - s01e17 - Calypso"), and we speak of a
            # series by its name.
            group["label"] = label

        weight = float(row.get(next(iter(values.values()))) or 0)
        for target, source in values.items():
            group[target] += float(row.get(source) or 0)
        if weight > group["_strongest"][0]:
            group["_strongest"] = (weight, row)

        # A representative for the link. An **archived** item is taken too, i.e. one that was in the library and is
        # no longer in Jellyfin: the watching really happened, the detail opens and shows the title is in the
        # archive. A live one comes first, hence the first number (0/1).
        #
        # Without the archive a movie you once watched and have deleted since would fall among the "unsorted" and
        # `hide_unsorted` would throw it out - a valid statistic would vanish, not waste.
        if row.get("existing_id"):
            group["_representatives"].append(
                (1 if row.get("is_missing") else 0,
                 -weight,
                 # A movie's copy links to the main copy - that one represents the record.
                 str(row.get("main_id") or row["existing_id"])))

    order_key = next(iter(values))
    ordered = sorted(groups.values(), key=lambda r: (-r[order_key], r["label"].casefold(), r["group_key"]))

    # The link is built only here, so an "unsorted" one is known only after it. That is why it is cut to `limit`
    # only at the end - otherwise hidden rows would take room from those that are to show.
    for group in ordered:
        _, strongest = group.pop("_strongest")
        for column in carry:
            group[column] = strongest.get(column)

        # The link of a series follows **the group's key**, not the strongest record: a record assigned to the series
        # by its name does not carry `series_id`, and the link came out to its own item - the label said one thing and
        # the link led elsewhere (a reported bug). Even when no record leads to a live item any more, the series itself
        # may still be in the library.
        #
        # Otherwise to the live item (0 < 1) that was watched the most (the weight is negative, so a plain ascending
        # sort gives the largest first). A title nothing at all is left of in the library stays without a link - a link
        # to a 404 error page is worse than none.
        representatives = sorted(group.pop("_representatives"))
        key = str(group["group_key"])
        group["detail_url"] = (f"/series/{key.removeprefix('series:')}" if key.startswith("series:")
                               else f"/item/{representatives[0][-1]}" if representatives else None)

    if not hide_unsorted:
        return ordered[:limit]

    placed = [s for s in ordered if s["detail_url"]]

    # When hiding would leave nothing at all, nothing is hidden. It happens in one situation only, but an important
    # one: the history is imported BEFORE the app connects to Jellyfin. The library is empty then, so no title has
    # a counterpart - and after the import one would stare at an empty ranking and think nothing was imported. As
    # soon as the sync runs, the titles link up and hiding starts making sense by itself.
    if not placed:
        return ordered[:limit]

    hidden = len(ordered) - len(placed)
    result = placed[:limit]
    if result:
        result[0]["_hidden"] = hidden
    return result


def titles_watched(days: Any, limit: int = 10, kind: str = KIND_BOTH, where: str = "", params: tuple[Any, ...] = (),
                   hide_unsorted: bool = False) -> list[dict[str, Any]]:
    """The most watched titles of the plays that meet `where` (a piece of SQL over the play `p` from the code, " AND
    ..." with its `params`): the viewer's page and a library's Activity ask for theirs, top_items() for everybody's.

    One rule of what one title is for all of them (title_key): the pages used to group by the series' name of the
    history or by the item - a series renamed in Jellyfin was two titles there, two series of one name one, and a
    movie's two copies two.
    """
    rows = db.query_all(
        f"""
        SELECT {TITLE_GROUP_COLUMNS},
               SUM(p.watched_seconds) AS seconds,
               COUNT(*)               AS plays
        FROM playback p
   LEFT JOIN items i ON i.id = p.item_id
       WHERE p.started_at >= ? AND p.started_at < ?
       {watching_only("p.")}
         AND p.watched_seconds > 0{where}
    GROUP BY {TITLE_GROUP_KEY}
        """,  # nosec B608 - `where` is the caller's constant
        (*_bounds(days), *params),
    )

    titles = _merge_titles(rows, kind, limit,
                           {"seconds": "seconds", "plays": "plays"},
                           hide_unsorted=hide_unsorted)
    for title in titles:
        title["hours"] = title["seconds"] / 3600.0
        title["plays"] = int(title["plays"])
    return titles


def top_items(days: int, limit: int = 10,
              kind: str = KIND_BOTH) -> list[dict[str, Any]]:
    """The most watched titles. Episodes of the same series are summed.

    `kind` is "both" / "movies" / "series" - the same three choices as with watching by day, so that one does not
    have to learn two different controls.

    How a series is told and where the link leads is described by `title_key()` and `_merge_titles()`.
    """
    return titles_watched(days, limit, kind, hide_unsorted=True)
