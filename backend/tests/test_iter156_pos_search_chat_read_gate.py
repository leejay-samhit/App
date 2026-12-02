# Iteration 156 — live (public URL) checks: BUG-001 Cloud POS search + BUG-003 chat READ gating.
# Creates TEST_ users/products by id and removes them by id. Restores binding policy exactly.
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
RUN = uuid.uuid4().hex[:6]
NOW = datetime.now(timezone.utc).isoformat()
S = {"users": [], "products": []}
POL_KEYS = ("sim_binding_enabled", "device_binding_enabled", "enforce_comm", "max_devices",
            "sim_reverify_days", "confirm_window_seconds", "max_confirm_attempts")


def mk_user(tag, vendor=False, admin_role=None, role="user"):
    uid, sid = f"test-i156-{tag}-{RUN}", uuid.uuid4().hex
    doc = {"id": uid, "name": f"TEST_i156 {tag}", "email": f"{uid}@test.com",
           "phone": "7" + str(abs(hash(uid)))[:9].ljust(9, "3"), "phone_verified": True,
           "role": role, "admin_role": admin_role, "referral_code": f"T{RUN}{tag}".upper()[:14],
           "wallet_balance": 0.0, "is_blocked": False, "approval_status": "approved",
           "profile_complete": True, "active_session_ids": [sid], "created_at": NOW}
    if vendor:
        doc.update({"is_vendor": True, "vendor_status": "approved"})
    MDB.users.insert_one(doc)
    S["users"].append(uid)
    return {"id": uid, "h": {"Authorization": f"Bearer {create_access_token(uid, doc['email'], role, sid=sid)}"}}


def mk_product(vid, name, **kw):
    pid = f"test-i156-p-{uuid.uuid4().hex[:8]}"
    MDB.products.insert_one({"id": pid, "vendor_id": vid, "name": name, "price": 100, "stock": 5,
                             "created_at": NOW, "is_active": False, **kw})
    S["products"].append(pid)
    return pid


@pytest.fixture(scope="module", autouse=True)
def setup():
    r = requests.post(f"{API}/auth/login", json={"email": "support@slangcart.com",
                                                 "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    assert r.status_code == 200, r.status_code
    S["admin"] = {"Authorization": f"Bearer {r.json()['token']}"}
    S["pol"] = requests.get(f"{API}/admin/binding/config", headers=S["admin"], timeout=30).json()
    S["v1"], S["v2"] = mk_user("v1", vendor=True), mk_user("v2", vendor=True)
    S["u"] = mk_user("u")
    S["staff"] = mk_user("pm", admin_role="products_manager", role="admin")
    S["p1"] = mk_product(S["v1"]["id"], "TEST_i156 Tripod Camera Head", sku="I156-TRI-0099",
                         serial_number="SLC-I156-BAFAE1")
    S["p2"] = mk_product(S["v1"]["id"], "TEST_i156 Phone X", device_units=[{"serial_number": "SN-I156-1",
                                                                         "imei_1": "356938035699901"}])
    S["p3"] = mk_product(S["v2"]["id"], "TEST_i156 Tripod Other Vendor", sku="I156-TRI-0100")
    yield
    requests.patch(f"{API}/admin/binding/config", headers=S["admin"],
                   json={k: S["pol"][k] for k in POL_KEYS}, timeout=30)
    MDB.products.delete_many({"id": {"$in": S["products"]}})
    MDB.users.delete_many({"id": {"$in": S["users"]}})
    for c in ("device_bindings", "sim_device_bindings", "binding_audit", "ws_tickets"):
        MDB[c].delete_many({"user_id": {"$in": S["users"]}})


def pos(h, q):
    return requests.get(f"{API}/vendor/me/pos/search", params={"q": q}, headers=h, timeout=30)


# BUG-001 — auth
def test_pos_search_requires_auth():
    assert pos({}, "tripod").status_code in (401, 403)
    assert pos(S["u"]["h"], "tripod").status_code in (401, 403)  # non-vendor


# BUG-001 — repeat consistency + isolation
def test_pos_search_consistent_and_isolated():
    ids = []
    for _ in range(8):
        r = pos(S["v1"]["h"], "tripod")
        assert r.status_code == 200, r.text
        ids.append([i["id"] for i in r.json()["items"]])
    assert all(x == ids[0] for x in ids), ids
    assert S["p1"] in ids[0] and S["p3"] not in ids[0]


# BUG-001 — SKU / serial / IMEI / partial / no-match / empty
@pytest.mark.parametrize("q,pid", [("I156-TRI-0099", "p1"), ("i156tri0099", "p1"), ("SLC-I156-BAFAE1", "p1"),
                                   ("356938035699901", "p2"), ("99901", "p2"), ("tripod cam", "p1"),
                                   ("SN-I156-1", "p2")])
def test_pos_search_identifiers(q, pid):
    r = pos(S["v1"]["h"], q)
    assert r.status_code == 200
    assert S[pid] in [i["id"] for i in r.json()["items"]], (q, r.json())


def test_pos_search_no_match_and_empty():
    assert pos(S["v1"]["h"], "zzqqnomatch999").json()["items"] == []
    assert pos(S["v1"]["h"], "").json()["items"] == []


READS = [("get", "/chat/threads"), ("get", "/chat/requests"), ("get", "/chat/nonexistent-thread/messages"),
         ("get", "/chat/search?code=ZZZ"), ("post", "/chat/ws-ticket")]


# BUG-003 — policy OFF (current default) everything reachable
def test_chat_reads_open_when_policy_off():
    assert S["pol"]["enforce_comm"] is False, "policy unexpectedly on"
    for m, p in READS:
        r = getattr(requests, m)(f"{API}{p}", headers=S["u"]["h"], timeout=30)
        assert r.status_code != 403, (p, r.status_code, r.text[:200])


# BUG-003 — policy ON: unverified user blocked with code, staff exempt; then restore
def test_chat_reads_gated_when_policy_on():
    r = requests.patch(f"{API}/admin/binding/config", headers=S["admin"],
                       json={"device_binding_enabled": True, "enforce_comm": True}, timeout=30)
    assert r.status_code == 200, r.text
    try:
        for m, p in READS:
            r = getattr(requests, m)(f"{API}{p}", headers=S["u"]["h"], timeout=30)
            assert r.status_code == 403, (p, r.status_code)
            assert r.json()["detail"]["code"] == "comm_verification_required", (p, r.text[:200])
        for m, p in READS:
            r = getattr(requests, m)(f"{API}{p}", headers=S["staff"]["h"], timeout=30)
            assert r.status_code != 403, ("staff", p, r.status_code, r.text[:200])
    finally:
        requests.patch(f"{API}/admin/binding/config", headers=S["admin"],
                       json={k: S["pol"][k] for k in POL_KEYS}, timeout=30)
    after = requests.get(f"{API}/admin/binding/config", headers=S["admin"], timeout=30).json()
    assert all(after[k] == S["pol"][k] for k in POL_KEYS)
