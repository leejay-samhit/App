# iter153: admin SIM-check monitor + auto-start input validation (public URL; never sends a real SMS).
import os
import re

import pytest
import requests

BASE = (os.environ.get("EXPO_BACKEND_URL") or os.environ.get("EXPO_PUBLIC_BACKEND_URL")).rstrip("/") + "/api"
ADMIN_EMAIL = "support@slangcart.com"
BUYER = {"email": "testbuyer@test.com", "password": "Test@1234"}


def _login(email, password):
    r = requests.post(f"{BASE}/auth/login", json={"email": email, "password": password}, timeout=20)
    if r.status_code != 200:
        pytest.skip(f"login failed for {email}: {r.status_code}")
    return r.json().get("token") or r.json().get("access_token")


@pytest.fixture(scope="module")
def admin_h():
    pw = os.environ.get("ADMIN_PASSWORD")
    if not pw:
        pytest.skip("ADMIN_PASSWORD not set")
    return {"Authorization": f"Bearer {_login(ADMIN_EMAIL, pw)}"}


@pytest.fixture(scope="module")
def buyer_h():
    return {"Authorization": f"Bearer {_login(**BUYER)}"}


# Admin verifications endpoint — auth gating
def test_verifications_anon_401():
    r = requests.get(f"{BASE}/admin/binding/verifications", timeout=20)
    assert r.status_code == 401, r.text


def test_verifications_buyer_403(buyer_h):
    r = requests.get(f"{BASE}/admin/binding/verifications", headers=buyer_h, timeout=20)
    assert r.status_code == 403, r.text


# Admin verifications endpoint — shape + no secrets
def test_verifications_admin_shape(admin_h):
    r = requests.get(f"{BASE}/admin/binding/verifications", headers=admin_h, params={"limit": 30}, timeout=20)
    assert r.status_code == 200, r.text
    d = r.json()
    assert isinstance(d["items"], list) and isinstance(d["gateway_available"], bool)
    assert len(d["items"]) <= 30
    forbidden = {"challenge_hash", "code", "otp", "send_to", "sim_fp", "gateway_number", "_id", "message"}
    for it in d["items"]:
        assert not forbidden & set(it.keys()), it.keys()
        for k in ("id", "user_id", "mobile", "method", "status", "send_status", "sim_bound"):
            assert k in it, k
        assert it["method"] in ("auto_code", "customer_sms")
        assert isinstance(it["sim_bound"], bool)
        if it["mobile"]:
            assert not re.fullmatch(r"\+?\d{10,13}", it["mobile"]), f"mobile not masked: {it['mobile']}"
    print(f"items={len(d['items'])} gateway_available={d['gateway_available']}")


def test_verifications_limit_clamped(admin_h):
    r = requests.get(f"{BASE}/admin/binding/verifications", headers=admin_h, params={"limit": 0}, timeout=20)
    assert r.status_code == 200 and len(r.json()["items"]) <= 50


# Auto-start validation — bad hash rejected before any device/SMS work
def test_auto_start_anon_401():
    r = requests.post(f"{BASE}/sim-binding/auto-start", json={"app_hash": "x"}, timeout=20)
    assert r.status_code == 401, r.text


def test_auto_start_bad_hash_400(buyer_h):
    r = requests.post(f"{BASE}/sim-binding/auto-start", headers={**buyer_h, "X-Client-Platform": "android"},
                      json={"app_hash": "x", "sim": {}, "reading": {}}, timeout=20)
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["code"] == "bad_app_hash"


# Existing admin binding endpoints used by the same screen
@pytest.mark.parametrize("path", ["/admin/binding/config", "/admin/binding/users", "/admin/binding/audit"])
def test_existing_admin_binding_endpoints(admin_h, path):
    r = requests.get(f"{BASE}{path}", headers=admin_h, timeout=20)
    assert r.status_code == 200, r.text
