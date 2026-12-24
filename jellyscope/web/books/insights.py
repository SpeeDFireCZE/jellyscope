"""Insights of Books: /books/insights.

Laid out like the insights of Music: the full charts of books, authors and genres and what nobody reads - the cards of
`cards_books.PAGES["insights"]`, area `books_insights`. The overview keeps a short chart. Like the overview, the page
is drawn from the card registry, so the same cards can go to a custom dashboard.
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


@router.get("/books/insights", response_class=HTMLResponse)
def insights(request: Request, days: int | None = None, since: str | None = None, until: str | None = None,
             account: dict[str, Any] = Depends(require_login)):
    """The charts and what nobody reads: registry cards in a fixed layout (books/insights.html)."""
    days = cards_books.books_period(_days(request, days, since, until))
    return templates.TemplateResponse(request, "books/insights.html", _context(
        request, account, days=days, **_registry_page(request, account, cards_books.page_keys("insights"), days)))
