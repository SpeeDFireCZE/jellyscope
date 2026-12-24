"""Music sync: artists, albums and tracks of Jellyfin's music libraries.

Part of the music package (see jellyscope/music/__init__.py). Listening itself is not here - the
collector writes it into the playback history (`playback`, type "Audio"). This only fetches what
the music libraries hold, so that listening has an artist, an album, a format and a size.

The two modes of the run (incremental, a full pass once a day), libraries that are gone and the state of the last run are
the same as for books: kind_sync.py.

After every run, imported history whose item is a known track is marked as listening
(`item_type = 'Audio'`).

What Jellyfin returns about music (checked on 10.11 and 12.1, recorded in
tests/music_responses/): artists through `IncludeItemTypes=MusicArtist` (`/Artists` reports
`TotalRecordCount` 0 on 10.11); a track's artist need not be in the list ("A; B" in one field) -
it is added from the track; a track without an album has the album of its folder; the format is
the codec of the audio stream (the m4a container is "mov,mp4,m4a,3gp,3g2,mj2"); the MusicBrainz
id comes with tracks and albums, not with artists in the list.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from .. import db, kind_sync
from ..jellyfin import MUSIC_FIELDS, JellyfinClient
from ..kind_sync import genres as _genres, image_tag as _image_tag, source as _source, text as _text
from ..services import ServiceError, integer, utc_time

log = logging.getLogger("jellyscope.music")

NAME = "Music"                                  # a translation key - the name shown in the UI
ALREADY_RUNNING = "Music sync is already running."
PAGE_SIZE = 200                                 # items per request


class MusicError(ServiceError):
    """The music sync failed (Jellyfin did not answer, or it is running already)."""


KIND = kind_sync.KindSync(NAME, "music", "music", ("music_track", "music_album"), MusicError, ALREADY_RUNNING, log)


# ---------------------------------------------------------------------------
# Jellyfin items to rows
# ---------------------------------------------------------------------------

def _first(entries: Any) -> dict[str, Any]:
    """The first {"Id", "Name"} of a list of artists, or an empty dict."""
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and _text(entry.get("Id")):
                return entry
    return {}


def _provider_id(item: dict[str, Any], key: str) -> str:
    ids = item.get("ProviderIds")
    return _text(ids.get(key)) if isinstance(ids, dict) else ""


def _artist_row(item: dict[str, Any], now: str) -> dict[str, Any]:
    return {"id": _text(item.get("Id")), "name": _text(item.get("Name")), "genres": _genres(item),
            "musicbrainz_id": _provider_id(item, "MusicBrainzArtist"), "image_tag": _image_tag(item),
            "synced_at": now, "missing": 0}


def _album_row(item: dict[str, Any], library: str, now: str) -> dict[str, Any]:
    artist = _first(item.get("AlbumArtists"))
    return {"id": _text(item.get("Id")), "name": _text(item.get("Name")),
            "artist_id": _text(artist.get("Id")) or None,
            "artist": _text(item.get("AlbumArtist")) or _text(artist.get("Name")),
            "year": integer(item.get("ProductionYear"), None), "genres": _genres(item),
            "musicbrainz_id": _provider_id(item, "MusicBrainzAlbum"), "cover_tag": _image_tag(item),
            "added_at": utc_time(item.get("DateCreated")), "library_id": library, "synced_at": now, "missing": 0}


def _audio(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(source, audio stream) of a track; whatever is missing is an empty dict."""
    source = _source(item)
    streams = source.get("MediaStreams")
    return source, next((s for s in streams if isinstance(s, dict) and s.get("Type") == "Audio"), {}) if isinstance(streams, list) else {}


def _track_row(item: dict[str, Any], library: str, now: str, albums: dict[str, str]) -> dict[str, Any]:
    source, stream = _audio(item)
    artist = _first(item.get("ArtistItems")) or _first(item.get("AlbumArtists"))
    artists = [_text(a.get("Name")) for a in item.get("ArtistItems") or [] if isinstance(a, dict) and _text(a.get("Name"))]
    album_id = _text(item.get("AlbumId")) or None
    return {"id": _text(item.get("Id")), "name": _text(item.get("Name")),
            # A track without an album in its tags has the album of its folder: its `Album` is empty,
            # the album has the name.
            "album_id": album_id, "album": _text(item.get("Album")) or albums.get(album_id or "", ""),
            "artist_id": _text(artist.get("Id")) or None, "artist": _text(artist.get("Name")),
            "artists": "|".join(artists), "track_number": integer(item.get("IndexNumber"), None),
            "disk": integer(item.get("ParentIndexNumber"), None), "runtime_ticks": integer(item.get("RunTimeTicks"), None),
            "year": integer(item.get("ProductionYear"), None), "genres": _genres(item),
            "container": _text(item.get("Container")), "codec": _text(stream.get("Codec")).lower(),
            "bitrate": integer(stream.get("BitRate"), None) or integer(source.get("Bitrate"), None),
            "sample_rate": integer(stream.get("SampleRate"), None), "bit_depth": integer(stream.get("BitDepth"), None),
            "channels": integer(stream.get("Channels"), None), "size_bytes": integer(source.get("Size"), None),
            # The file path puts the track on its disk (content_kinds.py); '' = Jellyfin gave none.
            "path": _text(source.get("Path")),
            "added_at": utc_time(item.get("DateCreated")), "library_id": library, "synced_at": now, "missing": 0}


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def _write(table: str, rows: list[dict[str, Any]]) -> None:
    """An artist's MusicBrainz id is not overwritten with an empty value: the list of artists does not have it (it comes
    from tracks), and an incremental run would erase it for every artist it read. Albums and tracks have their own - when
    somebody deletes it in Jellyfin, it goes here too. A song is in the library since its first file came (_take_over)."""
    KIND.write(table, rows, keep=("musicbrainz_id",) if table == "music_artist" else (), earliest=("added_at",) if table == "music_track" else ())


def _gone_libraries(current: set[str]) -> int:
    """See KindSync.gone_libraries. When no library is left, the artists are missing too (they have no library)."""
    libraries, tracks = KIND.gone_libraries(current)
    if libraries:
        if not current:
            with db.connect() as conn:
                conn.execute("UPDATE music_artist SET missing = 1 WHERE missing = 0")
        log.info("music: libraries disappeared from Jellyfin (%s), %s tracks missing", libraries, tracks)
    return tracks


def _collect_artists(tracks: list[dict[str, Any]], names: dict[str, str], mbids: dict[str, str]) -> None:
    """From a page of tracks, collect artist names (also of artists missing from the list) and MusicBrainz ids.

    Called page by page: the raw Jellyfin answers (about 8 KB per track) are not kept until the end
    of the run - for a big library a full pass would take hundreds of MB. Only these two small dicts
    stay.
    """
    for track in tracks:
        album_artist = _first(track.get("AlbumArtists"))
        for artist in [*(track.get("ArtistItems") or []), *(track.get("AlbumArtists") or [])]:
            if isinstance(artist, dict) and _text(artist.get("Id")):
                names.setdefault(_text(artist["Id"]), _text(artist.get("Name")))
        if _text(album_artist.get("Id")) and _provider_id(track, "MusicBrainzAlbumArtist"):
            mbids.setdefault(_text(album_artist["Id"]), _provider_id(track, "MusicBrainzAlbumArtist"))
        only = [a for a in track.get("ArtistItems") or [] if isinstance(a, dict) and _text(a.get("Id"))]
        if len(only) == 1 and _provider_id(track, "MusicBrainzArtist"):
            mbids.setdefault(_text(only[0]["Id"]), _provider_id(track, "MusicBrainzArtist"))


def _add_artists(names: dict[str, str], mbids: dict[str, str], now: str) -> None:
    """An artist found only on a track (not in the list of artists) gets a row; MusicBrainz ids from tracks."""
    unknown = sorted(set(names) - KIND.known_ids("music_artist", sorted(names)))
    with db.connect() as conn:
        conn.executemany("INSERT INTO music_artist (id, name, synced_at, missing) VALUES (?, ?, ?, 0)"
                         " ON CONFLICT (id) DO NOTHING", [(i, names[i], now) for i in unknown])
        # An artist this run showed only on a track is in Jellyfin.
        conn.executemany("UPDATE music_artist SET synced_at = ?, missing = 0 WHERE id = ?", [(now, i) for i in names])
        conn.executemany("UPDATE music_artist SET musicbrainz_id = ? WHERE id = ? AND musicbrainz_id = ''",
                         [(m, i) for i, m in mbids.items()])


# ---------------------------------------------------------------------------
# Reading from Jellyfin
# ---------------------------------------------------------------------------

def _mark_missing(run: str, libraries: set[str]) -> int:
    """See KindSync.mark_missing. Artists have no library, so while one Jellyfin left out of its list waits for its second
    run they are not marked."""
    waiting = KIND.libraries_stored() - libraries
    tracks = KIND.mark_missing(run, libraries)
    if not waiting:
        with db.connect() as conn:
            conn.execute("UPDATE music_artist SET missing = 1 WHERE synced_at IS NULL OR synced_at <> ?", (run,))
    return tracks


def _song(row: dict[str, Any]) -> tuple[Any, ...]:
    """What tells a song in its library whatever its file is called: the artist, the album, the disc, the number and the name."""
    return (row["library_id"], *(str(row[c] or "").strip().casefold() for c in ("artist", "album", "name")), row["disk"], row["track_number"])


def _take_over() -> int:
    """The listening of a song whose file has another path now goes to the song it is. Returns how many plays moved.

    Jellyfin makes an item's id of its path: a tag editor that renames files, Lidarr with a better copy or a library moved to
    another disk bring every song under a new id. The old one stayed with its listening: the charts had the song twice, its
    album's page too, and "What nobody listens to" listed the most played album. Only where exactly one present song of the
    same library is the same - a copy in another library is another song, as with films - and has an artist: files without
    tags are all "Track 01". The old row goes and the new one is in the library since the old one came (the curve of its
    growth); a song that is really gone keeps its own row.
    """
    columns = "id, name, artist, album, disk, track_number, library_id, added_at"
    gone = [row for row in db.query_all(f"SELECT {columns} FROM music_track WHERE missing = 1") if row["name"] and row["artist"]]
    present: dict[tuple[Any, ...], list[str]] = {}
    for row in db.query_iter(f"SELECT {columns} FROM music_track WHERE missing = 0") if gone else ():
        present.setdefault(_song(row), []).append(row["id"])
    pairs, since = [], []
    for row in gone:
        same = present.get(_song(row), [])
        if len(same) == 1:
            pairs.append((same[0], row["id"]))
            since.append((row["added_at"], same[0], row["added_at"]))
    if not pairs:
        return 0
    with db.connect() as conn:
        moved = 0
        for table in ("playback", db.PLAYBACK_BIN):
            played = {row["item_id"] for row in conn.execute(f"SELECT DISTINCT item_id FROM {table}").fetchall()}
            count = conn.executemany(f"UPDATE {table} SET item_id = ? WHERE item_id = ?", [pair for pair in pairs if pair[1] in played]).rowcount
            moved += count if table == "playback" and count > 0 else 0
        conn.executemany("UPDATE music_track SET added_at = ? WHERE id = ? AND added_at > ?", since)
        conn.executemany("DELETE FROM music_track WHERE id = ?", [(old,) for _, old in pairs])
        conn.execute("DELETE FROM music_album WHERE missing = 1 AND id NOT IN (SELECT album_id FROM music_track WHERE album_id IS NOT NULL)")
    if moved:
        db.note_plays_rewritten()
        log.info("music: %s plays moved to songs whose files have a new path", moved)
    return moved


def _pair_history() -> int:
    """See KindSync.pair_history: a track's play is listening."""
    return KIND.pair_history(("Audio",), "'Audio'")


async def _fetch(full: bool | None) -> dict[str, Any]:
    from ..webhooks.new_titles import around_sync     # here: the package loads nothing else

    async with JellyfinClient(*db.jellyfin_connection()) as client, around_sync("music_album"):
        libraries = await KIND.libraries(client)
        gone = await asyncio.to_thread(_gone_libraries, libraries)
        if not libraries:
            return {"library_count": 0, "missing": gone} if gone else {"library_count": 0}
        # After the gone libraries: when one is gone, the record of the full pass is cleared and this
        # run is a full one.
        full = await asyncio.to_thread(KIND.full_pass_due) if full is None else full
        now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
        albums = {r["id"]: r["name"] for r in await asyncio.to_thread(db.query_all, "SELECT id, name FROM music_album")}
        # Names and MusicBrainz ids of artists from tracks, filled page by page (_collect_artists).
        artists: tuple[dict[str, str], dict[str, str]] = ({}, {})
        # The keys of the result are shown in Settings > Tasks and stored with the task log.
        result: dict[str, Any] = {"library_count": len(libraries), "full": full, "artist_count": 0, "album_count": 0, "track_count": 0, "new_count": 0}
        for library in sorted(libraries):
            def album_rows(items: list[dict[str, Any]], library: str = library) -> list[dict[str, Any]]:
                rows = [_album_row(i, library, now) for i in items]
                albums.update({r["id"]: r["name"] for r in rows})
                return rows

            def track_rows(items: list[dict[str, Any]], library: str = library) -> list[dict[str, Any]]:
                _collect_artists(items, *artists)
                return [_track_row(i, library, now, albums) for i in items]

            for count, item_type, table, to_rows in (("artist_count", "MusicArtist", "music_artist", lambda items: [_artist_row(i, now) for i in items]),
                                                     ("album_count", "MusicAlbum", "music_album", album_rows), ("track_count", "Audio", "music_track", track_rows)):
                read, new = await KIND.walk(client, library, item_type, table, full, PAGE_SIZE, MUSIC_FIELDS, to_rows, _write)
                result[count] += read
                result["new_count"] += new
        if full:
            await KIND.keep_known(client, now, libraries)
    # Work over whole tables (and the whole history) in a thread: the task runs in the server's main
    # loop and the web and the collector would stand still meanwhile.
    await asyncio.to_thread(_add_artists, *artists, now)
    result["missing"] = gone
    if full:
        result["missing"] += await asyncio.to_thread(_mark_missing, now, libraries)
        await asyncio.to_thread(_take_over)
        await asyncio.to_thread(db.set_setting, KIND.full_pass_key, now[:19])
    result["paired"] = await asyncio.to_thread(_pair_history)
    return result


async def synchronize(full: bool | None = None) -> dict[str, Any]:
    """Fetch the artists, albums and tracks of Jellyfin's music libraries.

    `full` = force (True) or forbid (False) a full pass; without it the time since the last one
    decides. Without a music library it returns {"library_count": 0} (and `missing` when that confirmed a
    library is gone - see _gone_libraries). A Jellyfin error is written into the state and raises
    MusicError.
    """
    result = await KIND.run(lambda: _fetch(full))
    if result.get("library_count"):
        log.info("music: %s new items (artists %s, albums %s, tracks %s)",
                 result["new_count"], result["artist_count"], result["album_count"], result["track_count"])
    return result


def sync_running() -> bool:
    return KIND.running


def sync_state() -> dict[str, Any]:
    """See KindSync.state."""
    return KIND.state()


def has_music() -> bool:
    """Has Jellyscope anything to show on the Music page? At least one track that is in Jellyfin.

    A music library alone is not enough (the user, 16. 11. 2026): an empty library would give a tab
    with nothing in it. The menu entry, the cards of the dashboards and the field in Settings follow
    this condition too.
    """
    return bool(db.query_value("SELECT 1 FROM music_track WHERE missing = 0 LIMIT 1"))
