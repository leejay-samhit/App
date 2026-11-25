# Iteration 134 — Vendor catalogue: schema registry, migrations, import/export,
# images, GST, inventory, isolation, performance. Uses the permanent Version 1
# fixture tests/fixtures/slangcart-catalogue-2026-11-03.json (Dal).
import base64
import concurrent.futures as cf
import copy
import io
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import pymongo
import pytest
import requests
from dotenv import dotenv_values

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, ".."))
ENV = dotenv_values(os.path.join(HERE, "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core.security import create_access_token  # noqa: E402
from core import catalogue as cat  # noqa: E402
from core.gst import pricing_block, public_pricing  # noqa: E402

API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
FIXTURE = json.load(open(os.path.join(HERE, "fixtures", "slangcart-catalogue-2026-11-03.json")))
S = {}


def mk(tag, vendor=True):
    uid = f"test-i134-{tag}-{RUN}"
    sid = uuid.uuid4().hex
    MDB.users.insert_one({
        "id": uid, "name": f"TEST i134 {tag}", "email": f"{uid}@test.com", "role": "user",
        "is_vendor": vendor, "vendor_status": "approved" if vendor else None,
        "shop_name": f"Shop {tag}", "referral_code": f"C{RUN}{tag}".upper(), "wallet_balance": 0.0,
        "is_blocked": False, "approval_status": "approved", "profile_complete": True,
        "active_session_ids": [sid], "created_at": datetime.now(timezone.utc).isoformat(),
    })
    return {"id": uid, "h": {"Authorization": f"Bearer {create_access_token(uid, uid + '@test.com', 'user', sid=sid)}"}}


def imp(u, products, version=1, fmt=cat.FORMAT, **kw):
    body = {"products": products, "mode": "merge", **kw}
    if version is not None:
        body["version"] = version
    if fmt is not None:
        body["format"] = fmt
    return requests.post(f"{API}/vendor/me/catalogue/import", headers=u["h"], json=body, timeout=60)


def export_all(u, version):
    out, offset = [], 0
    while True:
        d = requests.get(f"{API}/vendor/me/catalogue/export", headers=u["h"],
                         params={"offset": offset, "limit": 25, "version": version}, timeout=60).json()
        out += d["products"]
        if not d["has_more"]:
            return d, out
        offset += 25


def mine(u):
    return list(MDB.products.find({"vendor_id": u["id"]}, {"_id": 0}))


def jpeg(w=64, h=64):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 200)).save(b, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


@pytest.fixture(scope="module", autouse=True)
def setup():
    S["A"], S["B"], S["C"] = mk("va"), mk("vb"), mk("cust", vendor=False)
    S["snap_chunks"] = MDB.db_snapshot_chunks.estimated_document_count()
    yield
    ids = [S["A"]["id"], S["B"]["id"], S["C"]["id"]]
    pids = [p["id"] for p in MDB.products.find({"vendor_id": {"$in": ids}}, {"id": 1})]
    MDB.stock_movements.delete_many({"product_id": {"$in": pids}})
    MDB.products.delete_many({"vendor_id": {"$in": ids}})
    MDB.orders.delete_many({"user_id": {"$in": ids}})
    MDB.transactions.delete_many({"user_id": {"$in": ids}})
    MDB.users.delete_many({"id": {"$in": ids}})


# ───────── registry / detection ─────────
def test_registry_lists_v1_and_v2():
    r = requests.get(f"{API}/catalogue/schemas", headers=S["A"]["h"], timeout=20).json()
    assert r["format"] == "slangcart.vendor-catalogue" and r["current_version"] == 2
    assert set(map(int, r["versions"])) == {1, 2}


@pytest.mark.parametrize("fmt,ver,code", [
    ("acme.products", 1, "unknown_format"), (cat.FORMAT, 99, "unsupported_version"),
    (cat.FORMAT, "abc", "bad_version")])
def test_bad_header_rejected(fmt, ver, code):
    r = imp(S["A"], FIXTURE["products"], version=ver, fmt=fmt)
    assert r.status_code == 422 and r.json()["detail"]["code"] == code
    assert mine(S["A"]) == []


def test_customer_cannot_import_or_export():
    assert imp(S["C"], FIXTURE["products"]).status_code == 403
    assert requests.get(f"{API}/vendor/me/catalogue/export", headers=S["C"]["h"], timeout=20).status_code == 403


def test_chunk_size_limit():
    assert imp(S["A"], [FIXTURE["products"][0]] * 101).status_code == 413


# ───────── the Dal fixture (v1) ─────────
def test_validate_is_dry_run():
    r = requests.post(f"{API}/vendor/me/catalogue/validate", headers=S["A"]["h"],
                      json={"format": FIXTURE["format"], "version": FIXTURE["version"], "products": FIXTURE["products"]}, timeout=30)
    assert r.status_code == 200 and r.json()["valid"] == 1 and r.json()["migrations"] == ["v1→v2"]
    assert mine(S["A"]) == []


def test_import_dal_fixture_preserves_values_and_moves_image_out_of_db():
    r = imp(S["A"], FIXTURE["products"], version=FIXTURE["version"], fmt=FIXTURE["format"],
            restore_session="s1", first_chunk=True)
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["total"], d["created"], d["updated"], d["status"]) == (1, 1, 0, "complete")
    [p] = mine(S["A"])
    assert p["name"] == "Dal" and p["category"] == "Slangcart" and p["description"] == ""
    assert (p["price"], p["purchase_price"], p["selling_gst_pct"], p["purchase_gst_pct"]) == (100.0, 90.0, 18.0, 18.0)
    assert p["stock"] == 100 and p["cashback_pct"] == 0 and p["cashback_flat"] == 0
    assert p["variants"] == [] and p["spec_tabs"] == []
    assert p["is_published"] is False and p["vendor_id"] == S["A"]["id"]
    assert p["image_url"].startswith("/api/img/") and "base64" not in json.dumps(p)
    img = requests.get(f"{API}{p['image_url'][4:]}", timeout=20)
    assert img.status_code == 200 and img.headers["content-type"].startswith("image/")
    mv = MDB.stock_movements.find_one({"product_id": p["id"], "reason": "catalogue_import"})
    assert mv and mv["delta"] == 100
    S["dal"] = p


def test_reimport_same_v1_file_updates_not_duplicates():
    d = imp(S["A"], FIXTURE["products"], restore_session="s2").json()
    assert (d["created"], d["updated"]) == (0, 1)
    assert len(mine(S["A"])) == 1


def test_legacy_client_without_header_still_works():
    d = imp(S["A"], FIXTURE["products"], version=None, fmt=None).json()
    assert d["version"] == 1 and d["updated"] == 1 and len(mine(S["A"])) == 1


def test_gst_reference_calculation_dal():
    pb = pricing_block(S["dal"])
    sell, buy = pb["selling"], pb["purchase"]
    assert (sell["final_amount"], sell["base_amount"], sell["total_gst"]) == (100.0, 84.75, 15.25)
    assert round(sell["cgst_amount"] + sell["sgst_amount"], 2) == 15.25
    assert (buy["final_amount"], buy["base_amount"], buy["total_gst"]) == (90.0, 76.27, 13.73)
    assert round(buy["cgst_amount"] + buy["sgst_amount"], 2) == 13.73
    assert pb["profit_per_unit"] == 10.0 and pb["cashback"]["amount"] == 0.0
    assert pb["potential_stock_profit"] == 1000.0
    assert public_pricing(S["dal"])["selling"]["final_amount"] == 100.0   # customer pays card price
    assert "purchase" not in public_pricing(S["dal"])
    from routes.vendor_pos import _compute_totals
    t = _compute_totals([{"qty": 1, "price": 100, "gst_pct": 18, "cost": 90}], True, None, False)
    assert t["grand_total"] == 100.0 and t["subtotal"] == 84.75 and t["gst_total"] == 15.25


# ───────── export / round trip ─────────
def test_export_v2_roundtrip_and_stable_id():
    meta, recs = export_all(S["A"], 2)
    assert meta["version"] == 2 and "id" not in meta["vendor"]
    [r] = recs
    assert r["catalogue_id"].startswith("sc_") and r["pricing"]["selling_price"] == 100.0
    assert r["inventory"]["stock"] == 100 and r["pricing"]["tax_basis"] == "gst_inclusive"
    assert "vendor_id" not in json.dumps(r) and "purchase_price" in r["pricing"]
    d = imp(S["A"], recs, version=2, restore_session="s3").json()
    assert (d["created"], d["updated"], d["failed"]) == (0, 1, [])
    _, recs2 = export_all(S["A"], 2)
    assert recs2[0]["catalogue_id"] == r["catalogue_id"]
    S["v2"] = recs


def test_export_v1_roundtrip():
    meta, recs = export_all(S["A"], 1)
    assert meta["version"] == 1 and recs[0]["price"] == 100.0 and "id" not in recs[0]
    d = imp(S["A"], recs, version=1, restore_session="s4").json()
    assert (d["created"], d["updated"]) == (0, 1)


def test_default_export_is_v1_for_old_apps():
    d = requests.get(f"{API}/vendor/me/catalogue/export", headers=S["A"]["h"], timeout=20).json()
    assert d["version"] == 1


def test_duplicate_in_file_skipped():
    d = imp(S["A"], S["v2"] * 2, version=2, restore_session="s5").json()
    assert d["updated"] == 1 and d["skipped_duplicates"] == 1


# ───────── validation ─────────
def test_record_level_validation_partial_import():
    base = copy.deepcopy(FIXTURE["products"][0]); base.pop("image_url"); base.pop("images")
    good = dict(base, name=f"Good {RUN}")
    bad = [dict(base, name="P1", price="abc"), dict(base, name="P2", price=-5), dict(base, name="P3", price=0),
           dict(base, name="G1", selling_gst_pct=150), dict(base, name="S1", stock=-3),
           dict(base, name="S2", stock=2.5), dict(base, name=""), "not-an-object",
           dict(base, name="CB", cashback_flat=500)]
    d = imp(S["A"], [good] + bad, restore_session="s6").json()
    assert d["created"] == 1 and len(d["failed"]) == len(bad) and d["status"] == "partial"
    errs = " ".join(e for f in d["failed"] for e in f["errors"])
    for frag in ("must be a number", "greater than 0", "at most 100", "at least 0", "whole number",
                 "name is required", "not an object", "cannot exceed"):
        assert frag in errs, frag


def test_missing_optionals_defaults_unknown_and_protected_fields():
    rec = {"name": f"Minimal {RUN}", "price": 50, "colour_family": "red", "is_published": True,
           "vendor_id": S["B"]["id"], "id": "hijack", "brand": "Acme"}
    d = imp(S["A"], [rec], restore_session="s7").json()
    assert d["created"] == 1
    p = MDB.products.find_one({"vendor_id": S["A"]["id"], "name": f"Minimal {RUN}"})
    assert p["stock"] == 0 and p["is_published"] is False and p["id"] != "hijack" and p["brand"] == "Acme"
    assert p["catalogue_extensions"] == {"colour_family": "red"}
    w = " ".join(x for item in d["warnings"] for x in item["warnings"])
    assert "protected field 'vendor_id' ignored" in w and "stock missing" in w
    # extensions survive export v2 → import
    _, recs = export_all(S["A"], 2)
    r = next(x for x in recs if x["name"] == f"Minimal {RUN}")
    assert r["extensions"] == {"colour_family": "red"}


def test_v2_renamed_and_type_changes_detected():
    rec = {"name": f"V2 {RUN}", "pricing": {"selling_price": "120", "selling_gst_pct": 5},
           "inventory": {"stock": 7}, "media": {"images": "not-a-list"}}
    d = imp(S["A"], [rec], version=2, restore_session="s8").json()
    assert d["failed"] and "images must be a list" in d["failed"][0]["errors"]
    rec["media"] = {}
    d = imp(S["A"], [rec], version=2, restore_session="s9").json()
    assert d["created"] == 1
    assert any("read as 120" in w for it in d["warnings"] for w in it["warnings"])


# ───────── images ─────────
@pytest.mark.parametrize("src,reason", [
    ("data:image/jpeg;base64,@@@notbase64", "not valid base64"),
    ("data:image/svg+xml;base64," + base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'>" + b" " * 200 + b"</svg>").decode(), "unsupported image type"),
    ("data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(400)).decode(), "corrupted"),
    ("data:image/jpeg;base64," + base64.b64encode(b"x" * (6 * 1024 * 1024)).decode(), "larger than 5 MB"),
    (None, "16"),
])
def test_bad_images_dropped_product_kept(src, reason):
    if src is None:
        src = jpeg(4, 4)
    name = f"Img {reason[:6]} {RUN}"
    d = imp(S["A"], [{"name": name, "price": 10, "images": [src]}], restore_session=f"i-{reason[:4]}").json()
    assert d["created"] == 1
    assert any(reason in w for it in d["warnings"] for w in it["warnings"]), d["warnings"]
    p = MDB.products.find_one({"vendor_id": S["A"]["id"], "name": name})
    assert not p.get("images") and not p.get("image_url")


def test_same_photo_stored_once_and_replacement():
    src = jpeg(80, 80)
    imp(S["A"], [{"name": f"Dup1 {RUN}", "price": 10, "images": [src]},
                 {"name": f"Dup2 {RUN}", "price": 10, "images": [src]}], restore_session="d1")
    a = MDB.products.find_one({"name": f"Dup1 {RUN}"}); b = MDB.products.find_one({"name": f"Dup2 {RUN}"})
    assert a["image_url"] == b["image_url"]
    imp(S["A"], [{"name": f"Dup1 {RUN}", "price": 10, "images": [jpeg(90, 90)]}], restore_session="d2")
    a2 = MDB.products.find_one({"name": f"Dup1 {RUN}"})
    assert a2["image_url"] != a["image_url"] and len(a2["images"]) == 1


# ───────── isolation ─────────
def test_vendor_isolation():
    _, recs_b = export_all(S["B"], 2)
    assert recs_b == []
    d = imp(S["B"], S["v2"], version=2, restore_session="b1").json()
    assert d["created"] == 1                                      # B gets its own copy
    assert MDB.products.find_one({"id": S["dal"]["id"]})["vendor_id"] == S["A"]["id"]
    pid = S["dal"]["id"]
    assert requests.patch(f"{API}/vendor/me/products/{pid}", headers=S["B"]["h"], json={"price": 1}, timeout=20).status_code in (403, 404)
    assert requests.delete(f"{API}/vendor/me/products/{pid}", headers=S["B"]["h"], timeout=20).status_code in (403, 404)
    assert MDB.products.find_one({"id": pid})["price"] == 100.0
    mv = requests.get(f"{API}/vendor/me/stock-movements", headers=S["B"]["h"], params={"product_id": pid}, timeout=20).json()
    assert mv["movements"] == []


# ───────── inventory ─────────
def test_cancel_restores_stock_once_and_refunds_once():
    pid = S["dal"]["id"]
    MDB.products.update_one({"id": pid}, {"$inc": {"stock": -2}})
    before = MDB.products.find_one({"id": pid})["stock"]
    oid = f"o-{RUN}"
    MDB.users.update_one({"id": S["C"]["id"]}, {"$set": {"wallet_balance": 0.0}})
    MDB.orders.insert_one({"id": oid, "user_id": S["C"]["id"], "status": "placed", "paid_via": "wallet",
                           "total": 200.0, "items": [{"product_id": pid, "quantity": 2, "price": 100.0}],
                           "created_at": datetime.now(timezone.utc).isoformat()})
    with cf.ThreadPoolExecutor(5) as ex:
        codes = list(ex.map(lambda _: requests.post(f"{API}/orders/{oid}/cancel", headers=S["C"]["h"], timeout=30).status_code, range(5)))
    assert codes.count(200) == 1, codes
    assert MDB.users.find_one({"id": S["C"]["id"]})["wallet_balance"] == 200.0
    assert MDB.products.find_one({"id": pid})["stock"] == before + 2
    assert MDB.stock_movements.count_documents({"product_id": pid, "reason": "order_cancelled", "ref": oid}) == 1


def test_concurrent_stock_decrement_never_negative():
    pid = S["dal"]["id"]
    MDB.products.update_one({"id": pid}, {"$set": {"stock": 3}})
    def take(_):
        return MDB.products.update_one({"id": pid, "stock": {"$gte": 1}}, {"$inc": {"stock": -1}}).modified_count
    with cf.ThreadPoolExecutor(10) as ex:
        n = sum(ex.map(take, range(10)))
    assert n == 3 and MDB.products.find_one({"id": pid})["stock"] == 0


# ───────── backup separation + performance ─────────
def test_catalogue_import_does_not_touch_backups():
    assert MDB.db_snapshot_chunks.estimated_document_count() == S["snap_chunks"]


def test_perf_5000_records_migrate_and_validate():
    rec = {k: v for k, v in FIXTURE["products"][0].items() if k not in ("image_url", "images")}
    t0 = time.perf_counter()
    for i in range(5000):
        r = cat.to_internal(dict(rec, name=f"Item {i}"), 1)
        assert not r["errors"]
    dt = time.perf_counter() - t0
    print(f"\nPERF to_internal 5000 records: {dt:.2f}s")
    assert dt < 10


def test_perf_import_1000_products_via_api():
    rec = {k: v for k, v in FIXTURE["products"][0].items() if k not in ("image_url", "images")}
    u = S["B"]
    t0 = time.perf_counter()
    for c in range(40):
        chunk = [dict(rec, name=f"Bulk {c}-{i} {RUN}") for i in range(25)]
        assert imp(u, chunk, restore_session="bulk").json()["created"] == 25
    t_imp = time.perf_counter() - t0
    t0 = time.perf_counter()
    meta, recs = export_all(u, 2)
    t_exp = time.perf_counter() - t0
    print(f"\nPERF import 1000 products (40×25): {t_imp:.1f}s · export {len(recs)}: {t_exp:.1f}s")
    assert len(recs) == meta["total"] == 1001
    assert len({r["catalogue_id"] for r in recs}) == len(recs)
    d = imp(u, recs[:25], version=2, restore_session="bulk2").json()
    assert d["created"] == 0 and d["updated"] == 25


def test_export_links_absolute_and_same_server_reimport_keeps_ref():
    _, recs = export_all(S["A"], 2)
    r = next(x for x in recs if x["name"] == "Dal")
    assert r["media"]["cover"].startswith("http") and "/api/img/" in r["media"]["cover"]
    imp(S["A"], [r], version=2, restore_session="abs1")
    p = MDB.products.find_one({"id": S["dal"]["id"]})
    assert p["image_url"].startswith("/api/img/")


def test_validate_predicts_name_match_for_v1_files():
    r = requests.post(f"{API}/vendor/me/catalogue/validate", headers=S["A"]["h"],
                      json={"format": FIXTURE["format"], "version": 1, "products": FIXTURE["products"]}, timeout=30).json()
    assert r["will_update"] == 1
