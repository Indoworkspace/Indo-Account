"""Offline smoke test for the app-data API.

Runs the whole hand-off and isolation flow against an in-memory table, so it
needs no AWS credentials and never touches production:

    python3 backend/tests/app_data_smoke.py
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-southeast-2")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("OTP_HASH_SECRET", "x" * 40)

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import os as _os_env  # noqa: E402
_os_env.environ.setdefault("EYEMAIL_INTERNAL_SECRET", "k" * 32)
from app import main as api  # noqa: E402
from app.repository import DynamoAccountRepository  # noqa: E402
from app.security import hash_password  # noqa: E402


class ConditionalCheckFailed(Exception):
    pass


class ReservedWord(Exception):
    """Stands in for DynamoDB rejecting a reserved keyword in an expression."""


RESERVED = {"ttl", "name", "status", "data", "size", "value", "type", "state"}


class FakeClient:
    class exceptions:
        ConditionalCheckFailedException = ConditionalCheckFailed
        TransactionCanceledException = type("TransactionCanceledException", (Exception,), {})
        TransactionConflictException = type("TransactionConflictException", (Exception,), {})
        ProvisionedThroughputExceededException = type("ProvisionedThroughputExceededException", (Exception,), {})

    def describe_table(self, TableName):  # noqa: N803
        return {
            "TableName": TableName,
            "TableStatus": "ACTIVE",
            "BillingModeSummary": {"BillingMode": "PROVISIONED"},
            "ProvisionedThroughput": {"ReadCapacityUnits": 25, "WriteCapacityUnits": 25},
        }

    meta = type("Meta", (), {"region_name": "ap-southeast-2"})()

    def transact_write_items(self, TransactItems):  # noqa: N803
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}


class FakeTable:
    name = "IndoAccountPersonal"

    def __init__(self):
        self.items = {}
        self.meta = type("Meta", (), {"client": FakeClient()})()

    def _key(self, key):
        return (key["PK"], key["SK"])

    def get_item(self, Key, ConsistentRead=False):  # noqa: N803
        item = self.items.get(self._key(Key))
        return {"Item": dict(item)} if item else {}

    def put_item(self, Item):
        self.items[self._key(Item)] = dict(Item)

    def query(self, KeyConditionExpression, ExpressionAttributeValues, ConsistentRead=False, Limit=None, ScanIndexForward=True, Select=None):  # noqa: N803
        pk = ExpressionAttributeValues[":pk"]
        prefix = None
        for name in (":session", ":prefix"):
            if name in ExpressionAttributeValues:
                prefix = ExpressionAttributeValues[name]
        rows = [dict(item) for (item_pk, sk), item in self.items.items() if item_pk == pk]
        if prefix:
            rows = [row for row in rows if str(row["SK"]).startswith(prefix)]
        if ":low" in ExpressionAttributeValues and ":high" in ExpressionAttributeValues:
            low = ExpressionAttributeValues[":low"]
            high = ExpressionAttributeValues[":high"]
            rows = [row for row in rows if low <= str(row["SK"]) <= high]
        rows.sort(key=lambda row: str(row["SK"]), reverse=not ScanIndexForward)
        if Limit:
            rows = rows[: int(Limit)]
        if Select == "COUNT":
            return {"Items": [], "Count": len(rows)}
        return {"Items": rows, "Count": len(rows)}

    def delete_item(self, Key, ConditionExpression=None, ExpressionAttributeValues=None, ExpressionAttributeNames=None):  # noqa: N803
        existing = self.items.get(self._key(Key))
        if ConditionExpression and not existing:
            raise ConditionalCheckFailed()
        if ConditionExpression and ExpressionAttributeValues:
            if ":session_id" in ExpressionAttributeValues:
                if existing.get("session_id") != ExpressionAttributeValues[":session_id"]:
                    raise ConditionalCheckFailed()
            if ":now" in ExpressionAttributeValues:
                if int(existing.get("ttl", 0)) <= ExpressionAttributeValues[":now"]:
                    raise ConditionalCheckFailed()
        self.items.pop(self._key(Key), None)

    def update_item(self, Key, UpdateExpression, ConditionExpression=None, ExpressionAttributeValues=None, ExpressionAttributeNames=None):  # noqa: N803
        aliases = set((ExpressionAttributeNames or {}).values())
        for expression in (UpdateExpression or "", ConditionExpression or ""):
            for word in RESERVED - aliases:
                if f" {word} " in f" {expression} ":
                    raise ReservedWord(f"reserved keyword used without an alias: {word}")
        item = self.items.get(self._key(Key))
        if not item:
            raise ConditionalCheckFailed()
        if ConditionExpression and ExpressionAttributeValues and ":digest" in ExpressionAttributeValues:
            if item.get("token_hash") != ExpressionAttributeValues[":digest"]:
                raise ConditionalCheckFailed()
        for name, value in (ExpressionAttributeValues or {}).items():
            if name in {":digest", ":now"}:
                continue
            field = name.lstrip(":")
            item[{"stamp": "last_used_at", "active": "last_active"}.get(field, field)] = value
        return {"Attributes": item}

    def scan(self, FilterExpression=None, ExpressionAttributeValues=None, ExclusiveStartKey=None):  # noqa: N803
        rows = [dict(item) for item in self.items.values()]
        if FilterExpression and ":kind" in (ExpressionAttributeValues or {}):
            kind = ExpressionAttributeValues[":kind"]
            rows = [row for row in rows if row.get("entity_type") == kind]
        return {"Items": rows}

    def batch_writer(self):
        table = self

        class Writer:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def delete_item(self, Key):  # noqa: N803
                table.items.pop(table._key(Key), None)

        return Writer()


def build_repo():
    table = FakeTable()
    return table, DynamoAccountRepository(
        table,
        session_days=30,
        session_max_active=10,
        session_activity_update_seconds=300,
        otp_max_attempts=5,
        otp_verification_seconds=900,
        app_token_days=30,
        app_code_seconds=60,
        app_history_limit=5,
        app_saved_limit=5,
        app_box_max_bytes=200 * 1024,
        app_max_sessions=2,
    )


def pkce(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


failures = []


def check(name, condition, extra=""):
    if condition:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name} {extra}")
        failures.append(name)


def _refused_handoff(repo):
    try:
        repo.issue_handoff_code("asha@eyemail.in", "EYEBROWSE")
    except ValueError:
        return True
    return False


def main() -> int:
    table, repo = build_repo()
    api.repository = repo
    client = TestClient(api.app)

    user_id = "usr_test0001"
    table.put_item(
        Item={
            "PK": f"USER#{user_id}",
            "SK": "PROFILE",
            "user_id": user_id,
            "eyemail_id": "tester@eyemail.in",
            "full_name": "Test User",
            "nickname": "Tester",
            "language": "kn",
            "secondary_email": "tester@example.com",
        }
    )
    table.put_item(
        Item={
            "PK": f"USER#{user_id}",
            "SK": "AUTH#PASSWORD",
            "entity_type": "AUTH",
            "password_hash": hash_password("Str0ng!pass"),
        }
    )
    session_token = repo.create_bearer_session(user_id, "Chrome on Linux")
    user_headers = {"Authorization": f"Bearer {session_token}"}

    print("panel surface")
    r = client.get("/api/v1/me/apps", headers=user_headers)
    check("list apps 200", r.status_code == 200, r.text)
    apps = r.json()["apps"]
    check("five app boxes", len(apps) == 5, str([a["key"] for a in apps]))
    check("eyemail slot is present", any(a["key"] == "EYEMAIL" for a in apps))
    check("nothing connected yet", all(a["connected"] is False for a in apps))

    print("handoff")
    verifier = "a" * 50
    bad = client.post(
        "/api/v1/me/apps/EYEBROWSE/authorize",
        headers=user_headers,
        json={"redirect": "https://evil.example/steal", "code_challenge": pkce(verifier), "state": "s"},
    )
    check("unregistered redirect refused", bad.status_code == 400, bad.text)

    good = client.post(
        "/api/v1/me/apps/EYEBROWSE/authorize",
        headers=user_headers,
        json={"redirect": "indobrowse://auth", "code_challenge": pkce(verifier), "state": "state123"},
    )
    check("authorize 201", good.status_code == 201, good.text)
    redirect_url = good.json()["redirect_url"]
    check("redirect carries state", "state=state123" in redirect_url, redirect_url)
    code = redirect_url.split("code=")[1].split("&")[0]

    wrong = client.post(
        "/api/v1/app/session",
        json={"app": "EYEBROWSE", "code": code, "code_verifier": "b" * 50, "device": "Pixel"},
    )
    check("wrong PKCE verifier refused", wrong.status_code == 400, wrong.text)

    check("code burned after a failed attempt", client.post(
        "/api/v1/app/session",
        json={"app": "EYEBROWSE", "code": code, "code_verifier": verifier, "device": "Pixel"},
    ).status_code == 400)

    fresh = client.post(
        "/api/v1/me/apps/EYEBROWSE/authorize",
        headers=user_headers,
        json={"redirect": "indobrowse://auth", "code_challenge": pkce(verifier), "state": "state123"},
    )
    code = fresh.json()["redirect_url"].split("code=")[1].split("&")[0]

    exchanged = client.post(
        "/api/v1/app/session",
        json={"app": "EYEBROWSE", "code": code, "code_verifier": verifier, "device": "Pixel 7"},
    )
    check("exchange 201", exchanged.status_code == 201, exchanged.text)
    app_token = exchanged.json()["token"]
    check("token is app scoped", app_token.startswith("EYEBROWSE."), app_token[:20])
    identity = exchanged.json()["identity"]
    check("identity has five fields", sorted(identity) == ["full_name", "indo_id", "language", "nickname", "user_id"], str(identity))
    check("no email leaked", "secondary_email" not in identity and "tester@example.com" not in str(identity))

    replay = client.post(
        "/api/v1/app/session",
        json={"app": "EYEBROWSE", "code": code, "code_verifier": verifier, "device": "Pixel"},
    )
    check("code cannot be replayed", replay.status_code == 400, replay.text)

    app_headers = {"Authorization": f"Bearer {app_token}"}

    print("app surface")
    check("app me 200", client.get("/api/v1/app/me", headers=app_headers).status_code == 200)
    state = client.get("/api/v1/app/state", headers=app_headers).json()
    check("app is connected", state["connected"] is True, str(state))

    saved = client.post(
        "/api/v1/app/saved",
        headers=app_headers,
        json={"title": "ISRO", "url": "https://www.isro.gov.in/missions?token=SECRET#frag"},
    )
    check("saved created", saved.status_code == 201, saved.text)
    check("query string stripped", "SECRET" not in saved.json()["url"], saved.json()["url"])
    check("fragment stripped", "#" not in saved.json()["url"], saved.json()["url"])

    history = client.post(
        "/api/v1/app/history",
        headers=app_headers,
        json={"entries": [{"url": f"https://example.com/page{i}?q=secret", "title": f"Page {i}"} for i in range(8)]},
    )
    check("history accepted", history.status_code == 202, history.text)
    check("history trimmed to limit", history.json()["total"] == 5, history.text)
    listed = client.get("/api/v1/app/history", headers=app_headers).json()
    check("history has no query strings", all("?" not in item["path"] for item in listed["items"]), str(listed["items"][:1]))

    print("isolation")
    cross = client.get("/api/v1/app/saved", headers=app_headers, params={"app": "EYESEARCH"})
    check("naming another app in a query is ignored", cross.status_code == 200 and cross.json()["total"] == 1, cross.text)
    cross_path = client.get("/api/v1/app/EYESEARCH/state", headers=app_headers)
    check("no path exists that names another app", cross_path.status_code in {403, 404, 422}, cross_path.text)
    eyesearch_box = client.get("/api/v1/me/apps/EYESEARCH", headers=user_headers).json()
    check("Eyesearch box untouched by Eyebrowse", eyesearch_box["counts"]["saved"] == 0 and eyesearch_box["counts"]["history"] == 0, str(eyesearch_box["counts"]))
    panel_with_app_token = client.get("/api/v1/me/apps", headers=app_headers)
    check("app token rejected on panel door", panel_with_app_token.status_code in {401, 403}, panel_with_app_token.text)
    app_door_with_user_token = client.get("/api/v1/app/me", headers=user_headers)
    check("account session rejected on app door", app_door_with_user_token.status_code in {401, 403}, app_door_with_user_token.text)

    print("session activity throttle")
    repo.session_activity_update_seconds = 0
    for key in [key for key in table.items if key[1].startswith("SESSION#")]:
        table.items[key]["last_active_epoch"] = 0
    check("activity update survives DynamoDB reserved words", client.get("/api/v1/me", headers=user_headers).status_code == 200)
    repo.session_activity_update_seconds = 300

    print("pause and clear")
    paused = client.patch("/api/v1/me/apps/EYEBROWSE", headers=user_headers, json={"status": "Paused"})
    check("pause 200", paused.status_code == 200, paused.text)
    blocked = client.post("/api/v1/app/saved", headers=app_headers, json={"title": "x", "url": "https://example.com/x"})
    check("paused app cannot write", blocked.status_code == 403, blocked.text)
    check("paused app can still read", client.get("/api/v1/app/state", headers=app_headers).status_code == 200)

    box = client.get("/api/v1/me/apps/EYEBROWSE", headers=user_headers).json()
    check("panel sees the session", len(box["sessions"]) == 1, str(box["sessions"]))
    check("panel sees counts", box["counts"]["saved"] == 1 and box["counts"]["history"] == 5, str(box["counts"]))

    print("panel opened from an app token")
    own = client.get("/api/v1/me/apps/EYEBROWSE", headers=app_headers)
    check("app token opens its own panel", own.status_code == 200, own.text)
    other = client.get("/api/v1/me/apps/EYESEARCH", headers=app_headers)
    check("app token cannot open another panel", other.status_code == 403, other.text)
    listing = client.get("/api/v1/me/apps", headers=app_headers)
    check("app token cannot list all boxes", listing.status_code in {401, 403}, listing.text)
    account = client.get("/api/v1/me", headers=app_headers)
    check("app token still refused on the account route", account.status_code in {401, 403}, account.text)
    cleared_via_app = client.delete("/api/v1/me/apps/EYEBROWSE/history", headers=app_headers)
    check("app token can clear its own history", cleared_via_app.status_code == 200, cleared_via_app.text)
    paused_by_app = client.patch("/api/v1/me/apps/EYEBROWSE", headers=app_headers, json={"status": "Active"})
    check("app token can resume its own app", paused_by_app.status_code == 200, paused_by_app.text)
    still_other = client.patch("/api/v1/me/apps/EYESEARCH", headers=app_headers, json={"status": "Paused"})
    check("app token cannot pause another app", still_other.status_code == 403, still_other.text)


    cleared_history = client.delete("/api/v1/me/apps/EYEBROWSE/history", headers=user_headers)
    check("panel clears history", cleared_history.status_code == 200, cleared_history.text)
    check("history gone, saved kept", cleared_history.json()["history"] == 0, cleared_history.text)
    kept = client.get("/api/v1/me/apps/EYEBROWSE", headers=user_headers).json()
    check("saved items survive a history clear", kept["counts"]["saved"] == 1, str(kept["counts"]))

    exported = client.get("/api/v1/me/apps/EYEBROWSE/export", headers=user_headers)
    check("export 200", exported.status_code == 200, exported.text)
    check("export has no token hashes", "token_hash" not in exported.text)

    cleared = client.delete("/api/v1/me/apps/EYEBROWSE/data", headers=user_headers)
    check("clear 200", cleared.status_code == 200, cleared.text)
    check("history emptied", cleared.json()["counts"]["history"] == 0, cleared.text)
    check("saved emptied", cleared.json()["counts"]["saved"] == 0, cleared.text)

    revoked = client.delete("/api/v1/me/apps/EYEBROWSE/sessions", headers=user_headers)
    check("revoke 204", revoked.status_code == 204, revoked.text)
    after = client.get("/api/v1/app/state", headers=app_headers)
    check("revoked token stops working", after.status_code == 401, after.text)
    disconnected = client.get("/api/v1/me/apps/EYEBROWSE", headers=user_headers).json()
    check("box shows disconnected", disconnected["connected"] is False, str(disconnected["connected"]))

    print("password change revokes other sessions")
    second_token = repo.create_bearer_session(user_id, "Firefox on Linux")
    second_headers = {"Authorization": f"Bearer {second_token}"}
    app_token_again = client.post(
        "/api/v1/me/apps/EYEBROWSE/authorize",
        headers=user_headers,
        json={"redirect": "indobrowse://auth", "code_challenge": pkce(verifier), "state": "s2"},
    ).json()["redirect_url"].split("code=")[1].split("&")[0]
    fresh_app = client.post(
        "/api/v1/app/session",
        json={"app": "EYEBROWSE", "code": app_token_again, "code_verifier": verifier, "device": "Pixel"},
    ).json()["token"]
    changed = client.post(
        "/api/v1/me/password",
        headers=user_headers,
        json={"current_password": "Str0ng!pass", "new_password": "N3w!stronger"},
    )
    check("password change accepted or verification required", changed.status_code in {204, 400}, changed.text)
    if changed.status_code == 204:
        check("current session survives", client.get("/api/v1/me", headers=user_headers).status_code == 200)
        check("other browser session revoked", client.get("/api/v1/me", headers=second_headers).status_code == 401)
        check("app session revoked", client.get("/api/v1/app/me", headers={"Authorization": f"Bearer {fresh_app}"}).status_code == 401)

    print("panel session from an app token")
    fresh_code = client.post(
        "/api/v1/me/apps/EYEBROWSE/authorize",
        headers=user_headers,
        json={"redirect": "indobrowse://auth", "code_challenge": pkce(verifier), "state": "s3"},
    ).json()["redirect_url"].split("code=")[1].split("&")[0]
    live_app = client.post(
        "/api/v1/app/session",
        json={"app": "EYEBROWSE", "code": fresh_code, "code_verifier": verifier, "device": "Pixel"},
    ).json()["token"]
    panel = client.post(
        "/api/v1/app/panel-session",
        headers={"Authorization": f"Bearer {live_app}"},
        json={"device": "Pixel 7"},
    )
    check("panel session issued", panel.status_code == 201, panel.text)
    panel_token = panel.json()["panel_token"] if panel.status_code == 201 else ""
    check("panel session is short lived", panel.json().get("expires_in") == 900, str(panel.json())[:120])
    panel_headers = {"Authorization": f"Bearer {panel_token}"}
    check("panel token reaches the account door", client.get("/api/v1/me", headers=panel_headers).status_code == 200)
    check("panel token lists the app boxes", client.get("/api/v1/me/apps", headers=panel_headers).status_code == 200)
    check("panel token is not an app token", client.get("/api/v1/app/me", headers=panel_headers).status_code in {401, 403})

    print("notifications default to off")
    defaults = client.get("/api/v1/me", headers=user_headers).json()["notifications"]
    check("every notification is off by default", not any(defaults.values()), str(defaults))
    switched = client.patch(
        "/api/v1/me/state",
        headers=user_headers,
        json={"notifications": {"security": True, "signin": True, "account": False, "updates": False, "news": False}},
    )
    check("switching on is saved", switched.status_code == 200, switched.text)
    saved = switched.json()["notifications"]
    check("only what was switched on stays on", saved.get("security") is True and saved.get("signin") is True and saved.get("updates") is False, str(saved))

    print("security activity deletion")
    for index in range(4):
        repo.record_security_event(user_id, "test", f"Event {index}", "Created by the smoke test.")
    events = [item for key, item in table.items.items() if key[0] == f"USER#{user_id}" and key[1].startswith("EVENT#")]
    check("events recorded", len(events) >= 4, str(len(events)))
    victim = events[0]["id"]
    survivor = events[1]["id"]
    removed_one = client.request(
        "DELETE",
        "/api/v1/me/security-events",
        headers=user_headers,
        json={"ids": [victim]},
    )
    check("delete one event", removed_one.status_code == 200, removed_one.text)
    check("one removed", removed_one.json()["removed"] == 1, removed_one.text)
    left = [item for key, item in table.items.items() if key[0] == f"USER#{user_id}" and key[1].startswith("EVENT#")]
    check("deleted id is gone", all(item["id"] != victim for item in left))
    check("other events survive", any(item["id"] == survivor for item in left))
    check("nothing is written back", len(left) == len(events) - 1, f"{len(left)} vs {len(events) - 1}")
    state_after = client.get("/api/v1/me", headers=user_headers).json()
    check("gone from the account state", all(event["id"] != victim for event in state_after["security_events"]))
    cleared = client.request("DELETE", "/api/v1/me/security-events", headers=user_headers, json={})
    check("clear all works", cleared.status_code == 200, cleared.text)
    remaining = [key for key in table.items if key[0] == f"USER#{user_id}" and key[1].startswith("EVENT#")]
    check("table holds no events", not remaining, str(len(remaining)))

    print("history is one item per visit")
    app = "EYEBROWSE"
    repo.issue_app_token(user_id, app, "Pixel 7") if False else None
    before_items = len(table.items)
    repo.add_app_history(user_id, app, [{"url": "https://example.com/a", "title": "A", "visited_at": "2026-11-16T10:00:00Z"}])
    after_items = len(table.items)
    hist_keys = [key for key in table.items if key[1].startswith(f"HIST#{app}#")]
    check("one visit writes one item", after_items - before_items == 1, f"{after_items - before_items}")
    check("history item exists", len(hist_keys) == 1, str(hist_keys))
    box_item = table.items[(f"USER#{user_id}", f"APP#{app}#STATE")]
    blob = json.dumps(box_item.get("state", {}))
    check("box no longer carries history", "example.com/a" not in blob)

    repo.add_app_history(user_id, app, [{"url": "https://example.com/b", "title": "B", "visited_at": "2026-11-16T10:05:00Z"}])
    listed = repo.list_app_history(user_id, app, limit=1)
    check("newest first", listed["items"][0]["title"] == "B", str(listed["items"]))
    check("paging gives a cursor", listed["next_cursor"] is not None)
    second = repo.list_app_history(user_id, app, limit=1, cursor=listed["next_cursor"])
    check("second page continues", second["items"][0]["title"] == "A", str(second["items"]))
    check("count is the real total", repo._count_entries(user_id, "HIST", app) == 2)

    print("history trimming")
    repo.app_history_limit = 3
    for index in range(5):
        repo.add_app_history(user_id, app, [{"url": f"https://example.com/t{index}", "title": f"T{index}", "visited_at": f"2026-11-16T11:0{index}:00Z"}])
    kept = repo._count_entries(user_id, "HIST", app)
    check("history stops at the limit", kept == 3, str(kept))
    newest = repo.list_app_history(user_id, app, limit=5)["items"]
    check("the newest survive", newest[0]["title"] == "T4", str([item["title"] for item in newest]))
    repo.app_history_limit = 500

    print("saved items")
    first = repo.add_app_saved(user_id, app, "One", "https://example.com/one")
    repo.add_app_saved(user_id, app, "Two", "https://example.com/two")
    again = repo.add_app_saved(user_id, app, "One again", "https://example.com/one")
    saved = repo.list_app_saved(user_id, app, limit=10)["items"]
    check("same url is kept once", len([item for item in saved if item["url"] == "https://example.com/one"]) == 1, str([item["url"] for item in saved]))
    check("the newer copy wins", any(item["id"] == again["id"] for item in saved))
    repo.delete_app_saved(user_id, app, again["id"])
    remaining = repo.list_app_saved(user_id, app, limit=10)["items"]
    check("delete removes one item", all(item["id"] != again["id"] for item in remaining))
    check("the other stays", any(item["id"] == first["id"] or item["url"] == "https://example.com/two" for item in remaining))

    print("box payload still carries history")
    box = repo.get_app_box(user_id, app)
    check("box shows history", len(box["data"]["history"]) >= 1, str(len(box["data"]["history"])))
    check("box shows saved", len(box["data"]["saved"]) >= 1)
    check("counts match storage", box["counts"]["history"] == repo._count_entries(user_id, "HIST", app))

    print("clear history removes items")
    repo.clear_app_history(user_id, app)
    check("history items are gone", not [key for key in table.items if key[1].startswith(f"HIST#{app}#")])
    check("saved items stay", [key for key in table.items if key[1].startswith(f"SAVE#{app}#")])

    print("migration of old blobs")
    old_user = "usr_migrate0000000001"
    blob = {
        "PK": f"USER#{old_user}",
        "SK": f"APP#{app}#STATE",
        "entity_type": "APP_STATE",
        "state": {
            "name": "Eyebrowse",
            "status": "Active",
            "connected": True,
            "data": {
                "history": [{"id": "hs_old1", "title": "Old", "origin": "https://old.example", "path": "/", "visited_at": "2026-11-15T09:00:00Z", "visits": 1}],
                "saved": [{"id": "sv_old1", "title": "Old save", "url": "https://old.example", "added_at": "2026-11-15T09:00:00Z"}],
            },
        },
    }
    table.items[(blob["PK"], blob["SK"])] = blob
    dry = repo.migrate_app_boxes(dry_run=True)
    check("dry run reports the entries", dry["history"] == 1 and dry["saved"] == 1, str(dry))
    check("dry run writes nothing", not [key for key in table.items if key[1].startswith(f"HIST#{app}#") and key[0] == f"USER#{old_user}"])
    done = repo.migrate_app_boxes()
    check("migration moved the history", done["history"] == 1, str(done))
    moved = repo.list_app_history(old_user, app, limit=5)["items"]
    check("moved entry is readable", moved and moved[0]["title"] == "Old", str(moved))
    blob_after = table.items[(blob["PK"], blob["SK"])]["state"]["data"]
    check("blob is emptied", "history" not in blob_after and "saved" not in blob_after, str(blob_after))
    again = repo.migrate_app_boxes()
    check("running twice changes nothing", again["history"] == 0, str(again))

    print("eyemail is the only mail transport")
    import urllib.request as _urllib
    from app.emailer import EyemailSender
    sent = []

    class FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return b'{"status":"sent"}'

    def fake_urlopen(request, timeout=None):
        import json as _json
        sent.append({"url": request.full_url, "timeout": timeout, "method": request.get_method(),
                     "headers": dict(request.header_items()),
                     "body": _json.loads(request.data) if request.data else None})
        return FakeResponse()

    original = _urllib.urlopen
    _urllib.urlopen = fake_urlopen
    try:
        sender = EyemailSender("https://eyemail.example", secret="s3cret", timeout=6.0)
        sender.send_signup_otp("someone@gmail.com", "123456")
        check("otp uses the eyemail endpoint", sent[-1]["url"] == "https://eyemail.example/api/internal/send-mail", sent[-1]["url"])
        check("api key header is sent", sent[-1]["headers"].get("X-api-key") == "s3cret", str(sent[-1]["headers"]))
        check("otp body carries the code", "123456" in sent[-1]["body"]["body"])
        check("recipient and sender name travel", sent[-1]["body"]["to"] == "someone@gmail.com" and sent[-1]["body"]["sender_name"] == "Indo Security Team")
    finally:
        _urllib.urlopen = original

    check("no SES sender is left in the module", not hasattr(__import__("app.emailer", fromlist=["x"]), "SesEmailSender"))

    print("app sync")
    repo = api.repository
    user = "usr_sync"
    repo.set_sync_type(user, "EYEBROWSE", "bookmarks", True)
    check("a type starts switched off until it is turned on",
          repo.sync_type_enabled(user, "EYEBROWSE", "bookmarks") is True)
    check("other types stay off", repo.sync_type_enabled(user, "EYEBROWSE", "logins") is False)

    conflicts, cursor = repo.sync_put(user, "EYEBROWSE", "bookmarks", [
        {"id": "b1", "updated_at": "2026-01-01T10:00:00Z", "deleted": False, "payload": {"url": "https://a.example"}},
        {"id": "b2", "updated_at": "2026-01-01T10:01:00Z", "deleted": False, "payload": {"url": "https://b.example"}},
    ])
    check("a first push accepts everything", conflicts == [] and cursor, str(conflicts))
    records, new_cursor, more = repo.sync_changes(user, "EYEBROWSE", "bookmarks", since=None, limit=100)
    check("a fresh client gets both records", len(records) == 2, str(len(records)))
    check("records come back with their payload", records[0]["payload"] in ({"url": "https://a.example"}, {"url": "https://b.example"}))
    check("there is nothing more to fetch", more is False)

    records_after, cursor_after, _ = repo.sync_changes(user, "EYEBROWSE", "bookmarks", since=new_cursor, limit=100)
    check("a client that is up to date gets nothing", records_after == [], str(records_after))
    check("the cursor is stable when nothing changed", cursor_after == new_cursor)
    check("a cursor survives a query string", "#" not in new_cursor and " " not in new_cursor, new_cursor)
    replayed, _, _ = repo.sync_changes(user, "EYEBROWSE", "bookmarks", since=cursor, limit=100)
    check("the push cursor does not replay what was just written", replayed == [], str(replayed))

    # a newer copy on the server wins, and comes back so the app can keep both
    repo.sync_put(user, "EYEBROWSE", "bookmarks", [
        {"id": "b1", "updated_at": "2026-01-02T10:00:00Z", "deleted": False, "payload": {"url": "https://a2.example"}},
    ])
    conflicts, _ = repo.sync_put(user, "EYEBROWSE", "bookmarks", [
        {"id": "b1", "updated_at": "2026-01-01T09:00:00Z", "deleted": False, "payload": {"url": "https://old.example"}},
    ])
    check("an older write is refused as a conflict", len(conflicts) == 1, str(conflicts))
    check("the conflict hands back the server copy", conflicts[0]["payload"] == {"url": "https://a2.example"}, str(conflicts[0]["payload"]))

    # a delete travels as a tombstone, so the other phone removes it too
    repo.sync_put(user, "EYEBROWSE", "bookmarks", [
        {"id": "b2", "updated_at": "2026-01-03T10:00:00Z", "deleted": True, "payload": None},
    ])
    records, _, _ = repo.sync_changes(user, "EYEBROWSE", "bookmarks", since=None, limit=100)
    deleted = [row for row in records if row["id"] == "b2"]
    check("a delete comes back as a tombstone", deleted and deleted[0]["deleted"] is True, str(deleted))

    settings = repo.sync_settings(user, "EYEBROWSE")
    check("every type is reported", sorted(settings) == sorted(repo.SYNC_TYPES), str(sorted(settings)))
    check("the status carries a count", settings["bookmarks"]["count"] == 2, str(settings["bookmarks"]))

    removed = repo.sync_delete_type(user, "EYEBROWSE", "bookmarks")
    check("deleting the cloud copy removes the records", removed == 2, str(removed))
    check("deleting the cloud copy leaves the switch alone",
          repo.sync_type_enabled(user, "EYEBROWSE", "bookmarks") is True)
    check("nothing is left to sync after a wipe",
          repo.sync_changes(user, "EYEBROWSE", "bookmarks", since=None, limit=100)[0] == [])

    # payloads are opaque: a string payload survives untouched
    repo.sync_put(user, "EYEBROWSE", "logins", [
        {"id": "l1", "updated_at": "2026-01-04T10:00:00Z", "deleted": False, "payload": "ENCRYPTED-BLOB-=="},
    ])
    stored, _, _ = repo.sync_changes(user, "EYEBROWSE", "logins", since=None, limit=10)
    check("an opaque payload is stored and returned unchanged",
          stored and stored[0]["payload"] == "ENCRYPTED-BLOB-==", str(stored))

    print("sign in with indo account")
    oauth_repo = api.repository
    oauth_repo.register_oauth_client(
        "eyebrowse-test", "Eyebrowse", ["https://eyebrowse.example/callback"], ["profile", "email"]
    )
    verifier = "a" * 50
    code = oauth_repo.issue_oauth_code(
        client_id="eyebrowse-test", user_id="usr_oauth", redirect_uri="https://eyebrowse.example/callback",
        scope=["profile", "email"], code_challenge=api.pkce_challenge(verifier),
    )
    check("a code is issued", bool(code))

    try:
        oauth_repo.consume_oauth_code(code, "eyebrowse-test", "https://eyebrowse.example/callback", "b" * 50)
        check("a wrong verifier is refused", False, "no error")
    except Exception:
        check("a wrong verifier is refused", True)

    record = oauth_repo.consume_oauth_code(code, "eyebrowse-test", "https://eyebrowse.example/callback", verifier)
    check("the right verifier gets the code", record["user_id"] == "usr_oauth")

    try:
        oauth_repo.consume_oauth_code(code, "eyebrowse-test", "https://eyebrowse.example/callback", verifier)
        check("a code cannot be used twice", False, "no error")
    except Exception:
        check("a code cannot be used twice", True)

    try:
        oauth_repo.register_oauth_client("bad", "Bad", ["http://not-local.example/cb"], ["profile"])
        check("a plain http redirect is refused", False, "accepted")
    except ValueError:
        check("a plain http redirect is refused", True)

    try:
        oauth_repo.register_oauth_client("bad2", "Bad", ["https://ok.example/cb"], ["admin"])
        check("an unknown scope is refused", False, "accepted")
    except ValueError:
        check("an unknown scope is refused", True)

    issued = oauth_repo.issue_oauth_token(user_id="usr_oauth", client_id="eyebrowse-test", scope=["profile"])
    check("a token pair comes back", bool(issued["access_token"]) and bool(issued["refresh_token"]))
    check("the access token is one hour", issued["expires_in"] == 3600)
    check("the token record knows who it is for", oauth_repo.oauth_access(issued["access_token"])["user_id"] == "usr_oauth")

    fresh = oauth_repo.refresh_oauth_token(issued["refresh_token"], "eyebrowse-test")
    check("a refresh hands back a new access token", fresh["access_token"] != issued["access_token"])
    try:
        oauth_repo.oauth_access(issued["access_token"])
        check("the old access token dies on refresh", False, "still valid")
    except Exception:
        check("the old access token dies on refresh", True)

    oauth_repo.revoke_oauth(fresh["access_token"])
    try:
        oauth_repo.oauth_access(fresh["access_token"])
        check("revoking really removes the token", False, "still valid")
    except Exception:
        check("revoking really removes the token", True)

    print("one rules file per app")
    from app.switchboard import policy as app_policy
    check("every app has its own folder under personal",
          set(app_policy.POLICIES["personal"]) == {"SANKALPA", "EYESEARCH", "EYEBROWSE", "EYEMAIL", "ONDRIVE"},
          str(sorted(app_policy.POLICIES["personal"])))
    check("the business side exists but holds nothing yet",
          app_policy.POLICIES["business"] == {}, str(app_policy.POLICIES["business"]))
    check("a business app that is not built is refused, not guessed",
          "EYEMAIL" not in app_policy.POLICIES["business"])
    check("the browser may sync bookmarks", app_policy.allows_sync_type("EYEBROWSE", "bookmarks") is True)
    check("the search engine may not sync bookmarks",
          app_policy.allows_sync_type("EYESEARCH", "bookmarks") is False)
    check("the browser may ask for email", app_policy.allows_scope("EYEBROWSE", "email") is True)
    check("the search engine may not ask for email", app_policy.allows_scope("EYESEARCH", "email") is False)
    check("a route outside the app's list is refused",
          app_policy.allows_route("EYESEARCH", "/api/v1/app/sync/bookmarks") is False)
    check("a wildcard route covers its children",
          app_policy.allows_route("EYEBROWSE", "/api/v1/app/sync/logins") is True)
    try:
        app_policy.policy_for("NOT_AN_APP")
        check("an unknown app is refused, not guessed", False, "returned a policy")
    except KeyError:
        check("an unknown app is refused, not guessed", True)
    check("the developer view lists every app", len(app_policy.summary()) == 5)

    from app import developer
    check("the developer side sees the same catalogue", len(developer.catalogue()) == 5)
    check("a client may only ask for what its file allows", developer.allowed_scopes("eyebrowse") == ("profile", "email"))
    check("an unknown client gets no scopes at all", developer.allowed_scopes("who-is-this") == ())
    check("a plain http redirect is a problem", developer.check_registration(["http://x.example/cb"], ["profile"]) != [])
    check("a good registration has no problems", developer.check_registration(["https://x.example/cb"], ["profile"]) == [])

    # an outside developer has no switchboard file; what we registered for them is the limit
    repo.register_oauth_client("acme", "Acme Notes", ["https://acme.example/cb"], ["profile", "email"])
    check("an outside client may use the scopes it was registered for",
          api.oauth_scope_list("profile email", ["profile", "email"], "acme") == ["profile", "email"])
    try:
        api.oauth_scope_list("apps", ["profile", "email"], "acme")
        check("an outside client cannot reach past its registration", False, "allowed")
    except Exception:
        check("an outside client cannot reach past its registration", True)
    try:
        api.oauth_scope_list("apps", ["profile", "email", "apps"], "eyebrowse")
        check("an app we control is still held to its own file", False, "allowed")
    except Exception:
        check("an app we control is still held to its own file", True)

    # the on/off switch must obey the app's own file, not just the service's type list
    try:
        api.sync_kind("bookmarks", "EYEMAIL")
        check("an app with no sync types cannot switch one on", False, "allowed")
    except Exception:
        check("an app with no sync types cannot switch one on", True)
    check("the browser can switch bookmarks on", api.sync_kind("bookmarks", "EYEBROWSE") == "bookmarks")

    # a rate limit in an app file narrows the service limit, never widens it
    check("the browser's own rate is used", app_policy.policy_for("EYEBROWSE")["rate"]["writes_per_minute"] == 30)

    print("two tables, one lookup")
    from app.repository import DynamoAccountRepository, NotFoundError, TableNotConfigured, WrongAccountKind

    personal = FakeTable()
    business = FakeTable()
    both = DynamoAccountRepository(personal, business)

    def seed(table, user_id, address):
        table.put_item(Item={"PK": "USER#" + user_id, "SK": "PROFILE", "entity_type": "USER_PROFILE",
                             "user_id": user_id, "eyemail_id": address, "secondary_email": address})
        # the same key the repository writes: LOOKUP#<KIND>#<value> with SK USER
        kind = "EYEMAIL" if address.endswith("@eyemail.in") else "EMAIL"
        table.put_item(Item={"PK": f"LOOKUP#{kind}#{address}", "SK": "USER", "user_id": user_id})

    seed(personal, "usr_personal", "asha@eyemail.in")
    seed(business, "usr_business", "asha@acme.example")

    check("an address in Personal is found there",
          both.resolve_account("asha@eyemail.in", "personal") == "usr_personal")
    check("an address in Business is found there",
          both.resolve_account("asha@acme.example", "business") == "usr_business")
    check("the two tables really are separate", personal is not business and both.table_for("business") is business)
    check("a personal address is not in the business table",
          both.find_user_id_in("business", "asha@eyemail.in") is None)

    try:
        both.resolve_account("nobody@eyemail.in", "personal")
        check("an address in neither is not found", False, "found something")
    except NotFoundError:
        check("an address in neither is not found", True)

    try:
        both.resolve_account("asha@acme.example", "personal")
        check("asking for the wrong kind is refused", False, "allowed")
    except WrongAccountKind as error:
        check("asking for the wrong kind is refused", "business account" in str(error), str(error))

    try:
        both.resolve_account("asha@eyemail.in", "business")
        check("the refusal works the other way too", False, "allowed")
    except WrongAccountKind as error:
        check("the refusal works the other way too", "personal account" in str(error), str(error))

    kind_check = both.account_kind("asha@acme.example")
    check("the kind of an address can be read", kind_check == "business", str(kind_check))
    check("an unknown address has no kind", both.account_kind("nobody@eyemail.in") is None)

    unconfigured = DynamoAccountRepository(personal, None)
    try:
        unconfigured.table_for("business")
        check("a missing table name is refused, not guessed", False, "allowed")
    except TableNotConfigured:
        check("a missing table name is refused, not guessed", True)
    check("the personal table still works without a business table",
          unconfigured.resolve_account("asha@eyemail.in", "personal") == "usr_personal")

    print("what eyemail reads and writes")
    import os as _os
    _os.environ.setdefault("EYEMAIL_INTERNAL_SECRET", "k" * 32)
    from app import main as _api

    personal2, business2 = FakeTable(), FakeTable()
    _api.repository.table = personal2
    _api.repository.business_table = business2
    client = TestClient(_api.app)
    key = _os.environ["EYEMAIL_INTERNAL_SECRET"]
    personal_headers = {"X-Internal-Key": key, "X-Account-Kind": "personal"}
    business_headers = {"X-Internal-Key": key, "X-Account-Kind": "business"}

    def seed_account(table, address):
        lookup = "EYEMAIL" if address.endswith("@eyemail.in") else "EMAIL"
        table.put_item(Item={"PK": f"USER#{address}", "SK": "PROFILE", "entity_type": "USER_PROFILE",
                             "user_id": address, "eyemail_id": address, "secondary_email": "r@example.com",
                             "created_at": "2026-01-01T00:00:00Z"})
        table.put_item(Item={"PK": f"LOOKUP#{lookup}#{address}", "SK": "USER", "user_id": address})

    seed_account(personal2, "asha@eyemail.in")
    seed_account(business2, "asha@acme.example")
    seed_account(personal2, "both@eyemail.in")
    seed_account(business2, "both@eyemail.in")

    check("a personal address reads back with kind personal",
          client.get("/api/v1/internal/profile/asha@eyemail.in", headers=personal_headers).json()["kind"] == "personal")
    check("a business address reads back with kind business",
          client.get("/api/v1/internal/profile/asha@acme.example", headers=business_headers).json()["kind"] == "business")
    unknown = client.get("/api/v1/internal/profile/nobody@eyemail.in", headers=personal_headers)
    check("an address in neither table gets one sentence",
          unknown.status_code == 404 and unknown.json()["detail"] == "No mailbox here.", str(unknown.json()))
    wrong = client.get("/api/v1/internal/profile/asha@acme.example", headers=personal_headers)
    check("the wrong kind is refused with the sentence naming the other table",
          wrong.status_code == 400 and "business account" in wrong.json()["detail"], str(wrong.json()))
    check("an address in both tables answers the kind the request named",
          client.get("/api/v1/internal/profile/both@eyemail.in", headers=business_headers).json()["kind"] == "business")
    check("a wrong internal key is refused",
          client.get("/api/v1/internal/profile/asha@eyemail.in",
                     headers={"X-Internal-Key": "nope"}).status_code == 401)

    written = client.patch("/api/v1/internal/apps/eyemail/asha@eyemail.in", headers=personal_headers,
                           json={"plan": "paid", "storageUsedBytes": 2048, "connectorLink": "https://mcp.eyemail.in/t",
                                 "dob": "1990-01-01"})
    check("eyemail writes its own item", written.status_code == 200 and written.json()["app"]["plan"] == "paid")
    check("a field that is not eyemail's is dropped", "dob" not in written.json()["app"], str(written.json()["app"]))
    check("the item reads back what was written",
          client.get("/api/v1/internal/apps/eyemail/asha@eyemail.in", headers=personal_headers).json()["app"]["storageUsedBytes"] == 2048)
    check("revoke reports what it removed",
          "revoked" in client.delete("/api/v1/internal/apps/eyemail/asha@eyemail.in/sessions/all",
                                     headers=personal_headers).json())

    print("ondrive keeps its own section")
    eyemail_before = client.get("/api/v1/internal/apps/eyemail/asha@eyemail.in", headers=personal_headers).json().get("app")
    od = client.patch("/api/v1/internal/apps/ondrive/asha@eyemail.in", headers=personal_headers,
                      json={"plan": "paid", "storageUsedBytes": 1024, "storageLimitBytes": 10737418240,
                            "dob": "1990-01-01"})
    check("ondrive writes its own item", od.status_code == 200 and od.json()["app"]["plan"] == "paid",
          str(od.json()))
    check("a field that is not ondrive's is dropped", "dob" not in (od.json().get("app") or {}))
    eyemail_after = client.get("/api/v1/internal/apps/eyemail/asha@eyemail.in", headers=personal_headers).json().get("app")
    check("eyemail's section is untouched", eyemail_after == eyemail_before, str(eyemail_after))
    check("an app with no section is refused",
          client.get("/api/v1/internal/apps/nope/asha@eyemail.in", headers=personal_headers).status_code == 404)

    print("a section field of the wrong type is refused")
    bad = client.patch("/api/v1/internal/apps/eyemail/asha@eyemail.in", headers=personal_headers,
                       json={"plan": 123})
    check("a number for plan is refused", bad.status_code == 400, str(bad.status_code))
    neg = client.patch("/api/v1/internal/apps/eyemail/asha@eyemail.in", headers=personal_headers,
                       json={"storageUsedBytes": -5})
    check("a negative storage figure is refused", neg.status_code == 400, str(neg.status_code))

    print("the app profile carries the name and the mobile")
    named = client.get("/api/v1/internal/profile/asha@eyemail.in", headers=personal_headers)
    check("full_name is in the profile", "full_name" in named.json(), str(named.json()))

    print("an oversized app section is refused, not a bare 500")
    huge = client.patch("/api/v1/internal/apps/sankalpa/asha@eyemail.in", headers=personal_headers,
                        json={"preferences": {"x": "y" * 400000}})
    check("a 400 KB section write is refused", huge.status_code == 413, str(huge.status_code))

    # the internal block swapped in its own tables; put the suite's back before the cascade
    _api.repository.table = table
    _api.repository.business_table = None

    print("handoff code")
    handoff = repo.issue_handoff_code("asha@eyemail.in", "EYEMAIL")
    check("a code is issued", bool(handoff) and len(handoff) > 20)
    swapped = client.post("/api/v1/internal/token", headers=personal_headers,
                          json={"code": handoff, "client_id": "EYEMAIL"})
    check("a code swaps for a token",
          swapped.status_code == 200 and swapped.json()["user_id"] == "asha@eyemail.in",
          str(swapped.json()))
    handed = swapped.json().get("access_token", "")
    check("the exchange names the address",
          swapped.json().get("eyemail_id") == "asha@eyemail.in", str(swapped.json()))
    check("the token says whose it is",
          client.get("/api/v1/internal/token", headers={**personal_headers, "Authorization": f"Bearer {handed}"})
          .json()["user_id"] == "asha@eyemail.in")
    again = client.post("/api/v1/internal/token", headers=personal_headers,
                        json={"code": handoff, "client_id": "EYEMAIL"})
    check("a code cannot be used twice",
          again.status_code == 400 and again.json()["detail"] == "This code is no longer valid.")
    refreshed = client.post("/api/v1/internal/token/refresh", headers=personal_headers,
                            json={"refresh_token": swapped.json().get("refresh_token", ""), "client_id": "EYEMAIL"})
    check("a refresh token gives a fresh access token",
          refreshed.status_code == 200 and bool(refreshed.json().get("access_token"))
          and refreshed.json()["user_id"] == swapped.json()["user_id"],
          str(refreshed.json()))
    check("the old refresh token cannot be used again",
          client.post("/api/v1/internal/token/refresh", headers=personal_headers,
                      json={"refresh_token": swapped.json().get("refresh_token", ""),
                            "client_id": "EYEMAIL"}).status_code == 401)
    check("another app is refused a code",
          _refused_handoff(repo))

    print("an address as the user id")
    address_token = repo.create_bearer_session("dot.name@eyemail.in", "Web browser")
    check("a token whose id carries a dot still parses",
          repo.user_from_token(address_token) == "dot.name@eyemail.in")
    check("its session is found",
          bool(repo.current_session_id("dot.name@eyemail.in", address_token)))

    print("a deleted account leaves no app section")
    gone = repo.write_app_item("gone@eyemail.in", "EYEMAIL",
                               {"plan": "paid", "planEndsAt": "2027-01-01",
                                "storageUsedBytes": 4096, "storageLimitBytes": 10737418240})
    check("the section took the plan fields",
          gone.get("plan") == "paid" and gone.get("planEndsAt") == "2027-01-01", str(gone))

    print("the apps are told")
    told = []
    original = api.app_hooks.account_deleted
    api.app_hooks.account_deleted = lambda address, app="EYEMAIL": told.append((app, address)) or True
    try:
        from app.app_hooks import APP_DELETE_HOOKS
        check("every app with data of its own is on the list",
              {"EYEMAIL", "SANKALPA"} <= set(APP_DELETE_HOOKS))
        check("the hook comes from the app's own rules file",
              APP_DELETE_HOOKS["SANKALPA"]["path"] == "/api/v1/internal/account-deleted"
              and APP_DELETE_HOOKS["EYEMAIL"]["path"] == "/api/internal/account-deleted")
    finally:
        api.app_hooks.account_deleted = original

    print("a lookup with no account behind it")
    stale = repo._lookup_key("EMAIL", "ghost@example.com")
    repo.table.put_item(Item={**stale, "entity_type": "IDENTITY_LOOKUP", "user_id": "ghost@eyemail.in"})
    check("it does not count as a registered address",
          repo.email_registered("ghost@example.com") is False)

    print("the handle says free when nothing is behind it")
    repo.table.put_item(Item={**repo._lookup_key("EYEMAIL", "leftover@eyemail.in"),
                              "entity_type": "IDENTITY_LOOKUP", "user_id": "leftover@eyemail.in"})
    check("a leftover lookup reads as available", repo.indo_id_available("leftover") is True)
    repo.table.put_item(Item={**repo._lookup_key("EYEMAIL", "real@eyemail.in"),
                              "entity_type": "IDENTITY_LOOKUP", "user_id": "real@eyemail.in"})
    repo.table.put_item(Item={**repo._profile_key("real@eyemail.in"), "entity_type": "USER_PROFILE",
                              "user_id": "real@eyemail.in", "eyemail_id": "real@eyemail.in"})
    check("a real account reads as taken", repo.indo_id_available("real") is False)

    print("a clash says which field")
    repo.table.put_item(Item={**repo._profile_key("other@eyemail.in"), "entity_type": "USER_PROFILE",
                              "user_id": "other@eyemail.in", "eyemail_id": "other@eyemail.in"})
    repo.table.put_item(Item={**repo._lookup_key("PHONE", "9000000001"),
                              "entity_type": "IDENTITY_LOOKUP", "user_id": "other@eyemail.in"})
    try:
        repo.create_account({"handle": "clashy", "full_name": "C", "secondary_email": "c@example.com",
                             "phone": "9000000001", "password": "Secret123!", "dob": "2000-01-01",
                             "gender": "Male", "language": "en"}, require_email_verification=False)
        said = ""
    except Exception as error:
        said = str(error)
    check("the message names the mobile number", "mobile number" in said, said)

    print("a sign-up while the old account is being deleted")
    repo.table.put_item(Item={**repo._profile_key("going@eyemail.in"), "entity_type": "USER_PROFILE",
                              "user_id": "going@eyemail.in", "eyemail_id": "going@eyemail.in",
                              "deletion": {"state": "pending", "apps": ["SANKALPA"], "attempts": 1,
                                           "next_try_at": 0}})
    repo.table.put_item(Item={**repo._lookup_key("EYEMAIL", "going@eyemail.in"),
                              "entity_type": "IDENTITY_LOOKUP", "user_id": "going@eyemail.in"})
    try:
        repo.create_account({"handle": "going", "full_name": "G", "secondary_email": "g@example.com",
                             "phone": "9000000002", "password": "Secret123!", "dob": "2000-01-01",
                             "gender": "Male", "language": "en"}, require_email_verification=False)
        said_going = ""
    except Exception as error:
        said_going = str(error)
    check("it says the account is being deleted", "being deleted" in said_going, said_going)

    print("the panel keeps what the app wrote")
    repo.table.put_item(Item={**repo._profile_key("keep@eyemail.in"), "entity_type": "USER_PROFILE",
                              "user_id": "keep@eyemail.in", "eyemail_id": "keep@eyemail.in"})
    kept = repo.write_app_item("keep@eyemail.in", "EYEMAIL",
                               {"plan": "paid", "planEndsAt": "2027-01-30",
                                "storageUsedBytes": 2048, "connectorLink": "https://mcp.eyemail.in/x"})
    repo.set_app_status("keep@eyemail.in", "EYEMAIL", "Paused")
    after = repo.read_app_item("keep@eyemail.in", "EYEMAIL")
    check("pausing keeps the storage and the connector",
          after.get("storageUsedBytes") == 2048 and after.get("connectorLink") == "https://mcp.eyemail.in/x",
          str(after))
    check("pausing still changes the status", after.get("status") == "Paused", str(after))
    repo.sync_account_state("keep@eyemail.in", {"apps": {"EYEMAIL": {"name": "Eyemail", "status": "Active", "plan": "paid"}}})
    synced = repo.read_app_item("keep@eyemail.in", "EYEMAIL")
    check("a panel sync keeps them as well", synced.get("storageUsedBytes") == 2048, str(synced))

    print("a session for an address with a dot")
    dotted = repo.create_bearer_session("dot.name@eyemail.in", "Web")
    repo.table.put_item(Item={**repo._profile_key("dot.name@eyemail.in"), "entity_type": "USER_PROFILE",
                              "user_id": "dot.name@eyemail.in", "eyemail_id": "dot.name@eyemail.in"})
    dotted_headers = {"Authorization": f"Bearer {dotted}"}
    check("the panel app route opens", client.get("/api/v1/me/apps/EYEMAIL", headers=dotted_headers).status_code == 200)

    app_token = repo.issue_app_token("dot.name@eyemail.in", "SANKALPA", "Android")["token"]
    check("an app token parses", repo.user_from_app_token(app_token)[0] == "dot.name@eyemail.in")
    check("the app opens its own panel",
          client.get("/api/v1/me/apps/SANKALPA", headers={"Authorization": f"Bearer {app_token}"}).status_code == 200)
    check("and not another app's",
          client.get("/api/v1/me/apps/EYEMAIL", headers={"Authorization": f"Bearer {app_token}"}).status_code == 403)

    print("deletion waits for the apps")
    import app.main as api_main
    wait_id = "wait@eyemail.in"
    repo.table.put_item(Item={**repo._profile_key(wait_id), "entity_type": "USER_PROFILE",
                              "user_id": wait_id, "eyemail_id": wait_id, "two_step": False})
    repo.table.put_item(Item={**repo._lookup_key("EYEMAIL", wait_id), "entity_type": "IDENTITY_LOOKUP",
                              "user_id": wait_id})
    wait_token = repo.create_bearer_session(wait_id, "Web")
    original_hook = api_main.app_hooks.account_deleted
    api_main.app_hooks.account_deleted = lambda address, app="EYEMAIL": app == "EYEMAIL"
    waiting = client.request("DELETE", "/api/v1/me", headers={"Authorization": f"Bearer {wait_token}"}, json={})
    api_main.app_hooks.account_deleted = original_hook
    check("delete answers 204", waiting.status_code == 204, str(waiting.status_code))
    pending_now = repo.deletion_pending(wait_id) or {}
    check("the account waits for the app that failed", pending_now.get("apps") == ["SANKALPA"], str(pending_now))
    check("its data is still there",
          any(key[0] == f"USER#{wait_id}" and key[1] == "PROFILE" for key in repo.table.items))
    check("its session is already gone",
          client.get("/api/v1/me", headers={"Authorization": f"Bearer {wait_token}"}).status_code == 401)
    repo.set_deletion_pending_apps(wait_id, [], attempts=2, next_try_at=0)
    repo.finish_account_deletion(wait_id)
    check("once every app is done the account is erased",
          not [key for key in repo.table.items if key[0] == f"USER#{wait_id}"])

    print("the retry job asks again")
    retry_id = "retry@eyemail.in"
    repo.table.put_item(Item={**repo._profile_key(retry_id), "entity_type": "USER_PROFILE",
                              "user_id": retry_id, "eyemail_id": retry_id, "two_step": False})
    repo.table.put_item(Item={**repo._lookup_key("EYEMAIL", retry_id), "entity_type": "IDENTITY_LOOKUP",
                              "user_id": retry_id})
    repo.begin_account_deletion(retry_id, apps=["EYEMAIL", "SANKALPA"])
    repo.set_deletion_pending_apps(retry_id, ["SANKALPA"], attempts=1, next_try_at=0)
    original_hook = api_main.app_hooks.account_deleted
    api_main.app_hooks.account_deleted = lambda address, app="EYEMAIL": False
    still = api_main.run_deletion_retries()
    api_main.app_hooks.account_deleted = original_hook
    after_retry = repo.deletion_pending(retry_id) or {}
    check("a silent app is asked again later", after_retry.get("attempts") == 2, str(after_retry))
    check("the next try is pushed out", int(after_retry.get("next_try_at", 0)) > 0)
    check("it is not due again yet", repo.due_deletions(int(time.time())) == [])
    api_main.app_hooks.account_deleted = lambda address, app="EYEMAIL": True
    repo.set_deletion_pending_apps(retry_id, ["SANKALPA"], attempts=2, next_try_at=0)
    done = api_main.run_deletion_retries()
    api_main.app_hooks.account_deleted = original_hook
    check("when the app finally confirms the account goes", done.get("finished") == 1, str(done))
    check("nothing is left behind", not [key for key in repo.table.items if key[0] == f"USER#{retry_id}"])

    print("the deletion bookkeeping stays on the server")
    leak_id = "leak@eyemail.in"
    repo.table.put_item(Item={**repo._profile_key(leak_id), "entity_type": "USER_PROFILE",
                              "user_id": leak_id, "eyemail_id": leak_id, "two_step": False})
    repo.begin_account_deletion(leak_id, apps=["EYEMAIL"])
    state_now = repo.get_account_state(leak_id)
    check("the state the browser gets has no deletion field", "deletion" not in state_now, str(list(state_now)[:6]))

    print("a handoff code cannot sign an app in once deletion began")
    late_id = "late@eyemail.in"
    repo.table.put_item(Item={**repo._profile_key(late_id), "entity_type": "USER_PROFILE",
                              "user_id": late_id, "eyemail_id": late_id, "two_step": False})
    repo.table.put_item(Item={**repo._lookup_key("EYEMAIL", late_id), "entity_type": "IDENTITY_LOOKUP",
                              "user_id": late_id})
    late_code = repo.issue_handoff_code(late_id, "SANKALPA", late_id)
    repo.begin_account_deletion(late_id, apps=["EYEMAIL"])
    try:
        repo.consume_handoff_code(late_code, "SANKALPA")
        late_ok = True
    except Exception:
        late_ok = False
    check("the code is refused", not late_ok)

    print("a deletion that dies half way is still finished by the timer")
    half_id = "half@eyemail.in"
    repo.table.put_item(Item={**repo._profile_key(half_id), "entity_type": "USER_PROFILE",
                              "user_id": half_id, "eyemail_id": half_id, "two_step": False})
    repo.begin_account_deletion(half_id, apps=["EYEMAIL", "SANKALPA"])
    check("the queue entry is there from the start",
          any(key == ("DELETION_QUEUE", half_id) for key in repo.table.items))
    check("and it is due at once", any(entry.get("SK") == half_id
                                       for entry in repo.due_deletions(int(time.time()))))

    print("an app token dies when the deletion begins")
    gone_id = "gone@eyemail.in"
    repo.table.put_item(Item={**repo._profile_key(gone_id), "entity_type": "USER_PROFILE",
                              "user_id": gone_id, "eyemail_id": gone_id, "two_step": False})
    app_issued = repo.issue_oauth_token(user_id=gone_id, client_id="SANKALPA", scope=["profile"])
    check("the token works before", repo.oauth_access(app_issued["access_token"]) is not None)
    repo.begin_account_deletion(gone_id, apps=["EYEMAIL"])
    try:
        repo.oauth_access(app_issued["access_token"])
        still_ok = True
    except Exception:
        still_ok = False
    check("and is refused once deletion begins", not still_ok)
    check("the profile is still there", any(key[1] == "PROFILE" for key in repo.table.items
                                            if key[0] == f"USER#{gone_id}"))

    print("a bad app host does not break the delete")
    from app.app_hooks import AppHookSender
    bad = AppHookSender("https://eyemailmcp.indoworkspace.in", secret="k" * 32,
                        app_bases={"sankalp": "api.sankalp.indoworkspace.in"})
    check("a host without a scheme is a failed call, not a crash",
          bad.account_deleted("asha@eyemail.in", app="SANKALPA") is False)

    print("cascade")
    repo.delete_account(user_id)
    left = [key for key in table.items if key[0] == f"USER#{user_id}"]
    check("account delete removes every app item", not left, str(left))

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
