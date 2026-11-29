# Iter151: Campaign/festival engine API (admin CRUD, validation, status flow, public resolver, preview) + vendor missing-photos
import os
from datetime import datetime, timedelta, timezone

import pytest
import requests
from pymongo import MongoClient

FE_ENV = dict(l.strip().split("=", 1) for l in open("/app/frontend/.env") if "=" in l and not l.startswith("#"))
BE_ENV = dict(l.strip().split("=", 1) for l in open("/app/backend/.env") if "=" in l and not l.startswith("#"))
BASE = (FE_ENV.get("EXPO_PUBLIC_BACKEND_URL") or FE_ENV.get("EXPO_BACKEND_URL")).strip('"').rstrip("/") + "/api"
T = 60
mdb = MongoClient(BE_ENV["MONGO_URL"].strip('"'))[BE_ENV["DB_NAME"].strip('"')]
IST = timezone(timedelta(hours=5, minutes=30))
TODAY = datetime.now(IST).date()
CREATED = []


def login(email, pw):
    r = requests.post(f"{BASE}/auth/login", json={"email": email, "password": pw}, timeout=T)
    if r.status_code != 200:
        pytest.skip(f"login failed {email}: {r.status_code}")
    return {"Authorization": f"Bearer {r.json().get('token') or r.json().get('access_token')}"}


@pytest.fixture(scope="module")
def admin():
    return login("support@slangcart.com", os.environ["ADMIN_PASSWORD"])


@pytest.fixture(scope="module")
def buyer():
    return login("testbuyer@test.com", "Test@1234")


@pytest.fixture(scope="module")
def vendor():
    return login("testvendor@test.com", "Test@1234")


@pytest.fixture(scope="module")
def camp(admin):
    brand_before = mdb.settings.find_one({"id": "branding"}, {"_id": 0, "colors": 1, "gradient": 1, "festival": 1})
    r = requests.post(f"{BASE}/admin/campaigns", json={"name": "TEST Iter151 Campaign"}, headers=admin, timeout=T)
    assert r.status_code == 200, r.text
    c = r.json()
    CREATED.append(c["id"])
    yield c
    for cid in CREATED:
        mdb.campaigns.delete_one({"id": cid})
    brand_after = mdb.settings.find_one({"id": "branding"}, {"_id": 0, "colors": 1, "gradient": 1, "festival": 1})
    assert brand_before == brand_after, "live branding palette changed by TEST campaign"


def put(admin, cid, body):
    return requests.put(f"{BASE}/admin/campaigns/{cid}", json=body, headers=admin, timeout=T)


def status(admin, cid, body):
    return requests.post(f"{BASE}/admin/campaigns/{cid}/status", json=body, headers=admin, timeout=T)


def active(pin=None):
    r = requests.get(f"{BASE}/campaigns/active", params={"pincode": pin} if pin else {}, timeout=T)
    assert r.status_code == 200
    return r.json()


# --- auth guards
def test_auth_guards(buyer):
    assert requests.get(f"{BASE}/admin/campaigns", timeout=T).status_code == 401
    assert requests.get(f"{BASE}/admin/campaigns", headers=buyer, timeout=T).status_code == 403


# --- seeded catalogue list
def test_list_seeded(admin):
    r = requests.get(f"{BASE}/admin/campaigns", headers=admin, timeout=T)
    assert r.status_code == 200, r.text
    d = r.json()
    built = [x for x in d["items"] if x.get("builtin")]
    assert len(built) >= 56, len(built)
    for x in d["items"]:
        assert {"month", "kind", "status", "window", "id", "name"} <= set(x)
    assert "shop" in d["screens"]
    xmas = next(x for x in built if x["id"] == "christmas")
    assert xmas["window"]["start"].endswith("-12-25")


# --- create + validation
def test_create_and_validation(admin, camp):
    g = requests.get(f"{BASE}/admin/campaigns/{camp['id']}", headers=admin, timeout=T).json()
    assert g["status"] == "draft" and g["name"] == "TEST Iter151 Campaign" and g["colors"] == {}
    assert put(admin, camp["id"], {"colors": {"primary": "red"}}).status_code == 400
    assert put(admin, camp["id"], {"dates": [{"start": "2026/11/01", "end": "2026-11-02"}]}).status_code == 400
    assert put(admin, camp["id"], {"dates": [{"start": "2026-11-05", "end": "2026-11-02"}]}).status_code == 400
    assert put(admin, camp["id"], {"kind": "bogus"}).status_code == 400


# --- impossible calendar date must be rejected (else list endpoint crashes)
def test_impossible_date_rejected(admin, camp):
    r = put(admin, camp["id"], {"dates": [{"start": "2026-13-45", "end": "2026-13-46", "verified": True}]})
    lst = requests.get(f"{BASE}/admin/campaigns", headers=admin, timeout=T).status_code
    put(admin, camp["id"], {"dates": []})  # restore
    assert r.status_code == 400, f"impossible date accepted ({r.status_code}); list endpoint then returned {lst}"


# --- status flow
def test_activate_without_date_400(admin, camp):
    r = status(admin, camp["id"], {"action": "activate"})
    assert r.status_code == 400 and "verified" in r.text.lower()
    assert status(admin, camp["id"], {"action": "activate_now"}).status_code == 400
    assert status(admin, camp["id"], {"action": "nope"}).status_code == 400


def test_future_dates_scheduled(admin, camp):
    s = (TODAY + timedelta(days=20)).isoformat()
    e = (TODAY + timedelta(days=22)).isoformat()
    assert put(admin, camp["id"], {"dates": [{"start": s, "end": e, "verified": True}]}).status_code == 200
    r = status(admin, camp["id"], {"action": "activate"})
    assert r.status_code == 200 and r.json()["status"] == "scheduled"
    assert (active().get("campaign") or {}).get("id") != camp["id"]


def test_preview_not_published(admin, camp):
    put(admin, camp["id"], {"products": {"mode": "categories", "categories": ["Men", "Women", "Electronics"]}})
    r = requests.get(f"{BASE}/admin/campaigns/{camp['id']}/preview", headers=admin, timeout=T)
    assert r.status_code == 200
    assert r.json()["campaign"]["id"] == camp["id"]
    assert (active().get("campaign") or {}).get("id") != camp["id"]


def test_live_regional_and_products(admin, camp):
    pin = mdb.pincodes.find_one({"pincode": {"$exists": True}}, {"_id": 0, "pincode": 1, "state": 1})
    other = mdb.pincodes.find_one({"state": {"$ne": pin.get("state")}}, {"_id": 0, "pincode": 1})
    t = TODAY.isoformat()
    assert put(admin, camp["id"], {"dates": [{"start": t, "end": t, "verified": True}], "priority": 100,
                                   "regions": {"states": [], "pincodes": [pin["pincode"]]}}).status_code == 200
    r = status(admin, camp["id"], {"action": "activate"})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    a = active(pin["pincode"])["campaign"]
    assert a and a["id"] == camp["id"]
    if other:
        assert (active(other["pincode"]).get("campaign") or {}).get("id") != camp["id"]
    assert (active().get("campaign") or {}).get("id") != camp["id"]
    prods = a["products"]
    approved = {u["id"] for u in mdb.users.find({"is_vendor": True, "vendor_status": "approved"}, {"id": 1})}
    for p in prods:
        db_p = mdb.products.find_one({"id": p["id"]}, {"stock": 1, "price": 1, "vendor_id": 1})
        assert db_p["price"] > 0 and db_p.get("stock", 1) > 0 and db_p["vendor_id"] in approved
    print("eligible products:", len(prods))


def test_end(admin, camp):
    r = status(admin, camp["id"], {"action": "end"})
    assert r.status_code == 200 and r.json()["status"] == "ended"
    pin = mdb.pincodes.find_one({}, {"_id": 0, "pincode": 1})
    assert (active(pin["pincode"]).get("campaign") or {}).get("id") != camp["id"]


# --- activate_now: a manual campaign must be live even if it also has a future verified window
def test_activate_now_with_future_window(admin, camp):
    pin = mdb.pincodes.find_one({}, {"_id": 0, "pincode": 1})
    s = (TODAY + timedelta(days=20)).isoformat()
    put(admin, camp["id"], {"dates": [{"start": s, "end": s, "verified": True}], "regions": {"states": [], "pincodes": []}})
    r = status(admin, camp["id"], {"action": "activate_now", "end_date": (TODAY + timedelta(days=2)).isoformat()})
    assert r.status_code == 200 and r.json()["status"] == "active" and r.json()["activated_manually"] is True
    live = (active(pin["pincode"]).get("campaign") or {}).get("id")
    status(admin, camp["id"], {"action": "pause"})
    assert live == camp["id"], "activate_now campaign not served by /campaigns/active when it has a future verified window"


def test_pause_status(admin, camp):
    g = requests.get(f"{BASE}/admin/campaigns/{camp['id']}", headers=admin, timeout=T).json()
    assert g["status"] == "paused"


# --- vendor missing photos
def test_vendor_missing_photos(vendor):
    r = requests.get(f"{BASE}/vendor/me/missing-photos", headers=vendor, timeout=120)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["count"] >= len(d["items"]) and len(d["items"]) <= 200
    reasons = {i["reason"] for i in d["items"]}
    assert reasons <= {"No photo added yet", "Photo file no longer exists", "An admin asked for a new photo"}
    print("count", d["count"], "items", len(d["items"]), "reasons", reasons)
    ids = [i["product_id"] for i in d["items"]]
    oids = {p["id"]: p["_id"] for p in mdb.products.find({"id": {"$in": ids}}, {"id": 1})}
    order = [oids[i] for i in ids]
    assert order == sorted(order, reverse=True), "not newest first"
