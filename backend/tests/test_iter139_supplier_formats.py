# Iteration 139 — Supplier Format Setup, CSV/Excel/JSON detection, moderation, import reports.
import base64
import csv
import io
import json
import os
import sys
import time
import uuid
import zipfile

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
PW = "Formats-i139!"
S = {}


def _user(role, name, approved=True):
    uid = f"t139-{RUN}-{name}"
    sid = uuid.uuid4().hex
    MDB.users.insert_one({"id": uid, "email": f"{uid}@test.com", "name": name, "password_hash": hash_password(PW),
                          "active_session_ids": [sid], "referral_code": f"F{RUN}{name}".upper()[:16], "shop_name": f"Shop {name}",
                          **({"role": "user", "is_vendor": True, "vendor_status": "approved" if approved else "pending"}
                             if role == "vendor" else {"role": "admin", "admin_role": role})})
    return uid, {"Authorization": f"Bearer {create_access_token(uid, uid + '@test.com', 'user' if role == 'vendor' else 'admin', sid=sid)}"}


def csv_bytes(rows, header=("Item Code", "Product Name", "SKU", "Selling Price", "MRP", "Qty", "Brand")):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow(r)
    return buf.getvalue().encode()


def xlsx_bytes(rows, header):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def b64(b):
    return base64.b64encode(b).decode()


def post(h, path, body=None):
    return requests.post(f"{API}{path}", headers=h, json=body or {}, timeout=60)


def get(h, path):
    return requests.get(f"{API}{path}", headers=h, timeout=60)


def upload_job(h, raw, name, mode="merge"):
    r = post(h, "/vendor/me/catalogue/jobs", {"size": len(raw), "mode": mode, "filename": name})
    assert r.status_code == 200, r.text
    jid = r.json()["job_id"]
    assert post(h, f"/vendor/me/catalogue/jobs/{jid}/piece", {"seq": 0, "data": b64(raw)}).status_code == 200
    return jid, post(h, f"/vendor/me/catalogue/jobs/{jid}/complete")


def wait(h, jid, until, tries=120):
    for _ in range(tries):
        j = get(h, f"/vendor/me/catalogue/jobs/{jid}").json()
        if j.get("status") in until:
            return j
        time.sleep(1.5 if "status" in j else 15)
    raise AssertionError(j)


def run_import(raw, name, expect_format=None):
    jid, r = upload_job(S["vh"], raw, name)
    assert r.status_code == 200, r.text
    j = wait(S["vh"], jid, {"pending_admin_review", "validation_failed", "quarantined", "rejected"})
    assert j["status"] == "pending_admin_review", (j.get("findings"), j.get("risk"), j.get("format"))
    if expect_format:
        assert j["format"]["id"] == expect_format
    r = post(S["ah"], f"/admin/catalogue/jobs/{jid}/decision", {"action": "approve", "password": PW, "reason": "checked sample rows ok"})
    assert r.status_code == 200, r.text
    assert post(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/confirm", {"sha256": j["sha256"], "mode": "merge"}).status_code == 200
    j = wait(S["vh"], jid, {"completed", "failed"})
    assert j["status"] == "completed", j.get("error")
    return jid, j


ROWS = [("A1", "Basmati Rice 5kg", "SKU-1", "450", "500", "10", "Daawat"),
        ("A2", "Toor Dal 1kg", "SKU-2", "160", "180", "20", "Tata"),
        ("A3", "=HYPERLINK(\"http://x\")", "SKU-3", "99", "120", "5", "X"),
        ("A1", "Basmati Rice 5kg (repeat)", "SKU-1", "450", "500", "10", "Daawat"),   # duplicate row
        ("A5", "Broken price", "SKU-5", "abc", "100", "3", "Y"),                       # invalid price
        ("A6", "replica watch deluxe", "SKU-6", "999", "1500", "2", "Z"),              # flagged keyword
        ("A7", "Tiger skin rug", "SKU-7", "5000", "9000", "1", "Z")]                   # rejected keyword


@pytest.fixture(scope="module", autouse=True)
def setup():
    S["vid"], S["vh"] = _user("vendor", "v1")
    S["v2id"], S["v2h"] = _user("vendor", "v2")
    S["uid"], S["uh"] = _user("vendor", "pending", approved=False)
    S["aid"], S["ah"] = _user("super_admin", "a1")
    S["pid"], S["ph"] = _user("products_manager", "a2")
    S["rules"] = []
    for value, action in ((f"replica{RUN}", "flag"), (f"tiger skin{RUN}", "reject")):
        r = post(S["ah"], "/admin/moderation/rules", {"kind": "keyword", "value": value, "action": action})
        assert r.status_code == 200, r.text
        S["rules"].append(r.json()["id"])
    yield
    ids = [S[k] for k in ("vid", "v2id", "uid")]
    MDB.users.delete_many({"id": {"$regex": f"^t139-{RUN}"}})
    MDB.products.delete_many({"vendor_id": {"$in": ids}})
    jobs = [j["id"] for j in MDB.catalogue_import_jobs.find({"vendor_id": {"$in": ids}})]
    MDB.catalogue_upload_chunks.delete_many({"job_id": {"$in": jobs}})
    MDB.product_import_records.delete_many({"job_id": {"$in": jobs}})
    MDB.catalogue_import_jobs.delete_many({"id": {"$in": jobs}})
    fids = [f["id"] for f in MDB.supplier_formats.find({"vendor_id": {"$in": ids + [None]}, "supplier_name": {"$regex": RUN}})]
    MDB.supplier_format_versions.delete_many({"format_id": {"$in": fids}})
    MDB.supplier_formats.delete_many({"id": {"$in": fids}})
    MDB.supplier_format_samples.delete_many({"uploaded_by": {"$regex": f"^t139-{RUN}"}})
    MDB.moderation_rules.delete_many({"id": {"$in": S["rules"]}})


def _rows():
    return [tuple(c.replace("replica", f"replica{RUN}").replace("Tiger skin", f"Tiger skin{RUN}") for c in r) for r in ROWS]


def test_unapproved_vendor_blocked_and_admin_only_routes():
    r = post(S["uh"], "/vendor/me/supplier-formats/samples", {"filename": "a.csv", "data": b64(csv_bytes(ROWS))})
    assert r.status_code == 403 and "available only to approved vendors" in r.json()["detail"]
    assert get(S["vh"], "/admin/supplier-formats").status_code == 403
    assert post(S["vh"], "/admin/moderation/rules", {"kind": "keyword", "value": "x1", "action": "flag"}).status_code == 403


def test_bad_files_rejected():
    cases = {"empty.csv": b"", "bin.csv": b"\x00\x01\x02binary", "old.xls": b"\xd0\xcf\x11\xe0" + b"0" * 100,
             "bad.json": b'{"products": [ {"name": ', "exe.json": b"MZ\x90\x00" + b"0" * 50}
    for name, data in cases.items():
        r = post(S["vh"], "/vendor/me/supplier-formats/samples", {"filename": name, "data": b64(data)})
        assert r.status_code == 400, (name, r.status_code, r.text)
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w") as z:
        z.writestr("xl/workbook.xml", "<x/>")
        z.writestr("xl/vbaProject.bin", "macro")
    r = post(S["vh"], "/vendor/me/supplier-formats/samples", {"filename": "m.xlsx", "data": b64(zb.getvalue())})
    assert r.status_code == 400 and "macro" in r.json()["detail"].lower()
    # renamed file: CSV content with .xlsx name is detected as CSV by content
    r = post(S["vh"], "/vendor/me/supplier-formats/samples", {"filename": "lie.xlsx", "data": b64(csv_bytes(ROWS))})
    assert r.status_code == 200 and r.json()["file_type"] == "csv"


def test_detection_suggestions_json_nested_and_xlsx():
    doc = {"supplier": "acme", "items": [{"meta": {"code": "P1"}, "title": "Soap", "pricing": {"price": 30, "mrp": 35},
                                          "qty": 4, "barcode": "8901"}] * 3}
    r = post(S["vh"], "/vendor/me/supplier-formats/samples", {"filename": "n.json", "data": b64(json.dumps(doc).encode())})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["file_type"] == "json" and d["items_path"] == "items"
    sug = d["suggestions"]
    assert sug["name"]["source"] == "title" and sug["selling_price"]["source"] == "pricing.price"
    assert sug["mrp"]["source"] == "pricing.mrp" and sug["stock"]["source"] == "qty" and sug["barcode"]["source"] == "barcode"
    r = post(S["vh"], "/vendor/me/supplier-formats/samples",
             {"filename": "x.xlsx", "data": b64(xlsx_bytes(ROWS[:2], ("Code", "Item Name", "SKU", "Price", "MRP", "Stock", "Brand")))})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["file_type"] == "xlsx" and d["total_rows"] == 2
    assert d["suggestions"]["name"]["source"] == "Item Name" and d["suggestions"]["selling_price"]["source"] == "Price"


def _mapping():
    return {"supplier_product_id": "Item Code", "name": "Product Name", "supplier_sku": "SKU", "selling_price": "Selling Price",
            "mrp": "MRP", "stock": "Qty", "brand": "Brand"}


def test_format_lifecycle_and_permissions():
    r = post(S["vh"], "/vendor/me/supplier-formats/samples", {"filename": "s.csv", "data": b64(csv_bytes(ROWS[:3]))})
    sid = r.json()["id"]
    sug = r.json()["suggestions"]
    assert sug["supplier_sku"]["source"] == "SKU" and sug["stock"]["source"] == "Qty"
    bad = post(S["vh"], "/vendor/me/supplier-formats", {"sample_id": sid, "supplier_name": f"Metro {RUN}", "format_name": "Daily",
                                                       "mapping": {"name": "Product Name"}})
    assert bad.status_code == 400                                              # selling price missing
    r = post(S["vh"], "/vendor/me/supplier-formats", {"sample_id": sid, "supplier_name": f"Metro {RUN}", "format_name": "Daily",
                                                     "mapping": _mapping(), "mandatory": ["supplier_sku"]})
    assert r.status_code == 200, r.text
    fid = r.json()["format"]["id"]
    S["fid"] = fid
    assert post(S["vh"], "/vendor/me/supplier-formats", {"sample_id": sid, "supplier_name": f"Metro {RUN}", "format_name": "Daily",
                                                        "mapping": _mapping()}).status_code == 409   # duplicate format
    assert post(S["vh"], f"/vendor/me/supplier-formats/{fid}/versions/1/submit").status_code == 409     # untested
    assert get(S["v2h"], f"/vendor/me/supplier-formats/{fid}").status_code == 404                       # other vendor
    rep = post(S["vh"], f"/vendor/me/supplier-formats/{fid}/versions/1/test").json()["report"]
    assert rep["passed"] and rep["detected_as_self"], rep
    assert post(S["vh"], f"/vendor/me/supplier-formats/{fid}/versions/1/submit").status_code == 200
    assert post(S["vh"], f"/admin/supplier-formats/{fid}/decision", {"action": "approve", "version": 1}).status_code == 403
    assert post(S["ah"], f"/admin/supplier-formats/{fid}/decision", {"action": "reject", "version": 1}).status_code == 400   # reason
    r = post(S["ah"], f"/admin/supplier-formats/{fid}/decision", {"action": "approve", "version": 1})
    assert r.status_code == 200, r.text
    assert r.json()["active_version"] == 1 and r.json()["status"] == "approved"
    detail = get(S["ph"], f"/admin/supplier-formats/{fid}").json()
    assert detail["vendor"]["id"] == S["vid"] and detail["samples"]["1"]["file_type"] == "csv"


def test_csv_import_classification_and_reports():
    raw = csv_bytes(_rows())
    jid, j = run_import(raw, "daily.csv", expect_format=f"{S['fid']}@v1")
    S["jid1"] = jid
    p = j["progress"]
    assert (p["new"], p["duplicate"], p["rejected"], p["pending_review"]) == (3, 1, 2, 1), p
    recs = {r["index"]: r for r in get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/records?limit=50").json()["records"]}
    assert recs[3]["status"] == "duplicate" and recs[4]["status"] == "rejected" and "not a number" in recs[4]["validation_error"]
    assert recs[4]["name"] == "Broken price" and recs[4]["supplier_sku"] == "SKU-5"     # rejected rows keep identity
    assert recs[5]["status"] == "pending_review" and recs[5]["moderation_status"] == "flagged"
    assert recs[6]["status"] == "rejected" and recs[6]["rejection_reason"] == "moderation"
    flagged = MDB.products.find_one({"id": recs[5]["product_id"]})
    assert flagged["review_status"] == "pending" and flagged["is_published"] is False
    # reports: CSV (formula-safe), XLSX, JSON; ownership enforced
    c = get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/report?format=csv")
    assert c.status_code == 200
    rows = list(csv.reader(io.StringIO(c.content.decode("utf-8-sig"))))
    assert rows[0][0] == "Import ID" and len(rows) == 8
    assert any(r[4].startswith("'=HYPERLINK") for r in rows[1:])
    assert {r[5] for r in rows[1:]} == {"NEW", "DUPLICATE", "REJECTED", "PENDING REVIEW"}
    new_row = next(r for r in rows[1:] if r[5] == "NEW")
    assert new_row[6] == "" and new_row[8] == ""                                # previous values blank for new
    x = get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/report?format=xlsx")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    js_ = get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/report?format=json").json()
    assert len(js_["records"]) == 7
    assert get(S["v2h"], f"/vendor/me/catalogue/jobs/{jid}/report?format=csv").status_code == 404
    assert get(S["ah"], f"/admin/catalogue/jobs/{jid}/report?format=csv").status_code == 200
    assert get(S["vh"], f"/admin/catalogue/jobs/{jid}/report?format=csv").status_code == 403


def test_reimport_updates_unchanged_and_version_protection():
    rows = _rows()
    rows[1] = ("A2", "Toor Dal 1kg", "SKU-2", "170", "180", "", "Tata")        # price change, empty stock must not overwrite
    # create v2 (pending) — v1 must keep working meanwhile
    sid = post(S["vh"], "/vendor/me/supplier-formats/samples", {"filename": "s2.csv", "data": b64(csv_bytes(ROWS[:3]))}).json()["id"]
    m = _mapping() | {"brand": ""}
    r = post(S["vh"], f"/vendor/me/supplier-formats/{S['fid']}/versions", {"sample_id": sid, "mapping": m})
    assert r.status_code == 200, r.text
    jid, j = run_import(csv_bytes(rows), "daily2.csv", expect_format=f"{S['fid']}@v1")
    S["jid2"] = jid
    p = j["progress"]
    assert p["updated"] == 1 and p["unchanged"] == 3 and p["duplicate"] == 1 and p.get("new", 0) == 0, p
    upd = next(r for r in get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/records?status=updated").json()["records"])
    assert upd["prev_price"] == 160 and upd["new_price"] == 170 and upd["changed_fields"] == ["price"] or "price" in upd["changed_fields"]
    prod = MDB.products.find_one({"id": upd["product_id"]})
    assert prod["stock"] == 20                                                  # empty cell did not wipe stock
    # approve v2 → v1 superseded; v1-bound history stays
    assert post(S["vh"], f"/vendor/me/supplier-formats/{S['fid']}/versions/2/test").json()["report"]["passed"]
    assert post(S["vh"], f"/vendor/me/supplier-formats/{S['fid']}/versions/2/submit").status_code == 200
    r = post(S["ah"], f"/admin/supplier-formats/{S['fid']}/decision", {"action": "approve", "version": 2})
    assert r.json()["active_version"] == 2 and {v["version"]: v["status"] for v in r.json()["versions"]}[1] == "superseded"


def test_merge_rollback_and_admin_history():
    r = post(S["ah"], f"/admin/catalogue/jobs/{S['jid2']}/rollback", {"password": PW})
    assert r.status_code == 200 and r.json()["restored"] == 1, r.text
    upd = next(r for r in get(S["vh"], f"/vendor/me/catalogue/jobs/{S['jid2']}/records?status=updated").json()["records"])
    assert MDB.products.find_one({"id": upd["product_id"]})["price"] == 160
    h = get(S["ph"], f"/admin/catalogue/history?vendor={S['vid']}").json()
    assert h["total"] >= 2 and all(j["vendor_id"] == S["vid"] for j in h["jobs"])
    assert any(j["downloads"] >= 3 for j in h["jobs"])
    h = get(S["ph"], f"/admin/catalogue/history?product_id={upd['product_id']}").json()
    assert {j["id"] for j in h["jobs"]} >= {S["jid1"], S["jid2"]}
    h = get(S["ph"], "/admin/catalogue/history?moderation=flagged&vendor=" + S["vid"]).json()
    assert S["jid1"] in {j["id"] for j in h["jobs"]}


def test_suspend_blocks_detection_and_csv_without_format_rejected():
    r = post(S["ah"], f"/admin/supplier-formats/{S['fid']}/decision", {"action": "suspend", "reason": "supplier changed columns"})
    assert r.json()["status"] == "suspended"
    jid, r = upload_job(S["vh"], csv_bytes(_rows()), "daily3.csv")
    j = wait(S["vh"], jid, {"pending_admin_review", "validation_failed", "quarantined", "rejected"})
    assert j["status"] != "pending_admin_review" and any(f["code"] == "unknown_format" for f in j["findings"])
    assert post(S["ah"], f"/admin/supplier-formats/{S['fid']}/decision", {"action": "reactivate"}).json()["status"] == "approved"


def test_single_product_moderation():
    r = post(S["vh"], "/vendor/me/products", {"name": f"Tiger skin{RUN} coat", "price": 10, "stock": 1, "category": "Fashion", "image_url": "https://example.com/a.jpg"})
    assert r.status_code == 400, r.text
    r = post(S["vh"], "/vendor/me/products", {"name": f"Replica{RUN} bag", "price": 10, "stock": 1, "category": "Fashion", "image_url": "https://example.com/a.jpg"})
    assert r.status_code in (200, 201), r.text
    p = MDB.products.find_one({"vendor_id": S["vid"], "name": f"Replica{RUN} bag"})
    assert p["review_status"] == "pending" and p["review_reason"].startswith("moderation")


def test_bench_large_csv_and_xlsx():
    """Performance evidence: 20,000-row CSV and 5,000-row Excel through the full gateway."""
    for name, n, maker in (("big.csv", 20000, lambda rows: csv_bytes(rows)),
                           ("big.xlsx", 5000, lambda rows: xlsx_bytes(rows, ("Item Code", "Product Name", "SKU", "Selling Price", "MRP", "Qty", "Brand")))):
        fmt_id = S["fid"] + "@v2"
        if name.endswith(".xlsx"):                                 # Excel needs its own (xlsx) format
            hdr = ("Item Code", "Product Name", "SKU", "Selling Price", "MRP", "Qty", "Brand")
            sid = post(S["vh"], "/vendor/me/supplier-formats/samples", {"filename": "x.xlsx", "data": b64(xlsx_bytes(ROWS[:2], hdr))}).json()["id"]
            f = post(S["vh"], "/vendor/me/supplier-formats", {"sample_id": sid, "supplier_name": f"Metro {RUN}", "format_name": "Excel",
                                                             "mapping": _mapping()}).json()["format"]["id"]
            assert post(S["vh"], f"/vendor/me/supplier-formats/{f}/versions/1/test").json()["report"]["passed"]
            assert post(S["vh"], f"/vendor/me/supplier-formats/{f}/versions/1/submit").status_code == 200
            assert post(S["ph"], f"/admin/supplier-formats/{f}/decision", {"action": "approve", "version": 1}).status_code == 200
            fmt_id = f + "@v1"
        rows = [(f"B{name[-4:]}{i}", f"Bulk item {i}", f"BSKU-{name[-4:]}-{i}", str(100 + i % 50), "200", str(i % 30), "Bulk") for i in range(n)]
        raw = maker(rows)
        t0 = time.time()
        jid, j = run_import(raw, name, expect_format=fmt_id)
        total = time.time() - t0
        assert j["progress"]["new"] == n, j["progress"]
        print(f"\nBENCH {name}: {n} rows {len(raw) / 1048576:.1f} MB verify {j['verify_timings']['total_s']}s "
              f"execute {j['execute_timings']['execute_s']}s end-to-end (incl. approval+polling) {total:.1f}s")
        r = get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/report?format=xlsx")
        assert r.status_code == 200 and r.content[:2] == b"PK"


def test_suggestion_passes():
    from core import supplier_formats as sf
    f = [{"path": p, "kind": k} for p, k in (("Barcode", "text"), ("MRP Rs", "number"), ("Item Code", "text"), ("Name", "text"))]
    sug = sf.suggest_mapping(f)
    assert sug["barcode"]["source"] == "Barcode" and sug["supplier_product_id"]["source"] == "Item Code"
    assert sug["mrp"]["source"] == "MRP Rs" and not sug["mrp"]["confirmed"]
