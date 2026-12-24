"""Two periods side by side: /video/compare.

Part of the "Movies & series" section (web/video/).

The page keeps its own memory of the two periods, not the shared period
filter: it has two periods and the shared filter carries one. Taking the
shared one would switch the period on every other page too - and back.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ... import access, stats
from ..base import _context, _period_for_template, require_login, templates
from ..periods import DEFAULT_DAYS, _asked_period, _days, _remembered_period

router = APIRouter()


def _period_query(prefix: str, period: dict[str, Any]) -> dict[str, str]:
    """A period (_period_for_template) as the pair for an address, so the links of one keep the other.

    Without it every switch would fall back to what is in the session and
    the choice of the other period would jump under the reader's hands.

    A dict, not a ready string: the template needs it twice - in the link
    address (`| urlencode`) and as hidden fields of the form.
    """
    if period["own"]:
        return {f"{prefix}_since": period["since"], f"{prefix}_until": period["until"]}
    return {f"{prefix}_days": str(period["days"])}


class TwoPeriods:
    """The two periods of a comparison page - of this one, of Music's and of Books': a dependency of their routes, so the
    address of all three is read the same way (`?a_days=`, `?b_since=…`).

    The default pair is what the reader knows from the overview: the chosen period and an equally long window before it. The
    page shows something at once; only who wants "August versus December" touches the switches.
    """

    def __init__(self, request: Request, a_days: int | None = None, a_since: str | None = None, a_until: str | None = None,
                 b_days: int | None = None, b_since: str | None = None, b_until: str | None = None) -> None:
        self.request, self.a, self.b = request, (a_days, a_since, a_until), (b_days, b_since, b_until)

    def context(self, prefix: str, compute: Callable[[Any, Any], dict[str, Any]]) -> dict[str, Any]:
        """What the page's template needs: the comparison and both switches. `prefix` keeps each page's memory of its two
        periods its own - a period chosen on one comparison does not move the others."""
        default = _days(self.request, None)
        if getattr(default, "whole_history", False):
            # The whole history has no equally long window before it - it would be compared with emptiness.
            default = DEFAULT_DAYS
        first = self._chosen(f"{prefix}compare_a", self.a) or default
        second = self._chosen(f"{prefix}compare_b", self.b) or stats.previous_period(first)
        period_a, period_b = _period_for_template(first), _period_for_template(second)
        return {"comparison": compute(first, second), "period_a": period_a, "period_b": period_b,
                # The links of one switch carry the state of the other.
                "query_a": _period_query("a", period_a), "query_b": _period_query("b", period_b)}

    def _chosen(self, key: str, asked: tuple[int | None, str | None, str | None]) -> Any:
        """One of the two periods: from the address, or the remembered one. None = the default applies."""
        return _asked_period(self.request, key, *asked) or _remembered_period(self.request, key)


@router.get("/video/compare", response_class=HTMLResponse)
def compare(request: Request, periods: TwoPeriods = Depends(), account: dict[str, Any] = Depends(require_login)):
    """Any two periods side by side."""
    # The keys in the session stay as before the move, so a period chosen before an upgrade is remembered after it.
    context = periods.context("", stats.comparison)
    comparison = context["comparison"]
    # The network, the languages and the library have pages and cards of their own: their groups only with
    # their area.
    comparison["groups"] = [group for group in comparison["groups"]
                            if not group.get("area") or access.account_sees(account, group["area"])]

    return templates.TemplateResponse(request, "video/compare.html", _context(request, account, **context))
