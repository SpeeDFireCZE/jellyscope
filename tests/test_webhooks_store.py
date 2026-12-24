"""Webhooks: the catalog of events and the stored webhooks (jellyscope/webhooks/catalog.py, store.py).

Run: .venv/bin/python tests/test_webhooks_store.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import applog, db  # noqa: E402
from jellyscope.webhooks import catalog, store  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()

# --- the catalog ---------------------------------------------------------------------------------------------------
check(len(catalog.EVENTS) == 22 and len(set(catalog.EVENTS)) == 22, "22 events in the catalog, none twice",
      f"({len(catalog.EVENTS)})")
in_areas = [event for _, events in catalog.AREAS for event in events]
check(sorted(in_areas) == sorted(catalog.EVENTS), "every event is in exactly one area of the form")
check([heading for heading, _ in catalog.AREAS] == ["Jellyscope", "Jellyfin", "*Arr", "Prowlarr", "Seerr"],
      "the areas in the order of the spec")
check(set(catalog.LABELS) == set(catalog.EVENTS) and all(catalog.LABELS.values()), "every event has its label")
polled = {event for events in catalog.POLLED.values() for event in events}
check(polled <= set(catalog.EVENTS) and set(catalog.POLLED) == {"jellyfin", "arr_health", "indexers", "collector",
                                                                  "disk", "summary"},
      "the watcher's sources and their events are from the catalog")
check(catalog.TEST_EVENT == "jellyscope.test" and catalog.TEST_EVENT not in catalog.EVENTS,
      "the test event cannot be subscribed to")

# --- saving ------------------------------------------------------------------------------------------------------
error = store.save_webhook(None, "Flowyard", "https://flow.example/webhook/abc", "s3cret-token",
                           ["arr.health.problem", "nonsense"], True)
check(error == "", "a webhook is saved", repr(error))
listed = store.list_webhooks()
first = listed[0] if listed else {}
check(len(listed) == 1 and first.get("host") == "flow.example" and first.get("events") == ["arr.health.problem"]
      and first.get("has_token") is True and first.get("enabled") is True and first.get("name") == "Flowyard",
      "the list shows the host, the known events and whether there is a token", repr(first))
check("token" not in first and "url" not in first, "the list carries neither the token nor the whole address")
hook_id = int(first.get("id") or 0)
check(store.get_webhook(hook_id) is not None and store.get_webhook(hook_id)["token"] == "s3cret-token"
      and store.get_webhook(hook_id)["url"] == "https://flow.example/webhook/abc", "the delivery reads it whole")

for url in ("ftp://flow.example/x", "javascript:alert(1)", "", "https://", "https://flow.example/" + "a" * 2030,
            # What could never be sent to: the Try button then said "ExceptionGroup: unhandled errors in a TaskGroup".
            "http://127.0.0.1:99999/", "http://flow.example:port/", "http://flow example/x", "https://flow.example/a b", "flow.example/x"):
    check(store.save_webhook(None, "Other", url, "", ["playback.started"], True) != "",
          "a wrong address is refused", repr(url[:40]))
check(store.save_webhook(None, "x" * 101, "https://a.example/", "", [], True) != "", "a name over 100 characters is refused")
check(store.save_webhook(None, "  ", "https://a.example/", "", [], True) != "", "an empty name is refused")
check(len(store.list_webhooks()) == 1, "nothing refused was stored")

# --- the token goes to its own server only ---------------------------------------------------------------------------
# Another path on the same server may be another receiver (Make, Zapier, a shared n8n: one host, a path for each),
# so only the very same address keeps the saved token (the security review before 1.10.0).
moved = store.save_webhook(hook_id, "Flowyard", "https://flow.example/webhook/other", "", ["arr.health.problem"], True)
check(moved == store.TOKEN_FOR_ANOTHER_ADDRESS and store.get_webhook(hook_id)["url"] == "https://flow.example/webhook/abc"
      and store.get_webhook(hook_id)["token"] == "s3cret-token",
      "another path on the same server with an empty token field is refused and nothing changes", repr(moved))
check(store.save_webhook(hook_id, "Flowyard", "https://flow.example/webhook/abc", "", ["arr.health.problem"], True) == ""
      and store.get_webhook(hook_id)["token"] == "s3cret-token", "the very same address with an empty field keeps the token")
refused = store.save_webhook(hook_id, "Flowyard", "https://evil.example/collect", "", ["arr.health.problem"], True)
check(refused == store.TOKEN_FOR_ANOTHER_SERVER and store.get_webhook(hook_id)["url"] == "https://flow.example/webhook/abc",
      "another server with an empty token field is refused and nothing changes", repr(refused))
check(store.save_webhook(hook_id, "Flowyard", "https://new.example/hook", "new-token-123", ["arr.health.problem"], True)
      == "" and store.get_webhook(hook_id)["token"] == "new-token-123", "another server with a new token is fine")

check(store.save_webhook(hook_id, "Renamed", "", "", ["arr.health.problem"], True) == ""
      and store.get_webhook(hook_id)["url"] == "https://new.example/hook" and store.get_webhook(hook_id)["name"] == "Renamed",
      "an empty address field keeps the stored address (its path may be a secret, it is never shown)")
check(store.save_webhook(None, "New", "", "", [], True) != "", "a new webhook needs its address")
check(store.save_webhook(None, "Creds", "https://user:pw@flow.example/x", "", ["playback.started"], True) == "",
      "an address with credentials is saved")
creds = next(w for w in store.list_webhooks() if w["name"] == "Creds")
check(creds["host"] == "flow.example" and creds["has_token"] is False, "the list shows only its host", repr(creds))

# --- the token itself, and an address with a name and password (review M7, M8, M14) -----------------------------------
for bad in ("has space", "tab\there", "del\x7f", "x" * 513, "čeština"):
    check(store.save_webhook(None, "Bad token", "https://t.example/", bad, [], True) == store.TOKEN_WRONG,
          "a token with a space, a control character, a non-ASCII letter or over 512 characters is refused", repr(bad[:12]))
check(store.save_webhook(None, "Both", "https://user:pw@both.example/", "tok-123456", [], True) == store.CREDENTIALS_AND_TOKEN,
      "an address with a name and password and a token is refused (the Basic header would replace the Bearer one)")
check(store.save_webhook(hook_id, "Renamed", "https://user:pw@new.example/hook", "", ["arr.health.problem"], True)
      == store.CREDENTIALS_AND_TOKEN, "the same with the kept token")
store.forget_token(hook_id)
check(store.get_webhook(hook_id)["token"] == "" and not next(w for w in store.list_webhooks() if w["id"] == hook_id)["has_token"],
      "a stored token can be forgotten")
store.save_webhook(hook_id, "Renamed", "", "new-token-123", ["arr.health.problem"], True)

# --- who gets an event -----------------------------------------------------------------------------------------------
subscribed = store.subscribers("arr.health.problem")
check([w["id"] for w in subscribed] == [hook_id] and subscribed[0]["token"] == "new-token-123",
      "the subscriber of an event is found with its address and token")
check(store.subscribers(catalog.TEST_EVENT) == [], "nobody subscribes to the test event")
check(store.any_subscriber(["playback.started", "library.added"]) and not store.any_subscriber(["library.added"]),
      "any_subscriber tells whether somebody wants one of the events")
store.save_webhook(hook_id, "Flowyard", "https://new.example/hook", "", ["arr.health.problem"], False)
check(store.subscribers("arr.health.problem") == [] and store.get_webhook(hook_id) is not None,
      "a switched-off webhook stays saved and gets nothing")
store.delete_webhook(creds["id"])
check(not store.any_subscriber(["playback.started"]) and len(store.list_webhooks()) == 1, "a deleted one is gone")

# --- the limit and the log ---------------------------------------------------------------------------------------------
for number in range(19):
    store.save_webhook(None, f"Hook {number}", f"https://h{number}.example/", "", [], True)
check(len(store.list_webhooks()) == 20, "20 webhooks can be saved")
check(store.save_webhook(None, "One too many", "https://more.example/", "", [], True) != ""
      and len(store.list_webhooks()) == 20, "the 21st is refused")
check("new-token-123" in applog._secrets(), "the token is masked in the log")
check("webhooks" in db.TABLES, "the table is backed up and converted with the others")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
