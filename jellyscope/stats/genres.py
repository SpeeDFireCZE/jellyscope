"""The genres of movies and series: what is watched by genre, and the library by genre (the cards "Genres" and
"Genres in the library").

A title has more genres ("Drama|Mystery|Sci-Fi"), so it counts towards each of them - the sums are therefore more
than the watched time or the number of titles, and the cards say so (as the music cards do).
An episode carries its series' genres since the sync gives them to it (scanner/from_series.py); in the library a
series counts once, not once per episode.

Part of the package stats (see jellyscope/stats/__init__.py).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from .. import db
from ..i18n import translate as _t
from .kinds import KIND_BOTH, _kind_condition
from .periods import _bounds


def split_genres(genres: Any) -> list[str]:
    """The genres of a title, an album or a book as they are stored ("Rock|Pop")."""
    return [genre.strip() for genre in str(genres or "").split("|") if genre.strip()]


def _ranked(totals: Mapping[str, float], unit: str, limit: int) -> list[dict[str, Any]]:
    """The genres by their value (ties by name), the rest folded into one row "Other" with the number of genres."""
    ordered = sorted(totals.items(), key=lambda pair: (-pair[1], pair[0].casefold()))
    total = sum(totals.values())

    def entry(label: str, value: float) -> dict[str, Any]:
        return {"label": label, unit: value, "value": value, "percent": value / total * 100 if total else 0.0}

    result = [entry(genre, value) for genre, value in ordered[:limit]]
    rest = ordered[limit:]
    if rest:
        result.append({**entry(_t("Other"), sum(value for _genre, value in rest)), "genres": len(rest)})
    return result


def watched_genres(period: Any, kind: str = KIND_BOTH, user_id: str | None = None, limit: int = 8) -> list[dict[str, Any]]:
    """The hours watched by genre over the period: `{"label", "hours", "value", "percent"}`, the most watched first.

    `kind` is "both" / "movies" / "series" (music and books are no watching in any of them); `user_id` only what that
    viewer watched (their page). Splitting a title's time between its genres would look fairer, but it would be no truer:
    nobody knows how much of a movie was "action" and how much "sci-fi". The UI says out loud that a title counts more times.
    """
    who, params = (" AND p.user_id = ?", (user_id,)) if user_id is not None else ("", ())
    rows = db.query_all(
        f"""
        SELECT i.genres, SUM(p.watched_seconds) / 3600.0 AS hours
          FROM playback p
          JOIN items i ON i.id = p.item_id
         WHERE p.started_at >= ? AND p.started_at < ?
           AND p.watched_seconds > 0
           {_kind_condition(kind, "p.")}{who}
           AND i.genres IS NOT NULL AND i.genres != ''
         GROUP BY i.genres
        """,
        (*_bounds(period), *params),
    )
    totals: dict[str, float] = defaultdict(float)
    for row in rows:
        for genre in split_genres(row["genres"]):
            totals[genre] += float(row["hours"] or 0)
    return _ranked(totals, "hours", limit)


def video_library_genres(limit: int = 12) -> list[dict[str, Any]]:
    """The movies and series of the library by genre: `{"label", "titles", "value", "percent"}`.

    A movie is one title, a series is one title whatever its episodes (their genres together). Only what is in the
    library now - an archived title is not counted.
    """
    rows = db.query_all(
        """
        SELECT COALESCE(series_id, main_id, id) AS title, genres
          FROM items
         WHERE is_missing = 0 AND type IN ('Movie', 'Episode')
           AND genres IS NOT NULL AND genres != ''
         GROUP BY COALESCE(series_id, main_id, id), genres
        """
    )
    by_title: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        by_title[str(row["title"])].update(split_genres(row["genres"]))
    titles_by_genre = Counter(genre for genres in by_title.values() for genre in genres)
    return _ranked(titles_by_genre, "titles", limit)
