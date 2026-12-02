# Isolated end-to-end: complete backup → restore test → Shop Catalogue Reset →
# JSON re-import reuses photos → Whole App Reset → restore from the file.
# Runs ONLY against the isolated copy (DB referral_ecom_iso, server :8002):
#   DB_NAME=referral_ecom_iso python -m pytest tests/iso_iter143_backup_reset.py -q -s
import asyncio
import base64
import hashlib
import json
import os
import sys
import time
import uuid

import pymongo
import pytest
import requests

assert os.environ.get("DB_NAME") == "referral_ecom_iso", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dotenv import dotenv_values  # noqa: E402
ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core.security import create_access_token, hash_password  # noqa: E402

API = "http://127.0.0.1:8002/api"
DB = pymongo.MongoClient(ENV["MONGO_URL"])["referral_ecom_iso"]
PW, PIN = "IsoBackup#2026", "482913"
S = {}


def h():
    return {"Authorization": f"Bearer {S['tok']}"}


def digest():
    rows = sorted(DB.products.find({}, {"_id": 0, "id": 1, "image_url": 1, "images": 1}), key=lambda r: str(r.get("id")))
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def counts():
    return {c: DB[c].count_documents({}) for c in ("users", "products", "orders", "transactions", "cart_items", "tickets",
                                                    "image_library", "image_assets", "product_image_files", "shop_categories", "wallet_topups")}


def poll(url, done, timeout=240):
    t = time.time()
    while time.time() - t < timeout:
        r = requests.get(url, headers=h(), timeout=60).json()
        if done(r):
            return r
        time.sleep(2)
    raise AssertionError(f"timeout {url}: {r}")


@pytest.fixture(scope="module", autouse=True)
def setup():
    seed = DB.users.find_one({"email": ENV["ADMIN_EMAIL"].lower()})
    sid = uuid.uuid4().hex
    DB.users.update_one({"id": seed["id"]}, {"$set": {"admin_role": "super_admin", "role": "admin", "is_blocked": False},
                                              "$push": {"active_session_ids": sid}})
    S["tok"] = create_access_token(seed["id"], seed["email"], "admin", sid=sid)
    S["sid"] = sid; S["admin_id"] = seed["id"]
    DB.settings.update_one({"id": "global"}, {"$set": {"danger_pin_hash": hash_password(PIN)}}, upsert=True)
    # Sample image library from the copied photo files.
    r = requests.post(f"{API}/admin/image-library/jobs/backfill", headers=h(), timeout=60)
    assert r.status_code == 200, r.text
    poll(f"{API}/admin/image-library/jobs", lambda j: j["jobs"][0]["status"] != "running")
    yield


def test_1_complete_backup_and_restore_test():
    S["before"] = counts(); S["digest"] = digest()
    S["urls"] = sorted(r["source_url"] for r in DB.image_assets.find({}, {"source_url": 1}))
    r = requests.post(f"{API}/admin/backup/file/prepare", headers=h(), json={"password": PW}, timeout=60)
    assert r.status_code == 200, r.text
    job = poll(f"{API}/admin/backup/file/jobs/{r.json()['job_id']}", lambda j: j["status"] not in ("packing", "verifying"))
    assert job["status"] == "ready", job
    S["job"] = job["id"]
    print("backup:", job.get("docs_written"), "records,", round(job.get("bytes_written", 0) / 1024 / 1024, 1), "MB")
    t = time.time()
    c = requests.post(f"{API}/admin/backup/file/jobs/{job['id']}/restore-check", headers=h(), json={"password": PW}, timeout=60).json()
    res = poll(f"{API}/admin/backup/restore-checks/{c['check_id']}", lambda x: x["status"] != "running")
    print("restore test:", {k: res.get(k) for k in ("status", "collections_restored", "documents_restored", "product_image_links_identical", "image_library", "image_urls", "mismatches", "image_binaries_in_backup")}, f"{time.time() - t:.1f}s")
    assert res["status"] == "passed" and res["product_image_links_identical"] and not res["image_binaries_in_backup"]
    assert res["image_library"]["restored"] == res["image_library"]["live"] > 0
    bad = requests.post(f"{API}/admin/backup/file/jobs/{job['id']}/restore-check", headers=h(), json={"password": "wrong-password-1"}, timeout=60).json()
    assert poll(f"{API}/admin/backup/restore-checks/{bad['check_id']}", lambda x: x["status"] != "running")["status"] == "failed"
    # The backup holds no secrets that let someone sign in without a password.
    raw = b"".join(ch["data"] for ch in DB.backup_file_chunks.find({"job_id": job["id"]}).sort("seq", 1))
    S["file"] = raw
    assert S["tok"].encode() not in raw and PW.encode() not in raw       # file is encrypted


def test_2_shop_catalogue_reset_keeps_images_and_operations():
    pre = requests.get(f"{API}/admin/system/reset-shop-catalogue/preview", headers=h(), timeout=60).json()
    assert pre["delete"]["products"] == S["before"]["products"]
    assert requests.post(f"{API}/admin/system/reset-shop-catalogue", headers=h(), json={"danger_pin": "000000", "confirm_phrase": "RESET SHOP", "backup_downloaded": True}, timeout=60).status_code == 401
    assert requests.post(f"{API}/admin/system/reset-shop-catalogue", headers=h(), json={"danger_pin": PIN, "confirm_phrase": "RESET", "backup_downloaded": True}, timeout=60).status_code == 400
    r = requests.post(f"{API}/admin/system/reset-shop-catalogue", headers=h(), json={"danger_pin": PIN, "confirm_phrase": "RESET SHOP", "backup_downloaded": True}, timeout=120)
    assert r.status_code == 200, r.text
    assert r.json()["images_intact"] is True
    after = counts()
    assert after["products"] == 0
    assert after["shop_categories"] == S["before"]["shop_categories"]   # WEB-V2-003: categories survive
    for c in ("users", "orders", "transactions", "cart_items", "tickets", "wallet_topups", "image_library", "image_assets", "product_image_files"):
        assert after[c] == S["before"][c], c
    print("catalogue reset:", r.json()["summary"])


def test_3_json_reimport_reuses_existing_images():
    from core import image_store
    calls = []

    async def no_network(url):
        calls.append(url)
        return None, "network disabled in test"
    image_store._download = no_network
    links = [r["source_url"] for r in DB.image_assets.find({"ok": True}, {"source_url": 1}).limit(20)]
    files = [f["_id"] for f in DB.product_image_files.find({}, {"_id": 1}).limit(20)]
    assert links and files
    prods = []
    loop = asyncio.new_event_loop()
    for i in range(40):
        p = {"id": f"iso-reimport-{i}", "name": f"Reimport {i}", "vendor_id": f"v{i % 4}", "price": 1, "stock": 1, "category": "Test",
             "image_url": links[i % len(links)], "images": [links[i % len(links)], f"/api/img/{files[i % len(files)]}"]}
        rep = loop.run_until_complete(image_store.persist_product_images(p))
        assert rep["failed"] == 0, rep
        prods.append(p)
    DB.products.insert_many([dict(p) for p in prods])
    assert calls == []                                       # nothing downloaded again
    assert DB.image_library.count_documents({}) == S["before"]["image_library"]
    for p in prods[:5]:
        assert requests.get(f"{API}/img/{p['image_url'].split('/')[-1]}", timeout=30).status_code == 200


def test_4_whole_app_reset_then_restore_from_file():
    pv = requests.get(f"{API}/admin/system/wipe-all/preview", headers=h(), timeout=60).json()
    print("wipe preview:", {k: pv[k] for k in ("photo_files", "photo_bytes", "library_records", "recoverable", "last_photo_backup")})
    assert pv["photo_files"] > 0 and pv["recoverable"] is False          # no photo backup in the isolated copy
    r = requests.post(f"{API}/admin/system/wipe-all", headers=h(), json={"danger_pin": PIN, "confirm_phrase": "RESET", "backup_downloaded": True}, timeout=180)
    assert r.status_code == 400 and "NOT in any photo backup" in r.text   # photo deletion must be confirmed
    assert DB.product_image_files.count_documents({}) == pv["photo_files"]
    r = requests.post(f"{API}/admin/system/wipe-all", headers=h(), json={"danger_pin": PIN, "confirm_phrase": "RESET", "backup_downloaded": True, "confirm_delete_photos": True}, timeout=180)
    assert r.status_code == 200, r.text
    hist = DB.reset_history.find_one({"kind": "whole_app"}, sort=[("at", -1)])
    assert hist["photos_deleted"] == pv["photo_files"] and hist["photos_recoverable"] is False
    c = counts()
    assert c["users"] == 1 and c["products"] == 0 and c["orders"] == 0 and c["image_library"] == 0 and c["product_image_files"] == 0
    assert DB.reset_history.count_documents({"kind": "whole_app"}) >= 1
    # session of the remaining super admin survives the wipe
    raw = S["file"]
    up = requests.post(f"{API}/admin/backup/restore-file/start", headers=h(), json={"size": len(raw)}, timeout=60).json()
    piece = 2 * 1024 * 1024
    for seq, i in enumerate(range(0, len(raw), piece)):
        rr = requests.post(f"{API}/admin/backup/restore-file/{up['upload_id']}/chunk", headers=h(),
                           json={"seq": seq, "data": base64.b64encode(raw[i:i + piece]).decode()}, timeout=120)
        assert rr.status_code == 200, rr.text
    ck = requests.post(f"{API}/admin/backup/restore-file/{up['upload_id']}/check", headers=h(), json={"password": PW}, timeout=180)
    assert ck.status_code == 200, ck.text
    st = poll(f"{API}/admin/backup/restore-file/{up['upload_id']}", lambda x: x.get("status") not in ("checking", "uploading", "assembling"))
    assert st["status"] == "checked", st
    ap = requests.post(f"{API}/admin/backup/restore-file/{up['upload_id']}/apply", headers=h(), json={"mode": "wipe", "password": PW, "danger_pin": PIN}, timeout=120)
    assert ap.status_code == 200, ap.text
    poll(f"{API}/admin/backup/restore-file/{up['upload_id']}", lambda x: x.get("status") not in ("applying",), timeout=280)
    c = counts()
    for k in ("users", "products", "orders", "transactions", "image_library", "image_assets", "shop_categories"):
        assert c[k] == S["before"][k], (k, c[k], S["before"][k])
    assert digest() == S["digest"]                           # every photo link byte-for-byte
    assert sorted(r["source_url"] for r in DB.image_assets.find({}, {"source_url": 1})) == S["urls"]
    print("restored:", c)
