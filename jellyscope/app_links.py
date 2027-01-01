"""Links from a title in the library to its page in Radarr, Sonarr and Seerr.

Jellyscope only reads: it finds what takes space for nothing, but deletes nothing, in Jellyfin nor in the
apps. These links are the way from finding to acting - the title's page opens in the app that manages it
and the deleting happens there, under that app's own sign-in and with its own questions.

Where a link leads:

* a movie to its page in Radarr, an episode to its series' page in Sonarr (`page_paths` of their packages),
* both to Seerr: `/movie/<TMDB id>` and `/tv/<TMDB id>`.

An app that is not switched on with an address and a key gets no links at all (`is_connected`), whatever
else is stored of it.

The address Jellyscope reads an app at often works only inside the server (`http://radarr:7878` in Docker),
so the browser may have another one: `arr_<app>_web` from Settings → *Arr. Seerr tells its own by itself
("Application URL").
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from . import db, seerr
from .arr import radarr, sonarr
from .config import load_config
from .services import address, without_credentials

# The apps with the field "Address in the browser" in Settings → *Arr: those a link here leads to.
WITH_WEB_ADDRESS = ("sonarr", "radarr")


def web_address(app: str) -> str:
    """The saved address of an *Arr app for the browser, "" = the same one Jellyscope reads it at."""
    return db.get_setting(f"arr_{app}_web", "") or ""


def checked_web_address(text: str) -> tuple[str, str]:
    """An address for the browser from the form: (address, error). Empty is fine.

    A name and a password do not belong in it - it is written into a page - so they are left out.
    """
    url, error = address(text)
    return ("", error) if error else (without_credentials(url), "")


def save_web_address(app: str, url: str) -> None:
    if url != web_address(app):
        db.set_setting(f"arr_{app}_web", url)


def _base(app: str) -> str:
    return web_address(app) or without_credentials(db.get_setting(f"arr_{app}_url", "") or "")


def _pages(app: Any, key: str, ids: set[str]) -> dict[str, str]:
    """{id: the address of its page} in Radarr or Sonarr; nothing when the app is not connected."""
    base = _base(key) if app.is_connected() else ""
    return {i: base + path for i, path in app.page_paths(ids).items()} if base and ids else {}


def with_app_links(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows with `app_links`: [{"name": "Radarr", "url": …}], empty = no app has the title.

    A row needs `type`, `tmdb_id` and `series_id`. In the demo there are none: its apps are made up and
    their addresses lead nowhere.
    """
    if load_config().demo_mode:
        return [{**r, "app_links": []} for r in rows]
    movies = _pages(radarr, "radarr", {str(r["tmdb_id"]) for r in rows if r["type"] == "Movie" and r["tmdb_id"]})
    series = _pages(sonarr, "sonarr", {str(r["series_id"]) for r in rows if r["type"] == "Episode" and r["series_id"]})
    requests = seerr.web_address() if seerr.is_connected() else ""
    linked = []
    for r in rows:
        movie, tmdb_id = r["type"] == "Movie", str(r["tmdb_id"] or "")
        url = movies.get(tmdb_id) if movie else series.get(str(r["series_id"] or ""))
        links = [{"name": radarr.NAME if movie else sonarr.NAME, "url": url}] if url else []
        if requests and tmdb_id:
            links.append({"name": seerr.NAME, "url": f"{requests}/{'movie' if movie else 'tv'}/{quote(tmdb_id, safe='')}"})
        linked.append({**r, "app_links": links})
    return linked


def series_links(series_id: str, episodes: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The links of a whole series, for its page. Its TMDB id is the one its episodes carry."""
    tmdb_id = next((e["tmdb_id"] for e in episodes if e["tmdb_id"]), None)
    return with_app_links([{"type": "Episode", "series_id": series_id, "tmdb_id": tmdb_id}])[0]["app_links"]


def with_copy_links(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Groups of duplicates with the links of all their copies, every address once: copies of one movie share
    its page, two movies of one name have a page each."""
    copies = iter(with_app_links([{**c, "type": "Movie", "series_id": None} for g in groups for c in g["copy_items"]]))
    return [{**g, "app_links": list({link["url"]: link for _ in g["copy_items"] for link in next(copies)["app_links"]}.values())}
            for g in groups]
