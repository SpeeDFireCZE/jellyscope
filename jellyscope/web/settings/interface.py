"""The interface, checking for updates and the language.

A part of the subpackage web/settings (see jellyscope/web/settings/__init__.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData
from typing import Any

from ... import cards, db, i18n, navigation, updates
from ...config import use_time_zone
from ...i18n import translate as _t
from ..base import (
    LIMIT_MAX,
    LIMIT_MIN,
    LIMITS,
    MAP_BASEMAPS,
    SEASON_DAY,
    SELF_REFRESH_KEY,
    SKINS,
    YEAR_REVIEW_FROM,
    YEAR_REVIEW_KEY,
    YEAR_REVIEW_TO,
    ZOOM_MODES,
    _clamp,
    _flash,
    require_admin,
    sent_form,
)
from .common import _zone_exists

router = APIRouter()

def _year_review_days(form: FormData) -> dict[str, str] | None:
    """From which day to which the Year in review is open, as the two settings hold it. {} = the form does not say (an older
    page) or says what its lists do not have: the days stay. None = the last day is before the first."""
    days = [f"{form.get(f'{end}_month')}-{form.get(f'{end}_day')}" for end in ("year_from", "year_to")]
    if not all(map(SEASON_DAY.fullmatch, days)):
        return {}
    first, last = ((day[:2] == "01", day) for day in days)                # December comes before January
    return dict(zip((YEAR_REVIEW_FROM, YEAR_REVIEW_TO), days)) if first <= last else None


@router.post("/settings/interface")
def settings_interface(request: Request, form: FormData = Depends(sent_form),
                       account: dict[str, Any] = Depends(require_admin)):
    """Settings → Interface: the limits of long lists, the map, the skin, the dashboard for everyone.

    The limits are cut to their bounds at saving already (`_clamp`) and to be safe
    again at reading (`_limits`): the form then shows exactly the number that
    holds. An empty or nonsense field means the default. The rows of the *Arr, Seerr and
    music tables are in the form only with a connected app (music only with music); what is
    not in it is left alone.
    """
    values = {name: _clamp(str(form[name]), LIMIT_MIN, LIMIT_MAX, fallback)
              for key, default, default_mobile in LIMITS
              for name, fallback in ((key, default), (key + "_mobile", default_mobile)) if name in form}
    # Anything outside the known modes is a typo or a forged form - in both cases the right answer is the
    # default, not saving it. (The OSM basemap sends the viewers' browsers to a foreign server: only an explicit "osm".)
    for key, modes, default in (("ui_map_zoom", ZOOM_MODES, "click"), ("ui_map_base", MAP_BASEMAPS, "drawn"), ("ui_skin", SKINS, "new")):
        values[key] = str(form[key]) if form.get(key) in modes else default
    values.update({key: "1" if form.get(key) == "1" else "0" for key in ("ui_exact_time", "ui_dates_by_language")})
    # The seasonal decoration, the Year in review and the cards that refresh by themselves are on by default: only an
    # explicit "0" switches one off - a form without the field (another card, an older page) leaves it on.
    values.update({key: "0" if form.get(key) == "0" else "1" for key in ("ui_events", YEAR_REVIEW_KEY, SELF_REFRESH_KEY)})
    year_review_days = _year_review_days(form)
    db.set_settings(values | (year_review_days or {}))
    dashboard_name, ui_default_page = str(form.get("dashboard_name") or ""), str(form.get("ui_default_page") or "")
    # The dashboard for everyone has a name that goes into the menu. It is checked whenever
    # somebody sends it or switches the dashboard on; an invalid one is not saved and the
    # previous one holds. Without a valid name the dashboard is not switched on - there
    # would be nothing to write in the menu. The other settings are saved all the same.
    wants_dashboard = form.get("ui_dashboard") == "1"
    name_error = None
    if wants_dashboard or dashboard_name.strip():
        try:
            db.set_setting(cards.NAME_KEY, cards.check_dashboard_name(dashboard_name))
        except cards.InvalidDashboardName as error:
            name_error = error
    # Switching on with an invalid name is not possible, even though a dashboard that is
    # off remembers the old one: the message says "cannot" and the dashboard is not to come
    # on silently under a name the administrator has just rewritten. One that is on stays on under the old name.
    if wants_dashboard and (not cards.dashboard_name()
                            or (name_error is not None and not cards.is_enabled())):
        wants_dashboard = False
    switching_on = wants_dashboard and not cards.is_enabled()
    db.set_setting(cards.ENABLED_KEY, "1" if wants_dashboard else "0")
    # The default page: "Automatic" clears the choice (the way of installations from before),
    # otherwise only a choice on offer now (a section with content, the custom dashboard while
    # it is on - so after the switch above). Anything else - a form without the field, an
    # unavailable or forged value - leaves the saved choice alone.
    if ui_default_page == navigation.AUTO:
        db.set_setting(navigation.DEFAULT_PAGE_KEY, "")
    elif ui_default_page in dict(navigation.default_page_options(account)):
        db.set_setting(navigation.DEFAULT_PAGE_KEY, ui_default_page)
    wrong = [i18n.translate_with(name_error.template, None, **name_error.values)] if name_error is not None else []
    if year_review_days is None:
        wrong.append(_t("The days of the Year in review stay as they were: the last one is before the first. Everything else is saved."))
    if wrong:
        _flash(request, " ".join(wrong), "error", translated=True)
        return RedirectResponse("/settings?section=interface", status_code=303)
    _flash(request, "Saved.", "success")

    # Whoever has just switched the dashboard on goes straight to building it - switching on
    # and building are two steps of the same thing, not two different places to look for.
    if switching_on and not cards.load_layout():
        return RedirectResponse("/dashboard", status_code=303)
    return RedirectResponse("/settings?section=interface", status_code=303)


@router.post("/settings/updates")
async def settings_updates(request: Request,
                           account: dict[str, Any] = Depends(require_admin)):
    """Checking for a new version by hand.

    Whether to ask regularly and when is set in Tasks like
    everything else that runs by itself - see the task "Check for updates".
    Only a one-off click is left here, which asks regardless of
    whether the task is on: that is an action, not a schedule.
    """
    result = await updates.check()
    new_release = bool(result.get("is_newer"))
    translations = int(result.get("new_translations") or 0)
    # Four answers, each different - a person is to know from the message what is
    # ahead before opening anything. "Something is new" without details would send
    # them searching.
    if result.get("status") == "error":
        _flash(request, "The check failed: {reason}", "error",
               reason=result.get("message", "?"))
    elif new_release and translations:
        _flash(request,
               "Version {version} is available, and new translations "
               "with it ({n} files). Both come down in one go.", "success",
               version=result.get("found_one", "?"), n=translations)
    elif new_release:
        _flash(request, "Version {version} is available.", "success",
               version=result.get("found_one", "?"))
    elif translations:
        _flash(request,
               "The release is current, but new translations have landed on "
               "GitHub ({n} files).", "success", n=translations)
    else:
        _flash(request, "You have the latest version and the latest translations.", "success")

    return RedirectResponse("/settings?section=general#version", status_code=303)


@router.post("/settings/language")
def settings_language(
    request: Request,
    ui_language: str = Form(i18n.DEFAULT_LANGUAGE),
    app_timezone: str = Form(""),
    account: dict[str, Any] = Depends(require_admin),
):
    if ui_language not in i18n.LANGUAGES:
        ui_language = i18n.DEFAULT_LANGUAGE
    db.set_setting("ui_language", ui_language)

    # The zone is saved only when Python knows it. A typo would otherwise make
    # times be written by the system, and nobody would know why.
    zone = app_timezone.strip()
    if _zone_exists(zone):
        db.set_setting("app_timezone", zone)
        # The process environment is rewritten right away - writing out times is
        # straight at once. The split into days in SQL only after a restart, see lifespan().
        use_time_zone(zone)
    else:
        _flash(request, "I do not know the time zone {zone}, so I kept the previous one.",
               "error", zone=zone)
        return RedirectResponse("/settings?section=general", status_code=303)

    # The message in the language the page shows in right away: the newly chosen language
    # of the server, unless the administrator has a language of their own (My account) - then that.
    own = account.get("ui_language")
    message_language = own if own in i18n.LANGUAGES else ui_language
    _flash(request, i18n.translate("Save language", message_language) + " ✓", "success", translated=True)
    return RedirectResponse("/settings?section=general", status_code=303)
