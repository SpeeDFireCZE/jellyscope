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
# A wrong one in that field (a translation key). The app's own address stands in the same form, so the message names this one.
INVALID_WEB_ADDRESS = "The address in the browser is not valid."


def web_address(app: str) -> str:
    """The saved address of an *Arr app for the browser, "" = the same one Jellyscope reads it at."""
    return db.get_setting(f"arr_{app}_web", "")


def save_web_address(app: str, text: str) -> str:
    """Saves the address for the browser from the form, an empty one too. Returns an error (a translation key), or "".

    A name and a password do not belong in it - it is written into a page - so they are left out.
    """
    url, error = address(text)
    if error:
        return INVALID_WEB_ADDRESS
    url = without_credentials(url)
    if url != web_address(app):
        db.set_setting(f"arr_{app}_web", url)
    return ""


def _pages(app: Any, key: str, ids: set[str]) -> dict[str, str]:
    """{id: the address of its page} in Radarr or Sonarr; nothing when the app is not connected or its address is none
    for a link."""
    base = web_address(key) or without_credentials(app.stored_settings()["url"])
    if not (ids and base and app.is_connected()):
        return {}
    return {i: base + path for i, path in app.page_paths(ids).items()}


def with_app_links(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows with `app_links`: [{"name": "Radarr", "url": …}], empty = no app has the title.

    A row needs `type`, `tmdb_id` and `series_id`. In the demo there are none: its apps are made up and
    their addresses lead nowhere.
    """
    if load_config().demo_mode:
        return [{**r, "app_links": []} for r in rows]
    movies = _pages(radarr, "radarr", {str(r["tmdb_id"]) for r in rows if r["type"] == "Movie" and r["tmdb_id"]})
    series = _pages(sonarr, "sonarr", {str(r["series_id"]) for r in rows if r["type"] == "Episode" and r["series_id"]})
    seerr_address = seerr.web_address() if seerr.is_connected() else ""
    linked = []
    for r in rows:
        tmdb_id = str(r["tmdb_id"] or "")
        if r["type"] == "Movie":
            app_name, url, seerr_kind = radarr.NAME, movies.get(tmdb_id), "movie"
        elif r["type"] == "Episode":
            app_name, url, seerr_kind = sonarr.NAME, series.get(str(r["series_id"] or "")), "tv"
        else:       # a file Jellyfin has not filed yet (scanner/item_types.py): nobody knows whether it is a movie
            app_name, url, seerr_kind = "", None, ""
        links = [{"name": app_name, "url": url}] if url else []
        if seerr_address and seerr_kind and tmdb_id:
            links.append({"name": seerr.NAME, "url": f"{seerr_address}/{seerr_kind}/{quote(tmdb_id, safe='')}"})
        linked.append({**r, "app_links": links})
    return linked


def with_series_links(series: dict[str, Any]) -> dict[str, Any]:
    """A whole series (stats.series_detail) with `app_links`, for its page. Its TMDB id is the one its episodes carry."""
    tmdb_id = next((e["tmdb_id"] for season in series["seasons"] for e in season["episodes"] if e["tmdb_id"]), None)
    row = {"type": "Episode", "series_id": series["id"], "tmdb_id": tmdb_id}
    return {**series, "app_links": with_app_links([row])[0]["app_links"]}


def with_copy_links(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Groups of duplicates with the links of their movie. When the copies are different movies of one name, every copy
    has its own links instead, beside its path (`different_movies`): a person decides here what to delete, and two pairs
    of the same names in one line would not say which file each of them is about."""
    movies = with_app_links([{**copy, "type": "Movie", "series_id": None} for group in groups for copy in group["copy_items"]])
    by_id = {movie["id"]: movie for movie in movies}
    linked = []
    for group in groups:
        copies = [by_id[copy["id"]] for copy in group["copy_items"]]
        pages = [copy["app_links"] for copy in copies if copy["app_links"]]
        different = any(page != pages[0] for page in pages)
        linked.append({**group, "different_movies": different, "app_links": pages[0] if pages and not different else [],
                       "copy_items": copies if different else group["copy_items"]})
    return linked
