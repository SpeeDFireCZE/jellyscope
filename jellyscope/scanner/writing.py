"""Writing items, versions, images and streams; merging the archive into live items; cleaning up phantoms.

Part of the package scanner (see jellyscope/scanner/__init__.py)."""
from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any

from .. import db, images, same_title
from ..stats.kinds import REMOVED_AFTER_RUNS
from .item_types import WRITTEN_TYPES

log = logging.getLogger("jellyscope.scanner")


def write_versions(versions: list[tuple[str, list[dict[str, Any]]]]) -> int:
    """Store the titles' versions. What did not come with a title is deleted.

    The deleting is on purpose: when one of two versions is removed from the disk, Jellyfin stops sending it
    and the detail would keep a row promising a file that is not there.
    """
    if not versions:
        return 0
    now = db.utcnow()
    written = 0
    sizes: list[tuple[str, str, int]] = []
    with db.connect() as conn:
        for item_id, entries in versions:
            if not item_id or not entries:
                # An empty list does not mean "the files are gone" but "Jellyfin did not send them in this
                # answer" - say a request without `MediaSources` in `Fields`. Deleting by what nobody claimed
                # would erase versions in the detail that are still on the disk.
                continue
            conn.execute("DELETE FROM item_versions WHERE item_id = ?",
                         (item_id,))
            for v in entries:
                conn.execute(
                    "INSERT INTO item_versions (item_id, source_id, position,"
                    " name, path, container, video_codec, audio_codec,"
                    " audio_channels, width, height, bitrate, size_bytes,"
                    " video_range, runtime_ticks, audio_languages,"
                    " subtitle_languages, synced_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (item_id, v.get("source_id"), v.get("position") or 0,
                     v.get("name"), v.get("path"), v.get("container"),
                     v.get("video_codec"), v.get("audio_codec"),
                     v.get("audio_channels"), v.get("width"), v.get("height"),
                     v.get("bitrate"), v.get("size_bytes"),
                     v.get("video_range"), v.get("runtime_ticks"),
                     v.get("audio_languages"), v.get("subtitle_languages"),
                     now))
                written += 1
                if v.get("path") and v.get("size_bytes"):
                    sizes.append((item_id, v["path"], v["size_bytes"]))
        # A file transcoded over itself keeps its path, so Jellyfin keeps the item and only its size tells. What ffprobe
        # measured described the file before: the analysis takes it again - it passed it by for good, it goes only
        # through titles without data (the audit of 22 Dec 2026).
        conn.executemany("UPDATE items SET tech_source = NULL WHERE id = ? AND path = ? AND size_bytes <> ? AND tech_source = 'ffprobe'", sizes)
    return written


def _write_batch(
    items: list[tuple[Any, ...]],
    streams: list[tuple[str, list[dict[str, Any]]]],
    versions: list[tuple[str, list[dict[str, Any]]]],
    keep_existing_tech: bool,
) -> None:
    """Write one batch of a library's items. Runs in a thread, not on the event loop."""
    if items:
        _write_items(items, keep_existing_tech=keep_existing_tech)
    # Streams only after the items - they refer to them by a foreign key, so the item must exist in the database
    # already. The whole batch in one transaction: with one for every title the nightly sync of 40 000 titles waited
    # 200 000 times for the disk (the audit of 22 Dec 2026).
    with db.connect() as conn:
        for item_id, item_streams in streams:
            _write_streams(conn, item_id, item_streams)
    write_versions(versions)


def _write_items(rows: list[tuple[Any, ...]], keep_existing_tech: bool) -> None:
    """Write a batch of items.

    `keep_existing_tech` handles a fine but important detail: when ffprobe is the source of the technical data,
    a usual library sync must not overwrite the values measured before with empty ones. COALESCE(?, column)
    means "take the new value, and when it is NULL, keep the original".
    """
    if keep_existing_tech:
        tech_update = """
                    container       = COALESCE(excluded.container, items.container),
                    video_codec     = COALESCE(excluded.video_codec, items.video_codec),
                    audio_codec     = COALESCE(excluded.audio_codec, items.audio_codec),
                    audio_channels  = COALESCE(excluded.audio_channels, items.audio_channels),
                    width           = COALESCE(excluded.width, items.width),
                    height          = COALESCE(excluded.height, items.height),
                    bitrate         = COALESCE(excluded.bitrate, items.bitrate),
                    size_bytes      = COALESCE(excluded.size_bytes, items.size_bytes),
                    video_range     = COALESCE(excluded.video_range, items.video_range),
                    video_range_reported = excluded.video_range_reported,
                    audio_languages = COALESCE(excluded.audio_languages, items.audio_languages),
                    subtitle_languages = COALESCE(excluded.subtitle_languages, items.subtitle_languages),
                    default_audio_language = COALESCE(excluded.default_audio_language,
                                                      items.default_audio_language),
                    tech_source     = COALESCE(excluded.tech_source, items.tech_source),
                    tech_updated_at = COALESCE(excluded.tech_updated_at, items.tech_updated_at),
        """
    else:
        tech_update = """
                    container       = excluded.container,
                    video_codec     = excluded.video_codec,
                    audio_codec     = excluded.audio_codec,
                    audio_channels  = excluded.audio_channels,
                    width           = excluded.width,
                    height          = excluded.height,
                    bitrate         = excluded.bitrate,
                    size_bytes      = excluded.size_bytes,
                    video_range     = excluded.video_range,
                    video_range_reported = excluded.video_range_reported,
                    audio_languages = excluded.audio_languages,
                    subtitle_languages = excluded.subtitle_languages,
                    default_audio_language = excluded.default_audio_language,
                    tech_source     = excluded.tech_source,
                    tech_updated_at = excluded.tech_updated_at,
                    tech_error      = NULL,
                    tech_error_values = NULL,
        """

    sql = f"""
        INSERT INTO items (
            id, name, type, library_id, series_id, series_name, season_name,
            index_number, parent_index_number, production_year, runtime_ticks,
            date_created, path, tmdb_id, genres, container, video_codec, audio_codec,
            audio_channels, width, height, bitrate, size_bytes, video_range,
            video_range_reported,
            audio_languages, subtitle_languages, default_audio_language,
            tech_source, tech_updated_at, series_image_tag, image_tag, synced_at, first_seen_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            type = excluded.type,
            library_id = excluded.library_id,
            series_id = excluded.series_id,
            series_name = excluded.series_name,
            genres = excluded.genres,
            season_name = excluded.season_name,
            index_number = excluded.index_number,
            parent_index_number = excluded.parent_index_number,
            production_year = excluded.production_year,
            runtime_ticks = excluded.runtime_ticks,
            date_created = excluded.date_created,
            path = excluded.path,
            -- COALESCE: when Jellyfin does not send tmdb_id this time (metadata
            -- not found), the stored one must not be overwritten with NULL - we
            -- would lose the only thing by which items can be merged.
            tmdb_id = COALESCE(excluded.tmdb_id, items.tmdb_id),
            {tech_update}
            image_tag = excluded.image_tag,
            series_image_tag = excluded.series_image_tag,
            synced_at = excluded.synced_at,
            is_missing = 0
    """

    # Which items changed their image? We must ask BEFORE writing - afterwards the new tag is in the database and
    # the difference could not be told.
    changed = _items_with_new_image(rows)

    with db.connect() as conn:
        # first_seen_at = this sync's stamp (the row's last value), and only for a row that is new.
        conn.executemany(sql, [(*row, row[-1]) for row in rows])

    # Only after the write: if the write failed, we would delete images for nothing.
    if changed:
        _forget_images(changed)


# In an item's row (see _item_row) the image tag is the second to last and the id the first.
_ID_COLUMN = 0
_SERIES_COLUMN = 4
_SERIES_IMAGE_TAG_COLUMN = -3
_IMAGE_TAG_COLUMN = -2


def _items_with_new_image(rows: list[tuple[Any, ...]]) -> list[str]:
    """Which images no longer hold - ids of items and ids of series.

    Jellyfin reports the tag (`ImageTags.Primary`) with every item. When it changes, the poster is a different
    one - typically because somebody fixed a wrongly identified item in Jellyfin.

    With a series it is a step more complex: we have no item for it, but the poster is downloaded under its id.
    So Jellyfin also reports `SeriesPrimaryImageTag` with every episode - the tag of its series' poster. When it
    changes, we return **the series' id**, so that its image is dropped too.
    """
    by_id = {str(row[_ID_COLUMN]): row[_IMAGE_TAG_COLUMN]
             for row in rows if row[_ID_COLUMN]}
    series = {str(row[_SERIES_COLUMN]): row[_SERIES_IMAGE_TAG_COLUMN]
              for row in rows if row[_SERIES_COLUMN]}
    if not by_id:
        return []

    changed: list[str] = []
    for row in db.query_all_in("SELECT id, image_tag FROM items WHERE id IN ({})", list(by_id)):
        old_tag, new_tag = row["image_tag"], by_id[str(row["id"])]
        if old_tag and new_tag and old_tag != new_tag:
            changed.append(str(row["id"]))

    # Series: it is enough to ask one episode of each - all have the same tag of the series' poster.
    with db.connect() as conn:
        for series_id, new_tag in series.items():
            if not new_tag:
                continue
            row = conn.execute(
                "SELECT series_image_tag FROM items "
                " WHERE series_id = ? AND series_image_tag IS NOT NULL LIMIT 1",
                (series_id,)).fetchone()
            old_tag = row["series_image_tag"] if row else None
            # No stored tag means either a series we have not seen yet (so nothing can be in the cache), or a
            # database from before this column - and a poster lies there we do not know still holds. The column
            # came to be exactly because of it, so we drop it once; next time there is something to compare.
            if old_tag != new_tag:
                changed.append(series_id)
    return changed


def _forget_images(ids: list[str]) -> int:
    """Delete these items' images from the cache.

    Where the images lie and what they are called only the store knows (jellyscope/images.py). All kinds and
    sizes are deleted - when the poster changed, there is no point trusting even the backdrop.

    It is not just a clean-up: while the file lies there, we serve the old image and the user has no way to get
    to the new one.
    """
    deleted = images.forget_items(ids)
    if deleted:
        log.info("forgot %s images that no longer match Jellyfin", deleted)
    return deleted


def save_streams(item_id: str, streams: list[dict[str, Any]]) -> None:
    """Rewrite one item's streams (a batch of them: _write_batch)."""
    if streams:
        with db.connect() as conn:
            _write_streams(conn, item_id, streams)


def _write_streams(conn: Any, item_id: str, streams: list[dict[str, Any]]) -> None:
    """Delete first, then insert. If we only inserted, streams that are no longer in the file would stay hanging
    after it was transcoded."""
    conn.execute("DELETE FROM item_streams WHERE item_id = ?", (item_id,))
    # A freshly measured file beats the guess from the name: if the guess stayed, it would be added to the
    # summary even after the language is known.
    conn.execute("UPDATE items SET audio_from_name = NULL, "
                 "subtitle_from_name = NULL WHERE id = ?", (item_id,))
    # ON CONFLICT ... DO UPDATE instead of SQLite's INSERT OR REPLACE - SQLite and PostgreSQL both understand
    # it. And it shows what exactly happens on a conflict, which was never clear with "REPLACE".
    conn.executemany(
        """
        INSERT INTO item_streams (
            item_id, stream_index, type, codec, language, language_source,
            title, channels, channel_layout, width, height, bitrate,
            is_default, is_forced, is_external
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT (item_id, stream_index) DO UPDATE SET
            type = excluded.type,
            codec = excluded.codec,
            language = excluded.language,
            language_source = excluded.language_source,
            title = excluded.title,
            channels = excluded.channels,
            channel_layout = excluded.channel_layout,
            width = excluded.width,
            height = excluded.height,
            bitrate = excluded.bitrate,
            is_default = excluded.is_default,
            is_forced = excluded.is_forced,
            is_external = excluded.is_external
        """,
        [
            (
                item_id, s.get("stream_index"), s.get("type"), s.get("codec"),
                s.get("language"), s.get("language_source"), s.get("title"),
                s.get("channels"), s.get("channel_layout"), s.get("width"),
                s.get("height"), s.get("bitrate"), s.get("is_default", 0),
                s.get("is_forced", 0), s.get("is_external", 0),
            )
            for s in streams
        ],
    )


def _unconfirmed_libraries(listed: list[dict[str, Any]]) -> list[str]:
    """Libraries with items in the library that this list left out, but not two lists in a row yet.

    At its start Jellyfin returns an empty or incomplete list of libraries. A library is gone only when it is
    missing from two lists in a row (`missing_runs`, see sync._sync_libraries); until then its items are not marked as
    gone (_mark_missing).
    """
    read = {library["id"] for library in listed}
    return sorted(row["library_id"] for row in db.query_all(
        "SELECT DISTINCT i.library_id FROM items i JOIN libraries l ON l.id = i.library_id"
        f" WHERE i.is_missing = 0 AND l.missing_runs < {REMOVED_AFTER_RUNS}") if row["library_id"] not in read)


def _library_names(ids: list[str]) -> list[str]:
    names = {row["id"]: row["name"] for row in db.query_all_in("SELECT id, name FROM libraries WHERE id IN ({})", ids)}
    return [names.get(library_id) or library_id for library_id in ids]


def archive(ids: list[str]) -> int:
    """Mark items as gone. Deletes nothing - the history refers to them."""
    if not ids:
        return 0
    with db.connect() as conn:
        for start in range(0, len(ids), 200):
            batch = ids[start:start + 200]
            marks = ",".join("?" for _ in batch)
            # With `main_id` too (copies of a movie, scanner/copies.py): a gone item is no copy, and nobody may
            # point at a gone main one.
            conn.execute(
                f"UPDATE items SET is_missing = 1, main_id = NULL WHERE id IN ({marks})",
                tuple(batch))
            conn.execute(
                f"UPDATE items SET main_id = NULL WHERE main_id IN ({marks})",
                tuple(batch))
    return len(ids)


def _mark_missing(started_at: str, spared: list[str] | tuple[str, ...] = ()) -> None:
    """Items the sync did not see are gone - except in the `spared` libraries (Jellyfin left them out of its list)."""
    where, values = "synced_at < ?", [started_at]
    if spared:
        where += f" AND (library_id IS NULL OR library_id NOT IN ({','.join('?' * len(spared))}))"
        values += list(spared)
    with db.connect() as conn:
        # `main_id` goes in the same step: a gone item is no copy...
        conn.execute(f"UPDATE items SET is_missing = 1, main_id = NULL WHERE {where}", tuple(values))
        # ...and nobody may point at a gone main copy - the tile would lead into the archive until the next
        # recount (scanner/copies.py).
        conn.execute(
            "UPDATE items SET main_id = NULL WHERE main_id IS NOT NULL"
            " AND main_id IN (SELECT id FROM items WHERE is_missing = 1)"
        )


# How long each title was watched, all plays together.
_WATCHED = "(SELECT item_id, SUM(watched_seconds) AS watched FROM playback GROUP BY item_id)"


def _archive_pairs(certain_only: bool = False, replaced: Collection[str] = ()) -> list[tuple[str, str]]:
    """Pairs (an archived title, the live one it belongs to). Changes nothing - so the card of tidying the data
    (`archive_overview()`) shows in advance exactly what will be merged.

    A film is told by its file and its TMDB id only, an episode by its series and its numbers too (`same_title`). Older records have no
    TMDB id, and when somebody deletes and re-adds a series' whole folder, its episodes get another series id and only the
    name is left. Not by the name while the series is still in Jellyfin under its id: then the missing episode really is
    missing, and a match of names would send the history to another series of that name. `certain_only` (right after
    a sync): never by the name - but for the films in `replaced`: Jellyfin forgot them as another file of that name and
    year came (refresh.straighten_after_new).

    The same library goes first, there the most watched copy. Another library only when the title was moved to it: one
    that both libraries had is two titles, and what a removed library left is merged when somebody decides so.
    """
    columns = ", ".join(f"i.{column}" for column in (*same_title.COLUMNS, "first_seen_at"))
    gone = db.query_all(f"SELECT {columns}, i.synced_at, COALESCE(l.missing_runs, 0) AS missing_runs"
                        " FROM items i LEFT JOIN libraries l ON l.id = i.library_id WHERE i.is_missing = 1")
    if not gone:
        return []
    rows = db.query_all(
        f"SELECT {columns} FROM items i LEFT JOIN {_WATCHED} p ON p.item_id = i.id"
        " WHERE i.is_missing = 0 ORDER BY COALESCE(p.watched, 0) DESC, i.id")
    live, live_series = same_title.titles(rows, year_known=False), {row["series_id"] for row in rows if row["series_id"]}
    pairs: list[tuple[str, str]] = []
    elsewhere: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for old in gone:
        by: tuple[str, ...] = same_title.EVERY_MARK
        if old["type"] != "Episode":
            by = (same_title.BY_FILE, same_title.BY_TMDB, *((same_title.BY_NAME,) if old["id"] in replaced else ()))
        elif certain_only or old["series_id"] in live_series:
            by = (same_title.BY_FILE, same_title.BY_SERIES, same_title.BY_TMDB)
        found = same_title.same(old, live, by, year_known=old["id"] not in replaced)
        here = [new for new in found if old["library_id"] in (None, new["library_id"])]
        if here:
            pairs.append((str(old["id"]), str(here[0]["id"])))
            # It replaced a file of its own library, so the title is there since the old one came (same_title.take_over).
            here[0]["first_seen_at"] = same_title.since(old["first_seen_at"], here[0]["first_seen_at"])
        elif found:
            elsewhere.append((old, found))
    for old, found in elsewhere:
        # Since when each library has the title: its first copy tells, not the one that came beside it yesterday.
        since: dict[Any, str | None] = {}
        for new in found:
            since[new["library_id"]] = same_title.since(since.get(new["library_id"], new["first_seen_at"]), new["first_seen_at"])
        there = [new for new in found if same_title.moved(since[new["library_id"]], old["synced_at"], old["missing_runs"] >= REMOVED_AFTER_RUNS)]
        if there:
            pairs.append((str(old["id"]), str(there[0]["id"])))
    return pairs


def merge_archive_into_live(certain_only: bool = False, replaced: Collection[str] = ()) -> int:
    """Join an archived title that is in Jellyfin again to the live one. Returns how many were merged.

    What happened: the file was replaced (another quality, a new rip) or moved. Jellyfin did not record a change but
    **a new item with a new ItemId** - and the old one fell into the archive at the next sync. The series' detail then
    said "3 more episodes are in the archive", although those episodes are in the library as usual.

    Only an archived title is merged into a live one, never the other way round: the archived one provably is not in
    Jellyfin, so we lose nothing. While both are there, they are two copies (4K beside 1080p) and stay two. The play
    history is rewritten to the live one - so that "how many times I saw it" does not end on a record nobody will see
    any more.
    """
    pairs = dict(_archive_pairs(certain_only, replaced))
    if pairs:
        same_title.take_over(pairs)
        log.info("archive: merged %s titles that exist in the library again", len(pairs))
    return len(pairs)


def not_seen(started_at: str, libraries: list[str]) -> list[str]:
    """Titles of the `libraries` read in this run it did not see - so they may be gone, see settle_the_gone(). And those
    without a library: an import created them from what Jellyfin knows (importers/creation.py), in a library that is not
    read."""
    return [str(row["id"]) for row in db.query_all_in(
        "SELECT id FROM items WHERE is_missing = 0 AND synced_at < ? AND (library_id IS NULL OR library_id IN ({}))", libraries, (started_at,))]


def settle_the_gone(started_at: str, spared: list[str], still_there: set[str]) -> None:
    """After a full sync went through everything: what it did not see is gone, and a gone title that was moved to
    another library is merged into the one there. Items of a kind that does not belong here (collections from Jellyfin 12
    before the fix) go right away - not only after a restart, when clean_up_phantoms() runs at start-up.

    `still_there` = the titles it did not see, but Jellyfin knows them when asked by their ids: a file deleted while the
    library was read moves every later page by one, so one title is on none of them, and a page can come back empty."""
    if still_there:
        log.warning("%s titles were in no page Jellyfin sent, but it knows them - they stay", len(still_there))
        with db.connect() as conn:
            conn.executemany("UPDATE items SET synced_at = ? WHERE id = ?", [(started_at, item_id) for item_id in still_there])
    _mark_missing(started_at, spared)
    clean_up_phantoms()
    merge_archive_into_live(certain_only=True)


def archive_overview() -> dict[str, Any]:
    """What the tidy does with the archive - for the card of tidying the data. Changes nothing.

    `to_return`: how many titles the next tidy returns to the live ones (the same pairing as
    `merge_archive_into_live()`). `left`: the rest of the archive - titles that are not in the library, or came
    back so that the automation does not recognise them (another name, another numbering). Those are assigned
    by hand in the library's archive, hence `libraries`: how many are where (id, name, count).
    """
    pairs = _archive_pairs()
    returned = {old for old, _new in pairs}
    by_library: dict[str, dict[str, Any]] = {}
    left = 0
    for row in db.query_all(
        "SELECT i.id, i.library_id, l.name AS name FROM items i"
        "  LEFT JOIN libraries l ON l.id = i.library_id"
        " WHERE i.is_missing = 1"
    ):
        if str(row["id"]) in returned:
            continue
        left += 1
        if row["library_id"]:
            library = by_library.setdefault(
                str(row["library_id"]),
                {"id": str(row["library_id"]), "name": row["name"] or "?", "count": 0})
            library["count"] += 1
    return {"to_return": len(pairs), "left": left,
            "libraries": sorted(by_library.values(), key=lambda k: (-k["count"], k["name"]))}


def clean_up_phantoms() -> int:
    """Throw out of the library items of a kind the sync does not know.

    The remedy after a bug: `importers.create_from_jellyfin()` created an item from anything Jellyfin returned
    - a whole SERIES included, when a history record hung on its id. The sync asks only for movies and episodes,
    so it never saw such an item and `_mark_missing()` sent it to the archive on every run. The library then had
    an "archived" series that is in Jellyfin - and beside it the right one, put together from episodes.

    Deleting is the right solution, not just switching a flag: such an item should never have come to be. The
    history is not lost by it - the records stay and return among the orphans, which is the truth they told
    before.

    Called at start-up. It is a cheap query on an indexed column and a usual database has nothing to clean up,
    so nothing is delayed.
    """
    # Everything the sync cannot write is deleted - a kind nobody thought of here too (a music video, a trailer
    # from an old import). The exception is `Video`: a freshly added file is exactly that for a while and is to
    # stay until Jellyfin files it. Since 1.6.8 the clean-up runs after every full sync too, so it must not
    # delete what the sync just stored.
    # Their streams and versions go with them (ON DELETE CASCADE).
    marks = ",".join("?" for _ in WRITTEN_TYPES)
    with db.connect() as conn:
        removed = conn.execute(f"DELETE FROM items WHERE type NOT IN ({marks})", tuple(WRITTEN_TYPES)).rowcount or 0
    if removed:
        log.info("removed %s items that do not belong in the library (collections, series, seasons)", removed)
    return removed
