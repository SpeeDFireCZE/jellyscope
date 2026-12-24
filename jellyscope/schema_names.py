"""The permanent map of the database's old (Czech) names to the new (English) ones.

The database used Czech names for tables, columns, setting keys and stored values until 1.9.0.
`jellyscope.conversion` renames an old database by this map at start - a database of 1.8.x or an
old backup restored a year from now - so the map stays here for good. It holds the names a release
before 1.9.0 had. What came with 1.9.0 (music, books, the *Arr apps, Seerr, the disks) had Czech
names only in the development versions of November 2026; those were taken out on 24. 12. 2026.

* `TABLES` - a table's new name, its columns and indexes (a table whose name stays has
  `old == new` and lists only the columns or indexes that change).
* `SETTING_KEYS` - a setting's old key → the new one.
* `VALUES` - stored values: (table, column) as named after the renames → {old value: new}.

None of the old names may stand elsewhere in the code (a guard in tests/test_english_code.py). Spec:
docs/superpowers/specs/2026-11-21-database-english-design.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TableRename:
    """One table: its old and new name, the columns and indexes that change."""

    old: str
    new: str
    columns: dict[str, str] = field(default_factory=dict)
    indexes: dict[str, str] = field(default_factory=dict)


# The columns of the playback that the bin of forgotten viewers has too.
_PLAYBACK_COLUMNS = {"transcode_fps_soucet": "transcode_fps_sum", "transcode_fps_vzorku": "transcode_fps_samples"}

TABLES: tuple[TableRename, ...] = (
    # Layouts of dashboards, accounts, API keys, the detailed map.
    TableRename("dashboard_layout", "dashboard_layout", columns={"sekce": "card_key", "poradi": "position", "sirka": "width"}),
    TableRename("accounts", "accounts",
                columns={"pristup": "permissions", "smi_klic": "may_have_key", "udalosti_pohyb": "events_motion"}),
    TableRename("api_tokens", "api_tokens", columns={"ukazka": "preview", "prava": "permissions", "stav": "status"}),
    TableRename("mapa_dlazdice", "detailed_map_tile", columns={"podrobnost": "detail_level", "obsah": "content"}),
    # The daily snapshots of the library.
    TableRename("library_snapshot", "library_snapshot",
                columns={"den": "day", "polozek": "item_count", "filmu": "movie_count", "epizod": "episode_count",
                         "velikost": "size_bytes", "bez_technik": "without_tech", "volne_misto": "free_space",
                         "zapsano_v": "written_at"}),
    # The items' versions (files), the playback, the bin of forgotten viewers and the forgettings.
    # The bin has the playback's columns (it is made from its shape) plus the forgetting it belongs to.
    TableRename("item_versions", "item_versions", columns={"poradi": "position", "nazev": "name"}),
    TableRename("playback", "playback", columns=_PLAYBACK_COLUMNS,
                indexes={"idx_playback_item_cas": "idx_playback_item_time", "idx_playback_cas_item": "idx_playback_time_item"}),
    TableRename("playback_kos", "playback_bin", columns={**_PLAYBACK_COLUMNS, "udalost": "event_id"},
                indexes={"idx_kos_udalost": "idx_playback_bin_event"}),
    TableRename("zapomenuti", "forgettings",
                columns={"jmeno": "name", "relaci": "session_count", "zapomenuto_v": "forgotten_at", "zaloha": "backup",
                         "stav": "status"}),
)

# The permission areas and the groups (access.AREAS, access.VIEWER/READER). An area's
# key is stored in the groups' settings, in the JSON of an account's own permissions and of a root API key's.
_AREAS = {"dashboard": "dashboard", "prehled": "overview", "srovnani": "comparison", "prave_hraje": "now_playing",
          "zebricky": "charts", "jazyky": "languages", "knihovna": "library", "knihovna_kdo": "library_who",
          "sit": "network", "uzivatele": "users"}
_GROUPS = {"divak": "viewer", "ctenar": "reader"}
# The cards of the core (cards.ALL_CARDS) and the widths of cards in the layouts of dashboards.
_CORE_CARDS = {"prave_se_hraje": "now_playing", "nedavno_pridane": "recently_added", "souhrn": "summary", "dlazdice": "tiles", "sledovanost_po_dnech": "watching_by_day", "nejsledovanejsi": "most_watched", "nejaktivnejsi_uzivatele": "most_active_users", "doruceni": "delivery", "prehravace": "players", "kdy_se_sleduje": "when_watched", "zivy_tok": "live_traffic", "spicky_po_dnech": "peaks_by_day", "kdo_streamoval": "who_streamed", "podle_prehravace": "by_player", "odkud": "origin", "pomer_jazyku": "language_share", "dabing": "dubbing", "titulky": "subtitles", "jazyky_knihovny": "library_languages", "knihovna_celkem": "library_total", "rust_knihovny": "library_growth", "kodeky": "codecs", "rozliseni": "resolutions", "dynamicky_rozsah": "dynamic_range", "zj_nevyuzite": "insight_unused", "zj_transcodovane": "insight_transcoded", "zj_duvody": "insight_reasons", "zj_rychlost": "insight_speed", "zj_kvalita": "insight_quality", "zj_velke": "insight_large", "zj_knihovny": "insight_libraries", "zj_duplicity": "insight_duplicates", "zj_odlozene": "insight_postponed", "kdo_jazyk": "who_language", "kombinace": "combinations", "chybi_stopa": "missing_track", "uzivatele_graf": "users_chart", "uzivatele_tabulka": "users_table", "knihovny": "libraries", "sit_cisla": "network_numbers", "mapa": "map"}
_WIDTHS = {"tretina": "third", "pul": "half", "cela": "full"}
# The notifications (notifications.py): the events, the messages a change of state sends, the parts of an own text.
_EVENTS = {"sberac": "collector", "misto": "space", "souhrn": "summary"}
_MESSAGES = {"sberac_porucha": "collector_down", "sberac_obnova": "collector_back", "misto_porucha": "space_low",
             "misto_obnova": "space_ok", "souhrn": "summary"}

SETTING_KEYS: dict[str, str] = {
    # What a group sees, whether names are hidden from it, whether it may make own API keys.
    **{f"{who}_vidi_{area}": f"{new_who}_sees_{new_area}" for who, new_who in _GROUPS.items() for area, new_area in _AREAS.items()},
    **{f"{who}_anonymizace": f"{new_who}_anonymise" for who, new_who in _GROUPS.items()},
    **{f"{who}_smi_klic": f"{new_who}_may_have_key" for who, new_who in _GROUPS.items()},
    # Where the free space comes from, the detailed map and its base layer.
    "volne_misto_zdroj": "free_space_source",
    **{f"mapa_podrobna_{old}": f"detailed_map_{new}"
       for old, new in (("kdy", "at"), ("verze", "version"), ("format", "format"), ("dlazdic", "tiles"), ("bajtu", "bytes"))},
    "ui_map_podklad": "ui_map_base",
    # The notifications - the SMTP fields (the password stays a secret: db.SECRET_SETTINGS), the events,
    # their last states, the own texts of the messages, the times; the task of notifications.
    **{f"notify_smtp_{old}": f"notify_smtp_{new}"
       for old, new in (("uzivatel", "user"), ("heslo", "password"), ("odesilatel", "sender"), ("komu", "recipient"))},
    **{f"notify_event_{old}": f"notify_event_{new}" for old, new in _EVENTS.items()},
    **{f"notify_state_{old}": f"notify_state_{new}" for old, new in _EVENTS.items() if old != "souhrn"},
    **{f"notify_text_{old}_{part}": f"notify_text_{new}_{new_part}"
       for old, new in _MESSAGES.items() for part, new_part in (("predmet", "subject"), ("text", "body"))},
    "notify_ticho_minut": "notify_quiet_minutes", "notify_misto_dnu": "notify_space_days",
    "notify_souhrn_den": "notify_summary_day", "notify_souhrn_cas": "notify_summary_time", "notify_souhrn_odeslan": "notify_summary_sent",
    "task_notifikace_enabled": "task_notifications_enabled", "task_notifikace_last_auto": "task_notifications_last_auto",
    "notifikace_minuty": "notifications_minutes",
    # The log rotation, the look of the pages, the dashboard's name.
    "logrotate_dni": "logrotate_days", "logrotate_pocet": "logrotate_count", "_logrotate_naposledy": "_logrotate_last",
    "ui_cas_presne": "ui_exact_time", "ui_udalosti": "ui_events", "dashboard_nazev": "dashboard_name",
}

VALUES: dict[tuple[str, str], dict[str, str]] = {
    ("scan_log", "kind"): {"notifikace": "notifications", "mapa": "map"},
    ("forgettings", "status"): {"kos": "bin", "zaloha": "backup"},
    # Where a stream's language comes from (scanner/stream_languages.py): the file name, nothing found.
    ("item_streams", "language_source"): {"nazev": "name", "neznamy": "unknown"},
    ("api_tokens", "status"): {"aktivni": "active", "vypnuty": "disabled"},
    ("dashboard_layout", "width"): _WIDTHS,
    ("dashboard_layout", "card_key"): _CORE_CARDS,
}

# JSON inside a cell: the keys of its objects at any depth, renamed by JSON_KEYS[target], and the
# values under a key (a string, or the strings of a list) by JSON_VALUES[(target, the key's new name)]. A
# target is (table, column) by their new names. What is no JSON stays; an object that has the old and the
# new key already stays untouched (no value is lost).
JSON_KEYS: dict[tuple[str, str], dict[str, str]] = {
    # An account's own permissions (access.pack_permissions) and a root API key's (api.pack_key_permissions).
    ("accounts", "permissions"): {"oblasti": "areas", "anonymizace": "anonymise"},
    ("api_tokens", "permissions"): {"oblasti": "areas", "anonymizace": "anonymise", "historie": "history"},
    # The layers of a tile of the detailed map (converted, not downloaded again).
    ("detailed_map_tile", "content"): {"pevnina": "land", "jezera": "lakes", "mesta": "cities", "reky": "rivers",
                                       "hranice": "borders", "kraje": "regions"},
}
JSON_VALUES: dict[tuple[tuple[str, str], str], dict[str, str]] = {
    (("accounts", "permissions"), "areas"): {old: new for old, new in _AREAS.items() if old != new},
    (("api_tokens", "permissions"), "areas"): {old: new for old, new in _AREAS.items() if old != new},
}

# The plain value of one setting (no JSON), by the setting's new key: only that setting's value is mapped.
SETTING_VALUES: dict[str, dict[str, str]] = {
    "free_space_source": {"rucne": "manual"},
    "notify_state_collector": {"spatne": "bad"},
    "notify_state_space": {"spatne": "bad"},
    "ui_skin": {"novy": "new", "klasicky": "classic"},
    "ui_map_base": {"kresleny": "drawn"},
}

# The one old name a database of 1.9.0 keeps on purpose: a view named like the bin of 1.8.x. A start of 1.8.x
# adds columns to its bin and an index on it - on a view both end with an error, on SQLite and PostgreSQL, so
# 1.8.x does not run on a converted (or new) database, where it would quietly open what the new names guard
# (a restricted or disabled API key, a reader's rights). 1.9.0 never reads it; backups do not carry it
# (the own export saves tables), a restore drops it and init_db makes it again (db._lock_against_1_8).
LOCK_VIEW = "playback_kos"
