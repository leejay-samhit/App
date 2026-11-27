# Iteration 140 — catalogue stabilisation: Jio v1 file (22 products, base64 JPEG in image_url,
# empty images[]), format precedence, mapping semantics, reports with image/mapping sheets.
import io
import json
import time
import uuid

import pytest

import tests.test_iter139_supplier_formats as h  # reuse helpers (users, upload, wait)
from tests.test_iter139_supplier_formats import MDB, PW, b64, get, post, upload_job

RUN = uuid.uuid4().hex[:6]
S = {}


def jpeg_data_uri(seed: int, kb: int = 260) -> str:
    """A real JPEG whose base64 is larger than the old 200,000-character scanner limit."""
    import os
    from PIL import Image
    side = 700
    img = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
    b = io.BytesIO()
    img.save(b, "JPEG", quality=85)
    return "data:image/jpeg;base64," + __import__("base64").b64encode(b.getvalue()).decode()


def jio_file(n=22):
    prods = [{"name": f"Jio {RUN} plan ₹{199 + i}", "price": 199 + i, "description": f"{28 + i} days, 2GB/day",
              "stock": 100, "category": "Recharge", "brand": "Jio", "image_url": jpeg_data_uri(i), "images": []}
             for i in range(n)]
    return json.dumps({"format": "slangcart.vendor-catalogue", "version": 1, "products": prods}).encode()


@pytest.fixture(scope="module", autouse=True)
def setup():
    S["vid"], S["vh"] = h._user("vendor", f"j{RUN}")
    S["aid"], S["ah"] = h._user("super_admin", f"ja{RUN}")
    S["raw"] = jio_file()
    yield
    MDB.users.delete_many({"id": {"$in": [S["vid"], S["aid"]]}})
    MDB.products.delete_many({"vendor_id": S["vid"]})
    jobs = [j["id"] for j in MDB.catalogue_import_jobs.find({"vendor_id": S["vid"]})]
    MDB.catalogue_upload_chunks.delete_many({"job_id": {"$in": jobs}})
    MDB.product_import_records.delete_many({"job_id": {"$in": jobs}})
    MDB.catalogue_import_jobs.delete_many({"id": {"$in": jobs}})
    fids = [f["id"] for f in MDB.supplier_formats.find({"vendor_id": S["vid"]})]
    MDB.supplier_format_versions.delete_many({"format_id": {"$in": fids}})
    MDB.supplier_formats.delete_many({"id": {"$in": fids}})
    MDB.supplier_format_samples.delete_many({"uploaded_by": {"$in": [S["vid"], S["aid"]]}})


def _upload(raw, name):
    r = post(S["vh"], "/vendor/me/catalogue/jobs", {"size": len(raw), "mode": "merge", "filename": name})
    assert r.status_code == 200, r.text
    jid, piece = r.json()["job_id"], r.json()["piece_bytes"]
    for seq in range(0, (len(raw) + piece - 1) // piece):
        assert post(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/piece",
                    {"seq": seq, "data": b64(raw[seq * piece:(seq + 1) * piece])}).status_code == 200
    return jid, post(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/complete")


def _wait(jid, until):
    for _ in range(150):
        j = get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}").json()
        if j.get("status") in until:
            return j
        time.sleep(1.5 if "status" in j else 15)
    raise AssertionError(j)


def test_slangcart_file_cannot_become_supplier_format():
    r = post(S["vh"], "/vendor/me/supplier-formats/samples", {"filename": "jio.json", "data": b64(jio_file(3))})
    assert r.status_code == 400 and "Slangcart" in r.json()["detail"], r.text


def test_jio_file_verifies_and_imports_with_images():
    jid, r = _upload(S["raw"], "Jio Recharge plan's with images AP.json")
    assert r.status_code == 200, r.text
    j = _wait(jid, {"pending_admin_review", "validation_failed", "quarantined", "rejected"})
    assert j["status"] == "pending_admin_review", (j["status"], j.get("structure_score"), j.get("findings"), j.get("format"))
    assert j["format"]["id"] == "slangcart.v1" and j["counts"]["total"] == 22 and j["counts"]["valid"] == 22
    assert j["risk"]["level"] in ("info", "low"), j["risk"]
    S["jid"], S["sha"] = jid, j["sha256"]
    r = post(S["ah"], f"/admin/catalogue/jobs/{jid}/decision", {"action": "approve", "password": PW, "reason": "jio plans ok"})
    assert r.status_code == 200, r.text
    assert post(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/confirm", {"sha256": j["sha256"], "mode": "merge"}).status_code == 200
    j = _wait(jid, {"completed", "failed"})
    assert j["status"] == "completed" and j["progress"]["new"] == 22, (j.get("error"), j.get("progress"))
    prods = list(MDB.products.find({"vendor_id": S["vid"]}, {"_id": 0, "id": 1, "image_url": 1, "images": 1}))
    assert len(prods) == 22
    for p in prods:                                              # every cover stored permanently and served
        assert p["image_url"].startswith("/api/img/"), p["image_url"][:40]
        r = get({}, p["image_url"].replace("/api", "", 1))
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/") and len(r.content) > 1000


def test_same_file_again_is_flagged_and_creates_no_copies():
    jid, r = _upload(S["raw"], "copy.json")
    assert r.json()["duplicate_of"] == S["jid"]
    j = _wait(jid, {"pending_admin_review", "validation_failed", "quarantined", "rejected"})
    assert j["status"] == "pending_admin_review" and j["counts"]["unchanged"] == 22, j.get("counts")
    assert any(f["code"] == "duplicate_file" for f in j["findings"]), j["findings"]


def test_report_has_summary_images_and_mapping():
    import openpyxl
    r = get(S["vh"], f"/vendor/me/catalogue/jobs/{S['jid']}/report?format=xlsx")
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True)
    assert wb.sheetnames == ["Summary", "Products", "Images", "Mapping"], wb.sheetnames
    summary = {row[0]: row[1] for row in wb["Summary"].iter_rows(values_only=True) if row and row[0]}
    assert summary["Total records"] == 22 and summary["New products"] == 22
    rows = list(wb["Images"].iter_rows(values_only=True))
    assert len(rows) == 23 and all(r[3] == 1 and r[4] == 1 and r[5] == 0 for r in rows[1:]), rows[:3]
    assert len(list(wb["Products"].iter_rows(values_only=True))) == 23


def test_report_for_import_without_rows_explains_why():
    jid, _ = _upload(b'{"hello": "world"}', "unknown.json")
    j = _wait(jid, {"validation_failed", "quarantined", "rejected"})
    r = get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/report?format=csv")
    assert r.status_code == 200
    text = r.content.decode("utf-8-sig")
    assert "No product rows were processed" in text and "unknown_format" in text, text[:400]


def test_mapping_semantics():
    from core import supplier_formats as sf
    fields = [{"path": "specifications", "kind": "object"}, {"path": "variants.price_mode", "kind": "text"},
              {"path": "item_name", "kind": "text"}, {"path": "rate", "kind": "number"}, {"path": "sku_code", "kind": "text"}]
    sug = sf.suggest_mapping(fields)
    assert "supplier_sku" not in sug or sug["supplier_sku"]["source"] == "sku_code"
    assert sug.get("attributes", {}).get("source") != "variants.price_mode"
    with pytest.raises(sf.SupplierFileError):                    # object can't feed a text field
        sf.validate_mapping({"supplier_sku": "specifications", "name": "item_name", "selling_price": "rate"}, [],
                            [f["path"] for f in fields], {f["path"]: f["kind"] for f in fields})


def test_absolute_self_photo_links_do_not_loop_and_are_reported_missing():
    from core.image_store import canonical_ref
    key = "a" * 40 + ".jpg"
    assert canonical_ref(f"https://network-pay-1.emergent.host/api/img/{key}?w=360") == f"/api/img/{key}"
    doc = {"format": "slangcart.vendor-catalogue", "version": 1, "products": [
        {"name": f"Peeler {RUN}", "price": 15, "stock": 3, "category": "Kitchen", "catalogue_id": f"sc_{RUN}peeler01",
         "image_url": f"https://network-pay-1.emergent.host/api/img/{key}",
         "images": [f"https://network-pay-1.emergent.host/api/img/{'b' * 40}.jpg"]}]}
    jid, r = _upload(json.dumps(doc).encode(), "peeler.json")
    j = _wait(jid, {"pending_admin_review", "validation_failed", "quarantined", "rejected"})
    f = {x["code"]: x for x in j["findings"]}
    assert j["status"] == "pending_admin_review" and "photo_files_missing" in f and f["photo_files_missing"]["severity"] == "medium", j["findings"]
    assert post(S["ah"], f"/admin/catalogue/jobs/{jid}/decision", {"action": "approve", "password": PW, "reason": "photos re-uploaded later"}).status_code == 200
    assert post(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/confirm", {"sha256": j["sha256"], "mode": "merge"}).status_code == 200
    j = _wait(jid, {"completed", "failed"})
    p = MDB.products.find_one({"vendor_id": S["vid"], "catalogue_id": f"sc_{RUN}peeler01"})
    assert p["image_url"] == f"/api/img/{key}" and p.get("image_import_status") != "pending"   # no self-download loop
    rep = get(S["vh"], f"/vendor/me/catalogue/jobs/{jid}/report?format=json").json()
    img = rep["images"][0]
    assert img["Image references"] == 2 and img["Stored images"] == 0 and img["Failed images"] == 2 and "missing" in img["Failure reason"]
