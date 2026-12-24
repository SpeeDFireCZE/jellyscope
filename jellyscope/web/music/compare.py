"""Two periods of listening side by side: /music/compare.

Laid out like the comparison of Movies & series (the user, 22. 11. 2026): the same two switches of the periods, the
same table with the difference and the charts of both periods (templates/_compare.html); the numbers from
stats.music_comparison(). The listeners' chart only with "...including who listened" (`music_who`). The page keeps
its own memory of the two periods, apart from the video comparison's.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ... import access, stats
from ..base import _context, require_login, templates
from ..video.compare import TwoPeriods

router = APIRouter()


@router.get("/music/compare", response_class=HTMLResponse)
def compare(request: Request, periods: TwoPeriods = Depends(), account: dict[str, Any] = Depends(require_login)):
    """Any two periods side by side; by default the chosen period and an equally long window before it."""
    context = periods.context("music_", stats.music_comparison)
    shown = access.account_sees(account, "music_who")
    if not shown:
        # Without "...including who listened" no listener is even handed to the template.
        context["comparison"]["a"]["users"] = context["comparison"]["b"]["users"] = []
    return templates.TemplateResponse(request, "music/compare.html", _context(request, account, shows_listeners=shown, **context))
