"""A key of the API has four questions worked on at a time; the rest wait in its own line, without a thread or a connection (22. 12. 2026).

A part of the web package (see jellyscope/web/__init__.py).

The pages and the API share forty threads (anyio) and PostgreSQL's pool of eight connections. Grafana asks for all panels of a
dashboard at once: forty questions for a year of insights left nothing for anybody - a page of 16 ms waited 17 s for the first of
them to end, and on PostgreSQL half of the questions ended in an error (its usual container has 64 MB of shared memory for all).
Nothing is lost by the line: the questions compete for the same processor anyway. Every key has a line of its own, so a burst of one
tool holds up only that tool.

Pure ASGI, outside the API's log and everything that reads the database. The turn ends when the answer starts to go out: it is
computed by then, and whoever reads it slowly holds nobody up.
"""
from __future__ import annotations

import asyncio
from typing import Any
from weakref import WeakValueDictionary

AT_ONCE = 4


class KeyLine:
    def __init__(self, app) -> None:
        self.app = app
        # {(the event loop, the key's header as it came): its line} - a line exists as long as somebody stands in it.
        self._lines: WeakValueDictionary[Any, asyncio.Semaphore] = WeakValueDictionary()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        key = next((value for name, value in scope["headers"] if name == b"authorization"), b"")
        line = self._lines.setdefault((asyncio.get_running_loop(), key), asyncio.Semaphore(AT_ONCE))
        await line.acquire()
        in_turn = True

        def leave() -> None:
            nonlocal in_turn
            if in_turn:
                in_turn = False
                line.release()

        async def forward(message) -> None:
            if message["type"] == "http.response.start":
                leave()
            await send(message)

        try:
            await self.app(scope, receive, forward)
        finally:
            leave()
