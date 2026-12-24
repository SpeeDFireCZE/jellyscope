"""Seerr in the API: /api/v1/seerr/requests, /pending (live) and /stats.

The requests as the last sync stored them (stats.seerr_requests - the same rows and states as the Seerr page), the
waiting ones live from Seerr (seerr.pending: 3 s, a minute's memory, shared with the card); the statistics as
seconds and counts. The requester only with "...including who requested" (seerr_who), as on the page
(cards_seerr: without it the name and id go), and never past the anonymising (api._for_owner on the source rows).
Seerr's own texts (its error) stay out - only a reason code when it does not answer.
"""
from __future__ import annotations

import asyncio
from typing import Any

from . import access, api, api_query, stats
from .api_query import ApiError
from .services import one_load

STATUSES = ("waiting", "approved", "available", "declined", "deleted", "failed", "removed")
api.KNOWN_PARAMS |= {
    "/api/v1/seerr/requests": {"days", "limit", "status"},
    "/api/v1/seerr/pending": set(),
    "/api/v1/seerr/stats": {"days"},
}
_T, _N, _TM, _YN = api_query.TEXT, api_query.NUMBER, api_query.TIME, api_query.YES_NO
_REQUEST = {"id": _N, "kind": _T, "title": _T, "tmdb_id": _T, "status": _T, "requested_at": _TM, "is_4k": _YN,
            "requester": _T, "requester_id": _T}
api.LISTS["/api/v1/seerr/requests"] = {"requests": _REQUEST}


def _connected() -> None:
    from . import seerr
    if not seerr.is_connected():
        raise ApiError(404, "app_not_connected", "Seerr is not connected.")


def _sees_who(token: dict[str, Any]) -> bool:
    return token["role"] == access.ADMIN or access.sees(token["role"], "seerr_who", token.get("account"))


def _request(row: dict[str, Any], who: bool, status: str | None = None) -> dict[str, Any]:
    return {"id": row.get("request_id"), "kind": row.get("media_type"), "title": row.get("title"),
            "tmdb_id": row.get("tmdb_id") or None, "status": status or row.get("group"),
            "requested_at": row.get("created_at"), "is_4k": bool(row.get("is_4k")),
            "requester": row.get("user_name") if who else None, "requester_id": row.get("user_id") if who else None}


@api.router.get("/seerr/requests", name="seerr_requests")
def requests(token: api.Token, query: api.Question) -> dict[str, Any]:
    _connected()
    days = api._query_days(query)
    limit = api._query_limit(query, 100, 500)
    wanted = None if query.values.get("status") in (None, "") else api_query.choice(query, "status", STATUSES[0], STATUSES)
    rows = [row for row in stats.seerr_requests(days) if wanted is None or row.get("group") == wanted]
    who = _sees_who(token)
    items = [_request(row, who) for row in api._for_owner(token, rows)]
    return {"days": days, "requests": api_query.apply(items, *query.for_list("requests"), limit)}


@api.router.get("/seerr/pending", name="seerr_pending")
async def pending(token: api.Token, query: api.Question) -> dict[str, Any]:
    _connected()
    from . import seerr
    state = await one_load(seerr.pending)
    if not state.get("available"):
        return {"available": False, "reason": "app_not_answering", "requests": None}
    # The rights, the hidden names and the rows read the database: in a thread, not on the event loop (audit
    # 14 Dec 2026, A2-05) - with a full pool the whole server would wait.
    return await asyncio.to_thread(_pending_rows, token, list(state.get("requests") or []))


def _pending_rows(token: dict[str, Any], requests: list[dict[str, Any]]) -> dict[str, Any]:
    who = _sees_who(token)
    rows = api._for_owner(token, requests)
    return {"available": True, "reason": None,
            "requests": [{**_request(row, who, "waiting"), "waiting_seconds": int(row.get("waiting_seconds") or 0)}
                         for row in rows]}


@api.router.get("/seerr/stats", name="seerr_stats")
def statistics(query: api.Question) -> dict[str, Any]:
    _connected()
    days = api._query_days(query)
    analysis = stats.seerr_events(days)
    summary = stats.seerr_summary(days, analysis=analysis)
    handling = stats.seerr_handling(days, analysis=analysis)
    watching = stats.seerr_watching(days, analysis=analysis)
    states = handling.get("states") or {}

    def median(part: str) -> int | None:
        value = (handling.get(part) or {}).get("median")
        return None if value is None else int(value)

    return {"days": days, "requests": int(summary.get("count") or 0), "movies": int(summary.get("movies") or 0),
            "series": int(summary.get("series_list") or 0), "waiting": int(states.get("waiting") or 0),
            "approved": int(states.get("approved") or 0), "available": int(states.get("available") or 0),
            "declined": int(states.get("declined") or 0), "failed": int(states.get("failed") or 0),
            "removed": int(states.get("removed") or 0), "deleted": int(states.get("deleted") or 0),
            "approval_median_seconds": median("to_approve"),
            "to_library_median_seconds": median("to_library"),
            "watched_by_requester": int(watching.get("requester") or 0),
            "watched_by_others": int(watching.get("other") or 0), "unwatched": int(watching.get("nobody") or 0)}
