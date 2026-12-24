"""Webhooks: Jellyscope sends its events to addresses the administrator sets up (spec 2026-12-18-webhooks-design).

`catalog` - the events, `store` - the saved webhooks, `delivery` - sending, `sources` - the events of the places
where things happen, `new_titles` - the titles a sync added, `watch` - the watcher of what only a question tells.
"""
from __future__ import annotations

from .delivery import emit

__all__ = ["emit"]
