# Iteration 143 — central image library (Nov 2026).
# Calls the real image pipeline in-process (only the network download is
# replaced by generated photos) and the admin review API over HTTP.
# Every row created is tagged and removed by id afterwards.
import asyncio
import io
import os
import random
import sys
import time
import uuid
from datetime import datetime, timezone

import pymongo
import pytest
import requests
from dotenv import dotenv_values
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core import image_library as lib  # noqa: E402
from core import image_store  # noqa: E402
from core.security import create_access_token  # noqa: E402

API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
LOOP = asyncio.new_event_loop()
run = LOOP.run_until_complete
CALLS = {}
CONTENT = {}
MADE = {"users": [], "products": [], "keys": set(), "urls": set(), "banners": []}


def photo(seed, size=(900, 700), alpha=False, quality=92):
    rnd = random.Random(seed)
    im = Image.new("RGBA" if alpha else "RGB", size, (255, 255, 255, 0) if alpha else (rnd.randint(0, 255),) * 3)
    d = ImageDraw.Draw(im)
    for _ in range(40):
        x, y = rnd.randint(0, size[0]), rnd.randint(0, size[1])
        d.ellipse([x, y, x + rnd.randint(40, 260), y + rnd.randint(40, 260)],
                  fill=(rnd.randint(0, 255), rnd.randint(0, 255), rnd.randint(0, 255), 255))
    b = io.BytesIO()
    im.save(b, format="PNG" if alpha else "JPEG", quality=quality)
    return b.getvalue()


async def fake_download(url):
    CALLS[url] = CALLS.get(url, 0) + 1
    await asyncio.sleep(0.01)
    return CONTENT[url], ""


image_store._download = fake_download


def url(tag):
    u = f"https://cdn.test-i143.example/{RUN}/{tag}.jpg?v=1&x=%20a"
    MADE["urls"].add(u)
    return u


def persist(u):
    ref, err = run(image_store.persist_external_image(u))
    if ref:
        MADE["keys"].add(ref.split("/")[-1])
    return ref, err


def entry(ref):
    return MDB.image_library.find_one({"ref": ref})


def admin():
    uid = f"test-i143-admin-{RUN}"
    if uid not in MADE["users"]:
        sid = uuid.uuid4().hex
        MDB.users.insert_one({"id": uid, "email": f"{uid}@test.com", "name": "TEST i143", "role": "admin",
                              "admin_role": "products_manager", "is_blocked": False, "referral_code": f"I143{RUN}".upper(),
                              "active_session_ids": [sid], "created_at": datetime.now(timezone.utc).isoformat()})
        MADE["users"].append(uid)
        admin.tok = create_access_token(uid, f"{uid}@test.com", "admin", sid=sid)
    return {"Authorization": f"Bearer {admin.tok}"}


def product(ref, vendor, extra_imgs=()):
    pid = f"test-i143-p-{uuid.uuid4().hex[:10]}"
    MDB.products.insert_one({"id": pid, "name": f"TEST i143 product {RUN}", "category": "TestCat", "vendor_id": vendor,
                             "image_url": ref, "images": [ref, *extra_imgs], "price": 10, "stock": 1})
    MADE["products"].append(pid)
    return pid


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    run(lib.ensure_indexes())
    yield
    MDB.products.delete_many({"id": {"$in": MADE["products"]}})
    MDB.users.delete_many({"id": {"$in": MADE["users"]}})
    MDB.image_assets.delete_many({"source_url": {"$in": list(MADE["urls"])}})
    keys = list(MADE["keys"])
    ids = [lib.image_id_for(k) for k in keys]
    MDB.image_library.delete_many({"key": {"$in": keys}})
    MDB.product_image_files.delete_many({"_id": {"$in": keys}})
    MDB.image_originals.delete_many({"image_id": {"$in": ids}})
    MDB.image_audit.delete_many({"image_id": {"$in": ids}})
    MDB.product_image_flags.delete_many({"product_id": {"$in": MADE["products"]}})
    MDB.promo_banners.delete_many({"id": {"$in": MADE["banners"]}})


# ── validation ──
def test_01_validation_uses_real_content():
    assert lib.validate(b"<html><body>enable js</body></html>")[1].startswith("not an image")
    jpg = photo(1)
    assert lib.validate(jpg[: len(jpg) // 3])[1] == "corrupted or truncated image"
    b = io.BytesIO(); Image.new("RGB", (8, 8)).save(b, format="PNG")
    assert "too small" in lib.validate(b.getvalue())[1]
    meta, err = lib.validate(jpg)
    assert not err and meta["width"] == 900 and meta["mime"] == "image/jpeg"
    u = url("html"); CONTENT[u] = b"<!doctype html><p>blocked</p>"
    ref, err = persist(u)
    assert ref is None and "not an image" in err


# ── repeated URLs ──
def test_02_same_url_100_times_concurrently_fetched_once():
    u = url("rice"); CONTENT[u] = photo(2)
    async def many():
        return await asyncio.gather(*[image_store.persist_external_image(u) for _ in range(100)])
    res = run(many())
    refs = {r for r, _ in res}
    MADE["keys"].update(r.split("/")[-1] for r in refs if r)
    assert len(refs) == 1 and None not in refs
    assert CALLS[u] == 1
    row = MDB.image_assets.find_one({"source_url": u})
    assert row["seen"] >= 1 and row["source_url"] == u          # URL kept byte-for-byte
    assert MDB.image_library.count_documents({"ref": row["ref"]}) == 1
    t = time.perf_counter()
    for _ in range(200):
        persist(u)
    per = (time.perf_counter() - t) / 200 * 1000
    print(f"repeat-URL lookup: {per:.2f} ms per call")
    assert CALLS[u] == 1 and per < 25
    plan = MDB.image_assets.find({"source_url": u}).explain()["queryPlanner"]["winningPlan"]
    assert "IXSCAN" in str(plan)


def test_03_same_image_used_by_100_vendors_one_file():
    u = url("oil"); CONTENT[u] = photo(3)
    ref, _ = persist(u)
    for i in range(100):
        product(ref, f"test-i143-vendor-{RUN}-{i}")
    refs = run(lib.references(ref))
    assert refs["count"] == 100 and refs["vendor_count"] == 100
    assert MDB.product_image_files.count_documents({"_id": ref.split("/")[-1]}) == 1


# ── SHA-256 ──
def test_04_different_urls_identical_content_one_asset():
    data = photo(4)
    us = [url(f"same-{i}") for i in range(20)]
    for u in us:
        CONTENT[u] = data
    before = MDB.image_library.count_documents({})
    async def many():
        return await asyncio.gather(*[image_store.persist_external_image(u) for u in us])
    refs = {r for r, _ in run(many())}
    MADE["keys"].update(r.split("/")[-1] for r in refs if r)
    assert len(refs) == 1
    assert MDB.image_library.count_documents({}) - before == 1
    e = entry(refs.pop())
    assert lib.sha256(data) in e["original_sha256s"]


# ── look-alikes + review ──
_SEED = [100]


def _lookalike():
    _SEED[0] += 1
    base = photo(_SEED[0], size=(1000, 800))
    u1 = url(f"tea-original-{_SEED[0]}"); CONTENT[u1] = base
    r1, _ = persist(u1)
    im = Image.open(io.BytesIO(base)).resize((640, 512))
    b = io.BytesIO(); im.save(b, format="JPEG", quality=55)
    u2 = url(f"tea-copy-{uuid.uuid4().hex[:4]}"); CONTENT[u2] = b.getvalue()
    r2, _ = persist(u2)
    return r1, r2


def test_05_lookalike_goes_to_review_unique_is_approved():
    r1, r2 = _lookalike()
    assert r1 != r2
    e1, e2 = entry(r1), entry(r2)
    assert e1["status"] == "approved"
    assert e2["status"] == "pending_review"
    assert e2["candidates"][0]["image_id"] == e1["id"] and e2["candidates"][0]["similarity"] >= 90
    u = url("unique"); CONTENT[u] = photo(999)
    r3, _ = persist(u)
    assert entry(r3)["status"] == "approved"


def test_06_admin_approves():
    _r1, r2 = _lookalike()
    e = entry(r2)
    d = requests.get(f"{API}/admin/image-library/items/{e['id']}", headers=admin(), timeout=30).json()
    assert d["image"]["status"] == "pending_review" and d["alternatives"]
    r = requests.post(f"{API}/admin/image-library/items/{e['id']}/approve", headers=admin(), json={}, timeout=30)
    assert r.status_code == 200 and entry(r2)["status"] == "approved"


def test_07_08_reject_with_alternative_switches_products_and_deletes_file():
    r1, r2 = _lookalike()
    p = product(r2, f"test-i143-v-{RUN}")
    e1, e2 = entry(r1), entry(r2)
    assert requests.get(f"{API}/img/{e2['key']}?w=360", timeout=30).status_code == 200   # warm the server cache
    assert requests.get(f"{API}/img/{e2['key']}", timeout=30).status_code == 200
    r = requests.post(f"{API}/admin/image-library/items/{e2['id']}/reject", headers=admin(),
                      json={"reason": "duplicate photo", "replacement_image_id": e1["id"], "confirm": True}, timeout=30)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["products_updated"] == 1 and j["file_deleted"] is True
    doc = MDB.products.find_one({"id": p})
    assert doc["image_url"] == r1 and doc["images"] == [r1]
    assert not MDB.product_image_files.find_one({"_id": e2["key"]})
    assert MDB.product_image_files.find_one({"_id": e1["key"]})
    assert requests.get(f"{API}/img/{e2['key']}", timeout=30).status_code == 404
    assert requests.get(f"{API}/img/{e2['key']}?w=360", timeout=30).status_code == 404
    # re-importing the rejected link does not bring it back
    u_back = MDB.image_assets.find_one({"source_url": e2["first_source_url"]})
    assert u_back["ok"] is False
    again = e2["first_source_url"] + "&again=1"; MADE["urls"].add(again)
    CONTENT[again] = CONTENT[e2["first_source_url"]]          # same rejected photo, new link
    assert persist(again) == (None, "this photo was rejected by an admin")
    assert requests.get(f"{API}/admin/image-library/items/{e2['id']}", headers=admin(), timeout=30).json()["history"][0]["event"] == "rejected"


def test_09_rejected_shared_or_uncertain_file_is_kept():
    _r1, r2 = _lookalike()
    e2 = entry(r2)
    bid = f"test-i143-banner-{RUN}"
    MDB.promo_banners.insert_one({"id": bid, "image": r2}); MADE["banners"].append(bid)
    r = requests.post(f"{API}/admin/image-library/items/{e2['id']}/reject", headers=admin(),
                      json={"reason": "wrong", "confirm": True}, timeout=30).json()
    assert r["file_deleted"] is False and "outside" in r["kept_reason"]
    assert MDB.product_image_files.find_one({"_id": e2["key"]})
    # pre-library file (ownership uncertain) is never deleted
    _r1b, r2b = _lookalike()
    MDB.image_library.update_one({"ref": r2b}, {"$set": {"library_created": False}})
    e = entry(r2b)
    r = requests.post(f"{API}/admin/image-library/items/{e['id']}/reject", headers=admin(),
                      json={"reason": "wrong", "confirm": True}, timeout=30).json()
    assert r["file_deleted"] is False and MDB.product_image_files.find_one({"_id": e["key"]})


def test_10_no_alternative_flags_product_for_replacement():
    _r1, r2 = _lookalike()
    keep = photo(77); u = url("keep"); CONTENT[u] = keep
    other, _ = persist(u)
    p = product(r2, f"test-i143-v2-{RUN}", extra_imgs=[other])
    e2 = entry(r2)
    j = requests.post(f"{API}/admin/image-library/items/{e2['id']}/reject", headers=admin(),
                      json={"reason": "blurry", "confirm": True}, timeout=30).json()
    assert j["products_needing_replacement"] == 1
    doc = MDB.products.find_one({"id": p})
    assert doc["images"] == [other] and doc["image_url"] == other      # other photos untouched
    assert MDB.product_image_flags.find_one({"product_id": p})["status"] == "needs_replacement"
    assert requests.post(f"{API}/admin/image-library/items/{e2['id']}/reject", headers=admin(),
                         json={"reason": "x", "confirm": True}, timeout=30).status_code == 409


def test_11_existing_references_still_served():
    u = url("served"); CONTENT[u] = photo(11)
    ref, _ = persist(u)
    r = requests.get(f"{API}/img/{ref.split('/')[-1]}", timeout=30)
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/")


# ── compression ──
def test_12_13_compression_quality_alpha_and_no_recompress():
    big = photo(12, size=(3000, 2400), quality=97)
    u = url("big"); CONTENT[u] = big
    ref, _ = persist(u)
    e = entry(ref)
    assert max(e["width"], e["height"]) <= 800 and e["stored_bytes"] < e["original_bytes"]   # Dec 2026: 800 px / 50 KB target
    assert e["compressed"] is True and MDB.image_originals.find_one({"image_id": e["id"]})["bytes"] == len(big)
    # quality: the optimised copy still looks like the original
    a = lib.phash(big); b = lib.phash(MDB.product_image_files.find_one({"_id": e["key"]})["data"])
    assert lib.hamming(a, b) <= 4
    print(f"compression: {len(big)//1024} KB -> {e['stored_bytes']//1024} KB")
    # same original again under another URL → reused, not compressed twice
    u2 = url("big-again"); CONTENT[u2] = big
    before = MDB.image_library.count_documents({})
    ref2, _ = persist(u2)
    assert ref2 == ref and MDB.image_library.count_documents({}) == before
    # transparency kept
    png = photo(13, alpha=True)
    u3 = url("alpha"); CONTENT[u3] = png
    ref3, _ = persist(u3)
    stored = MDB.product_image_files.find_one({"_id": ref3.split("/")[-1]})
    im = Image.open(io.BytesIO(stored["data"]))
    assert im.mode in ("RGBA", "LA") and im.getextrema()[3][0] < 255


def test_14_overview_and_permissions():
    j = requests.get(f"{API}/admin/image-library/overview", headers=admin(), timeout=60).json()
    for k in ("unique_images", "registered_urls", "repeated_urls", "exact_duplicates_prevented", "by_status",
              "compression_saved_bytes", "shared_across_vendors"):
        assert k in j
    uid = f"test-i143-cust-{RUN}"; sid = uuid.uuid4().hex
    MDB.users.insert_one({"id": uid, "email": f"{uid}@t.com", "role": "user", "referral_code": f"C143{RUN}".upper(),
                          "active_session_ids": [sid], "is_blocked": False})
    MADE["users"].append(uid)
    tok = create_access_token(uid, f"{uid}@t.com", "user", sid=sid)
    for path in ("/admin/image-library/overview", "/admin/image-library/items"):
        assert requests.get(f"{API}{path}", headers={"Authorization": f"Bearer {tok}"}, timeout=30).status_code == 403
    assert requests.put(f"{API}/admin/image-library/settings", headers=admin(), json={"threshold_bits": 8}, timeout=30).status_code == 403
