"""A full pool of connections to PostgreSQL answers 503 "busy", a database out of reach 503 too, not 500 (6. 12. 2026).

When every connection is lent out for 10 s, `pool.connection()` raises PoolTimeout. Uncaught it was Starlette's bare
"Internal Server Error". BusyPool sits right outside the session and the HTTP middlewares (which read the database
too) and turns it into 503 with Retry-After: the API gets {"error": "busy"}, a page the plain busy page of outage.py -
no side panel, nothing read from the database (another read would wait its 10 s and fail again), in the browser's
language. A database that cannot be opened at all is answered the same way: without the pool (a supported choice) an
outage was a bare 500 on every page and style for as long as it lasted (22. 12. 2026).

It sits inside the API's log (ApiUsageLog), so the log records the 503; the security headers outside it skip their
settings read for this answer (web/__init__.py). Once the response started it cannot be changed - then the error goes
on as before.
"""
from __future__ import annotations

import logging
import time

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

from .. import db, outage

try:
    from psycopg_pool import PoolTimeout

    NO_CONNECTION: tuple[type[Exception], ...] = (PoolTimeout, db.DatabaseUnavailable)
except ImportError:      # the pool's library is optional; without it there is no pool to fill
    NO_CONNECTION = (db.DatabaseUnavailable,)

log = logging.getLogger("jellyscope.web")

# Seconds a client is told to wait - the pool's own wait for a connection.
RETRY_AFTER = "10"
# One warning a minute at most for each kind ("busy", "unreachable"): under load every refused request would write
# a line. The ones left out are counted into the next one.
WARNING_EVERY_SECONDS = 60
_last_warning: dict[str, float] = {}
_suppressed: dict[str, int] = {}
# Set in the request's state for ApiUsageLog: a busy answer is not written to the API's log - the write would wait
# another 10 s for a connection and compete with the real requests for the first one free.
STATE_KEY = "busy_answer"


def is_busy_answer(response) -> bool:
    """Is this BusyPool's answer? Then nothing on its way out may read the database (it would wait its 10 s again)."""
    return response.status_code == 503 and response.headers.get("retry-after") == RETRY_AFTER


class BusyPool:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def forward(message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, forward)
        except NO_CONNECTION as error:
            if started:
                raise
            unreachable = not db.is_pool_timeout(error) or db.pool_is_full() is False
            reason = str(error).partition("\n")[0]           # an outage explains itself in more lines
            kind = "unreachable" if unreachable else "busy"
            if time.monotonic() - _last_warning.get(kind, 0.0) < WARNING_EVERY_SECONDS:
                _suppressed[kind] = _suppressed.get(kind, 0) + 1
            else:
                _last_warning[kind] = time.monotonic()
                left_out, path = _suppressed.pop(kind, 0), _printable(scope.get("path", ""))
                if unreachable:
                    log.warning("the database cannot be reached for %s %s: %s (%s more not logged)",
                                scope.get("method"), path, reason, left_out)
                else:
                    log.warning("no free connection to the database for %s %s: %s (%s more not logged)",
                                scope.get("method"), path, reason, left_out)
            await _answer(scope, receive, send, unreachable)


def _printable(text: str) -> str:
    """The address for the log without control characters (a %0A in it would forge a line)."""
    return "".join(ch if ch.isprintable() else "?" for ch in text)


async def _answer(scope, receive, send, unreachable: bool) -> None:
    request = Request(scope)
    scope.setdefault("state", {})[STATE_KEY] = True
    if request.url.path.startswith("/api/"):
        answer = JSONResponse({"error": "database_unavailable" if unreachable else "busy"}, status_code=503)
    else:
        language = outage.browser_language(request.headers.get("accept-language", ""))
        answer = HTMLResponse(outage.busy_page(language, unreachable=unreachable), status_code=503)
    answer.headers["Retry-After"] = RETRY_AFTER
    answer.headers["Cache-Control"] = "no-store"
    await answer(scope, receive, send)
