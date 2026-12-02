# Iteration 131 — SIM/Device Binding edge cases (testing agent).
# Uses the PUBLIC URL (EXPO_BACKEND_URL). SMS forwarding + SIM readings are SIMULATED.
import os
import sys
import uuid
from datetime import datetime, timezone

import pymongo
import pytest
import requests
from dotenv import dotenv_values

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core.security import create_access_token  # noqa: E402

FE = dotenv_values("/app/frontend/.env")
API = (FE.get("EXPO_BACKEND_URL") or FE["EXPO_PUBLIC_BACKEND_URL"]).rstrip("/") + "/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
INCOMING_KEY = os.environ.get("SMS_GATEWAY_INCOMING_KEY") or ""
RUN = uuid.uuid4().hex[:6]
S = {"users": []}
FP1, FP2 = "c1" * 32, "c2" * 32
POL_KEYS = ("sim_binding_enabled", "device_binding_enabled", "enforce_comm", "max_devices",
            "sim_reverify_days", "confirm_window_seconds", "max_confirm_attempts")


def now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def mk_user(tag, admin_role=None, role="user"):
    uid = f"test-i131-{tag}-{RUN}"
    mobile = "8" + str(abs(hash(uid)))[:9].ljust(9, "7")
    sid = uuid.uuid4().hex
    MDB.users.insert_one({
        "id": uid, "name": f"TEST_i131 {tag}", "email": f"{uid}@test.com", "phone": mobile,
        "phone_verified": True, "phone_verified_method": "whatsapp_otp",
        "otply_verified_at": datetime.now(timezone.utc).isoformat(),
        "role": role, "admin_role": admin_role, "referral_code": f"T{RUN}{tag}".upper(),
        "wallet_balance": 0.0, "is_blocked": False, "kyc_status": "none",
        "approval_status": "approved", "profile_complete": True,
        "active_session_ids": [sid], "created_at": datetime.now(timezone.utc).isoformat(),
    })
    S["users"].append(uid)
    return {"id": uid, "mobile": mobile, "token": create_access_token(uid, f"{uid}@test.com", role, sid=sid)}


def h(u, dev=None, platform="android"):
    out = {"Authorization": f"Bearer {u['token']}", "X-Client-Platform": platform}
    if dev:
        out["X-Slangcart-Device"] = f"{dev['device_id']}:{dev['device_secret']}"
    return out


def reading(*subs):
    return {"state": "SIM_PRESENT", "subs": [
        {"slot_index": s, "sim_fp": fp, "carrier": "Jio", "mcc": "405", "mnc": "857"} for fp, s in subs]}


def register(u, inst):
    return requests.post(f"{API}/devices/register", headers=h(u),
                         json={"installation_id": inst, "platform": "android", "model": "T"}, timeout=30)


def start(u, dev, fp=FP1, slot=0):
    return requests.post(f"{API}/sim-binding/start", headers=h(u, dev),
                         json={"sim": {"slot_index": slot, "sim_fp": fp}, "reading": reading((fp, slot))}, timeout=30)


def forward(sender, message):
    return requests.post(f"{API}/v1/sms-gateway/incoming", json={
        "type": "incoming_sms", "sender": sender, "message": message, "timestamp": now_ms()},
        headers={"X-API-Key": INCOMING_KEY}, timeout=30)


def confirm(u, dev, cid, rd):
    return requests.post(f"{API}/sim-binding/confirm", headers=h(u, dev),
                         json={"challenge_id": cid, "reading": rd}, timeout=30)


def patch_policy(**kw):
    r = requests.patch(f"{API}/admin/binding/config", headers=S["admin"], json=kw, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()["config"]


@pytest.fixture(scope="module", autouse=True)
def setup():
    assert INCOMING_KEY, "SMS_GATEWAY_INCOMING_KEY missing from env"
    r = requests.post(f"{API}/auth/login", json={"email": os.environ.get("ADMIN_EMAIL", ENV.get("ADMIN_EMAIL") or "support@slangcart.com"), "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    assert r.status_code == 200, r.text
    S["admin"] = {"Authorization": f"Bearer {r.json()['token']}"}
    S["pol"] = requests.get(f"{API}/admin/binding/config", headers=S["admin"], timeout=30).json()
    gw = requests.get(f"{API}/admin/sms-gateway/config", headers=S["admin"], timeout=30).json()
    S["gw"] = {"enabled": gw["enabled"], "sim_number": gw["sim_number"]}
    requests.patch(f"{API}/admin/sms-gateway/config", headers=S["admin"],
                   json={"sim_number": "9000000001", "enabled": True}, timeout=30)
    S["u1"], S["u2"] = mk_user("u1"), mk_user("u2")
    yield
    requests.patch(f"{API}/admin/binding/config", headers=S["admin"],
                   json={k: S["pol"][k] for k in POL_KEYS}, timeout=30)
    requests.patch(f"{API}/admin/sms-gateway/config", headers=S["admin"], json=S["gw"], timeout=30)
    MDB.users.delete_many({"id": {"$in": S["users"]}})
    for c in ("device_bindings", "sim_device_bindings", "binding_audit", "sms_gateway_challenges", "chat_requests"):
        MDB[c].delete_many({"user_id": {"$in": S["users"]}})


# Regression: chat write gate open while enforce_comm is off (default)
def test_01_chat_open_when_enforce_off():
    assert S["pol"]["enforce_comm"] is False
    r = requests.post(f"{API}/chat/request", headers=h(S["u1"]), json={"to_user_id": S["u1"]["id"]}, timeout=30)
    assert r.status_code == 400, r.text  # gate passed; self-request refused by business rule
    r = requests.get(f"{API}/chat/threads", headers=h(S["u1"]), timeout=30)
    assert r.status_code == 200


# Admin endpoints require super_admin
@pytest.mark.parametrize("method,path", [
    ("get", "/admin/binding/config"), ("patch", "/admin/binding/config"), ("get", "/admin/binding/users"),
    ("get", "/admin/binding/audit"), ("post", "/admin/binding/devices/x/revoke"),
    ("post", "/admin/binding/sim/x/invalidate")])
def test_02_admin_endpoints_gated(method, path):
    kw = {"json": {}} if method != "get" else {}
    assert getattr(requests, method)(f"{API}{path}", timeout=30, **kw).status_code in (401, 403)
    r = getattr(requests, method)(f"{API}{path}", headers=h(S["u1"]), timeout=30, **kw)
    assert r.status_code == 403, (path, r.status_code)
    if "scoped" not in S:
        S["scoped"] = mk_user("pm", admin_role="products_manager", role="admin")
    r = getattr(requests, method)(f"{API}{path}", headers=h(S["scoped"]), timeout=30, **kw)
    assert r.status_code == 403, ("scoped admin", path, r.status_code, r.text[:120])


# Policy validation
def test_03_policy_bad_values():
    for body in ({"max_devices": 0}, {"max_devices": "abc"}, {"confirm_window_seconds": 5}, {"max_confirm_attempts": 99}):
        r = requests.patch(f"{API}/admin/binding/config", headers=S["admin"], json=body, timeout=30)
        assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_value", body


# max_devices enforcement + same-installation replace
def test_04_max_devices():
    patch_policy(max_devices=1)
    a = register(S["u1"], "inst-1-" + RUN + "y" * 10)
    assert a.status_code == 200
    S["d1"] = a.json()
    b = register(S["u1"], "inst-2-" + RUN + "y" * 10)
    assert b.status_code == 409 and b.json()["detail"]["code"] == "device_limit"
    again = register(S["u1"], "inst-1-" + RUN + "y" * 10)  # same installation → replaces, allowed
    assert again.status_code == 200 and again.json()["device_id"] != S["d1"]["device_id"]
    old = S["d1"]
    S["d1"] = again.json()
    st = requests.get(f"{API}/verification/binding-status", headers=h(S["u1"], old), timeout=30).json()
    assert st["stages"]["device"]["bound"] is False  # old secret dead
    assert register(S["u1"], "short").status_code == 400
    patch_policy(max_devices=3)


# Header spoofing: u2 presenting u1's device id+secret
def test_05_header_spoofing():
    S["d2"] = register(S["u2"], "inst-u2-" + RUN + "y" * 10).json()
    st = requests.get(f"{API}/verification/binding-status", headers=h(S["u2"], S["d1"]), timeout=30).json()
    assert st["stages"]["device"]["bound"] is False
    devs = requests.get(f"{API}/devices", headers=h(S["u2"], S["d1"]), timeout=30).json()["devices"]
    assert [d["id"] for d in devs] == [S["d2"]["device_id"]] and devs[0]["this_device"] is False
    assert all("secret_hash" not in d and "installation_id" not in d for d in devs)
    patch_policy(sim_binding_enabled=True)
    r = start(S["u2"], S["d1"])
    assert r.status_code == 403 and r.json()["detail"]["code"] == "device_not_bound"
    r = requests.post(f"{API}/sim-binding/heartbeat", headers=h(S["u2"], S["d1"]), json={"reading": {}}, timeout=30)
    assert r.status_code == 403


# Owner revoke of another user's device → 404; own device → ok
def test_06_owner_revoke_other_user_404():
    r = requests.post(f"{API}/devices/{S['d1']['device_id']}/revoke", headers=h(S["u2"]), timeout=30)
    assert r.status_code == 404
    st = requests.get(f"{API}/verification/binding-status", headers=h(S["u1"], S["d1"]), timeout=30).json()
    assert st["stages"]["device"]["bound"] is True
    tmp = register(S["u2"], "inst-u2b-" + RUN + "y" * 10).json()
    assert requests.post(f"{API}/devices/{tmp['device_id']}/revoke", headers=h(S["u2"]), timeout=30).status_code == 200
    assert requests.post(f"{API}/devices/{tmp['device_id']}/revoke", headers=h(S["u2"]), timeout=30).status_code == 404


# Garbage sim_fp / malformed reading
def test_07_garbage_sim_fp():
    for fp in ("zz" * 32, "abc", "", "A1" * 33):
        r = start(S["u1"], S["d1"], fp=fp)
        assert r.status_code == 400 and r.json()["detail"]["code"] == "bad_sim", (fp, r.text)
    r = requests.post(f"{API}/sim-binding/start", headers=h(S["u1"], S["d1"]),
                      json={"sim": "nope", "reading": "nope"}, timeout=30)
    assert r.status_code == 400
    r = requests.post(f"{API}/sim-binding/start", headers=h(S["u1"], S["d1"]),
                      json={"sim": {"sim_fp": FP1, "slot_index": "x"}, "reading": reading((FP1, 0))}, timeout=30)
    assert r.status_code == 400


# A failed confirm closes the challenge; attempts cap honoured
def test_08_confirm_after_failure_closed_and_attempt_cap():
    r = start(S["u1"], S["d1"])
    assert r.status_code == 200, r.text
    ch = r.json()
    assert forward("+91" + S["u1"]["mobile"], ch["message"]).status_code == 200
    bad = confirm(S["u1"], S["d1"], ch["challenge_id"], reading((FP1, 1)))  # slot moved
    assert bad.status_code == 409 and bad.json()["detail"]["code"] == "sim_slot_changed"
    good = confirm(S["u1"], S["d1"], ch["challenge_id"], reading((FP1, 0)))
    # Jun-2027: a slot mix-up is retryable (counts toward max_confirm_attempts);
    # the SIM missing from the phone is final (covered in iter130 test_07).
    assert good.status_code == 200, good.text
    # attempts cap
    ch2 = start(S["u1"], S["d1"]).json()
    assert forward("+91" + S["u1"]["mobile"], ch2["message"]).status_code == 200
    MDB.sms_gateway_challenges.update_one({"id": ch2["challenge_id"]}, {"$set": {"confirm_attempts": 5}})
    r = confirm(S["u1"], S["d1"], ch2["challenge_id"], reading((FP1, 0)))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "too_many_attempts"
    # other user cannot confirm u1's challenge id
    r = confirm(S["u2"], S["d2"], ch2["challenge_id"], reading((FP1, 0)))
    assert r.status_code == 404


# Garbage reading in heartbeat drops an active binding
def test_09_bind_then_garbage_heartbeat_invalidates():
    ch = start(S["u1"], S["d1"]).json()
    assert forward("+91" + S["u1"]["mobile"], ch["message"]).status_code == 200
    r = confirm(S["u1"], S["d1"], ch["challenge_id"], reading((FP1, 0)))
    assert r.status_code == 200 and r.json()["binding"].get("sim_fp") is None
    hb = requests.post(f"{API}/sim-binding/heartbeat", headers=h(S["u1"], S["d1"]),
                       json={"reading": {"state": "SIM_PRESENT", "subs": [{"sim_fp": "zz", "slot_index": 0}]}}, timeout=30)
    assert hb.json() == {"sim_bound": False, "reason": "sim_removed"}


# Gate under enforce_comm + device_binding, and the web-only user
def test_10_enforce_gate_and_shopping_open():
    patch_policy(sim_binding_enabled=False, device_binding_enabled=True, enforce_comm=True)
    r = requests.post(f"{API}/chat/request", headers=h(S["u2"]), json={"to_user_id": S["u1"]["id"]}, timeout=30)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "comm_verification_required"
    assert r.json()["detail"]["missing"] == ["device"]
    r = requests.post(f"{API}/chat/request", headers=h(S["u2"], S["d2"]), json={"to_user_id": S["u2"]["id"]}, timeout=30)
    assert r.status_code == 400  # gate passed with device
    # Dec 2026 (BUG-003) — chat READS are gated too; with the device they open.
    assert requests.get(f"{API}/chat/threads", headers=h(S["u2"]), timeout=30).status_code == 403
    assert requests.get(f"{API}/chat/threads", headers=h(S["u2"], S["d2"]), timeout=30).status_code == 200
    assert requests.post(f"{API}/chat/ws-ticket", headers=h(S["u2"]), timeout=30).status_code == 403
    for p in ("/auth/me", "/cart", "/orders/me"):
        assert requests.get(f"{API}{p}", headers=h(S["u2"]), timeout=30).status_code == 200, p
    patch_policy(device_binding_enabled=False, enforce_comm=False)
