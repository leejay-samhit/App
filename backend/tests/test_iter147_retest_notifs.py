"""Iter147 retest: mark_one strict bool + soft-deleted 404, pause unknown job 404,
created_at always string, server-side category / unread_only filters + before cursor.
PREVIEW-SAFE: never calls read-all / clear / wipe / reset."""
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
load_dotenv(Path(__file__).resolve().parents[2] / "frontend" / ".env", override=False)
BASE = (os.environ.get("EXPO_BACKEND_URL") or os.environ["EXPO_PUBLIC_BACKEND_URL"]).rstrip("/") + "/api"
ADMIN_EMAIL = "support@slangcart.com"
BUYER_EMAIL = "testbuyer@test.com"
ORDER_KINDS = {"order", "vendor", "service", "approval", "vendor_edit_approved", "vendor_edit_request", "catalogue_import", "supplier_format"}
PAY_KINDS = {"payout", "withdrawal", "wallet", "cashback", "referral"}


def _buyer_pw():
    txt = Path("/app/memory/test_credentials.md").read_text()
    return re.search(r"testbuyer@test\.com`?\s*\n-\s*\*\*Password:\*\*\s*`([^`]+)`", txt).group(1)


def _login(email, pw):
    r = requests.post(f"{BASE}/auth/login", json={"email": email, "password": pw}, timeout=30)
    if r.status_code != 200:
        pytest.skip(f"login failed for {email}: {r.status_code}")
    return r.json()["token"]


def _db():
    from pymongo import MongoClient
    return MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


@pytest.fixture(scope="module")
def admin():
    s = requests.Session(); s.headers["Authorization"] = f"Bearer {_login(ADMIN_EMAIL, os.environ['ADMIN_PASSWORD'])}"
    return s


@pytest.fixture(scope="module")
def buyer():
    s = requests.Session(); s.headers["Authorization"] = f"Bearer {_login(BUYER_EMAIL, _buyer_pw())}"
    return s


@pytest.fixture(scope="module")
def seeded(buyer):
    me = buyer.get(f"{BASE}/auth/me").json()
    uid = me.get("id") or me["user"]["id"]
    future = datetime.now(timezone.utc) + timedelta(days=365)
    rows = [{"id": f"TEST_{uuid.uuid4()}", "user_id": uid, "kind": k, "title": f"TEST_ {k}", "body": "TEST_",
             "read": False, "created_at": (future + timedelta(seconds=i)).isoformat()} for i, k in enumerate(["order", "chat"])]
    _db().notifications.insert_many([dict(r) for r in rows])
    yield {"uid": uid, "rows": rows}
    _db().notifications.delete_many({"id": {"$in": [r["id"] for r in rows]}})


# mark_one strict boolean / soft-deleted
class TestMarkOne:
    @pytest.mark.parametrize("val", ["false", "true", 0, 1, None])
    def test_non_bool_422(self, buyer, seeded, val):
        nid = seeded["rows"][0]["id"]
        r = buyer.post(f"{BASE}/notifications/me/{nid}/read", json={"read": val})
        assert r.status_code == 422, r.text
        assert _db().notifications.find_one({"id": nid})["read"] is False

    def test_bool_ok(self, buyer, seeded):
        nid = seeded["rows"][0]["id"]
        r = buyer.post(f"{BASE}/notifications/me/{nid}/read", json={"read": True})
        assert r.status_code == 200 and r.json()["read"] is True
        r = buyer.post(f"{BASE}/notifications/me/{nid}/read", json={"read": False})
        assert r.status_code == 200 and r.json()["read"] is False

    def test_soft_deleted_404(self, buyer, seeded):
        nid = seeded["rows"][1]["id"]
        assert buyer.delete(f"{BASE}/notifications/me/{nid}").status_code == 200
        r = buyer.post(f"{BASE}/notifications/me/{nid}/read", json={"read": True})
        assert r.status_code == 404, r.text
        assert _db().notifications.find_one({"id": nid})["read"] is False


# pause unknown job
class TestPause:
    def test_pause_unknown_404(self, admin):
        r = admin.post(f"{BASE}/admin/image-library/jobs/nope-{uuid.uuid4()}/pause")
        assert r.status_code == 404, r.text


# created_at strings + server filters + cursor
class TestList:
    def _walk(self, buyer, params, pages=40):
        out, before = [], None
        for _ in range(pages):
            p = dict(params, limit=100)
            if before:
                p["before"] = before
            r = buyer.get(f"{BASE}/notifications/me", params=p)
            assert r.status_code == 200, r.text
            data = r.json()
            out += data
            if len(data) < 100:
                break
            before = data[-1]["created_at"]
        return out

    def test_created_at_strings_all_rows(self, buyer, seeded):
        rows = self._walk(buyer, {})
        assert rows
        bad = [x["id"] for x in rows if not isinstance(x.get("created_at"), str)]
        assert not bad, bad[:5]
        ids = [x["id"] for x in rows]
        assert len(ids) == len(set(ids)), "duplicate rows across pages"
        # paging must reach every non-deleted row (incl. old datetime rows)
        total = _db().notifications.count_documents({"user_id": seeded["uid"], "deleted": {"$ne": True}})
        print(f"walked={len(rows)} db_total={total}")
        assert len(rows) == total

    def test_no_bson_datetimes_left(self, seeded):
        n = _db().notifications.count_documents({"created_at": {"$type": "date"}})
        print(f"BSON-date created_at rows (all users): {n}")
        assert n == 0

    def test_orders_filter(self, buyer, seeded):
        r = buyer.get(f"{BASE}/notifications/me", params={"category": "orders", "limit": 50})
        data = r.json()
        assert r.status_code == 200 and data
        assert all(x["kind"] in ORDER_KINDS and x["category"] == "orders" for x in data)

    def test_payments_filter(self, buyer, seeded):
        r = buyer.get(f"{BASE}/notifications/me", params={"category": "payments", "limit": 50})
        assert r.status_code == 200
        assert all(x["kind"] in PAY_KINDS for x in r.json())

    def test_unread_paging(self, buyer, seeded):
        p1 = buyer.get(f"{BASE}/notifications/me", params={"unread_only": True, "limit": 50}).json()
        assert len(p1) == 50 and all(x["read"] is False for x in p1)
        p2 = buyer.get(f"{BASE}/notifications/me", params={"unread_only": True, "limit": 50, "before": p1[-1]["created_at"]}).json()
        assert p2 and all(x["read"] is False for x in p2)
        assert not ({x["id"] for x in p1} & {x["id"] for x in p2})
