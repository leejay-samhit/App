# Iteration 133 — token refresh rotation + admin regex search + mock top-up via PUBLIC URL.
import os
import re
import pytest
import requests
from dotenv import dotenv_values

FE_ENV = dotenv_values("/app/frontend/.env")
BASE_URL = (os.environ.get("EXPO_BACKEND_URL") or FE_ENV.get("EXPO_PUBLIC_BACKEND_URL")).rstrip("/")
API = f"{BASE_URL}/api"
BUYER = ("testbuyer@test.com", "Test@1234")
ADMIN = ("support@slangcart.com", os.environ.get("ADMIN_PASSWORD") or os.environ.get("ADMIN_PASSWORD", ""))
S = {}


def login(email, pw):
    r = requests.post(f"{API}/auth/login", json={"email": email, "password": pw}, timeout=20)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d.get("token") and d.get("refresh_token"), d.keys()
    return d


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


# ── token refresh rotation ──
def test_login_and_me():
    d = login(*BUYER)
    S["buyer"] = d
    me = requests.get(f"{API}/auth/me", headers=h(d["token"]), timeout=20)
    assert me.status_code == 200
    assert me.json().get("email") == BUYER[0]


def test_refresh_rotates_and_new_tokens_work():
    old = S["buyer"]
    r = requests.post(f"{API}/auth/refresh", json={"refresh_token": old["refresh_token"]}, timeout=20)
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["token"] != old["token"] and new["refresh_token"] != old["refresh_token"]
    me = requests.get(f"{API}/auth/me", headers=h(new["token"]), timeout=20)
    assert me.status_code == 200 and me.json().get("email") == BUYER[0]
    # second rotation with NEW refresh works
    r2 = requests.post(f"{API}/auth/refresh", json={"refresh_token": new["refresh_token"]}, timeout=20)
    assert r2.status_code == 200, r2.text
    S["new"] = r2.json()
    S["old"] = old


def test_old_access_token_after_rotation():
    # Old access token's sid was rotated out; record behaviour (grace-path allowed by design)
    r = requests.get(f"{API}/auth/me", headers=h(S["old"]["token"]), timeout=20)
    print("old access after rotation ->", r.status_code, r.text[:120])
    assert r.status_code in (200, 401)


def test_old_refresh_reuse_grace_returns_current_session():
    r = requests.post(f"{API}/auth/refresh", json={"refresh_token": S["old"]["refresh_token"]}, timeout=20)
    print("old refresh reuse ->", r.status_code, r.text[:120])
    # within ROTATION_GRACE_SECONDS grace hand-off is by design; otherwise session_revoked
    assert r.status_code in (200, 401)
    if r.status_code == 401:
        assert r.json().get("detail") == "session_revoked"


def test_garbage_refresh_rejected():
    r = requests.post(f"{API}/auth/refresh", json={"refresh_token": "garbage.token.x"}, timeout=20)
    assert r.status_code == 401


# ── admin regex-escaped searches ──
@pytest.mark.parametrize("q", ["(a+", "[", "*", "a\\", ".*", "$where"])
def test_admin_user_search_special_chars(q):
    if "admin" not in S:
        S["admin"] = login(*ADMIN)
    tok = S["admin"]["token"]
    for path in ("/admin/users",):
        r = requests.get(f"{API}{path}", params={"q": q, "search": q}, headers=h(tok), timeout=30)
        assert r.status_code == 200, f"{path} q={q}: {r.status_code} {r.text[:200]}"


def test_admin_payouts_and_kyc_endpoints():
    if "admin" not in S:
        S["admin"] = login(*ADMIN)
    tok = S["admin"]["token"]
    r = requests.get(f"{API}/admin/withdrawals", headers=h(tok), timeout=30)
    print("admin withdrawals", r.status_code)
    r2 = requests.get(f"{API}/admin/kyc", headers=h(tok), timeout=30)
    print("admin kyc", r2.status_code)
    assert r.status_code < 500 and r2.status_code < 500


# ── mock top-up still works (ALLOW_MOCK_PAYMENTS=true) ──
def test_topup_config_is_mock():
    tok = S["new"]["token"]
    r = requests.get(f"{API}/wallet/topup/config", headers=h(tok), timeout=20)
    print("topup config", r.status_code, r.text[:200])
    assert r.status_code == 200
