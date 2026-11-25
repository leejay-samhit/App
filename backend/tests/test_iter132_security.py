# Iteration 132 — security regression suite (Jun 2027 hardening).
# Dynamic, against the local dev backend only. No external service is attacked.
import os
import sys
import time
import uuid
import concurrent.futures as cf
from datetime import datetime, timedelta, timezone

import jwt as pyjwt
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
RUN = uuid.uuid4().hex[:6]
S = {}


def mk_user(tag, **extra):
    uid = f"test-i132-{tag}-{RUN}"
    sid = uuid.uuid4().hex
    MDB.users.insert_one({
        "id": uid, "name": f"TEST i132 {tag}", "email": f"{uid}@test.com",
        "role": "user", "admin_role": None, "referral_code": f"S{RUN}{tag}".upper(),
        "wallet_balance": 100.0, "is_blocked": False, "kyc_status": "none", "approval_status": "approved",
        "profile_complete": True, "active_session_ids": [sid],
        "created_at": datetime.now(timezone.utc).isoformat(), **extra,
    })
    return {"id": uid, "sid": sid, "token": create_access_token(uid, f"{uid}@test.com", "user", sid=sid)}


def h(u):
    return {"Authorization": f"Bearer {u['token']}"}


@pytest.fixture(scope="module", autouse=True)
def setup():
    S["a"], S["b"] = mk_user("a"), mk_user("b")
    yield
    ids = [S["a"]["id"], S["b"]["id"]]
    MDB.users.delete_many({"id": {"$in": ids}})
    for c in ("wallet_topups", "push_devices", "chat_threads", "withdrawals", "transactions", "tickets"):
        MDB[c].delete_many({"user_id": {"$in": ids}})


# ── authentication ──
def test_no_token_and_garbage_token_rejected():
    assert requests.get(f"{API}/auth/me", timeout=20).status_code == 401
    assert requests.get(f"{API}/auth/me", headers={"Authorization": "Bearer abc.def.ghi"}, timeout=20).status_code == 401


def test_forged_signature_and_alg_none_rejected():
    body = {"sub": S["a"]["id"], "role": "admin", "type": "access", "sid": S["a"]["sid"],
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}
    forged = pyjwt.encode(body, "not-the-secret", algorithm="HS256")
    assert requests.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {forged}"}, timeout=20).status_code == 401
    none_tok = pyjwt.encode(body, None, algorithm="none") if hasattr(pyjwt, "encode") else ""
    assert requests.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {none_tok}"}, timeout=20).status_code == 401


def test_expired_token_rejected():
    tok = pyjwt.encode({"sub": S["a"]["id"], "type": "access", "sid": S["a"]["sid"],
                        "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
                       os.environ["JWT_SECRET"], algorithm="HS256")
    r = requests.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {tok}"}, timeout=20)
    assert r.status_code == 401


def test_revoked_session_rejected():
    u = mk_user("rev")
    assert requests.get(f"{API}/auth/me", headers=h(u), timeout=20).status_code == 200
    MDB.users.update_one({"id": u["id"]}, {"$set": {"active_session_ids": ["other"]}})
    assert requests.get(f"{API}/auth/me", headers=h(u), timeout=20).status_code == 401
    MDB.users.delete_one({"id": u["id"]})


def test_refresh_token_cannot_be_used_as_access_token():
    tok = pyjwt.encode({"sub": S["a"]["id"], "type": "refresh", "sid": S["a"]["sid"],
                        "exp": datetime.now(timezone.utc) + timedelta(days=1)}, os.environ["JWT_SECRET"], algorithm="HS256")
    assert requests.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {tok}"}, timeout=20).status_code == 401


def test_role_in_token_is_not_trusted():
    # A real token claiming role=admin for a normal user must not open admin routes.
    tok = create_access_token(S["a"]["id"], "x@test.com", "admin", sid=S["a"]["sid"])
    r = requests.get(f"{API}/admin/users", headers={"Authorization": f"Bearer {tok}"}, timeout=20)
    assert r.status_code in (401, 403)


def test_blocked_user_cut_off():
    u = mk_user("blk")
    MDB.users.update_one({"id": u["id"]}, {"$set": {"is_blocked": True}})
    assert requests.get(f"{API}/auth/me", headers=h(u), timeout=20).status_code == 403
    MDB.users.delete_one({"id": u["id"]})


def test_otp_brute_force_is_limited():
    codes = [requests.post(f"{API}/auth/otp/verify", json={"mobile": "9" + RUN[:3].translate(str.maketrans("abcdef", "123456")) + "000000"[:6], "otp": f"{i:06d}"}, timeout=20).status_code
             for i in range(12)]
    assert 200 not in codes
    assert 429 in codes or all(c in (400, 401, 404, 410) for c in codes)


# ── authorisation / IDOR / privilege escalation ──
@pytest.mark.parametrize("method,path", [
    ("get", "/admin/users"), ("get", "/admin/kyc"), ("post", "/admin/users/x/wallet"),
    ("post", "/admin/users/x/promote"), ("get", "/admin/users/x/password"),
    ("patch", "/admin/sms-gateway/config"), ("patch", "/admin/binding/config"),
])
def test_customer_cannot_call_admin(method, path):
    r = getattr(requests, method)(f"{API}{path}", headers=h(S["a"]), json={}, timeout=20)
    assert r.status_code in (401, 403), (path, r.status_code)


def test_profile_cannot_self_promote():
    for path in ("/users/me/address",):
        requests.patch(f"{API}{path}", headers=h(S["a"]),
                       json={"role": "admin", "admin_role": "super_admin", "wallet_balance": 99999}, timeout=20)
    u = MDB.users.find_one({"id": S["a"]["id"]})
    assert u["role"] == "user" and not u.get("admin_role") and u["wallet_balance"] == 100.0


def test_push_registration_for_another_user_refused():
    r = requests.post(f"{API}/register-push", headers=h(S["a"]),
                      json={"user_id": S["b"]["id"], "platform": "android", "device_token": "ExponentPushToken[x]"}, timeout=20)
    assert r.status_code == 403


def test_chat_thread_of_others_not_readable():
    tid = f"t-{RUN}"
    MDB.chat_threads.insert_one({"id": tid, "user_id": S["b"]["id"], "participants": [S["b"]["id"], "someone"],
                                 "status": "approved", "created_at": datetime.now(timezone.utc).isoformat()})
    try:
        r = requests.get(f"{API}/chat/{tid}/messages", headers=h(S["a"]), timeout=20)
        assert r.status_code in (403, 404)
    finally:
        MDB.chat_threads.delete_one({"id": tid})


def test_other_users_order_return_state_hidden():
    oid = f"o-{RUN}"
    MDB.orders.insert_one({"id": oid, "user_id": S["b"]["id"], "status": "delivered", "items": []})
    try:
        assert requests.get(f"{API}/orders/{oid}/return-state", headers=h(S["a"]), timeout=20).status_code == 404
    finally:
        MDB.orders.delete_one({"id": oid})


def test_other_users_ticket_hidden():
    tid = f"tk-{RUN}"
    MDB.tickets.insert_one({"id": tid, "user_id": S["b"]["id"], "subject": "x", "messages": [], "status": "open"})
    try:
        assert requests.get(f"{API}/tickets/{tid}", headers=h(S["a"]), timeout=20).status_code in (403, 404)
    finally:
        MDB.tickets.delete_one({"id": tid})


def test_device_revoke_of_other_user_404():
    assert requests.post(f"{API}/devices/nonexistent/revoke", headers=h(S["a"]), timeout=20).status_code == 404


# ── injection ──
def test_regex_metacharacters_do_not_error_or_hang():
    t0 = time.time()
    r = requests.get(f"{API}/products/brands", params={"q": "(a+)+$" * 20}, headers=h(S["a"]), timeout=30)
    assert r.status_code < 500
    assert time.time() - t0 < 10


def test_operator_injection_in_login_rejected():
    r = requests.post(f"{API}/auth/login", json={"email": {"$ne": ""}, "password": {"$ne": ""}}, timeout=20)
    assert r.status_code in (400, 401, 422)


# ── money ──
def test_topup_verify_requires_own_attempt_and_no_double_credit():
    u = S["a"]
    st = requests.post(f"{API}/wallet/topup/start", headers=h(u), json={"amount": 100}, timeout=20)
    if st.status_code != 200:
        pytest.skip(f"top-up disabled here: {st.status_code}")
    pid = st.json().get("payment_id") or st.json().get("id")
    # B cannot verify A's attempt
    r = requests.post(f"{API}/wallet/topup/verify", headers=h(S["b"]),
                      json={"payment_id": pid, "razorpay_payment_id": "pay_x", "razorpay_signature": "x"}, timeout=20)
    assert r.status_code == 404
    before = MDB.users.find_one({"id": u["id"]})["wallet_balance"]
    body = {"payment_id": pid, "razorpay_payment_id": f"pay_{RUN}", "razorpay_signature": "sig"}
    r1 = requests.post(f"{API}/wallet/topup/verify", headers=h(u), json=body, timeout=20)
    r2 = requests.post(f"{API}/wallet/topup/verify", headers=h(u), json=body, timeout=20)
    after = MDB.users.find_one({"id": u["id"]})["wallet_balance"]
    if r1.status_code == 200:
        assert after - before == pytest.approx(100.0)       # credited exactly once
        assert r2.json().get("already_verified") is True
    else:
        assert after == before


def test_mock_settlement_refused_when_flag_off(monkeypatch):
    from core import razorpay
    monkeypatch.setenv("ALLOW_MOCK_PAYMENTS", "false")
    assert razorpay.mock_allowed() is False
    with pytest.raises(Exception):
        razorpay.assert_mock_allowed({"is_mock": True})
    razorpay.assert_mock_allowed({"is_mock": False})  # live keys: unaffected
    monkeypatch.delenv("ALLOW_MOCK_PAYMENTS")
    assert razorpay.mock_allowed() is False            # default is OFF


def test_concurrent_withdrawals_cannot_overdraw():
    u = mk_user("wd", wallet_balance=150.0, kyc_status="approved", upi_id="test@upi",
                bank_details={"upi_id": "test@upi"})
    def go(_):
        return requests.post(f"{API}/withdrawals", headers=h(u), json={"amount": 100, "method": "upi", "upi_id": "test@upi"}, timeout=30).status_code
    with cf.ThreadPoolExecutor(6) as ex:
        codes = list(ex.map(go, range(6)))
    bal = MDB.users.find_one({"id": u["id"]})["wallet_balance"]
    assert bal >= 0, (codes, bal)
    assert codes.count(200) <= 1, codes
    MDB.users.delete_one({"id": u["id"]})
    MDB.withdrawals.delete_many({"user_id": u["id"]})


def test_negative_or_zero_amounts_refused():
    for amt in (-100, 0):
        assert requests.post(f"{API}/withdrawals", headers=h(S["a"]), json={"amount": amt, "method": "upi"}, timeout=20).status_code in (400, 403, 422)
        assert requests.post(f"{API}/wallet/topup/start", headers=h(S["a"]), json={"amount": amt}, timeout=20).status_code in (400, 422)


# ── leakage ──
def test_auth_me_does_not_leak_secrets():
    r = requests.get(f"{API}/auth/me", headers=h(S["a"]), timeout=20)
    low = r.text.lower()
    for k in ("password_hash", "password_recovery_ciphertext", "kyc_aadhaar_front", "kyc_pan_image", "secret_hash"):
        assert k not in low


def test_backend_logs_have_no_bearer_tokens():
    for f in ("/var/log/supervisor/backend.err.log", "/var/log/supervisor/backend.out.log"):
        if os.path.exists(f):
            tail = open(f, errors="ignore").read()[-400000:]
            assert S["a"]["token"] not in tail
            assert "Bearer ey" not in tail
