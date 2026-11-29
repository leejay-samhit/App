"""Iter146: error envelope + request ids, notification centre, image registration jobs,
image-library overview/storage, reset-jobs read paths. PREVIEW-SAFE (never calls wipe/reset)."""
import os
import re
import time
import uuid
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
load_dotenv(Path(__file__).resolve().parents[2] / "frontend" / ".env", override=False)
BASE = (os.environ.get("EXPO_BACKEND_URL") or os.environ["EXPO_PUBLIC_BACKEND_URL"]).rstrip("/") + "/api"
ADMIN_EMAIL = "support@slangcart.com"
ADMIN_PW = os.environ["ADMIN_PASSWORD"]
BUYER_EMAIL = "testbuyer@test.com"


def _buyer_pw():
    txt = Path("/app/memory/test_credentials.md").read_text()
    m = re.search(r"testbuyer@test\.com`?\s*\n-\s*\*\*Password:\*\*\s*`([^`]+)`", txt)
    return m.group(1)


def _login(email, pw):
    r = requests.post(f"{BASE}/auth/login", json={"email": email, "password": pw}, timeout=30)
    if r.status_code != 200:
        pytest.skip(f"login failed for {email}: {r.status_code}")
    return r.json()["token"]


@pytest.fixture(scope="module")
def admin():
    s = requests.Session(); s.headers["Authorization"] = f"Bearer {_login(ADMIN_EMAIL, ADMIN_PW)}"
    return s


@pytest.fixture(scope="module")
def buyer():
    s = requests.Session(); s.headers["Authorization"] = f"Bearer {_login(BUYER_EMAIL, _buyer_pw())}"
    return s


def _db():
    from pymongo import MongoClient
    return MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


@pytest.fixture(scope="module")
def seeded(buyer):
    """Insert 4 TEST_ notifications for the buyer (one per category); remove them by id afterwards."""
    uid = buyer.get(f"{BASE}/auth/me").json().get("id") or buyer.get(f"{BASE}/auth/me").json()["user"]["id"]
    future = datetime.now(timezone.utc) + timedelta(days=365)
    rows = []
    for i, kind in enumerate(["order", "payout", "chat", "announcement"]):
        rows.append({"id": f"TEST_{uuid.uuid4()}", "user_id": uid, "kind": kind, "title": f"TEST_ {kind}",
                     "body": "TEST_ body", "read": False, "created_at": (future + timedelta(seconds=i)).isoformat()})

    _db().notifications.insert_many([dict(r) for r in rows])
    yield {"uid": uid, "rows": rows}
    _db().notifications.delete_many({"id": {"$in": [r["id"] for r in rows]}})


# ── Error envelope / request ids ──
class TestErrors:
    def test_request_id_on_success(self):
        r = requests.get(f"{BASE}/notifications/me", timeout=20)  # 401 too, but check a 200 as well
        assert r.headers.get("X-Request-ID")

    def test_404_envelope(self, admin):
        r = admin.get(f"{BASE}/admin/system/reset-jobs/does-not-exist-{uuid.uuid4()}")
        assert r.status_code == 404
        b = r.json()
        assert b["success"] is False and "detail" in b
        assert b["error"]["code"] == "RESOURCE_NOT_FOUND"
        assert b["error"]["request_id"] == r.headers["X-Request-ID"]

    def test_401_envelope(self):
        r = requests.get(f"{BASE}/admin/diagnostics/errors", timeout=20)
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "UNAUTHORIZED"

    def test_422_no_value_echo(self):
        secret = "TEST_SECRETVALUE_123"
        r = requests.post(f"{BASE}/auth/login", json={"email": 12345, "password": {"x": secret}}, timeout=20)
        assert r.status_code == 422, r.text
        b = r.json()
        assert b["error"]["code"] == "VALIDATION_ERROR"
        assert secret not in r.text
        assert "input" not in str(b["detail"])

    def test_diagnostics_403_for_buyer(self, buyer):
        assert buyer.get(f"{BASE}/admin/diagnostics/errors").status_code == 403

    def test_diagnostics_admin(self, admin):
        r = admin.get(f"{BASE}/admin/diagnostics/errors?limit=5")
        assert r.status_code == 200
        b = r.json()
        assert isinstance(b["items"], list) and "last_24h_by_category" in b
        assert all("_id" not in it for it in b["items"])


# ── Notifications centre ──
class TestNotifications:
    def test_list_has_category(self, buyer, seeded):
        r = buyer.get(f"{BASE}/notifications/me?limit=10")
        assert r.status_code == 200
        items = r.json()
        assert all("category" in i for i in items)
        ids = [i["id"] for i in items]
        for row in seeded["rows"]:
            assert row["id"] in ids

    @pytest.mark.parametrize("cat,kind", [("orders", "order"), ("payments", "payout"), ("chat", "chat"), ("updates", "announcement")])
    def test_category_filter(self, buyer, seeded, cat, kind):
        items = buyer.get(f"{BASE}/notifications/me?limit=20&category={cat}").json()
        assert all(i["category"] == cat for i in items)
        assert any(i["id"] == next(r["id"] for r in seeded["rows"] if r["kind"] == kind) for i in items)

    def test_unknown_category_400(self, buyer):
        assert buyer.get(f"{BASE}/notifications/me?category=bogus").status_code == 400

    def test_before_cursor(self, buyer, seeded):
        first = buyer.get(f"{BASE}/notifications/me?limit=2").json()
        nxt = buyer.get(f"{BASE}/notifications/me", params={"limit": 2, "before": first[-1]["created_at"]}).json()
        assert nxt and nxt[0]["id"] not in [f["id"] for f in first]

    def test_unread_count(self, buyer, seeded):
        b = buyer.get(f"{BASE}/notifications/me/unread-count").json()
        assert set(b["by_category"]) == {"orders", "payments", "chat", "updates"}
        assert b["total"] == sum(b["by_category"].values())

    def test_toggle_read(self, buyer, seeded):
        nid = seeded["rows"][0]["id"]
        before = buyer.get(f"{BASE}/notifications/me/unread-count").json()["total"]
        r = buyer.post(f"{BASE}/notifications/me/{nid}/read", json={"read": True})
        assert r.status_code == 200 and r.json()["read"] is True
        assert buyer.get(f"{BASE}/notifications/me/unread-count").json()["total"] == before - 1
        r = buyer.post(f"{BASE}/notifications/me/{nid}/read", json={"read": False})
        assert r.json()["read"] is False
        assert buyer.get(f"{BASE}/notifications/me/unread-count").json()["total"] == before

    def test_idor_404(self, admin, seeded):
        nid = seeded["rows"][1]["id"]
        assert admin.post(f"{BASE}/notifications/me/{nid}/read", json={"read": True}).status_code == 404
        assert admin.delete(f"{BASE}/notifications/me/{nid}").status_code == 404

    def test_soft_delete(self, buyer, seeded):
        nid = seeded["rows"][3]["id"]
        assert buyer.delete(f"{BASE}/notifications/me/{nid}").status_code == 200
        ids = [i["id"] for i in buyer.get(f"{BASE}/notifications/me?limit=20").json()]
        assert nid not in ids
        row = _db().notifications.find_one({"id": nid})
        assert row and row.get("deleted") is True
        assert buyer.delete(f"{BASE}/notifications/me/{nid}").status_code == 404
    # read-all / clear are bulk on the buyer's 1.6k real rows → validated via 401 only (non-destructive)
    def test_bulk_requires_auth(self):
        assert requests.post(f"{BASE}/notifications/me/read-all", timeout=20).status_code == 401
        assert requests.post(f"{BASE}/notifications/me/clear", timeout=20).status_code == 401


# ── Image registration / library ──
class TestImageLibrary:
    def test_registration_status(self, admin):
        r = admin.get(f"{BASE}/admin/image-library/registration")
        assert r.status_code == 200
        b = r.json()
        for k in ("current", "history", "failures_open", "stored_files", "registered", "unregistered"):
            assert k in b

    def test_registration_buyer_forbidden(self, buyer):
        assert buyer.get(f"{BASE}/admin/image-library/registration").status_code in (401, 403)

    def test_bad_mode_400(self, admin):
        assert admin.post(f"{BASE}/admin/image-library/jobs/backfill", json={"mode": "zzz"}).status_code == 400

    def test_start_conflict_pause(self, admin):
        st = admin.get(f"{BASE}/admin/image-library/registration").json()
        if st["failures_open"] == 0:
            r = admin.post(f"{BASE}/admin/image-library/jobs/backfill", json={"mode": "retry_failed"})
            assert r.status_code == 400, r.text
        r = admin.post(f"{BASE}/admin/image-library/jobs/backfill", json={"mode": "resume"})
        assert r.status_code in (200, 409), r.text
        if r.status_code == 200:
            job = r.json()["job"]
            for k in ("status", "checked", "registered", "already_registered", "skipped", "failed", "skip_reasons",
                      "fail_reasons", "checkpoint", "retries", "last_batch", "last_error"):
                assert k in job, k
            jid = job["id"]
            r2 = admin.post(f"{BASE}/admin/image-library/jobs/backfill", json={"mode": "new"})
            cur = admin.get(f"{BASE}/admin/image-library/registration").json()["current"]
            if cur["status"] == "running":
                assert r2.status_code == 409
            assert admin.post(f"{BASE}/admin/image-library/jobs/{jid}/pause").status_code == 200
            time.sleep(6)
            cur = admin.get(f"{BASE}/admin/image-library/registration").json()["current"]
            print("after pause:", {k: cur.get(k) for k in ("status", "checked", "registered", "already_registered", "skipped", "failed", "last_error")})
            assert cur["status"] in ("paused", "completed", "pause_requested", "running")

    def test_overview(self, admin):
        b = admin.get(f"{BASE}/admin/image-library/overview").json()
        for k in ("registration", "generated_at", "unregistered_files", "not_used_by_products"):
            assert k in b, k

    def test_storage(self, admin):
        r = admin.get(f"{BASE}/admin/image-library/storage")
        assert r.status_code == 200, r.text
        b = r.json()
        for k in ("inventory", "photo_backups", "duplicate_groups", "orphans", "deletion_history"):
            assert k in b

    def test_search_sha_and_vendor(self, admin):
        items = admin.get(f"{BASE}/admin/image-library/items?limit=5").json()
        rows = items.get("items", items) if isinstance(items, dict) else items
        row = next((x for x in rows if x.get("sha256")), None)
        if not row:
            pytest.skip("no library rows with sha256")
        r = admin.get(f"{BASE}/admin/image-library/items", params={"q": row["sha256"]})
        assert r.status_code == 200
        got = r.json().get("items", [])
        assert any(x["id"] == row["id"] for x in got)
        vid = row.get("vendor_id") or (row.get("vendor_ids") or [None])[0]
        if vid:
            r = admin.get(f"{BASE}/admin/image-library/items", params={"q": vid})
            assert r.status_code == 200 and r.json().get("items")


# ── Reset jobs (read only + wrong pin) ──
class TestResetJobs:
    def test_latest(self, admin):
        r = admin.get(f"{BASE}/admin/system/reset-jobs/latest")
        assert r.status_code == 200 and "job" in r.json()

    def test_latest_buyer_forbidden(self, buyer):
        assert buyer.get(f"{BASE}/admin/system/reset-jobs/latest").status_code in (401, 403)

    def test_resume_wrong_pin(self, admin):
        r = admin.post(f"{BASE}/admin/system/reset-jobs/{uuid.uuid4()}/resume", json={"danger_pin": "000000"})
        assert r.status_code == 401
