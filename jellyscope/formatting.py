"""Numbers turned into text for people.

"1099511627776" tells nobody anything. "1,0 TB" does. All such conversions are
here, so they need not repeat in the templates and look the same everywhere.

They register as Jinja2 filters, so a template then says:
    {{ item.size_bytes | bytes }}
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, UTC
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import db, i18n
from .i18n import translate as _t

_UNITS = ["B", "KB", "MB", "GB", "TB", "PB"]

# How a number is written in a language: (the decimal separator, the one after the thousands). The page's
# JavaScript writes its numbers in the page's language (toLocaleString), so the server writes them the same
# way - an English reader took the decimal comma of "12,5 %" for a thousands separator. A language not listed
# keeps the notation the application always had: a decimal comma and a space after the thousands.
NUMBER_SEPARATORS: dict[str, tuple[str, str]] = {"en": (".", ",")}
_USUAL_SEPARATORS = (",", " ")

# How a language writes a date when Settings -> Interface says "by the language": with the year, without it (the axis of a
# chart) and the short names of its months. With a number for the month, "1.8.2026" in an English page is 8 January to an
# American. A language not listed writes the numbers the application always did.
DATE_NOTATIONS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "en": ("{d} {month} {y}", "{d} {month}",
           ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")),
    "es": ("{d} {month} {y}", "{d} {month}",
           ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic")),
}
_USUAL_DATE: tuple[str, str, tuple[str, ...]] = ("{d}.{m}.{y}", "{d}.{m}.", ())


def in_notation(text: str, language: str | None = None) -> str:
    """A number as Python writes it ("1,234.5") in the notation of a language (the page's by default)."""
    decimal, thousands = NUMBER_SEPARATORS.get(language or i18n.current_language(), _USUAL_SEPARATORS)
    return text.translate({ord("."): decimal, ord(","): thousands})


def _number(value: Any) -> float | None:
    """A value of the data as a number: an empty one is zero, what is no number is None - a template shows a dash and does
    not fail because of it."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return None


def ticks_seconds(value: Any) -> float:
    """Jellyfin's "tick" to seconds. One tick is 100 nanoseconds.

    An empty value is zero, not an error: the length is missing for items not
    synchronised yet.
    """
    return (_number(value) or 0) / 10_000_000


def bytes_human(value: Any, language: str | None = None) -> str:
    """The size of a file in units a person can read (in the notation of `language`, the page's by default)."""
    size = _number(value)
    if not size:
        return "-"
    # A library that got smaller added less than nothing.
    sign, size = "-" if size < 0 else "", abs(size)

    index = 0
    while size >= 1024 and index < len(_UNITS) - 1:
        size /= 1024
        index += 1

    # Bytes and kilobytes without a decimal place - for them it would carry
    # no information.
    return f"{sign}{number_in_unit(size, whole=index <= 1, language=language)} {_UNITS[index]}"


def number_in_unit(value: float, whole: bool = False, language: str | None = None) -> str:
    """The number of a size as it is written: "28,8" or "145" ("28.8" in English).

    One place for the tiles and the charts. When it was in two, they drifted
    apart: a chart wrote "29 TB" where the tile next to it wrote "28,8 TB",
    and that made half a terabyte of difference between two numbers about
    the same thing.
    """
    if whole or value >= 100:
        return in_notation(f"{value:,.0f}", language)
    return in_notation(f"{value:.1f}", language)


def hours_human(value: Any) -> str:
    """Hours as "3 h 42 min" instead of "3.7"."""
    hours = _number(value)
    if hours is None:
        return "-"
    if hours <= 0:
        return "0 min"

    total_minutes = int(round(hours * 60))
    if total_minutes < 60:
        return f"{total_minutes} min"

    whole_hours, minutes = divmod(total_minutes, 60)
    if whole_hours >= 100:
        return f"{number(whole_hours)} h"
    return f"{whole_hours} h {minutes:02d} min"


def hours_hhmm(value: Any) -> str:
    """Hours as "12:24" instead of "12 h".

    In the charts, hours are written as decimals, and above ten the decimal
    places are cut off, because "40" reads better on an axis than "39,6". For
    a particular value, though, it means a day with 34.52 hours reports 35
    hours - nearly half an hour that never was. And "34,5 h" says half an
    hour to nobody; hours and minutes do.

    Switched on in Settings -> Interface; see exact_time().
    """
    hours = _number(value)
    if hours is None:
        return "-"
    minutes = int(round(max(0.0, hours) * 60))
    return f"{minutes // 60}:{minutes % 60:02d}"


def _switched_on(key: str) -> bool:
    """Is a switch of Settings -> Interface that is off by default on?"""
    try:
        return (db.get_setting(key, "0") or "0").strip() == "1"
    except Exception:                       # noqa: BLE001
        # Drawing a chart must not depend on whether the database is at
        # hand. That happens during a migration (the settings table does not
        # exist yet) and in tests that try just the shape of a chart.
        # Off is the default state, so nothing is lost.
        return False


def exact_time() -> bool:
    """Is the time in the charts to be written exact to the minute?

    Rounding is the default - round numbers read better in a chart, and they
    are enough for most people. Whoever needs precision switches it in the
    settings.
    """
    return _switched_on("ui_exact_time")


def dates_by_language() -> bool:
    """Does every language write dates its own way (DATE_NOTATIONS)? Off, they are the same in all: 1.8.2026."""
    return _switched_on("ui_dates_by_language")


def seconds_human(value: Any) -> str:
    seconds = _number(value)
    return "-" if seconds is None else hours_human(int(seconds) / 3600)


def timecode(value: Any) -> str:
    """The time in the shape a player shows: 1:17:04, or 17:04.

    Why not "1 h 17 min" as elsewhere: this number is compared with what the
    viewer has on the screen in front of them. When it says 00:01:17 there,
    the same has to stand here too, otherwise one has to recount it.

    Hours are printed only when there are some - "00:17:04" for a
    quarter-hour episode only takes up space.
    """
    total = _number(value)
    if total is None:
        return "-"
    hours, rest = divmod(max(0, int(total)), 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def bitrate_human(value: Any) -> str:
    """The bitrate in Mb/s - the unit quality is talked about in."""
    bits = _number(value)
    if bits is None or bits <= 0:
        return "-"
    if bits < 1_000_000:
        return f"{bits / 1000:.0f} kb/s"
    return f"{in_notation(f'{bits / 1_000_000:.1f}')} Mb/s"


def resolution_human(height: Any, width: Any = None) -> str:
    """The resolution group from the dimensions of the picture.

    The **width** decides, not the height. Movies shot in a widescreen format
    have the black bars baked into the picture, so a 4K movie in 2.40:1 has
    the dimensions 3840x1608 - the height 1608 is below the 1080p thresholds,
    and by it such a movie would come out as "1080p". The width 3840 is
    unambiguous, though.

    The height is used only as a fallback when the width is not known (older
    records) - and also as a safeguard for content that is narrow and tall
    the other way round.
    """
    try:
        h = int(height or 0)
        w = int(width or 0)
    except (TypeError, ValueError):
        return "-"
    if h <= 0 and w <= 0:
        return "-"
    if w >= 3400 or h >= 2000:
        return "4K"
    if w >= 1800 or h >= 1000:
        return "1080p"
    if w >= 1200 or h >= 700:
        return "720p"
    if w >= 900 or h >= 500:
        return "576p"
    return f"{h}p" if h > 0 else f"{w}x?"


# How the inner shortcut of a range is written for a person. "DOVI" is our
# notation, not the name of the technology, and "unknown" was an outright
# programmer's shortcut - and both used to show in the chart as they stand in
# the database.
RANGE_LABELS = {"SDR": "SDR", "HDR": "HDR", "DOVI": "Dolby Vision"}


def date_notation(language: str | None = None) -> tuple[str, str, tuple[str, ...]]:
    """How a date is written now in a language (the page's by default), see DATE_NOTATIONS. The page's calendar gets it too."""
    return DATE_NOTATIONS.get(language or i18n.current_language(), _USUAL_DATE) if dates_by_language() else _USUAL_DATE


def _written(day: date, pattern: str, months: tuple[str, ...]) -> str:
    return pattern.format(d=day.day, m=day.month, y=day.year, month=months[day.month - 1] if months else "")


def _day(iso: Any) -> date | None:
    try:
        return date.fromisoformat(str(iso or "")[:10])
    except ValueError:
        return None


def date_human(iso: Any, language: str | None = None) -> str:
    """2026-08-01 -> 1.8.2026, or 1 Aug 2026 where dates follow the language. What is no date is empty."""
    day = _day(iso)
    pattern, _short, months = date_notation(language)
    return _written(day, pattern, months) if day else ""


def day_label(day: date) -> str:
    """A day of these weeks, without its year: 01.08., or 1 Aug."""
    if not dates_by_language():
        return day.strftime("%d.%m.")
    _pattern, short, months = date_notation()
    return _written(day, short, months)


def moment_label(moment: datetime, numbers: bool = False) -> str:
    """A moment of these days, without its year: 01.08. 14:05. `numbers` = whatever the settings say (the API)."""
    return moment.strftime("%d.%m. %H:%M") if numbers else f"{day_label(moment)} {moment:%H:%M}"


def chart_day(label: Any, axis: bool = False) -> str:
    """The label of a chart's point: a day (2026-08-01) as dates are written, on the axis without its year - nobody asks for
    it there and it takes space. Any other label (an hour, "02.08. 22:11") is finished already."""
    text = str(label)
    day = _day(text) if len(text) == 10 and dates_by_language() else None
    if day:
        return day_label(day) if axis else date_human(text)
    return text[5:] if axis and re.match(r"\d{4}-", text) else text


def month_number(name: str) -> int | None:
    """The month a person named ("Aug", "august", "ago") in any language that writes the names."""
    return next((number for _pattern, _short, months in DATE_NOTATIONS.values() for number, month in enumerate(months, 1)
                 if month[:3].lower() == name[:3].lower()), None)


def video_range_human(value: Any) -> str:
    """The dynamic range for a person. What we do not know is admitted."""
    return RANGE_LABELS.get(str(value or "").strip().upper()) or _t("unknown#neuter")


def number(value: Any, language: str | None = None) -> str:
    """A whole number with the thousands separated ("1 234", in English "1,234")."""
    try:
        return in_notation(f"{int(value or 0):,}", language)
    except (TypeError, ValueError):
        return "-"


def decimal(value: Any, places: int = 1) -> str:
    """A number with a fixed number of decimal places, without the thousands separated ("2,5", in English "2.5")."""
    try:
        return in_notation(f"{float(value or 0):.{places}f}")
    except (TypeError, ValueError):
        return "-"


def percent(value: Any, decimals: int = 0) -> str:
    text = decimal(value, decimals)
    return text if text == "-" else f"{text} %"


def zone():
    """The application's time zone. `None` means "what the system says".

    One place for the whole application. Without it, it depended on the
    zone of the machine - and when the server ran in UTC and someone looked
    from Prague, the evening peak in the charts "came" two hours earlier
    than they lived it.

    A `ZoneInfo` is returned, not an offset in hours: the offset changes
    during the year (summer time), and a record stored in March has to be
    converted differently from a record of December.
    """
    name = (db.get_setting("app_timezone", "") or "").strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        # A nonsense zone must not bring the printing of times down - the system's instead.
        return None


def step_label(minutes: Any) -> str:
    """The length of a chart's step: "6 h", "45 min", "2 dny"."""
    m = int(_number(minutes) or 0)
    if m <= 0:
        return "-"
    if m < 90:
        return f"{m} min"
    if m < 60 * 36:
        hours = round(m / 60)
        return f"{hours} h"
    days = round(m / 60 / 24)
    return plural("{n} days", days)


def local_datetime_human(value: Any, language: str | None = None) -> str:
    """A moment in local time already (a datetime without a zone, as the tasks' schedule computes it) printed
    like datetime_human - without converting it from UTC first."""
    if not isinstance(value, datetime):
        return "-"
    return f"{date_human(value, language)} {value:%H:%M}" if dates_by_language() else value.strftime("%d.%m.%Y %H:%M")


def datetime_human(value: Any, language: str | None = None) -> str:
    """A stored time (UTC) converted to the application's time and printed nicely."""
    if not value:
        return "-"
    text = str(value)
    parsed = _parse_any(text)
    if parsed is None:
        return text

    return local_datetime_human(parsed.astimezone(zone()), language)


# A text with a count in the current language, in the form the number needs: plural("{n} records", 3).
plural = i18n.translate_plural


def moment_human(value: Any) -> str:
    """A stored time (UTC) in the application's zone, without its year - see moment_label."""
    parsed = _parse_any(str(value or ""))
    return moment_label(parsed.astimezone(zone())) if parsed else ""


def relative_human(value: Any) -> str:
    """"4 minutes ago" - for current data more readable than the exact time."""
    parsed = _parse_any(str(value or ""))
    if parsed is None:
        return "-"

    delta = datetime.now(UTC) - parsed
    if delta < timedelta(0):
        return _t("in a moment")
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return _t("just now")
    # The preposition and the unit are part of the translation: English says
    # "5 min ago", Czech "před 5 min" - the order differs, so putting it
    # together from pieces would not do.
    if seconds < 3600:
        return _t("{n} min ago").format(n=seconds // 60)
    if seconds < 86400:
        return _t("{n} h ago").format(n=seconds // 3600)
    days = seconds // 86400
    if days < 31:
        return plural("{n} days ago", days)
    return datetime_human(value)


def _parse_any(text: str) -> datetime | None:
    """Tries to read a time in several formats.

    Our own format is just one, but Jellyfin sends times its own way (with a T,
    with a Z, with a varying number of decimal places), so we have to be lenient.
    """
    if not text:
        return None

    candidate = text.strip().replace("Z", "+00:00")

    # Jellyfin sends up to 7 decimal places of a second, Python handles 6 at most.
    # So the fractional part is cut to six digits and the rest (a possible time
    # zone) is left in place.
    match = re.match(r"^(.*?)\.(\d+)(.*)$", candidate)
    if match:
        head, fraction, tail = match.groups()
        candidate = f"{head}.{fraction[:6]}{tail}"

    for parser in (
        lambda t: datetime.fromisoformat(t),
        lambda t: datetime.strptime(t, db.TIME_FORMAT),
    ):
        try:
            parsed = parser(candidate)
        except ValueError:
            continue
        # A time without a zone is taken for UTC - that is how we store it.
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed

    return None


# Why Jellyfin transcodes - its codes (TranscodeReason) and a sentence for a person.
#
# The code used to be printed as it came: "VideoCodecNotSupported,
# AudioCodecNotSupported". In History it did not even wrap for the missing
# space, and in the chart on Insights it was cut to "AudioCodecNotSupp...".
# The sentences are short and start with a small letter so they can be put
# one after another ("nepodporovany kodek videa, nepodporovany kodek zvuku");
# only the start of the whole text gets a capital letter. A code that is not
# here (a newer Jellyfin) shows as it came - better a foreign code than an
# empty space.
TRANSCODE_REASONS: dict[str, str] = {
    "ContainerNotSupported": "unsupported container",
    "VideoCodecNotSupported": "unsupported video codec",
    "AudioCodecNotSupported": "unsupported audio codec",
    "SubtitleCodecNotSupported": "unsupported subtitle format",
    "AudioIsExternal": "audio in a separate file",
    "SecondaryAudioNotSupported": "unsupported additional audio track",
    "VideoProfileNotSupported": "unsupported video profile",
    "VideoLevelNotSupported": "unsupported video level",
    "VideoResolutionNotSupported": "unsupported resolution",
    "VideoBitDepthNotSupported": "unsupported video bit depth",
    "VideoFramerateNotSupported": "unsupported frame rate",
    "RefFramesNotSupported": "unsupported number of reference frames",
    "AnamorphicVideoNotSupported": "unsupported anamorphic video",
    "InterlacedVideoNotSupported": "unsupported interlaced video",
    "AudioChannelsNotSupported": "unsupported number of audio channels",
    "AudioProfileNotSupported": "unsupported audio profile",
    "AudioSampleRateNotSupported": "unsupported audio sample rate",
    "AudioBitDepthNotSupported": "unsupported audio bit depth",
    "ContainerBitrateExceedsLimit": "bitrate over the limit",
    "VideoBitrateNotSupported": "video bitrate too high",
    "AudioBitrateNotSupported": "audio bitrate too high",
    "UnknownVideoStreamInfo": "missing video details",
    "UnknownAudioStreamInfo": "missing audio details",
    "DirectPlayError": "direct play error",
    "VideoRangeTypeNotSupported": "unsupported HDR format",
    "VideoCodecTagNotSupported": "unsupported video codec tag",
    "StreamCountExceedsLimit": "too many streams in the file",
}


def transcode_reasons_text(text: Any) -> str:
    """Jellyfin's reason codes ("A,B" and "A, B") as a sentence for a person."""
    codes = [code.strip() for code in str(text or "").split(",") if code.strip()]
    sentences = [_t(TRANSCODE_REASONS[code]) if code in TRANSCODE_REASONS else code for code in codes]
    result = ", ".join(sentences)
    return result[:1].upper() + result[1:]


def episode_code(row: Any) -> str:
    """"S01E03" from a row with `parent_index_number` and `index_number`, otherwise empty.

    In one place, not in every template: the copies asked for truthiness, and
    the episode code quietly disappeared for specials (season 0).
    """
    season = (row or {}).get("parent_index_number")
    episode = (row or {}).get("index_number")
    if season is None or episode is None:
        return ""
    return f"S{int(season):02d}E{int(episode):02d}"


def register(env: Any) -> None:
    """Adds every filter to the Jinja2 environment."""
    from jinja2 import pass_context

    env.filters.update({
        "bytes": bytes_human,
        "ticks": ticks_seconds,
        "hours": hours_human,
        "seconds": seconds_human,
        "timecode": timecode,
        "bitrate": bitrate_human,
        "resolution": resolution_human,
        "number": number,
        "decimal": decimal,
        "percent": percent,
        # The date as a person writes it into the period filter - so it is one
        # date on the page, not two different notations of the same. `pass_context`:
        # a date written in a template (an example in a field) would be computed only
        # once, in the language of the first reader.
        "date": pass_context(lambda _context, iso: date_human(iso)),
        "chart_day": chart_day,
        "datetime": datetime_human,
        "local_datetime": local_datetime_human,
        "moment": moment_human,
        "relative": relative_human,
        "step_label": step_label,
        "video_range": video_range_human,
        "transcode_reasons": transcode_reasons_text,
        "episode_code": episode_code,
    })
    # How the page's calendar and the fields of a period write dates (base.html, _macros.html).
    env.globals["date_notation"] = date_notation
    # A number with the right word form ("1 album", "3 alba", "5 alb") - a function, it takes three keys.
