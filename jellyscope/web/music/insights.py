"""Music's insights: /music/insights.

Laid out like the insights of Movies & series (the user, 22. 11. 2026): the full charts of albums, artists, tracks
and genres and what nobody listens to - the cards of `cards_music.PAGES["insights"]`, area `music_insights`. The
overview keeps a short chart. Like the overview, the page is drawn from the card registry, so the same cards can
go to a custom dashboard.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ... import cards_music
from ..base import _context, require_login, templates
from ..dashboards import _registry_page
from ..periods import _days

router = APIRouter()


@router.get("/music/insights", response_class=HTMLResponse)
def insights(request: Request, days: int | None = None, since: str | None = None, until: str | None = None,
             account: dict[str, Any] = Depends(require_login)):
    """The charts and what nobody listens to: registry cards in a fixed layout (music/insights.html)."""
    days = cards_music.music_period(_days(request, days, since, until))
    return templates.TemplateResponse(request, "music/insights.html", _context(
        request, account, days=days, **_registry_page(request, account, cards_music.page_keys("insights"), days)))
