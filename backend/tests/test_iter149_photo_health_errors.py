# Iter149: Photo health admin endpoints + error envelope sweep (public URL).
import os
import re
import pytest
import requests
from pymongo import MongoClient

BASE = (os.environ.get("EXPO_BACKEND_URL") or os.environ["EXPO_PUBLIC_BACKEND_URL"]).rstrip("/") + "/api"
ADMIN_PW = os.environ["ADMIN_PASSWORD"]


def _buyer_pw():
    txt = open("/app/memory/test_credentials.md").read()
    m = re.search(r"testbuyer@test\.com`\s*\n-\s*\*\*Password:\*\*\s*`([^`]+)`", txt)
    return m.group(1)


def _login(email, pw):
    r = requests.post(f"{BASE}/auth/login", json={"email": email, "password": pw}, timeout=30)
    if r.status_code != 200:
        pytest.skip(f"login failed {email}: {r.status_code}")
    return r.json()["token"]


@pytest.fixture(scope="module")
def admin_h():
    return {"Authorization": f"Bearer {_login('support@slangcart.com', ADMIN_PW)}"}


@pytest.fixture(scope="module")
def buyer_h():
    return {"Authorization": f"Bearer {_login('testbuyer@test.com', _buyer_pw())}"}


@pytest.fixture(scope="module")
def mdb():
    env = dict(l.strip().split("=", 1) for l in open("/app/backend/.env") if "=" in l and not l.startswith("#"))
    c = MongoClient(env["MONGO_URL"].strip('"'))
    return c[env["DB_NAME"].strip('"')]


def _env_ok(r, status):
    assert r.status_code == status, r.text[:300]
    assert r.headers.get("X-Request-ID"), "missing X-Request-ID"
    b = r.json()
    assert b["success"] is False
    assert set(b["error"]) >= {"code", "message", "request_id"}
    assert b["error"]["request_id"] == r.headers["X-Request-ID"]
    assert "Traceback" not in r.text and "/app/" not in r.text
    return b


# --- Photo health auth gating
class TestPhotoHealthAuth:
    def test_get_anon_401(self):
        _env_ok(requests.get(f"{BASE}/admin/image-library/health", timeout=30), 401)

    def test_get_buyer_403(self, buyer_h):
        _env_ok(requests.get(f"{BASE}/admin/image-library/health", headers=buyer_h, timeout=30), 403)

    def test_run_anon_401(self):
        _env_ok(requests.post(f"{BASE}/admin/image-library/health/run", timeout=30), 401)

    def test_run_buyer_403(self, buyer_h):
        _env_ok(requests.post(f"{BASE}/admin/image-library/health/run", headers=buyer_h, timeout=30), 403)


# --- Photo health admin flow
class TestPhotoHealthAdmin:
    def test_get_shape(self, admin_h):
        r = requests.get(f"{BASE}/admin/image-library/health", headers=admin_h, timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d["schedule"] == ["9 AM", "8 PM"]
        assert d["timezone"] == "Asia/Kolkata"
        assert "latest" in d and isinstance(d["history"], list)
        assert "_id" not in r.text

    def test_run_readonly_no_notifications(self, admin_h, mdb):
        before = {c: mdb[c].count_documents({}) for c in ("products", "image_library", "product_image_files", "notifications")}
        r = requests.post(f"{BASE}/admin/image-library/health/run", headers=admin_h, timeout=180)
        assert r.status_code == 200, r.text[:300]
        d = r.json()
        assert d["status"] == "completed" and d["label"] == "on demand" and d["slot"].startswith("manual-")
        s = d["summary"]
        assert {"count", "new_24h", "samples"} <= set(s["failed_links"])
        assert {"count", "checked", "samples"} <= set(s["broken_products"])
        assert {"count", "bytes", "scanned", "grace_days", "samples"} <= set(s["unused"])
        assert isinstance(s["pending_review"], int) and isinstance(s["unregistered"], int)
        assert s["broken_products"]["checked"] >= before["products"] - 5
        after = {c: mdb[c].count_documents({}) for c in before}
        for c in ("products", "image_library", "product_image_files"):
            assert after[c] == before[c], f"{c} changed {before[c]}->{after[c]}"
        assert mdb.notifications.count_documents({"photo_health_slot": d["slot"]}) == 0
        print("summary:", {k: (v.get("count") if isinstance(v, dict) else v) for k, v in s.items()})
        # GET now reflects latest
        g = requests.get(f"{BASE}/admin/image-library/health", headers=admin_h, timeout=30).json()
        assert g["latest"]["slot"] == d["slot"]


# --- Error envelope sweep
class TestErrorEnvelope:
    def test_ok_response_has_request_id(self):
        r = requests.get(f"{BASE}/products", params={"limit": 1}, timeout=30)
        assert r.status_code == 200 and r.headers.get("X-Request-ID")

    def test_request_id_echo(self):
        r = requests.get(f"{BASE}/products", params={"limit": 1}, headers={"X-Request-ID": "TEST_rid_12345"}, timeout=30)
        assert r.headers.get("X-Request-ID") == "TEST_rid_12345"

    def test_login_empty_422(self):
        b = _env_ok(requests.post(f"{BASE}/auth/login", json={}, timeout=30), 422)
        assert b["error"]["code"] == "VALIDATION_ERROR"
        assert "email" in b["error"]["message"] or "password" in b["error"]["message"]
        for e in b["detail"]:
            assert "input" not in e and "ctx" not in e

    def test_login_wrong_password_no_echo(self):
        r = requests.post(f"{BASE}/auth/login", json={"email": "testbuyer@test.com", "password": "TEST_wrongpw_xyz"}, timeout=30)
        assert r.status_code in (400, 401, 429)
        assert "TEST_wrongpw_xyz" not in r.text
        _env_ok(r, r.status_code)

    def test_product_not_found_404(self):
        b = _env_ok(requests.get(f"{BASE}/products/nonexistent-TEST-id", timeout=30), 404)
        assert b["error"]["code"] == "RESOURCE_NOT_FOUND"

    def test_unknown_route_404(self):
        _env_ok(requests.get(f"{BASE}/this-route-does-not-exist", timeout=30), 404)

    def test_422_bad_type_no_value_echo(self, buyer_h):
        r = requests.post(f"{BASE}/auth/login", json={"email": {"$gt": "SECRETVAL"}, "password": 123}, timeout=30)
        assert r.status_code in (400, 422)
        assert "SECRETVAL" not in r.text
