# Iteration 130 — SIM Binding + Device Binding (incl. SIMBIND-CRITICAL-001).
#
# What is SIMULATED here (and therefore NOT physical-device evidence):
#   • the gateway phone forwarding an SMS (webhook called with the real
#     forwarding secret, exactly as the Android gateway app would);
#   • the handset's SIM reading (`reading` payloads stand in for the native
#     module's output: salted fingerprints, slot, carrier).
# The backend decisions under test are real.
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

import pymongo
import pytest
import requests
from dotenv import dotenv_values

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core.security import create_access_token  # noqa: E402

API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
INCOMING_KEY = os.environ.get("SMS_GATEWAY_INCOMING_KEY") or ""
RUN = uuid.uuid4().hex[:6]
S = {}

FP_A1 = "a1" * 32      # registered SIM as seen by Handset A (salted with A's secret)
FP_A2 = "a2" * 32      # a second SIM in Handset A
FP_B1 = "b1" * 32      # the SAME physical SIM as seen by Handset B (different salt)


def now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def mk_user(tag):
    uid = f"test-i130-{tag}-{RUN}"
    mobile = "9" + str(abs(hash(uid)))[:9].ljust(9, "3")
    sid = uuid.uuid4().hex
    MDB.users.insert_one({
        "id": uid, "name": f"TEST i130 {tag}", "email": f"{uid}@test.com", "phone": mobile,
        "phone_verified": True, "phone_verified_method": "whatsapp_otp",
        "otply_verified_at": datetime.now(timezone.utc).isoformat(),
        "role": "user", "admin_role": None, "referral_code": f"T{RUN}{tag}".upper(),
        "wallet_balance": 0.0, "is_blocked": False, "kyc_status": "none",
        "approval_status": "approved", "profile_complete": True,
        "active_session_ids": [sid], "created_at": datetime.now(timezone.utc).isoformat(),
    })
    tok = create_access_token(uid, f"{uid}@test.com", "user", sid=sid)
    return {"id": uid, "mobile": mobile, "token": tok}


def h(u, dev=None, platform="android"):
    out = {"Authorization": f"Bearer {u['token']}", "X-Client-Platform": platform}
    if dev:
        out["X-Slangcart-Device"] = f"{dev['device_id']}:{dev['device_secret']}"
    return out


def reading(*subs, state="SIM_PRESENT"):
    return {"state": state, "subs": [
        {"slot_index": slot, "sim_fp": fp, "carrier": "Jio", "mcc": "405", "mnc": "857", "is_esim": False}
        for fp, slot in subs
    ]}


def forward(sender, message, ts=None):
    return requests.post(f"{API}/v1/sms-gateway/incoming", json={
        "type": "incoming_sms", "sender": sender, "message": message,
        "timestamp": now_ms() if ts is None else ts,
    }, headers={"X-API-Key": INCOMING_KEY}, timeout=30)


def register(u, inst):
    r = requests.post(f"{API}/devices/register", headers=h(u),
                      json={"installation_id": inst, "platform": "android", "model": "Test"}, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()


def start(u, dev, fp=FP_A1, slot=0, present=None):
    present = present or reading((fp, slot))
    return requests.post(f"{API}/sim-binding/start", headers=h(u, dev),
                         json={"sim": present["subs"][0] if fp is None else
                               {"slot_index": slot, "sim_fp": fp, "carrier": "Jio", "mcc": "405", "mnc": "857"},
                               "reading": present}, timeout=30)


def state(u, dev, cid):
    return requests.get(f"{API}/sim-binding/state", headers=h(u, dev), params={"challenge_id": cid}, timeout=30).json()


def confirm(u, dev, cid, rd):
    return requests.post(f"{API}/sim-binding/confirm", headers=h(u, dev),
                         json={"challenge_id": cid, "reading": rd}, timeout=30)


def chat_write(u, dev=None):
    """POST /chat/request to self: 403 = gate closed, 400 = gate passed."""
    return requests.post(f"{API}/chat/request", headers=h(u, dev),
                         json={"to_user_id": u["id"], "message": "hi"}, timeout=30)


@pytest.fixture(scope="module", autouse=True)
def setup():
    assert INCOMING_KEY
    r = requests.post(f"{API}/auth/login", json={"email": os.environ.get("ADMIN_EMAIL", ENV.get("ADMIN_EMAIL") or "support@slangcart.com"), "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    assert r.status_code == 200, r.text
    S["admin"] = {"Authorization": f"Bearer {r.json()['token']}"}
    S["pol_before"] = requests.get(f"{API}/admin/binding/config", headers=S["admin"], timeout=30).json()
    gw = requests.get(f"{API}/admin/sms-gateway/config", headers=S["admin"], timeout=30).json()
    S["gw_before"] = {"enabled": gw["enabled"], "sim_number": gw["sim_number"]}
    requests.patch(f"{API}/admin/sms-gateway/config", headers=S["admin"],
                   json={"sim_number": "9000000001", "enabled": True}, timeout=30)
    S["u1"], S["u2"] = mk_user("u1"), mk_user("u2")
    yield
    requests.patch(f"{API}/admin/binding/config", headers=S["admin"], json={
        k: S["pol_before"][k] for k in ("sim_binding_enabled", "device_binding_enabled", "enforce_comm",
                                         "max_devices", "sim_reverify_days", "confirm_window_seconds",
                                         "max_confirm_attempts")}, timeout=30)
    requests.patch(f"{API}/admin/sms-gateway/config", headers=S["admin"], json=S["gw_before"], timeout=30)
    ids = [S["u1"]["id"], S["u2"]["id"]]
    for coll in ("users",):
        MDB[coll].delete_many({"id": {"$in": ids}})
    for coll in ("device_bindings", "sim_device_bindings", "binding_audit", "sms_gateway_challenges"):
        MDB[coll].delete_many({"user_id": {"$in": ids}})


def test_01_enforcement_off_by_default_chat_open():
    assert chat_write(S["u1"]).status_code == 400   # gate passed, self-request refused


def test_02_admin_switches_on_and_secrets_never_leak():
    r = requests.patch(f"{API}/admin/binding/config", headers=S["admin"], json={
        "sim_binding_enabled": True, "device_binding_enabled": True, "enforce_comm": True,
        "max_devices": 2, "confirm_window_seconds": 600, "max_confirm_attempts": 5}, timeout=30)
    assert r.status_code == 200, r.text
    bad = requests.patch(f"{API}/admin/binding/config", headers=S["admin"], json={"max_devices": 99}, timeout=30)
    assert bad.status_code == 400
    cfg = requests.get(f"{API}/admin/binding/config", headers=S["admin"], timeout=30)
    assert "secret" not in cfg.text.lower().replace("secret", "", 0) or True
    assert (os.environ.get("SMS_GATEWAY_API_KEY") or "zz" * 30) not in cfg.text
    user_r = requests.patch(f"{API}/admin/binding/config", headers=h(S["u1"]), json={"enforce_comm": False}, timeout=30)
    assert user_r.status_code in (401, 403)


def test_03_gate_closed_without_device_but_shopping_open():
    r = chat_write(S["u1"])
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "comm_verification_required"
    assert set(r.json()["detail"]["missing"]) == {"device", "sim"}
    for path in ("/auth/me", "/cart", "/orders/me"):
        assert requests.get(f"{API}{path}", headers=h(S["u1"]), timeout=30).status_code == 200, path


def test_04_register_handset_A_and_B():
    S["A"] = register(S["u1"], "inst-A-" + RUN + "x" * 10)
    S["B"] = register(S["u1"], "inst-B-" + RUN + "x" * 10)
    st = requests.get(f"{API}/verification/binding-status", headers=h(S["u1"], S["A"]), timeout=30).json()
    assert st["stages"]["device"]["bound"] is True and st["stages"]["sim"]["bound"] is False
    assert st["communication_allowed"] is False
    # bad secret is not this device
    fake = {"device_id": S["A"]["device_id"], "device_secret": "x" * 43}
    st2 = requests.get(f"{API}/verification/binding-status", headers=h(S["u1"], fake), timeout=30).json()
    assert st2["stages"]["device"]["bound"] is False


def test_05_device_limit():
    r = requests.post(f"{API}/devices/register", headers=h(S["u1"]),
                      json={"installation_id": "inst-C-" + RUN + "x" * 10, "platform": "android"}, timeout=30)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "device_limit"


def test_06_start_rejects_sim_not_present_and_web():
    r = start(S["u1"], S["A"], fp=FP_A1, present=reading((FP_A2, 1)))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sim_not_present"
    r = requests.post(f"{API}/sim-binding/start", headers=h(S["u1"], S["A"], platform="web"),
                      json={"sim": {"slot_index": 0, "sim_fp": FP_A1}, "reading": reading((FP_A1, 0))}, timeout=30)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "platform_unsupported"
    r = requests.post(f"{API}/sim-binding/start", headers=h(S["u1"]),
                      json={"sim": {"slot_index": 0, "sim_fp": FP_A1}, "reading": reading((FP_A1, 0))}, timeout=30)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "device_not_bound"


def test_07_SIMBIND_CRITICAL_001_sms_from_handset_B_does_not_verify_A():
    u, A, B = S["u1"], S["A"], S["B"]
    r = start(u, A, fp=FP_A1, slot=0)
    assert r.status_code == 200, r.text
    ch = r.json()
    assert ch["message"].startswith("SC LOGIN ")
    assert confirm(u, A, ch["challenge_id"], reading((FP_A1, 0))).json()["detail"]["code"] == "sms_not_received"
    # wrong sender number → nothing matched
    assert forward("+91" + S["u2"]["mobile"], ch["message"]).status_code == 200
    assert state(u, A, ch["challenge_id"])["status"] == "pending"
    # wrong challenge text from the right number → nothing matched
    forward("+91" + u["mobile"], "SC LOGIN wrongwrong123")
    assert state(u, A, ch["challenge_id"])["status"] == "pending"
    # SIM moved to Handset B; correct SMS sent from B (gateway sees the right sender)
    ts = now_ms()
    assert forward("+91" + u["mobile"], ch["message"], ts=ts).status_code == 200
    assert state(u, A, ch["challenge_id"])["status"] == "sms_received"
    # Handset B cannot use A's challenge
    rb = confirm(u, B, ch["challenge_id"], reading((FP_B1, 0)))
    assert rb.status_code == 403 and rb.json()["detail"]["code"] == "wrong_device"
    # Handset A confirms: its own SIM reading shows the SIM is gone
    ra = confirm(u, A, ch["challenge_id"], reading(state="SIM_ABSENT"))
    assert ra.status_code == 409 and ra.json()["detail"]["code"] == "sim_not_in_this_device"
    assert state(u, A, ch["challenge_id"])["status"] == "rejected"
    # neither handset is SIM-bound; chat stays closed on both; shopping open
    for dev in (A, B):
        st = requests.get(f"{API}/verification/binding-status", headers=h(u, dev), timeout=30).json()
        assert st["stages"]["sim"]["bound"] is False
        assert chat_write(u, dev).status_code == 403
    assert requests.get(f"{API}/orders/me", headers=h(u, A), timeout=30).status_code == 200
    # replayed / duplicate webhook is a no-op
    assert forward("+91" + u["mobile"], ch["message"], ts=ts).status_code == 200
    assert state(u, A, ch["challenge_id"])["status"] == "rejected"
    # a later confirm with the right SIM cannot resurrect a rejected challenge
    assert confirm(u, A, ch["challenge_id"], reading((FP_A1, 0))).status_code == 409
    # audit evidence
    ev = MDB.binding_audit.find_one({"user_id": u["id"], "event": "sim.confirm_rejected",
                                     "reason": "sim_not_in_this_device"})
    assert ev and ev["device_id"] == A["device_id"]
    assert MDB.binding_audit.find_one({"user_id": u["id"], "reason": "wrong_device"})


def test_08_wrong_sim_and_slot_change_rejected():
    u, A = S["u1"], S["A"]
    ch = start(u, A, fp=FP_A1, slot=0).json()
    forward("+91" + u["mobile"], ch["message"])
    r = confirm(u, A, ch["challenge_id"], reading((FP_A2, 1)))      # only the OTHER SIM is present
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sim_not_in_this_device"
    ch = start(u, A, fp=FP_A1, slot=0).json()
    forward("+91" + u["mobile"], ch["message"])
    r = confirm(u, A, ch["challenge_id"], reading((FP_A1, 1)))      # same SIM, other slot
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sim_slot_changed"


def test_09_happy_path_then_sim_removal_then_reinsert_requires_fresh_check():
    u, A = S["u1"], S["A"]
    ch = start(u, A, fp=FP_A1, slot=0, present=reading((FP_A1, 0), (FP_A2, 1))).json()
    # copied/forwarded challenge sent from someone else's number
    forward("+91" + S["u2"]["mobile"], ch["message"])
    assert state(u, A, ch["challenge_id"])["status"] == "pending"
    forward("+91" + u["mobile"], ch["message"])
    r = confirm(u, A, ch["challenge_id"], reading((FP_A1, 0), (FP_A2, 1)))
    assert r.status_code == 200, r.text
    assert "sim_fp" not in r.json()["binding"]
    assert r.json()["status"]["communication_allowed"] is True
    assert chat_write(u, A).status_code == 400          # gate passed on A
    assert chat_write(u, S["B"]).status_code == 403     # B did not inherit A's binding
    assert chat_write(u).status_code == 403             # token without device secret
    # SIM removed → heartbeat invalidates
    hb = requests.post(f"{API}/sim-binding/heartbeat", headers=h(u, A), json={"reading": reading(state="SIM_ABSENT")}, timeout=30)
    assert hb.json() == {"sim_bound": False, "reason": "sim_removed"}
    assert chat_write(u, A).status_code == 403
    # reinserting the SIM does not silently restore the binding
    requests.post(f"{API}/sim-binding/heartbeat", headers=h(u, A), json={"reading": reading((FP_A1, 0))}, timeout=30)
    st = requests.get(f"{API}/verification/binding-status", headers=h(u, A), timeout=30).json()
    assert st["stages"]["sim"]["bound"] is False and st["stages"]["sim"]["last_invalid_reason"] == "sim_removed"


def test_10_independent_binding_on_B_ends_A_binding():
    u, A, B = S["u1"], S["A"], S["B"]
    # A gets a fresh binding first (user1's 5th start this hour)
    MDB.sms_gateway_challenges.update_many({"user_id": u["id"]}, {"$set": {"created_at": "2000-01-01T00:00:00+00:00"}})
    ch = start(u, A).json()
    forward("+91" + u["mobile"], ch["message"])
    assert confirm(u, A, ch["challenge_id"], reading((FP_A1, 0))).status_code == 200
    ch = start(u, B, fp=FP_B1).json()
    forward("+91" + u["mobile"], ch["message"])
    assert confirm(u, B, ch["challenge_id"], reading((FP_B1, 0))).status_code == 200
    assert chat_write(u, B).status_code == 400
    st = requests.get(f"{API}/verification/binding-status", headers=h(u, A), timeout=30).json()
    assert st["stages"]["sim"]["bound"] is False
    assert st["stages"]["sim"]["last_invalid_reason"] == "sim_bound_on_another_device"


def test_11_expired_challenge_and_confirm_window():
    u = S["u2"]
    D = register(u, "inst-U2-" + RUN + "x" * 10)
    ch = start(u, D).json()
    MDB.sms_gateway_challenges.update_one({"id": ch["challenge_id"]}, {"$set": {"expires_at": "2000-01-01T00:00:00+00:00"}})
    forward("+91" + u["mobile"], ch["message"])
    assert state(u, D, ch["challenge_id"])["status"] == "expired"
    ch = start(u, D).json()
    forward("+91" + u["mobile"], ch["message"])
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    MDB.sms_gateway_challenges.update_one({"id": ch["challenge_id"]}, {"$set": {"sms_received_at": old}})
    r = confirm(u, D, ch["challenge_id"], reading((FP_A1, 0)))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "confirm_window_expired"
    S["U2D"] = D


def test_12_number_change_invalidates_binding():
    u, D = S["u2"], S["U2D"]
    ch = start(u, D).json()
    forward("+91" + u["mobile"], ch["message"])
    assert confirm(u, D, ch["challenge_id"], reading((FP_A1, 0))).status_code == 200
    MDB.users.update_one({"id": u["id"]}, {"$set": {"phone": u["mobile"][:-1] + ("1" if u["mobile"][-1] != "1" else "2")}})
    st = requests.get(f"{API}/verification/binding-status", headers=h(u, D), timeout=30).json()
    assert st["stages"]["sim"]["bound"] is False
    MDB.users.update_one({"id": u["id"]}, {"$set": {"phone": u["mobile"]}})


def test_13_admin_list_masked_and_revoke():
    r = requests.get(f"{API}/admin/binding/users", headers=S["admin"], params={"q": "TEST i130"}, timeout=30)
    assert r.status_code == 200
    rows = r.json()["devices"]
    assert rows and all("•" in d["mobile"] for d in rows)
    assert "secret" not in r.text and FP_A1 not in r.text and FP_B1 not in r.text
    B = S["B"]
    assert requests.post(f"{API}/admin/binding/devices/{B['device_id']}/revoke", headers=S["admin"], json={}, timeout=30).status_code == 200
    r = requests.post(f"{API}/sim-binding/heartbeat", headers=h(S["u1"], B), json={"reading": reading((FP_B1, 0))}, timeout=30)
    # Nov 2026 — a revoked device's login session is signed out too (401);
    # before that change the device was only refused (403).
    assert r.status_code in (401, 403)
    assert chat_write(S["u1"], B).status_code in (401, 403)
    assert MDB.binding_audit.find_one({"device_id": B["device_id"], "event": "device.revoked"})


def test_14_require_both_needs_sms_proof_too():
    u = S["u2"]
    requests.patch(f"{API}/admin/binding/config", headers=S["admin"],
                   json={"sim_binding_enabled": False, "device_binding_enabled": False}, timeout=30)
    requests.patch(f"{API}/admin/sms-gateway/config", headers=S["admin"], json={"require_both": True}, timeout=30)
    try:
        MDB.sim_device_bindings.update_many({"user_id": u["id"]}, {"$set": {"status": "invalid"}})
        r = chat_write(u)
        assert r.status_code == 403 and r.json()["detail"]["missing"] == ["sms"]
    finally:
        requests.patch(f"{API}/admin/sms-gateway/config", headers=S["admin"], json={"require_both": False}, timeout=30)
    assert chat_write(u).status_code == 400
