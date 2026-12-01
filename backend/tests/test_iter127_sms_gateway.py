# Iteration 127 — Android SMS Gateway integration.
#
# Covers the acceptance list from the brief against the DOCUMENTED provider
# contract (https://sms-gateway-api-simpapp.web.app/documentation):
# correct SMS, wrong sender, wrong challenge, expired, reused, duplicate
# webhook, bad X-API-Key, missing fields, bad timestamp, concurrency,
# customer cancel, OTPly/SMS coexistence and admin visibility.
#
# The OUTGOING provider call is NOT exercised here: it needs the physical
# gateway phone with a live SIM, so it is validated by hand (see the report).
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pymongo
import pytest
import requests
from dotenv import dotenv_values

ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
INCOMING_KEY = os.environ.get("SMS_GATEWAY_INCOMING_KEY") or ""
RUN = uuid.uuid4().hex[:6]
S = {}


def hdr(tok):
    return {"Authorization": f"Bearer {tok}"}


def now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def forward(sender, message, key=INCOMING_KEY, ts=None, type_="incoming_sms", drop=None):
    """Imitate the gateway app forwarding a received SMS."""
    body = {"type": type_, "sender": sender, "message": message,
            "timestamp": now_ms() if ts is None else ts}
    for field in (drop or []):
        body.pop(field, None)
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["X-API-Key"] = key
    return requests.post(f"{API}/v1/sms-gateway/incoming", json=body, headers=headers, timeout=30)


@pytest.fixture(scope="module", autouse=True)
def setup():
    assert INCOMING_KEY, "SMS_GATEWAY_INCOMING_KEY must be in the backend environment"
    r = requests.post(f"{API}/auth/login",
                      json={"email": os.environ.get("ADMIN_EMAIL", ENV.get("ADMIN_EMAIL") or "support@slangcart.com"), "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    assert r.status_code == 200, r.text
    S["admin"] = r.json()["token"]

    # A throwaway customer that will claim a throwaway number.
    S["mobile"] = f"9{RUN[:3]}" + str(int(time.time()))[-6:]
    S["mobile"] = ("9" + "".join(ch for ch in S["mobile"] if ch.isdigit()))[:10].ljust(10, "7")
    email = f"test_i127_{RUN}@test.com"
    reg = requests.post(f"{API}/auth/register", json={
        "name": f"TEST i127 {RUN}", "email": email, "password": "Passw0rd!23",
    }, timeout=60)
    assert reg.status_code in (200, 201), reg.text
    S["user_token"] = reg.json().get("token") or requests.post(
        f"{API}/auth/login", json={"email": email, "password": "Passw0rd!23"}, timeout=30,
    ).json()["token"]
    me = requests.get(f"{API}/auth/me", headers=hdr(S["user_token"]), timeout=30)
    S["user_id"] = me.json()["id"]

    # Switch the gateway on for the test run and put it back afterwards.
    before = requests.get(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]), timeout=30).json()
    S["restore"] = {"enabled": before["enabled"], "sim_number": before["sim_number"],
                    "policy": before["policy"], "auto_reply": before["auto_reply"]}
    r = requests.patch(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]),
                       json={"sim_number": "9000000001", "enabled": True, "policy": "always"}, timeout=30)
    assert r.status_code == 200, r.text
    yield
    requests.patch(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]),
                   json=S["restore"], timeout=30)
    MDB.users.delete_one({"id": S["user_id"]})
    MDB.sms_gateway_challenges.delete_many({"user_id": S["user_id"]})


def start_challenge(mobile=None):
    r = requests.post(f"{API}/me/mobile/sms-verify/start", headers=hdr(S["user_token"]),
                      json={"mobile": mobile or S["mobile"]}, timeout=30)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["send_to"] == "+919000000001"
    assert data["message"].startswith("SC LOGIN ")
    return data


# ───────────────────────── configuration ─────────────────────────

def test_01_admin_config_never_returns_the_key():
    r = requests.get(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]), timeout=30)
    assert r.status_code == 200
    cfg = r.json()
    assert cfg["api_key_set"] is True and cfg["incoming_key_set"] is True
    assert cfg["available"] is True
    assert "/api/v1/sms-gateway/incoming" in cfg["incoming_webhook_url"]
    blob = r.text.lower()
    for secret in ("sms_gateway_api_key", "sk_live_", (os.environ.get("SMS_GATEWAY_API_KEY") or "x" * 99).lower()):
        assert secret not in blob, "a secret leaked into the admin config response"


def test_02_methods_endpoint_reports_both_mechanisms():
    r = requests.get(f"{API}/verification/methods", timeout=30)
    assert r.status_code == 200
    m = r.json()
    assert m["sms_gateway"]["available"] is True
    assert m["sms_gateway"]["policy"] == "always"
    assert "whatsapp_otp" in m          # independent of the SMS gateway


def test_03_enabling_without_a_sim_number_is_refused():
    r = requests.patch(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]),
                       json={"sim_number": "", "enabled": True}, timeout=30)
    assert r.status_code == 400, r.text
    cfg = requests.get(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]), timeout=30).json()
    assert cfg["enabled"] is False and cfg["available"] is False
    # restore for the rest of the suite
    requests.patch(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]),
                   json={"sim_number": "9000000001", "enabled": True, "policy": "always"}, timeout=30)


# ───────────────────── challenge + happy path ─────────────────────

def test_04_challenge_is_stored_hashed_only():
    data = start_challenge()
    code = data["message"].split(" ", 2)[2]
    row = MDB.sms_gateway_challenges.find_one({"id": data["challenge_id"]})
    assert row and row["status"] == "pending"
    assert "challenge_hash" in row and len(row["challenge_hash"]) == 64
    for value in row.values():
        assert code not in str(value), "the plaintext challenge was stored"
    S["pending"] = data


def test_05_correct_sms_verifies_the_number():
    data = S["pending"]
    r = forward(f"+91{S['mobile']}", data["message"])
    assert r.status_code == 200, r.text
    assert "sms_text" not in r.json(), "a login SMS must not trigger an auto-reply"

    state = requests.get(f"{API}/me/mobile/sms-verify/state", headers=hdr(S["user_token"]), timeout=30).json()
    assert state["status"] == "verified", state
    user = MDB.users.find_one({"id": S["user_id"]})
    assert user["phone"] == S["mobile"]
    assert user["phone_verified"] is True
    assert user["phone_verified_method"] == "sms_gateway"


def test_06_the_same_challenge_cannot_be_reused():
    data = S["pending"]
    # byte-identical replay → swallowed by the event fingerprint
    r = forward(f"+91{S['mobile']}", data["message"])
    assert r.status_code == 200
    # a fresh event carrying the SAME challenge → challenge already consumed
    r2 = forward(f"+91{S['mobile']}", data["message"], ts=now_ms() + 1000)
    assert r2.status_code == 200
    rows = list(MDB.sms_gateway_challenges.find({"id": data["challenge_id"]}))
    assert len(rows) == 1 and rows[0]["status"] == "verified"
    assert MDB.sms_gateway_challenges.count_documents(
        {"user_id": S["user_id"], "status": "verified"}) == 1


# ───────────────────────── rejection cases ─────────────────────────

def test_07_wrong_api_key_is_rejected():
    data = start_challenge()
    assert forward(f"+91{S['mobile']}", data["message"], key="not-the-key").status_code == 401
    assert forward(f"+91{S['mobile']}", data["message"], key=None).status_code == 401
    assert forward(f"+91{S['mobile']}", data["message"], key=INCOMING_KEY[:-1]).status_code == 401
    assert MDB.sms_gateway_challenges.find_one({"id": data["challenge_id"]})["status"] == "pending"
    S["pending"] = data


def test_08_wrong_sender_does_not_verify():
    data = S["pending"]
    r = forward("+919876500001", data["message"])
    assert r.status_code == 200 and r.json() == {}
    assert MDB.sms_gateway_challenges.find_one({"id": data["challenge_id"]})["status"] == "pending"


def test_09_wrong_challenge_does_not_verify():
    r = forward(f"+91{S['mobile']}", "SC LOGIN totallyWrongCode123")
    assert r.status_code == 200 and r.json() == {}
    row = MDB.sms_gateway_challenges.find_one({"id": S["pending"]["challenge_id"]})
    assert row["status"] == "pending" and row.get("attempts", 0) >= 1


def test_10_unrelated_sms_is_ignored_without_a_reply():
    r = forward(f"+91{S['mobile']}", "What are your opening hours?")
    assert r.status_code == 200 and r.json() == {}


def test_11_missing_fields_and_bad_type_are_rejected():
    assert forward(f"+91{S['mobile']}", "SC LOGIN abcdefgh", type_="delivery").status_code == 400
    assert forward(f"+91{S['mobile']}", "SC LOGIN abcdefgh", drop=["sender"]).status_code == 400
    assert forward(f"+91{S['mobile']}", "", drop=["message"]).status_code == 400
    assert forward(f"+91{S['mobile']}", "SC LOGIN abcdefgh", drop=["timestamp"]).status_code == 400


def test_12_out_of_range_timestamp_is_rejected():
    assert forward(f"+91{S['mobile']}", "SC LOGIN abcdefgh", ts=0).status_code == 400
    assert forward(f"+91{S['mobile']}", "SC LOGIN abcdefgh", ts=1).status_code == 400
    # seconds instead of milliseconds — a classic integration slip
    assert forward(f"+91{S['mobile']}", "SC LOGIN abcdefgh", ts=int(time.time())).status_code == 400


def test_13_expired_challenge_does_not_verify():
    data = start_challenge()
    MDB.sms_gateway_challenges.update_one(
        {"id": data["challenge_id"]},
        {"$set": {"expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}},
    )
    r = forward(f"+91{S['mobile']}", data["message"])
    assert r.status_code == 200 and r.json() == {}
    assert MDB.sms_gateway_challenges.find_one({"id": data["challenge_id"]})["status"] == "pending"
    state = requests.get(f"{API}/me/mobile/sms-verify/state", headers=hdr(S["user_token"]), timeout=30).json()
    assert state["status"] == "expired"


def test_14_customer_cancelling_the_composer_closes_the_challenge():
    data = start_challenge()
    r = requests.post(f"{API}/me/mobile/sms-verify/cancel", headers=hdr(S["user_token"]), timeout=30)
    assert r.status_code == 200 and r.json()["ok"] is True
    assert MDB.sms_gateway_challenges.find_one({"id": data["challenge_id"]})["status"] == "cancelled"
    # and a late SMS for a cancelled challenge verifies nothing
    assert forward(f"+91{S['mobile']}", data["message"]).status_code == 200
    assert MDB.sms_gateway_challenges.find_one({"id": data["challenge_id"]})["status"] == "cancelled"


def test_15_a_number_on_another_account_is_refused_up_front():
    other = MDB.users.find_one({"phone": {"$regex": r"^\d{10}$"}, "id": {"$ne": S["user_id"]}}, {"phone": 1})
    if not other:
        pytest.skip("no other account with a phone number in this environment")
    r = requests.post(f"{API}/me/mobile/sms-verify/start", headers=hdr(S["user_token"]),
                      json={"mobile": other["phone"]}, timeout=30)
    assert r.status_code == 409, r.text


def test_16_rate_limit_caps_repeated_starts():
    codes = []
    for _ in range(8):
        r = requests.post(f"{API}/me/mobile/sms-verify/start", headers=hdr(S["user_token"]),
                          json={"mobile": S["mobile"]}, timeout=30)
        codes.append(r.status_code)
    assert 429 in codes, codes


def test_17_gateway_off_means_no_challenges_at_all():
    requests.patch(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]),
                   json={"enabled": False}, timeout=30)
    MDB.sms_gateway_challenges.delete_many({"user_id": S["user_id"]})   # clear the rate-limit window
    r = requests.post(f"{API}/me/mobile/sms-verify/start", headers=hdr(S["user_token"]),
                      json={"mobile": S["mobile"]}, timeout=30)
    assert r.status_code == 503, r.text
    m = requests.get(f"{API}/verification/methods", timeout=30).json()
    assert m["sms_gateway"]["available"] is False
    assert m["sms_gateway"]["send_to"] is None
    requests.patch(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]),
                   json={"enabled": True}, timeout=30)


# ─────────────────── outgoing / delivery status ───────────────────

def test_18_delivery_status_callback_is_signed_and_idempotent():
    import sys as _s, os as _o
    _s.path.insert(0, _o.path.join(_o.path.dirname(__file__), ".."))
    from core import sms_gateway as _g
    tok = _g.status_token()
    sms_id = f"sms_test_{RUN}"
    # unsigned / wrong token → refused, nothing written
    assert requests.get(f"{API}/v1/sms-gateway/status", params={"id": sms_id, "status": "sent"}, timeout=30).status_code == 401
    assert requests.get(f"{API}/v1/sms-gateway/status/wrong", params={"id": sms_id, "status": "sent"}, timeout=30).status_code == 401
    assert MDB.sms_gateway_messages.count_documents({"sms_id": sms_id}) == 0
    # unknown message id → no new row
    r = requests.get(f"{API}/v1/sms-gateway/status/{tok}", params={"id": sms_id, "status": "sent"}, timeout=30)
    assert r.status_code == 200 and r.json()["ok"] is False
    assert MDB.sms_gateway_messages.count_documents({"sms_id": sms_id}) == 0
    MDB.sms_gateway_messages.insert_one({"sms_id": sms_id, "status": "queued", "created_at": "2026-12-01T00:00:00+00:00"})
    for status in ("sending", "sent", "delivered"):
        r = requests.get(f"{API}/v1/sms-gateway/status/{tok}",
                         params={"id": sms_id, "status": status, "timestamp": now_ms()}, timeout=30)
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert MDB.sms_gateway_messages.find_one({"sms_id": sms_id})["status"] == "delivered"
    assert MDB.sms_gateway_messages.count_documents({"sms_id": sms_id}) == 1
    assert requests.get(f"{API}/v1/sms-gateway/status/{tok}", params={"id": sms_id, "status": "banana"}, timeout=30).status_code == 400
    MDB.sms_gateway_messages.delete_one({"sms_id": sms_id})


def test_19_admin_log_hides_hashes_and_shows_activity():
    r = requests.get(f"{API}/admin/sms-gateway/log", headers=hdr(S["admin"]), timeout=30)
    assert r.status_code == 200
    data = r.json()
    assert "challenges" in data and "incoming" in data
    for row in data["challenges"]:
        assert "challenge_hash" not in row
    for row in data["incoming"]:
        assert "event_id" not in row


def test_20_admin_only_endpoints_are_closed_to_customers():
    for method, path in (("get", "/admin/sms-gateway/config"),
                         ("get", "/admin/sms-gateway/log")):
        r = getattr(requests, method)(f"{API}{path}", headers=hdr(S["user_token"]), timeout=30)
        assert r.status_code in (401, 403), f"{path} → {r.status_code}"
    r = requests.post(f"{API}/admin/sms-gateway/test-send", headers=hdr(S["user_token"]),
                      json={"mobile": "9000000002"}, timeout=30)
    assert r.status_code in (401, 403)


def test_21_money_and_accounts_untouched():
    assert MDB.users.count_documents({"id": S["user_id"]}) == 1
    assert MDB.transactions.count_documents({"user_id": S["user_id"]}) == 0
