"""Two periods of reading and listening side by side: the comparison of Books (/books/compare, web/books/compare.py).

A mirror of Music's comparison (music_comparison.py), which is laid out like Movies & series: groups of rows with the
difference (`_row`), the genres with their shares, and the charts of both periods side by side - the most read books
(to their page) and the most active readers (the page shows them only with "...including who read and listened"; their
rows carry `user_id`, so anonymising knows them). One set of template macros (templates/_compare.html) draws it.

The books' own accents: listening to audiobooks and reading e-books are two rows (one is the length of audio, the other
the time a reader stayed open), a multi-file audiobook is one work, and only audiobooks are played, so the play method
speaks about them alone.
"""
from __future__ import annotations

from typing import Any

from .. import db
from ..i18n import translate as _t
from .books_listening import (
    books_analysis,
    books_genres,
    books_numbers,
    books_play_method,
    books_readers,
    books_works,
    work_key,
)
from .overview_page import _daily_row, _genre_shares, _hours, _method_rows, _row, _share_rows, _side_by_side
from .periods import Period, _as_period

TOP = 5     # the charts of both periods, like the video comparison


def _added(period: Period) -> dict[str, int]:
    """Works added to the books library in the period (the files of one audiobook are one work) and their size."""
    rows = db.query_all(
        "SELECT id, kind, title_key, size_bytes FROM book WHERE missing = 0 AND added_at >= ? AND added_at < ?",
        (period.since, period.until))
    return {"works": len({work_key(r["kind"], r["title_key"], r["id"]) for r in rows}),
            "bytes": sum(int(r["size_bytes"] or 0) for r in rows)}


def _side(analysis: dict[str, Any]) -> dict[str, Any]:
    """One column's charts: the most read books (to their page) and the most active readers."""
    top = [{"label": row["title"], "detail_url": f"/book/{row['id']}" if row.get("id") else "",
            "hours": _hours(row["seconds"])} for row in books_works(analysis, TOP)]
    users = [{"label": row["user_name"], "user_id": row["user_id"], "hours": _hours(row["seconds"])}
             for row in books_readers(analysis)[:TOP]]
    return {"top": top, "users": users}


def books_comparison(first_spec: Any, second_spec: Any) -> dict[str, Any]:
    """The same statistics of reading and listening for two arbitrary periods, side by side (see the module)."""
    first, second = _as_period(first_spec), _as_period(second_spec)
    analysis_a, analysis_b = books_analysis(first), books_analysis(second)
    numbers_a, numbers_b = books_numbers(analysis_a), books_numbers(analysis_b)
    method_a, method_b = books_play_method(analysis_a), books_play_method(analysis_b)
    added_a, added_b = _added(first), _added(second)

    def total(numbers: dict[str, int]) -> float:
        return _hours(numbers["listening"] + numbers["reading"])

    groups = [
        {"heading": _t("Reading and listening"), "rows": [
            _row(_t("Audiobooks listened"), "hours", _hours(numbers_a["listening"]), _hours(numbers_b["listening"])),
            _row(_t("E-books read"), "hours", _hours(numbers_a["reading"]), _hours(numbers_b["reading"])),
            _daily_row(first, second, total(numbers_a), total(numbers_b)),
            _row(_t("Readers"), "number", numbers_a["reader_count"], numbers_b["reader_count"]),
            _row(_t("Works"), "number", numbers_a["work_count"], numbers_b["work_count"]),
            _row(_t("Authors"), "number", numbers_a["author_count"], numbers_b["author_count"]),
        ]},
        {"heading": _t("How it is played"), "rows": [
            *_method_rows(method_a, method_b),
        ]},
        {"heading": _t("Library"), "rows": [
            _row(_t("Works added"), "number", added_a["works"], added_b["works"]),
            _row(_t("Data added"), "bytes", added_a["bytes"], added_b["bytes"]),
        ]},
    ]
    genres = _share_rows(_genre_shares(analysis_a, books_genres(analysis_a)), _genre_shares(analysis_b, books_genres(analysis_b)))
    if genres:              # a library without genres has no empty table
        groups.append({"heading": _t("Which genre was read"), "rows": genres, "with_share": True})
    return _side_by_side(first, second, _side(analysis_a), _side(analysis_b), groups,
                         has_data=bool(analysis_a["rows"] or analysis_b["rows"]))
