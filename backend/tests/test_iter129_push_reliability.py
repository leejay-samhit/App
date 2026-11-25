# Iteration 129 — BUG-002 push reliability: device evidence, idempotency,
# backoff and dead-letter. Device DELIVERY itself cannot be proven from here;
# these tests prove the machinery that records it.
import asyncio
import os
import uuid

import pymongo
import pytest
import requests
from dotenv import dotenv_values

ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
S = {}


def hdr(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(scope="module", autouse=True)
def setup():
    r = requests.post(f"{API}/auth/login",
                      json={"email": os.environ.get("ADMIN_EMAIL", ENV.get("ADMIN_EMAIL") or "support@slangcart.com"), "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    assert r.status_code == 200, r.text
    S["admin"] = r.json()["token"]
    S["admin_id"] = requests.get(f"{API}/auth/me", headers=hdr(S["admin"]), timeout=30).json()["id"]
    yield
    MDB.push_receipts.delete_many({"idempotency_key": {"$regex": f"^i129-{RUN}"}})
    MDB.push_log.delete_many({"idempotency_key": {"$regex": f"^i129-{RUN}"}})
    MDB.push_dead_letter.delete_many({"idempotency_key": {"$regex": f"^i129-{RUN}"}})


def test_1_receipt_records_real_device_evidence():
    key = f"i129-{RUN}-a"
    MDB.push_log.insert_one({
        "id": str(uuid.uuid4()), "idempotency_key": key, "stage": "accepted",
        "created_at": "2099-01-01T00:00:00+00:00", "result": "sent",
    })
    for stage in ("device_received", "displayed", "opened"):
        r = requests.post(f"{API}/push/receipt", headers=hdr(S["admin"]), json={
            "stage": stage, "idempotency_key": key, "app_state": "background", "platform": "android",
        }, timeout=30)
        assert r.status_code == 200, r.text
        assert r.json()["recorded"] == stage
    assert MDB.push_receipts.count_documents({"idempotency_key": key}) == 3
    origin = MDB.push_log.find_one({"idempotency_key": key, "stage": "accepted"})
    assert origin.get("device_opened_at"), "the originating send was not stamped"
    assert origin.get("device_stage") == "opened"


def test_2_invented_stages_are_refused():
    r = requests.post(f"{API}/push/receipt", headers=hdr(S["admin"]),
                      json={"stage": "definitely_delivered"}, timeout=30)
    assert r.status_code == 400, r.text
    r2 = requests.post(f"{API}/push/receipt", json={"stage": "opened"}, timeout=30)
    assert r2.status_code in (401, 403)


def test_3_duplicate_sends_are_suppressed():
    """Same idempotency key twice inside the window → one notification."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from routes.push import send_push

    key = f"i129-{RUN}-dup"
    MDB.push_log.insert_one({
        "id": "origin-" + key, "idempotency_key": key, "stage": "accepted",
        "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "result": "sent",
    })
    result = asyncio.get_event_loop().run_until_complete(send_push(
        recipients=[S["admin_id"]],
        data={"title": "i129 duplicate", "message": "should not be sent twice"},
        idempotency_key=key,
    ))
    assert result == "duplicate", result
    row = MDB.push_log.find_one({"idempotency_key": key, "stage": "duplicate_suppressed"})
    assert row and row["duplicate_of"] == "origin-" + key


def test_4_unreachable_relay_lands_in_the_dead_letter_queue():
    """A transient relay failure is retried, then parked — never silently lost."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    import routes.push as push

    key = f"i129-{RUN}-dead"
    original = push._client

    class Boom:
        async def post(self, *_a, **_k):
            raise push.httpx.ConnectError("relay down")

    push._client = Boom()
    push.RETRY_BACKOFF_SECONDS = (0.01, 0.01)
    try:
        result = asyncio.get_event_loop().run_until_complete(push.send_push(
            recipients=[S["admin_id"]],
            data={"title": "i129 dead letter", "message": "relay is down"},
            idempotency_key=key,
        ))
    finally:
        push._client = original
    assert result == "relay_unreachable", result
    log = MDB.push_log.find_one({"idempotency_key": key})
    assert log["stage"] == "permanently_failed"
    assert log.get("retries") == 2, log.get("retries")
    assert MDB.push_dead_letter.count_documents({"idempotency_key": key}) == 1


def test_5_diagnostics_separates_relay_acceptance_from_device_proof():
    r = requests.get(f"{API}/admin/push/diagnostics", headers=hdr(S["admin"]), timeout=60)
    assert r.status_code == 200, r.text
    d = r.json()
    assert "device_evidence" in d and "dead_letter" in d
    ev = d["device_evidence"]
    for k in ("received", "displayed", "opened", "note"):
        assert k in ev
    assert d["totals"]["by_stage"] is not None
    # Relay acceptance must never be presented as delivery.
    assert "accepted_by_relay" in d["totals"]


def test_6_chat_and_order_triggers_still_exclude_the_sender():
    """Static guard: the chat push must target the OTHER party only."""
    chat = open(os.path.join(os.path.dirname(__file__), "..", "routes", "chat.py")).read()
    assert "recipients=[other_id]" in chat, "chat push no longer targets the counterparty only"
    assert 'idempotency_key=f"chat-{msg_snapshot[\'id\']}"' in chat, "chat push lost its idempotency key"
    server = open(os.path.join(os.path.dirname(__file__), "..", "server.py")).read()
    assert 'idempotency_key=f"order-status-' in server, "order-status push lost its idempotency key"
    assert 'category="vendor_new_order"' in server, "vendor new-order push trigger is missing"
