"""The page of Seerr's newest requests for the live card "Latest requests".

The table `seerr_request` is filled by the sync (every hour by default), so the card used to lag: a request made a
minute ago was missing, and one approved meanwhile still said "waiting" while "Waiting for approval" next to it
already knew better. Now the card reads one page of the newest requests straight from Seerr. This file reads that
page (`read_page`) and turns it into rows; now.py loads it together with the pending requests under one entry of
the one-minute cache (`now.latest_requests`), every request waiting at most LIVE_TIMEOUT (3 s), and has the names and
poster paths of titles the table does not know yet looked up once for both cards (`live._add_titles`). Nothing is
stored: the sync stays the only writer.

The rows have the shape of the table's rows (`sync.request_row`), with the stored title and the requester as a
Jellyscope viewer (`user_id`, `user_name`, as stats.seerr_events gives them); stats.seerr_with_live lays them over
the period's stored requests. A Seerr that does not answer: `available: False`, and the card shows the stored
requests.
"""
from __future__ import annotations

import asyncio
from typing import Any

from .. import db
from ..jellyfin import id_without_dashes
from ..services import integer
from .client import SeerrClient
from .sync import CONCURRENT, _page_rows, another_title, settle_seasons, settled, unsettled

# One request for as many as the card shows at most (cards_seerr.ROWS, insights.INSIGHT_ROWS) - guarded by
# tests/test_seerr_cards.py.
PAGE_SIZE = 100


def empty() -> dict[str, Any]:
    """The card's state before (or without) an answer."""
    return {"available": False, "error": "", "requests": [], "seen": frozenset(), "span_from": None}


def _rows(records: list[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The page's records as rows of the table, the newest first: the stored title, the requester as a viewer.

    A broken record is skipped, as the sync skips it (sync._page_rows). The title only from the table by the
    request's id, as for the pending card - the rest is looked up in Seerr (live._add_titles).

    The second list are the rows whose state only Seerr can settle (sync.unsettled): what the last sync found out about
    the seasons asked for holds as long as the request is still in the state it was in then.
    """
    rows = _page_rows(records)
    stored = {r["id"]: dict(r) for r in db.query_all_in(
        "SELECT id, media_type, tmdb_id, title, status, media_status FROM seerr_request WHERE id IN ({})", [r["id"] for r in rows])}
    viewers = {id_without_dashes(r["id"]): (str(r["id"]), str(r["name"])) for r in db.query_all("SELECT id, name FROM users")}
    to_settle = []
    for row in rows:
        known = stored.get(row["id"])
        known = None if known is None or another_title(known, row) else known
        row["title"] = known["title"] if known else ""
        row["deleted_at"] = None
        row["user_id"], row["user_name"] = viewers.get(row["requester_jellyfin_id"]) or ("", row["requester_name"])
        if unsettled(row):
            if verdict := settled(known, row):
                row["media_status"] = verdict
            else:
                to_settle.append(row)
    return sorted(rows, key=lambda r: (r["created_at"], r["id"]), reverse=True), to_settle


def _span_from(ids: list[int], full: bool) -> int | None:
    """The lowest request id the page speaks for: a stored request from it on that the page lacks is gone from Seerr.

    A page with fewer requests than asked for holds them all (0). A full page holds the newest ones, so it speaks
    from its lowest id on - but only when the ids really come from the highest down: a Seerr that sent another
    order would otherwise make "deleted" of requests it simply did not send. Unknown = None (nothing is gone).
    """
    if not full:
        return 0
    return min(ids) if ids and all(a > b for a, b in zip(ids, ids[1:], strict=False)) else None


async def read_page(client: SeerrClient) -> dict[str, Any]:
    """One page of the newest requests (`filter=all`, the newest first) as the card's state, the titles the table
    does not know yet still empty (live.py looks them up for both live cards at once).

    `requests` = rows in the shape of the table's rows, the newest first; `seen` = the ids the page held (a broken
    record too); `span_from` = from which id on the page holds every request (see _span_from). Raises SeerrError.
    """
    answer = await client.requests_page(0, PAGE_SIZE, "all", newest_first=True)
    records = answer.get("results")
    records = records if isinstance(records, list) else []
    ids = [number for r in records if isinstance(r, dict) and (number := integer(r.get("id"), None)) is not None]
    # Queries to the database are blocking work - in a thread, so the web runs meanwhile.
    rows, to_settle = await asyncio.to_thread(_rows, records)
    # Approved since the last sync, or at once: one, two. The page waits for it, so one round of questions at most.
    await settle_seasons(client, to_settle[:CONCURRENT])
    return {**empty(), "available": True, "requests": rows, "seen": frozenset(ids),
            "span_from": _span_from(ids, len(records) >= PAGE_SIZE)}
