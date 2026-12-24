"""The Seerr page: requests for movies and series.

A part of the web package (see jellyscope/web/__init__.py). The page is drawn
from the card registry (jellyscope/cards_seerr.py) - the same cards can be added
to a custom dashboard. The route only picks the cards the account may see and lets
the registry compute their data: stats/seerr.py computes the numbers over the saved
requests, the live card "Waiting for approval" comes from seerr.pending with a one-minute
cache. A Seerr that is not connected has no page (404, missing in the menu).

The requesters' names are only with the area "...including who requested" (`seerr_who`):
without it the card "Who requests" is not among the allowed ones and cards_seerr.py
removes the names from the other cards - the template then cannot write them, not even
by mistake. With it anonymising guards them (`_context`).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from .. import seerr as seerr_package
from .. import cards_seerr
from .base import _context, poster_response, require_login, templates
from .dashboards import _registry_page
from .periods import _days

router = APIRouter()


@router.get("/seerr", response_class=HTMLResponse)
def seerr_page(request: Request, days: int | None = None, since: str | None = None, until: str | None = None,
               account: dict[str, Any] = Depends(require_login)):
    """The statistics of requests: cards from the registry in a fixed layout (seerr.html)."""
    if not seerr_package.is_connected():
        raise HTTPException(status_code=404)
    # "The whole history" means the history of requests here, not playback: Seerr
    # tends to be older than Jellyscope. So the period switch at the top shows the same
    # range the cards compute with.
    days = cards_seerr.seerr_period(_days(request, days, since, until))
    page = _registry_page(request, account, [card.key for card in cards_seerr.CARDS], days)
    return templates.TemplateResponse(request, "seerr.html", _context(
        request, account, days=days,
        # A section's heading only where the account sees at least one card.
        sections_shown={title for title, names in cards_seerr.SECTIONS
                        if any(cards_seerr.card_key(name) in page["cards"] for name in names)},
        **page))


@router.get("/seerr/poster/{kind}/{tmdb_id}")
async def seerr_poster(kind: str, tmdb_id: str, account: dict[str, Any] = Depends(require_login)):
    """The provisional poster of a requested title that is not in Jellyfin.

    A title from the library has its poster from /image/; this one is for the others. Where
    to get it seerr/posters.py knows: from the disk, otherwise from Radarr or Sonarr, otherwise
    from Seerr - and only for a title somebody requested. From the address only
    the checked type and the numeric TMDB id are used; the download address is not put
    together from it. Only an account with the Seerr area may open the path (the middleware
    guards it by the prefix /seerr, like the page).
    """
    # provisional_poster checks the kind of the title and the shape of the id itself (one rule in one place).
    return poster_response(await seerr_package.provisional_poster(kind, tmdb_id))
