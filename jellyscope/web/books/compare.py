"""Two periods of reading and listening side by side: /books/compare.

A mirror of Music's comparison (web/music/compare.py): the same two switches of the periods, the same table with the
difference and the charts of both periods (templates/_compare.html); the numbers from stats.books_comparison(). The
readers' chart only with "...including who read and listened" (`books_who`). The page keeps its own memory of the two
periods, apart from the other comparisons'.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ... import access, stats
from ..base import _context, require_login, templates
from ..video.compare import TwoPeriods

router = APIRouter()


@router.get("/books/compare", response_class=HTMLResponse)
def compare(request: Request, periods: TwoPeriods = Depends(), account: dict[str, Any] = Depends(require_login)):
    """Any two periods side by side; by default the chosen period and an equally long window before it."""
    context = periods.context("books_", stats.books_comparison)
    shown = access.account_sees(account, "books_who")
    if not shown:
        # Without "...including who read and listened" no reader is even handed to the template.
        context["comparison"]["a"]["users"] = context["comparison"]["b"]["users"] = []
    return templates.TemplateResponse(request, "books/compare.html", _context(request, account, shows_readers=shown, **context))
