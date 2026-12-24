"""The Books page: /books/overview.

Drawn from the card registry (jellyscope/cards_books.py) - the same cards can go to a custom dashboard. The route
picks the cards an account may see and lets the registry compute their data: the period's rows are selected once
(stats.books_analysis in the memory of one computation) and the library cards read the stored books. Without a book
there is no page (404 from the section's guard in web/books/__init__.py, no menu item).

Reader names need the area "...including who read and listened" (`books_who`): without it the "Readers and listeners"
card is not among the allowed ones and no other card carries names; with it anonymisation guards them (`_context`).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ... import cards_books
from ..base import _context, require_login, templates
from ..dashboards import _registry_page
from ..periods import _days

router = APIRouter()


@router.get("/books/overview", response_class=HTMLResponse)
def overview(request: Request, days: int | None = None, since: str | None = None, until: str | None = None,
             account: dict[str, Any] = Depends(require_login)):
    """Books statistics: registry cards in a fixed layout (books/overview.html)."""
    # "Whole history" starts with the first row of books: the period switch at the top shows the same range the cards compute with.
    days = cards_books.books_period(_days(request, days, since, until))
    return templates.TemplateResponse(request, "books/overview.html", _context(
        request, account, days=days, **_registry_page(request, account, cards_books.page_keys("overview"), days)))
