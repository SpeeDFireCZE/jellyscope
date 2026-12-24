"""Viewers: summaries by viewer, the viewer table, a viewer's detail.

Part of the statistics package (see jellyscope/stats/__init__.py)."""
from __future__ import annotations

from typing import Any

from .. import db
from ..i18n import translate as _t
from .genres import watched_genres
from .kinds import watching_only
from .periods import _bounds, transcode_condition
from .titles import extra_copies, titles_watched, watched_totals

# A summary by viewer: one row per viewer, not per name. The history keeps the name from the time of the play
# (refresh_playback_metadata does not rewrite it on purpose), so grouping by name split a renamed viewer into two
# columns - and merged two different people of the same name. The current name is in `users`; rows without
# user_id (an import without UserId) split by name, otherwise NULL would merge them into one.
#
# The query must have `FROM playback p LEFT JOIN users u ON u.id = p.user_id`. The order `VIEWER_ORDER` has no NULL
# in the key: SQLite puts it on top, PostgreSQL at the bottom, and at the LIMIT boundary each would return other
# rows.
VIEWER_NAME = "COALESCE(MAX(u.name), MAX(p.user_name))"
VIEWER_GROUP = "p.user_id, CASE WHEN p.user_id IS NULL THEN p.user_name END"
VIEWER_ORDER = "p.user_id IS NULL, p.user_id"


def top_users(days: int, limit: int = 8) -> list[dict[str, Any]]:
    return db.query_all(
        f"""
        SELECT {VIEWER_NAME}                   AS label,
               p.user_id,
               SUM(p.watched_seconds) / 3600.0 AS hours,
               COUNT(*)                        AS plays
        FROM playback p
        LEFT JOIN users u ON u.id = p.user_id
        WHERE p.started_at >= ? AND p.started_at < ?
          AND p.watched_seconds > 0
          AND p.user_name IS NOT NULL
          {watching_only("p.")}
        GROUP BY {VIEWER_GROUP}
        ORDER BY hours DESC, {VIEWER_ORDER}, label
        LIMIT ?
        """,
        (*_bounds(days), limit),
    )


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

def user_table(days: int, by_name: bool = True) -> list[dict[str, Any]]:
    """Viewers with hours, plays and the count of different titles (a movie's copy is one title, see extra_copies): every
    account of Jellyfin, and who is known only from the history - an import holds plays of an account Jellyfin no longer
    has, and such a person can lead the rankings.

    Equal hours go by the name - the viewers who watched nothing in the period all do. For an account with names hidden
    `by_name` is False: "Viewer 7, Viewer 2, Viewer 4" in the alphabet's order tells who they are.

    The plays are summed by viewer first and given to the viewers then. Joined play by play, SQLite went through the
    whole history of every viewer for a period of any length - ten times slower for the last month.
    """
    sums = {row["id"]: row for row in db.query_all(
        f"""
        SELECT user_id AS id, MAX(user_name) AS name, 0 AS is_administrator,
               SUM(watched_seconds) / 3600.0 AS hours, COUNT(*) AS plays,
               COUNT(DISTINCT item_id) AS item_count, MAX(started_at) AS last_seen,
               SUM(CASE WHEN {transcode_condition()} THEN watched_seconds ELSE 0 END) / 3600.0 AS transcoded_hours
          FROM playback
         WHERE started_at >= ? AND started_at < ? AND watched_seconds > 0 {watching_only()}
           AND user_id IS NOT NULL AND user_id <> ''
         GROUP BY user_id
        """, _bounds(days))}
    for user_id, extra in extra_copies(_bounds(days), "p.watched_seconds > 0", group_by="p.user_id").items():
        if user_id in sums:
            sums[user_id]["item_count"] -= extra
    nothing = {"hours": 0.0, "plays": 0, "item_count": 0, "last_seen": None, "transcoded_hours": 0.0}
    viewers = [{**nothing, **sums.pop(user["id"], {}), **user}
               for user in db.query_all("SELECT id, name, is_administrator FROM users")]
    return sorted([*viewers, *sums.values()],
                  key=lambda row: (-row["hours"], str(row["name"] or "") if by_name else "", row["id"]))


def user_detail(user_id: str, days: int, name_if_new: str | None = None) -> dict[str, Any]:
    """A viewer's page. {} = no such viewer. One known only from the history - an import holds plays of an account Jellyfin
    no longer has - is there under the name of their last play: the rankings and the History link to them. With
    `name_if_new` also the account's own page before the users sync knows them (a Jellyfin user signed in for the first
    time; audit 14 Dec 2026, A1-04) - their plays, if any, under that name."""
    user = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if user is None:
        name = name_if_new or db.query_value(
            "SELECT user_name FROM playback WHERE user_id = ? AND user_name IS NOT NULL ORDER BY started_at DESC, id DESC LIMIT 1",
            (user_id,), default=None)
        if name is None:
            return {}
        user = {"id": user_id, "name": name, "is_administrator": 0, "is_disabled": 0, "last_activity": None,
                "synced_at": None, "image_tag": None}
    theirs = (" AND p.user_id = ?", (user_id,))
    return {
        "user": user,
        "totals": watched_totals(days, *theirs),
        "top_items": titles_watched(days, where=theirs[0], params=theirs[1]),
        "genres": watched_genres(days, user_id=user_id),
        # The device also under its own name and with the viewer: by that the anonymising knows the label is this
        # person's device (access.DEVICE_KEYS).
        "devices": [{**r, "device_name": r["label"], "user_id": user_id,
                     # the page's word for a play without its device, in the reader's language
                     "label": _t("unknown") if r["label"] == "unknown" else r["label"]} for r in db.query_all(
            f"""
            SELECT COALESCE(device_name, 'unknown') AS label,
                   COALESCE(client, '') AS client,
                   SUM(watched_seconds) / 3600.0 AS hours
            FROM playback
            WHERE user_id = ? AND started_at >= ? AND started_at < ? AND watched_seconds > 0
            {watching_only()}
            GROUP BY COALESCE(device_name, 'unknown'), COALESCE(client, '')
            ORDER BY hours DESC, label, client
            LIMIT 10
            """,
            (user_id, *_bounds(days)),
        )],
    }
