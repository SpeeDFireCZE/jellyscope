"""Users: the list and the detail.

A part of the web package (see jellyscope/web/__init__.py)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from .. import access, accounts, stats
from .base import _context, require_admin, require_login, review_year, templates, year_greeted
from .dashboards import _registry_page
from .periods import _days

router = APIRouter()

# The list's cards from the registry, in the order of users.html.
USERS_CARDS = ("users_chart", "users_table")


@router.get("/users", response_class=HTMLResponse)
def users(request: Request, days: int | None = None,
          since: str | None = None, until: str | None = None,
          account: dict[str, Any] = Depends(require_login)):
    days = _days(request, days, since, until)
    # Both cards read one users table (computed once for the two).
    return templates.TemplateResponse(request, "users.html", _context(
        request, account, days=days, server_year_review=_server_review(account),
        **_registry_page(request, account, USERS_CARDS, days)))


def _server_review(account: dict[str, Any]) -> int | None:
    """The year of the server's review for the administrator, when it is open and the server watched something."""
    year = review_year()
    return year if year and account.get("is_admin") and stats.server_has_year(year) else None


@router.get("/users/{user_id}", response_class=HTMLResponse)
def user_detail(
    request: Request, user_id: str, days: int | None = None,
    since: str | None = None, until: str | None = None,
    account: dict[str, Any] = Depends(require_login)
):
    days = _days(request, days, since, until)
    # With hidden names the link leads to a placeholder id (hidden-2) and the real
    # id of somebody else finds nothing - see access.viewer_from_address.
    viewer = access.viewer_from_address(user_id, account)
    own = access.own_viewer(account)
    # One's own page exists before the users sync knows the person (a Jellyfin user's first sign-in, A1-04).
    is_own = bool(own) and accounts.bare_id(own) == accounts.bare_id(str(viewer or ""))
    detail = stats.user_detail(viewer, days, name_if_new=account["username"] if is_own else None)
    if not detail:
        raise HTTPException(status_code=404, detail="User not found.")
    # Listening to music does not count as watching - it has a row of its own. Somebody else's
    # listening is "...including who listened" (the Listeners card's area); the own one needs
    # only the Music page (the artist comes from it).
    own_page = bool(own) and accounts.bare_id(own) == accounts.bare_id(str(detail["user"]["id"]))
    music_listening = (stats.music_viewer(detail["user"]["id"], days)
                       if access.account_sees(account, "music" if own_page else "music_who") else None)
    # What the person watched - the most watched titles, the devices, the genres - is "who watched what": somebody
    # else's only with "...including who watched it", the gate of History too (access.sees_history). The totals stay,
    # the list of users shows them as well.
    shows_watched = own_page or access.account_sees(account, "library_who")
    if not shows_watched:
        detail = {**detail, "top_items": [], "devices": [], "genres": []}

    # The Year in review of the person (15-31 December) - it is what they watched, so the same gate. The server's
    # year is the administrator's, on their own page: own_person, as an administrator has no own_viewer.
    year = review_year()
    year_review = year if year and shows_watched and stats.has_year(detail["user"]["id"], year) else None
    person = access.own_person(account)
    my_statistics = bool(person) and accounts.bare_id(person) == accounts.bare_id(str(detail["user"]["id"]))
    return templates.TemplateResponse(request, "user_detail.html", _context(
        request, account, days=days, music_listening=music_listening, shows_watched=shows_watched,
        year_review=year_review, server_year_review=_server_review(account) if my_statistics else None, **detail
    ))


@router.get("/users/{user_id}/year/{year}", response_class=HTMLResponse)
def viewer_year_page(request: Request, user_id: str, year: int,
                     account: dict[str, Any] = Depends(require_login)):
    """A viewer's Year in review - for whoever may see what the viewer watched: their own page, or "...including
    who watched it". Only the open year (review_year) and only a year with at least an hour of watching."""
    viewer = access.viewer_from_address(user_id, account)
    own = access.own_viewer(account)
    is_own = bool(own) and accounts.bare_id(own) == accounts.bare_id(str(viewer or ""))
    if not is_own and not access.account_sees(account, "library_who"):
        raise HTTPException(status_code=403, detail="Not allowed.")
    if not viewer or year != review_year() or not stats.has_year(viewer, year):
        raise HTTPException(status_code=404, detail="No Year in review.")
    if accounts.bare_id(access.own_person(account)) == accounts.bare_id(viewer):
        year_greeted(account, year)    # whoever opened their year needs no window inviting them to it (an admin too)
    story = stats.viewer_year(viewer, year)
    if access.hides_names(account) and not is_own:
        story["device"] = None      # a device's name tells whose it is (elsewhere it gets a nickname)
    # Music and books by their own gates, as on the viewer's page: somebody else's with "...including who listened"
    # / "...who read", one's own with the Music / Books pages.
    for kind, who in access.WHO_OF_KIND.items():
        if not access.account_sees(account, kind if is_own else who):
            story[kind] = None
    return templates.TemplateResponse(request, "year.html", _context(
        request, account, story=story, user=stats.year_subject(viewer), year=year, server=False,
        back_url=f"/users/{user_id}"))


@router.get("/year/{year}", response_class=HTMLResponse)
def server_year_page(request: Request, year: int, account: dict[str, Any] = Depends(require_admin)):
    """The server's Year in review - the administrator's, uncensored: it names who played the first and the last
    title, whose the longest binge is and who uses the favourite device most (stats.server_year)."""
    if year != review_year() or not stats.server_has_year(year):
        raise HTTPException(status_code=404, detail="No Year in review.")
    year_greeted(account, year)
    return templates.TemplateResponse(request, "year.html", _context(
        request, account, story=stats.server_year(year), user=None, year=year, server=True, back_url="/users"))
