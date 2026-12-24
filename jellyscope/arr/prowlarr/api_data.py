"""Prowlarr in the API: its query statistics and every indexer's availability (api_arr, App.api_stats/api_indexers)."""
from __future__ import annotations

from typing import Any


def api_stats(days: int, state: dict[str, Any]) -> dict[str, Any]:
    from ... import stats

    numbers = stats.prowlarr_numbers(days)
    return {"days": days, "searches": int(numbers.get("searches") or 0), "rss": int(numbers.get("rss") or 0),
            "failed_queries": int(numbers.get("failed_count") or 0),
            "failure_share": _share(numbers.get("failure_share")),
            "response_ms": None if numbers.get("response") is None else int(numbers["response"])}


def _share(value: Any) -> float | None:
    """A share of 0-1; None = nothing to count it from (the page shows a dash)."""
    return None if value is None else round(float(value), 4)


def _status_now(live: dict[str, Any] | None, enabled: bool, known: bool) -> str | None:
    """What the page's "Indexers now" says: "disabled", "failing" (left out, or named in Prowlarr's warning about
    unavailable indexers), "ok"; None = not known - Prowlarr does not answer, or its blocks or warnings did not load."""
    if not enabled:
        return "disabled"
    if live and (live.get("blocked_until") or live.get("reported")):
        return "failing"
    return "ok" if live and known else None


def api_indexers(days: int, state: dict[str, Any]) -> dict[str, Any]:
    """The availability of every indexer over the period (the measured samples) with its state now (live)."""
    from ... import stats

    now = {row.get("id"): row for row in state.get("indexers") or []}
    known = state.get("unavailable_count") is not None
    rows = []
    for row in stats.prowlarr_availability(days).get("indexers") or []:
        live = now.get(row.get("indexer_id"))
        enabled = bool(live["enabled"] if live else row["enabled"])
        rows.append({"id": row.get("indexer_id"), "name": row.get("name"), "enabled": enabled,
                     "status_now": _status_now(live, enabled, known),
                     "availability_share": _share(row.get("availability")),
                     "outages": int(row.get("outages") or 0), "longest_outage_seconds": row.get("longest"),
                     "queries": int(row.get("query_count") or 0), "failed_query_share": _share(row.get("failure_share"))})
    return {"days": days, "indexers": rows}
