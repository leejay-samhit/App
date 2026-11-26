# Iteration 138 — Vendor JSON Verification Gateway + durable import engine.
import base64
import json
import os
import sys
import time
import uuid

import pymongo
import pytest
import requests
from dotenv import dotenv_values

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, ".."))
ENV = dotenv_values(os.path.join(HERE, "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core.security import create_access_token, hash_password  # noqa: E402

API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
PW = "Gateway-i138!"
S = {}


def _user(role, name):
    uid = f"t138-{RUN}-{name}"
    sid = uuid.uuid4().hex
    MDB.users.insert_one({"id": uid, "email": f"{uid}@test.com", "name": name, "role": role,
                          "password_hash": hash_password(PW), "active_session_ids": [sid],
                          "referral_code": f"G{RUN}{name}".upper()[:16], "shop_name": f"Shop {name}",
                          **({"role": "user", "is_vendor": True, "vendor_status": "approved"} if role == "vendor" else
                             {"role": "admin", "admin_role": role})})
    return uid, {"Authorization": f"Bearer {create_access_token(uid, uid + '@test.com', 'user' if role == 'vendor' else 'admin', sid=sid)}"}


def products(n, prefix, price=100):
    return [{"catalogue_id": f"{prefix}-{i}", "name": f"Item {i}", "category": "Grocery",
             "description": "Fresh <b>organic</b> produce. " * 30, "pricing": {"selling_price": price + i % 7, "mrp": 500},
             "stock": 5} for i in range(n)]


def upload(h, doc, mode="merge"):
    raw = json.dumps(doc).encode() if not isinstance(doc, bytes) else doc
    r = requests.post(f"{API}/vendor/me/catalogue/jobs", headers=h, json={"size": len(raw), "mode": mode, "filename": "c.json"}, timeout=30)
    assert r.status_code == 200, r.text
    jid, piece = r.json()["job_id"], r.json()["piece_bytes"]
    for seq, i in enumerate(range(0, len(raw), piece)):
        rr = requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/piece", headers=h, timeout=60,
                           json={"seq": seq, "data": base64.b64encode(raw[i:i + piece]).decode()})
        assert rr.status_code == 200, rr.text
    assert requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/complete", headers=h, timeout=60).status_code == 200
    return jid


def wait(h, jid, until, tries=240):
    for _ in range(tries):
        j = requests.get(f"{API}/vendor/me/catalogue/jobs/{jid}", headers=h, timeout=30).json()
        if j.get("status") in until:
            return j
        time.sleep(2 if "status" in j else 15)   # back off on rate limiting
    raise AssertionError(j)


def decide(h, jid, action="approve", **kw):
    return requests.post(f"{API}/admin/catalogue/jobs/{jid}/decision", headers=h, timeout=30,
                         json={"action": action, "password": PW, **kw})


@pytest.fixture(scope="module", autouse=True)
def setup():
    S["vid"], S["vh"] = _user("vendor", "v1")
    S["v2id"], S["v2h"] = _user("vendor", "v2")
    S["a1"], S["a1h"] = _user("products_manager", "a1")
    S["a2"], S["a2h"] = _user("super_admin", "a2")
    MDB.products.insert_one({"id": f"other-{RUN}", "vendor_id": S["v2id"], "name": "Other vendor item", "price": 9})
    yield
    MDB.users.delete_many({"id": {"$regex": f"^t138-{RUN}"}})
    MDB.products.delete_many({"vendor_id": {"$in": [S["vid"], S["v2id"]]}})
    jobs = [j["id"] for j in MDB.catalogue_import_jobs.find({"vendor_id": {"$in": [S["vid"], S["v2id"]]}})]
    MDB.catalogue_upload_chunks.delete_many({"job_id": {"$in": jobs}})
    MDB.catalogue_versions.delete_many({"job_id": {"$in": jobs}})
    MDB.catalogue_import_jobs.delete_many({"id": {"$in": jobs}})


def test_merge_full_flow_10mb_and_unchanged_skip():
    doc = {"format": "slangcart.vendor-catalogue", "version": 2, "products": products(10000, f"m{RUN}")}
    raw = json.dumps(doc).encode()
    assert len(raw) > 10 * 1024 * 1024
    t0 = time.time()
    jid = upload(S["vh"], raw)
    t_up = time.time() - t0
    j = wait(S["vh"], jid, {"pending_admin_review", "validation_failed", "quarantined", "rejected"})
    assert j["status"] == "pending_admin_review", (j.get("findings"), j.get("risk"))
    assert j["structure_score"] == 100 and j["format"]["id"] == "slangcart.v2"
    assert j["counts"]["new"] == 10000
    # vendor cannot confirm before approval; other vendor can't even see it
    assert requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/confirm", headers=S["vh"], json={"sha256": j["sha256"], "mode": "merge"}).status_code == 409
    assert requests.get(f"{API}/vendor/me/catalogue/jobs/{jid}", headers=S["v2h"]).status_code == 404
    assert requests.get(f"{API}/admin/catalogue/jobs", headers=S["vh"]).status_code == 403
    assert decide(S["a1h"], jid, password="wrong").status_code == 401
    r = decide(S["a1h"], jid)
    assert r.status_code == 200 and r.json()["status"] == "pending_vendor_confirmation", r.text
    assert requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/confirm", headers=S["vh"], json={"sha256": "x", "mode": "merge"}).status_code == 409
    t1 = time.time()
    assert requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/confirm", headers=S["vh"], json={"sha256": j["sha256"], "mode": "merge"}).status_code == 200
    j = wait(S["vh"], jid, {"completed", "failed"}, tries=400)
    t_exec = time.time() - t1
    assert j["status"] == "completed", j.get("error")
    assert j["progress"]["created"] == 10000
    assert MDB.products.count_documents({"vendor_id": S["vid"]}) == 10000
    print(f"\nBENCH 10k/{len(raw)/1048576:.1f}MB upload {t_up:.1f}s verify {j['verify_timings']} exec {t_exec:.1f}s {j['execute_timings']}")
    # same file again → everything unchanged, nothing written
    doc["products"][0]["pricing"]["selling_price"] = 999
    jid2 = upload(S["vh"], doc)
    j2 = wait(S["vh"], jid2, {"pending_admin_review", "quarantined", "rejected", "validation_failed"})
    assert j2["counts"]["unchanged"] == 9999 and j2["counts"]["update"] == 1
    decide(S["a1h"], jid2)
    requests.post(f"{API}/vendor/me/catalogue/jobs/{jid2}/confirm", headers=S["vh"], json={"sha256": j2["sha256"], "mode": "merge"})
    j2 = wait(S["vh"], jid2, {"completed", "failed"})
    assert j2["progress"]["updated"] == 1 and j2["progress"]["unchanged"] == 9999
    assert MDB.products.find_one({"vendor_id": S["vid"], "catalogue_id": f"m{RUN}-0"})["price"] == 999


def test_replace_needs_two_admins_preserves_others_and_rolls_back():
    before = MDB.products.count_documents({"vendor_id": S["vid"]})
    doc = {"format": "slangcart.vendor-catalogue", "version": 2, "products": products(300, f"r{RUN}")}
    jid = upload(S["vh"], doc, mode="replace")
    j = wait(S["vh"], jid, {"pending_admin_review", "rejected", "quarantined", "validation_failed"})
    assert decide(S["a1h"], jid).json()["status"] == "pending_second_approval"
    assert decide(S["a1h"], jid).status_code == 403                      # same admin twice
    assert decide(S["a2h"], jid).json()["status"] == "pending_vendor_confirmation"
    requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/confirm", headers=S["vh"], json={"sha256": j["sha256"], "mode": "replace"})
    j = wait(S["vh"], jid, {"completed", "failed"})
    assert j["status"] == "completed", j.get("error")
    assert MDB.products.count_documents({"vendor_id": S["vid"]}) == 300
    assert MDB.products.find_one({"id": f"other-{RUN}"})                 # other vendor untouched
    r = requests.post(f"{API}/admin/catalogue/jobs/{jid}/rollback", headers=S["a2h"], json={"password": PW})
    assert r.status_code == 200, r.text
    assert MDB.products.count_documents({"vendor_id": S["vid"]}) == before


@pytest.mark.parametrize("doc,expect", [
    ({"items": [{"title": "x"}]}, "rejected"),                                               # unknown format
    (b'{"format": "slangcart.vendor-catalogue", "version": 2, "products": [', "rejected"),  # malformed
    ({"format": "slangcart.vendor-catalogue", "version": 2, "products": [
        {"name": "a", "pricing": {"selling_price": 1}, "$where": "1"}]}, "rejected"),           # operator key (critical)
    ({"format": "slangcart.vendor-catalogue", "version": 2, "products": [
        {"name": "a", "pricing": {"selling_price": 1}, "description": "<script>alert(1)</script>"}]}, "quarantined"),
    ({"format": "slangcart.vendor-catalogue", "version": 2, "products": [{"name": "a"}]}, "validation_failed"),
    ({"format": "slangcart.vendor-catalogue", "version": 2, "products": [{"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": {"j": {"k": {"l": {"m": 1}}}}}}}}}}}}}]}, "rejected"),
])
def test_bad_files_never_reach_approval(doc, expect):
    jid = upload(S["v2h"], doc)
    j = wait(S["v2h"], jid, {"pending_admin_review", "rejected", "quarantined", "validation_failed"})
    assert j["status"] == expect, (j["status"], j.get("findings"))
    assert decide(S["a1h"], jid).status_code == 409


def test_ownership_fields_are_ignored_and_vendor_is_caller():
    doc = {"format": "slangcart.vendor-catalogue", "version": 2,
           "products": [{"catalogue_id": f"own{RUN}", "name": "Mine", "vendor_id": S["v2id"], "pricing": {"selling_price": 5}}]}
    jid = upload(S["vh"], doc)
    j = wait(S["vh"], jid, {"pending_admin_review", "rejected", "quarantined", "validation_failed"})
    assert j["risk"]["counts"]["medium"] >= 1
    assert decide(S["a1h"], jid).status_code == 400                      # medium needs a note
    assert decide(S["a1h"], jid, reason="checked: ownership field ignored").status_code == 200
    requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/confirm", headers=S["vh"], json={"sha256": j["sha256"], "mode": "merge"})
    wait(S["vh"], jid, {"completed", "failed"})
    assert MDB.products.find_one({"catalogue_id": f"own{RUN}"})["vendor_id"] == S["vid"]


def test_supplier_format_registry_detects_and_converts():
    d = {"id": f"acme.v1.{RUN}", "name": "Acme feed", "supplier": "acme", "schema_version": 1, "items_path": "items",
         "root_signature": {"source": f"acme-{RUN}"}, "required_fields": ["title", "sale_price"],
         "mapping": {"name": "title", "pricing.selling_price": "sale_price", "catalogue_id": "sku"}}
    good = {"source": f"acme-{RUN}", "items": [{"title": "Soap", "sale_price": 30, "sku": f"ac{RUN}"}]}
    bad = {"source": f"acme-{RUN}", "items": [{"title": "Soap"}]}
    r = requests.post(f"{API}/admin/catalogue/formats", headers=S["a2h"], json={"definition": d, "valid_samples": [good], "invalid_samples": [bad]})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    jid = upload(S["vh"], good)
    j = wait(S["vh"], jid, {"pending_admin_review", "rejected", "quarantined", "validation_failed"})
    assert j["status"] == "pending_admin_review" and j["format"]["id"] == d["id"], j.get("findings")
    MDB.json_format_registry.delete_one({"id": d["id"]})


def test_worker_restart_resumes_from_checkpoint():
    doc = {"format": "slangcart.vendor-catalogue", "version": 2, "products": products(1200, f"c{RUN}")}
    jid = upload(S["vh"], doc)
    j = wait(S["vh"], jid, {"pending_admin_review"})
    decide(S["a1h"], jid)
    # simulate a crash after the first batch: job "processing" with an expired lease + checkpoint 500
    MDB.catalogue_import_jobs.update_one({"id": jid}, {"$set": {"status": "processing", "phase": "writing", "checkpoint": 500,
                                                                 "progress": {"processed": 500, "created": 0}, "lease_until": "2020-01-01",
                                                                 "confirmed_at": "x"}})
    j = wait(S["vh"], jid, {"completed", "failed"})
    assert j["status"] == "completed" and j["progress"]["created"] == 700        # resumed, earlier rows not redone


def test_vendor_list_works_and_hides_internals():
    r = requests.get(f"{API}/vendor/me/catalogue/jobs", headers=S["vh"], timeout=30)
    assert r.status_code == 200, r.text
    jobs = r.json()["jobs"]
    assert jobs and all(j["vendor_id"] == S["vid"] for j in jobs)
    assert not any(k in j for j in jobs for k in ("lease_owner", "change_set_hash", "approvals", "findings"))
