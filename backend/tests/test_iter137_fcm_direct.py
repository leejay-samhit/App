# Iteration 137 — direct FCM HTTP v1 transport inside the existing send_push.
import asyncio
import json
import os
import sys
import uuid

import httpx
import pymongo
import pytest
import requests
from dotenv import dotenv_values

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, ".."))
ENV = dotenv_values(os.path.join(HERE, "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")

from core import fcm  # noqa: E402

API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]


def _run(coro):
    # keep a current loop for later test modules that call get_event_loop()
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()
        asyncio.set_event_loop(asyncio.new_event_loop())


def _resp(status, body):
    return httpx.Response(status, json=body)


def _fake_client(handler):
    c = fcm.FCMClient.__new__(fcm.FCMClient)
    c.project_id = "slangcart"
    c._lock = asyncio.Lock()

    async def tok():
        return "test-access-token"
    c._access_token = tok
    c.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c


def _err(status, code=None, bad_request=False, status_name="NOT_FOUND"):
    details = []
    if code:
        details.append({"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError", "errorCode": code})
    if bad_request:
        details.append({"@type": "type.googleapis.com/google.rpc.BadRequest"})
    return _resp(status, {"error": {"status": status_name, "message": "x", "details": details}})


def test_project_guard_refuses_other_project(monkeypatch):
    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", json.dumps({
        "type": "service_account", "project_id": "slangcart-8eb8f", "private_key": "k", "client_email": "a@b"}))
    monkeypatch.setattr(fcm, "_client", None)
    monkeypatch.setattr(fcm, "_state", {"configured": False, "project_ok": False, "project_id": None, "error": None})
    assert fcm.get_client() is None
    st = fcm.status()
    assert st["project_ok"] is False and "slangcart-8eb8f" in st["error"]
    assert "private_key" not in json.dumps(st)


def test_payload_keeps_channel_sound_and_strings():
    seen = {}

    def h(req):
        seen.update(json.loads(req.content))
        assert req.headers["authorization"] == "Bearer test-access-token"
        return _resp(200, {"name": "projects/slangcart/messages/1"})
    c = _fake_client(h)
    _run(c.send("tok", "T", "B", {"action_url": "/chat/1", "n": 5}, "chat_v3", "doorbell_tone.wav"))
    m = seen["message"]
    assert m["android"]["notification"] == {"channel_id": "chat_v3", "sound": "doorbell_tone.wav"}
    assert m["data"] == {"action_url": "/chat/1", "n": "5"} and m["notification"]["title"] == "T"


def test_retries_transient_then_succeeds(monkeypatch):
    calls = []

    def h(req):
        calls.append(1)
        return _err(503, status_name="UNAVAILABLE") if len(calls) < 3 else _resp(200, {"name": "ok"})
    monkeypatch.setattr(asyncio, "sleep", lambda *_: asyncio.Future() if False else _noop())
    c = _fake_client(h)
    assert _run(c.send("t", "a", "b", {}, "orders_v3", "doorbell_tone.wav"))["name"] == "ok"
    assert len(calls) == 3


async def _noop():
    return None


@pytest.mark.parametrize("resp,invalid", [
    (lambda: _err(404, "UNREGISTERED"), True),
    (lambda: _err(403, "SENDER_ID_MISMATCH", status_name="PERMISSION_DENIED"), True),
    (lambda: _err(400, "INVALID_ARGUMENT", status_name="INVALID_ARGUMENT"), True),
    (lambda: _err(400, "INVALID_ARGUMENT", bad_request=True, status_name="INVALID_ARGUMENT"), False),
])
def test_invalid_token_classification(resp, invalid):
    c = _fake_client(lambda req: resp())
    with pytest.raises(fcm.FCMError) as ei:
        _run(c.send("t", "a", "b", {}, "orders_v3", "doorbell_tone.wav"))
    assert ei.value.token_invalid is invalid


def test_send_push_uses_fcm_marks_invalid_and_falls_back(monkeypatch):
    from routes import push as P
    from core import db as cdb
    import motor.motor_asyncio as m

    async def run():
        monkeypatch.setattr(cdb, "db", m.AsyncIOMotorClient(ENV["MONGO_URL"])[ENV["DB_NAME"]])
        P_db = cdb.db
        ua, ub, uc = (f"t137-{RUN}-{x}" for x in "abc")
        await P_db.push_tokens.insert_many([
            {"token": f"good-{RUN}", "user_id": ua, "platform": "android", "status": "active", "fingerprint": "g"},
            {"token": f"dead-{RUN}", "user_id": ub, "platform": "android", "status": "active", "fingerprint": "d"},
        ])
        sent = []

        def h(req):
            body = json.loads(req.content)["message"]
            sent.append(body)
            return _resp(200, {"name": "x"}) if body["token"].startswith("good") else _err(404, "UNREGISTERED")
        monkeypatch.setattr(fcm, "_client", _fake_client(h))
        relay_calls = []

        class FakeRelay:
            async def post(self, url, json=None):
                relay_calls.append(json)
                return httpx.Response(200, text="{}")
        monkeypatch.setattr(P, "_client", FakeRelay())
        key = f"t137-{RUN}"
        res = await P.send_push([ua, ub, uc], {"title": "New order", "message": "Order #1", "action_url": "/orders"},
                                idempotency_key=key, category="vendor_new_order")
        assert res == "sent"
        assert {b["token"] for b in sent} == {f"good-{RUN}", f"dead-{RUN}"}
        assert all(b["android"]["notification"]["channel_id"] == "orders_v3" for b in sent)
        assert sent[0]["data"]["idempotency_key"] == key and sent[0]["data"]["action_url"] == "/orders"
        dead = await P_db.push_tokens.find_one({"token": f"dead-{RUN}"})
        assert dead["status"] == "invalid" and dead["invalid_reason"] == "UNREGISTERED"
        assert relay_calls and relay_calls[0]["recipients"] == [uc]          # no-token user still served
        log = await P_db.push_log.find_one({"idempotency_key": key, "transport": "fcm"})
        assert log["fcm"] == {"tokens": 2, "accepted": 1, "rejected": 1, "reasons": {"UNREGISTERED": 1}}
        assert "good-" not in json.dumps(log, default=str)                    # no raw tokens in logs
        # duplicate prevention: same key again is suppressed, nothing sent
        sent.clear()
        assert await P.send_push([ua], {"title": "x", "message": "y"}, idempotency_key=key) == "duplicate"
        assert not sent
        await P_db.push_tokens.delete_many({"token": {"$regex": RUN}})
        await P_db.push_log.delete_many({"idempotency_key": key})
    _run(run())


def test_health_and_validate_endpoints_admin_only():
    r = requests.post(f"{API}/auth/login", json={"email": "support@slangcart.com", "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    j = requests.get(f"{API}/admin/push/fcm-health", headers=h, timeout=30).json()
    assert {"config", "devices", "last_24h", "last_attempt"} <= set(j)
    assert "private_key" not in json.dumps(j)
    v = requests.post(f"{API}/admin/push/fcm-validate", headers=h, json={}, timeout=60).json()
    assert "stage" in v
    assert requests.get(f"{API}/admin/push/fcm-health", timeout=30).status_code in (401, 403)
