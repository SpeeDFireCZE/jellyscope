"""The library, titles and items, refreshing from Jellyfin and images. What is done with the archive: web/library_archive.py.

A part of the web package (see jellyscope/web/__init__.py)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import access, app_links, cards, db, i18n, images, langstats, scanner, stats
from ..i18n import translate as _t
from ..stats.kinds import is_video_library
from . import library_kinds
from .base import _context, _flash, require_admin, require_login, templates
from .dashboards import _registry_page
from .disks import refused_form
from .periods import _days, _growth_disk

router = APIRouter()

# The Library page's cards from the registry, in the order of library_index.html. The sections of the other kinds
# of content (music, books: library_kinds.summaries) add their library cards after them.
INDEX_CARDS = ("libraries", "disks", "library_total", "library_growth", "codecs", "resolutions", "dynamic_range",
               "library_genres")


# How many archived items the archive windows show (the most played
# first). With assigning every row has a search of its own, hence fewer; after
# deleting or assigning the next ones show.
ARCHIVE_ASSIGN_LIMIT = 500
ARCHIVE_DELETE_LIMIT = 1000


@router.get("/library", response_class=HTMLResponse)
def library_index(request: Request, days: int | None = None,
                  since: str | None = None, until: str | None = None,
                  account: dict[str, Any] = Depends(require_login)):
    """The signpost: the tiles of the single libraries from Jellyfin.

    The period is the same as everywhere else - one choice for the whole app,
    a custom range included. It concerns a single chart on the page (the library
    growth); the tiles above it are a state, not a period, and say so themselves.
    The disk above that chart comes from the address (growth_disk) like on every page with the card.
    """
    days = _days(request, days, since, until)
    # Sections of the other kinds of content (music…) next to the video statistics. Each reads its libraries
    # once for its numbers and its cards; the registry draws those cards with the data the section computed.
    content_sections = library_kinds.summaries(account)
    computed = {key: data for section in content_sections for key, data in section["data"]["card_data"].items()}
    # The cards from the registry: the Disks card and Library growth share the disks' forecasts (one data_for).
    return templates.TemplateResponse(request, "library_index.html", _context(
        request, account,
        days=days,
        content_sections=content_sections,
        refused_form=refused_form(account) or {},
        **_registry_page(request, account, INDEX_CARDS + tuple(computed), days, computed),
    ))


@router.get("/library/partials/growth", response_class=HTMLResponse)
def growth_partial(request: Request, days: int | None = None,
                   since: str | None = None, until: str | None = None, growth_disk: str | None = None,
                   account: dict[str, Any] = Depends(require_login)):
    """Only the "Library growth" card - for the disk choice above the chart.

    A disk's chip replaces this one card (static/js/app.js), so the page stays
    where it is - it does not reload and does not scroll away. The same template as
    on the Library and in a custom dashboard. The address is under /library, so
    whoever may open the Library may open it (the area "library").
    """
    days = _days(request, days, since, until)
    return templates.TemplateResponse(request, "_card_growth.html", _context(
        request, account, **cards.growth_data(days, _growth_disk(request, growth_disk))))


@router.get("/library/{library_id}", response_class=HTMLResponse)
def library_detail(
    request: Request,
    library_id: str,
    tab: str = "",
    search: str | None = None,
    sort: str = "size",
    page: int = 1,
    archived: int = 0,
    days: int | None = None,
    since: str | None = None,
    until: str | None = None,
    account: dict[str, Any] = Depends(require_login),
):
    """The detail of one library. The tabs are switched by a parameter in the address.

    Why a parameter and not JavaScript: every tab then has an address of its own,
    so the back button works, a link can be sent and the page need not load all
    of it in advance.
    """
    library_row = stats.library(library_id)
    if library_row is None:
        raise HTTPException(status_code=404, detail="Library not found.")
    # A library of another kind Jellyscope collects (music, books) has its own page (web/library_kinds.py);
    # a type nobody collects (photos...) has a tile, not a page.
    kind = library_kinds.KINDS.get(library_row["collection_type"] or "")
    if kind is not None:
        return kind.page(request, library_row, account)
    if not is_video_library(library_row["collection_type"]):
        raise HTTPException(status_code=404, detail="Library not found.")

    # A library that is no longer in Jellyfin has only its archive: it opens there (library/_removed.html says why).
    left = stats.left_in(library_id)
    if left and not tab:
        tab, archived = "media", 1
    if tab not in ("overview", "media", "activity"):
        tab = "overview"

    show_archived = bool(archived)
    context: dict[str, Any] = {
        "library": library_row,
        "left": left,
        "tab": tab,
        "search": search or "",
        "sort": sort,
        "archived": show_archived,
        "archived_count": stats.archived_count(library_id),
        "overview": stats.library_overview(library_id),
        # The button "work out the technical data" makes sense only with ffprobe -
        # from Jellyfin the data come by themselves at synchronisation.
        "tech_source": db.get_setting("tech_source", "jellyfin"),
    }

    if tab == "overview":
        context.update(
            codecs=stats.codec_breakdown(library_id),
            resolutions=stats.resolution_breakdown(library_id),
            languages_in_library=langstats.library_languages(
                langstats.colour_map(), library_id
            ),
        )
    elif tab == "media":
        per_page = 48
        # Series show in the list as one row, not by episodes -
        # see stats.library_rows(). Hence the paging too is counted
        # from groups, not from items.
        total = stats.library_rows_count(library_id, search, archived=show_archived)
        pages = max(1, (total + per_page - 1) // per_page)
        # A page past the end is the last one, as in the History - a huge
        # number from the address would not even fit into OFFSET.
        page = min(max(1, page), pages)
        context.update(
            items=stats.library_rows(per_page, (page - 1) * per_page, library_id,
                                     search, sort, archived=show_archived),
            total=total,
            page=page,
            pages=pages,
        )
        # The windows "assign to other titles" and "delete from the archive" - only
        # in the archive and only for the administrator. Items one by one, episodes
        # separately: assigning and deleting go by files. Deleting has a longer list -
        # a row is only a tick box, while with assigning there is a search in each.
        if show_archived and account.get("is_admin"):
            archived_items = stats.archived_items(library_id, limit=ARCHIVE_DELETE_LIMIT)
            context["to_delete"] = archived_items
            context["delete_limit"] = ARCHIVE_DELETE_LIMIT
            context["to_assign"] = archived_items[:ARCHIVE_ASSIGN_LIMIT]
            # And what can be merged into another library at once.
            context["merge_targets"] = stats.merge_targets(library_id)
    else:
        # Activity takes the chosen period like the other pages (a custom
        # range too, also one remembered from elsewhere). It used to have 90 days
        # fixed and one could not tell - whoever had 30 days elsewhere read numbers
        # for 90. Overview and Media stay without a period: they are about what is
        # in the library, not what was watched.
        period = _days(request, days, since, until)
        # The viewers and their last play - only with "...including who watched it".
        activity = stats.library_activity(
            library_id, period, with_viewers=access.account_sees(account, "library_who"))
        context.update(days=period, activity=activity)

    return templates.TemplateResponse(
        request, "library_detail.html", _context(request, account, **context)
    )


@router.get("/series/{series_id}", response_class=HTMLResponse)
def series_detail(
    request: Request, series_id: str, account: dict[str, Any] = Depends(require_login)
):
    """A series split into seasons and episodes in them.

    In the library's list a series is one row - otherwise a series of ten
    seasons would take half a page and everything else would be lost in it. The
    split into episodes is only here, where a person really looks for it.
    """
    series = stats.series_detail(series_id)
    if not series:
        raise HTTPException(status_code=404, detail="Series not found.")

    return templates.TemplateResponse(request, "series_detail.html", _context(
        request, account,
        series=series,
        library=stats.library(series["library_id"]) if series["library_id"] else None,
        # Only for an administrator: the links carry the addresses of the server's apps.
        app_links=app_links.series_links(series_id, [e for s in series["seasons"] for e in s["episodes"]]) if account.get("is_admin") else [],
    ))


@router.get("/item/{item_id}", response_class=HTMLResponse)
def item_detail(
    request: Request, item_id: str, version: str | None = None,
    account: dict[str, Any] = Depends(require_login)
):
    """The detail of one item - with all its audio streams and subtitles."""
    item_row = stats.item(item_id)
    if item_row is None:
        raise HTTPException(status_code=404, detail="Item not found.")

    return templates.TemplateResponse(request, "item_detail.html", _context(
        request, account,
        item=item_row,
        # The range merges the measured value with what Jellyfin reports - see
        # stats.tech.RANGE_CASE. The template has nowhere to compute it.
        dynamic_range=stats.item_range(item_row),
        # The versions of a title (4K next to 1080p). `chosen_version` is the one whose data
        # are drawn; without the parameter it is the one Jellyfin takes for the
        # main one - the same the statistics are computed from.
        # Not `version_info`: that is the name of the app's version in the footer of base.html
        # and the list of files would overwrite it - the footer would show only "v".
        file_versions=stats.item_versions(item_id),
        chosen_version=version,
        # The switch in the "File" card: versions inside the item and other copies
        # of the same movie in the same library. It switches only the file (the path,
        # the data, the streams) - the rest of the page is the title's shared record.
        files_of_item=stats.title_files(item_id, version),
        streams=stats.item_streams(item_id),
        # "...including who watched it": without it the plays are not listed at all
        # (names, devices) - the template hides the section, it does not even get the data.
        playback=stats.item_playback(item_id) if access.account_sees(account, "library_who") else [],
        summary=stats.item_playback_summary(item_id),
        siblings=stats.sibling_episodes(item_row),
        app_links=app_links.with_app_links([item_row])[0]["app_links"] if account.get("is_admin") else [],
        # An archived title that is live elsewhere: the window for assigning it has it chosen already.
        same_title=stats.same_title_elsewhere(item_id) if item_row["is_missing"] and account.get("is_admin") else None,
    ))


@router.post("/series/{series_id}/refresh")
async def series_refresh(request: Request, series_id: str,
                         account: dict[str, Any] = Depends(require_admin)):
    """Reads the metadata of all episodes of a series again - images included.

    The same action as with one episode, only for the whole series: after fixing
    a wrongly identified series in Jellyfin all the episodes change at once.
    """
    result = await scanner.refresh_series(series_id)
    if result.get("status") != "ok":
        _flash(request, result.get("message", "It did not work."), "error")
        return RedirectResponse(f"/series/{series_id}", status_code=303)

    message = i18n.translate_plural("Metadata reloaded: {n} episodes", result["episode_count"])
    tech = result.get("tech") or {}
    if tech.get("ok"):
        message += " " + _t("(including measuring the files)")
    _flash(request, message, "success")
    return RedirectResponse(f"/series/{series_id}", status_code=303)


@router.post("/item/{item_id}/refresh")
async def item_refresh(
    request: Request,
    item_id: str,
    account: dict[str, Any] = Depends(require_admin),
):
    """Reads the metadata of one item from Jellyfin again.

    Unlike the library synchronisation, a single id is asked for - whoever
    fixed a year or a stream's language in Jellyfin need not wait for the nightly
    pass through the whole library. Jellyfin is only read from.
    """
    result = await scanner.refresh_item(item_id)
    if result.get("status") != "ok":
        _flash(request, result.get("message", "It did not work."), "error")
        return RedirectResponse(f"/item/{item_id}", status_code=303)

    message = _t("Metadata reloaded: {name}").format(
        name=result.get("name", "")).strip()
    tech = result.get("tech") or {}
    if tech.get("ok"):
        message += " " + _t("(including measuring the file)")
    elif tech.get("failed"):
        message += " " + _t("(the file could not be measured, see the Log)")
    _flash(request, message, "success")
    return RedirectResponse(f"/item/{item_id}", status_code=303)


@router.get("/image/{item_id}")
async def item_image(
    request: Request,
    item_id: str,
    kind: str = "Primary",
    w: int = 400,
    tag: str = "",
    account: dict[str, Any] = Depends(require_login),
):
    """An item's image - downloaded from Jellyfin and saved to the disk.

    Images are passed through our server on purpose: neither Jellyfin's address
    nor the API key ever gets into a page in the browser.

    Every image is downloaded only once. Without this memory a grid of fifty
    tiles would mean fifty queries to Jellyfin at every load.
    """
    if kind not in ("Primary", "Backdrop", "Thumb", "Logo"):
        kind = "Primary"
    # One of a few fixed widths, rounded up (images.WIDTHS): every width would be another file.
    w = next((width for width in images.WIDTHS if width >= w), images.WIDTHS[-1])

    # The id from the address is used further **only in this checked form** - and
    # that in both places: in the file's name in the cache and in the query to
    # Jellyfin.
    #
    # Why in the query too: the id goes into the path `/Items/<id>/Images/<kind>`.
    # Were a question mark or a slash left in it, a signed-in reader could use
    # that path to ask for another endpoint of Jellyfin - and that one is asked
    # with our API key, that is with the administrator's rights. An id from
    # Jellyfin is always a hexadecimal GUID, so this filter throws nothing valid away.
    # `isascii`: isalnum() alone lets through letters and digits outside ASCII too
    # ("é", "²"), which do not belong in a file name in the cache (images.py refuses them).
    # At most 64 characters (a GUID has 32, with dashes 36): a longer name is "File name too long"
    # when the cache is asked - a 500 instead of a 404.
    safe_id = "".join(c for c in item_id if c.isascii() and (c.isalnum() or c in "-_"))
    if not safe_id or safe_id != item_id or len(safe_id) > 64:
        raise HTTPException(status_code=404, detail="Invalid id.")

    # The image's tag (ImageTags from Jellyfin) is a part of the file's name.
    # So the cache need not be "invalidated" in any way: another image
    # has another tag, hence another address and another file. Without it
    # Jellyscope kept the first image for ever - even after a person fixed it in
    # Jellyfin, because a wrongly identified item had a wrong poster.
    # Only the tag stored with the item is kept (images.item_image), any other is dropped.
    safe_tag = images.clean_tag(tag)

    # Where the image lies and where it is taken from only the store knows (jellyscope/images.py):
    # from the disk, otherwise from Jellyfin - and then it is saved, so that it is downloaded only once.
    result = await images.item_image(safe_id, kind, w, safe_tag)
    if result is None:
        # A bare 404 the browser keeps for five minutes, as My account's picture: every page asked a Jellyfin that is
        # down again for every poster (audit 14 Dec 2026, A4-08).
        return Response(status_code=404, headers={"Cache-Control": "private, max-age=300"})

    content, media_type = result
    return Response(
        content,
        media_type=media_type,
        # `private`: the image is behind the sign-in - a shared cache in front of Jellyscope must not keep it.
        headers={"Cache-Control": "private, max-age=604800"},
    )
