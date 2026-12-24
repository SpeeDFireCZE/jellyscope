"""Settings -> Webhooks (jellyscope/web/settings/webhooks.py, templates/settings/webhooks.html).

Run: .venv/bin/python tests/test_webhooks_settings.py
"""
from __future__ import annotations

import os
import re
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

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, db, i18n, notifications, updates, web  # noqa: E402
from jellyscope.webhooks import catalog, delivery, store  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
accounts.create("admin", "longpassword", is_admin=True)
accounts.create("reader", "longpassword", is_admin=False)
client = TestClient(web.app)
client.post("/login", data={"username": "admin", "password": "longpassword"})

page = client.get("/settings?section=webhooks")
check(page.status_code == 200, "the section opens", str(page.status_code))
check(all(label in page.text for label in catalog.LABELS.values()), "every event is offered with its label",
      str([label for label in catalog.LABELS.values() if label not in page.text][:3]))
check('href="/settings?section=webhooks"' in page.text or "section=webhooks" in page.text, "the section is in the menu")

saved = client.post("/settings/webhooks/save", data={
    "webhook_id": "", "name": "Flowyard", "url": "https://flow.example/webhook/secret-path", "token": "tok-123456",
    "events": ["arr.health.problem", "playback.started"], "enabled": "1"}, follow_redirects=False)
check(saved.status_code == 303 and saved.headers.get("location") == "/settings?section=webhooks",
      "saving stays on the section", f"{saved.status_code} {saved.headers.get('location')}")
listed = store.list_webhooks()
check(len(listed) == 1 and listed[0]["events"] == ["playback.started", "arr.health.problem"] and listed[0]["has_token"],
      "the webhook is stored with its events (in the catalog's order) and token", repr(listed))
hook_id = listed[0]["id"] if listed else 0

page = client.get("/settings?section=webhooks").text
check("flow.example" in page and "Flowyard" in page, "the list shows the name and the host")
check("secret-path" not in page and "tok-123456" not in page, "neither the address's path nor the token is in the page")
token_fields = re.findall(r'<input[^>]*name="token"[^>]*>', page)
check(token_fields and all('type="password"' in f and 'value=""' in f for f in token_fields),
      "the token field is a password field and always empty", str(token_fields[:1]))

# Accessibility: a row's buttons say which webhook they act on; the hints belong to their fields; the form of a new
# webhook speaks of nothing stored.
check(re.search(r'>Try <span class="visually-hidden">Flowyard</span></button>', page) is not None
      and re.search(r'>Delete <span class="visually-hidden">Flowyard</span></button>', page) is not None,
      "Try and Delete name their webhook for a screen reader")
for prefix in (f"webhook-{hook_id}", "webhook-new"):
    for field in ("url", "token"):
        tag = re.search(rf'<input[^>]*id="{prefix}-{field}"[^>]*>', page)
        hint = re.search(rf'aria-describedby="({prefix}-{field}-hint)"', tag.group(0)) if tag else None
        check(hint is not None and f'id="{hint.group(1)}"' in page, f"the {field} field of {prefix} is described by its hint")
new_form = page[page.index('id="new-webhook"'):]
check("stored" not in new_form.lower(), "the new webhook's form speaks of nothing stored")

refused = client.post("/settings/webhooks/save", data={
    "webhook_id": str(hook_id), "name": "Flowyard", "url": "https://evil.example/collect", "token": "",
    "events": ["arr.health.problem"], "enabled": "1"})
check(store.get_webhook(hook_id)["url"] == "https://flow.example/webhook/secret-path",
      "another server with an empty token field changes nothing")
check(i18n.translate(store.TOKEN_FOR_ANOTHER_SERVER, "en")[:30] in refused.text, "and says why")

moved = client.post("/settings/webhooks/save", data={
    "webhook_id": str(hook_id), "name": "Flowyard", "url": "https://flow.example/webhook/other", "token": "",
    "events": ["arr.health.problem"], "enabled": "1"})
check(store.get_webhook(hook_id)["url"] == "https://flow.example/webhook/secret-path"
      and i18n.translate(store.TOKEN_FOR_ANOTHER_ADDRESS, "en")[:30] in moved.text,
      "another path on the same server with an empty token field changes nothing, and says why")

client.post("/settings/webhooks/save", data={
    "webhook_id": str(hook_id), "name": "Flowyard 2", "url": "", "token": "", "events": ["library.added"]})
check(store.get_webhook(hook_id)["name"] == "Flowyard 2" and store.get_webhook(hook_id)["token"] == "tok-123456"
      and store.get_webhook(hook_id)["enabled"] is False and store.get_webhook(hook_id)["events"] == ["library.added"],
      "the same address keeps the token; an unticked box switches it off")
check(store.get_webhook(hook_id)["url"] == "https://flow.example/webhook/secret-path",
      "an empty address field keeps the stored address")

answers: list[httpx.Request] = []


def receiver(request: httpx.Request) -> httpx.Response:
    answers.append(request)
    return httpx.Response(204)


delivery.TRANSPORT = httpx.MockTransport(receiver)
tested = client.post("/settings/webhooks/test", data={"webhook_id": str(hook_id)})
check(len(answers) == 1 and b'"jellyscope.test"' in answers[0].content, "Test sends the test event at once",
      str(len(answers)))
check(i18n.translate("Test message sent.", "en") in tested.text, "and says it went")
page = client.get("/settings?section=webhooks").text
check("jellyscope.test" in page and "204" in page, "the recent deliveries show the test")


def failing(request: httpx.Request) -> httpx.Response:
    return httpx.Response(500)


delivery.TRANSPORT = httpx.MockTransport(failing)
tested = client.post("/settings/webhooks/test", data={"webhook_id": str(hook_id)})
check("HTTP 500" in tested.text, "a failed test says why")
check(client.post("/settings/webhooks/test", data={"webhook_id": "999"}).status_code == 200, "an unknown id does not break")
odd = TestClient(web.app, raise_server_exceptions=False, cookies=client.cookies)
answers = {(route, number): odd.post(f"/settings/webhooks/{route}", data={"webhook_id": number}).status_code
           for route in ("save", "delete", "forget-token", "test") for number in ("\u00b2", str(2 ** 64))}
check(set(answers.values()) == {200} and len(store.list_webhooks()) == 1, "nor one that is no number, or a number no database holds", answers)

import inspect  # noqa: E402

from jellyscope.web.settings import webhooks as webhook_routes  # noqa: E402

check(not any(inspect.iscoroutinefunction(f) for f in (webhook_routes.settings_webhook_save,
                                                     webhook_routes.settings_webhook_delete,
                                                     webhook_routes.settings_webhook_forget_token)),
      "saving, deleting and forgetting run in a thread - a locked database does not stop the whole application")
page = client.get("/settings?section=webhooks").text
check(re.search(r'<form[^>]*action="/settings/webhooks/delete"[^>]*data-confirm="[^"]+"', page) is not None,
      "deleting a webhook asks first")
check(re.search(r'<form[^>]*action="/settings/webhooks/forget-token"[^>]*data-confirm="[^"]+"', page) is not None,
      "forgetting its token asks first")
client.post("/settings/webhooks/forget-token", data={"webhook_id": str(hook_id)})
check(store.get_webhook(hook_id)["token"] == "", "Forget removes the stored token")

deleted = client.post("/settings/webhooks/delete", data={"webhook_id": str(hook_id)}, follow_redirects=False)
check(deleted.status_code == 303 and store.list_webhooks() == [], "deleting removes it")

# Two events come only when something else is switched on, and both are off by default: a ticked box that never sends
# anything (the audit of 22 Dec 2026, A1-20).
HINTS = {"jellyscope.summary": "/settings?section=notifications", "jellyscope.update.available": "/settings?section=tasks"}


def hints() -> set[str]:
    """The events of the new webhook's form that say they need something else first."""
    text = client.get("/settings?section=webhooks").text
    form = text[text.index('id="new-webhook"'):]
    return {event for event, where in HINTS.items()
            if re.search(rf'value="{event}".*?</label>\s*<p class="hint">[^<]*<a href="{re.escape(where)}">', form, re.S)}


db.set_setting(notifications.event_key("summary"), "0")
db.set_setting(updates.ENABLED_KEY, "")
check(hints() == set(HINTS), "the summary and the new version say what they need", repr(hints()))
db.set_setting(notifications.event_key("summary"), "1")
db.set_setting(updates.ENABLED_KEY, "1")
check(hints() == set(), "and nothing once it is on", repr(hints()))

db.set_setting("ui_language", "cs")
page = client.get("/settings?section=webhooks").text
check(i18n.translate("A playback started", "cs") != "A playback started"
      and i18n.translate("A playback started", "cs") in page, "the labels are translated into Czech")
check(i18n.translate("Webhooks", "cs") != "Webhooks" or "Webhooky" in page, "the section's name is translated")
db.set_setting("ui_language", "en")

reader = TestClient(web.app)
reader.post("/login", data={"username": "reader", "password": "longpassword"})
check(reader.post("/settings/webhooks/save", data={"webhook_id": "", "name": "x", "url": "https://x.example/"},
                  follow_redirects=False).status_code in (303, 403) and store.list_webhooks() == [],
      "a reader cannot save a webhook")
check("Flowyard" not in reader.get("/settings?section=webhooks").text, "nor see the section")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
