# Iter141 UI test setup/cleanup: synthetic vendor+super_admin, approved format with image column, one completed import.
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import test_iter139_supplier_formats as t  # noqa: E402

STATE = "/tmp/ui141_state.json"
HDR = ("Item Code", "Product Name", "SKU", "Selling Price", "MRP", "Qty", "Image")
IMG = "https://images.unsplash.com/photo-1586201375761-83865001e31c?w=200"
ROWS = [("U1", "TEST_Basmati Rice 5kg", f"USKU-{t.RUN}-1", "450", "500", "10", IMG),
        ("U2", "TEST_Toor Dal 1kg", f"USKU-{t.RUN}-2", "160", "180", "20", ""),
        ("U3", "TEST_Sugar 1kg", f"USKU-{t.RUN}-3", "50", "60", "30", IMG)]


def setup():
    vid, vh = t._user("vendor", "v1")
    aid, ah = t._user("super_admin", "a1")
    t.S.update(vh=vh, ah=ah)
    sid = t.post(vh, "/vendor/me/supplier-formats/samples", {"filename": "s.csv", "data": t.b64(t.csv_bytes(ROWS, HDR))}).json()
    print("suggestions", {k: v["source"] for k, v in sid["suggestions"].items()})
    m = {"supplier_product_id": "Item Code", "name": "Product Name", "supplier_sku": "SKU", "selling_price": "Selling Price",
         "mrp": "MRP", "stock": "Qty", "images": "Image"}
    r = t.post(vh, "/vendor/me/supplier-formats", {"sample_id": sid["id"], "supplier_name": f"TEST_UI {t.RUN}", "format_name": "Daily", "mapping": m})
    assert r.status_code == 200, r.text
    fid = r.json()["format"]["id"]
    assert t.post(vh, f"/vendor/me/supplier-formats/{fid}/versions/1/test").json()["report"]["passed"]
    assert t.post(vh, f"/vendor/me/supplier-formats/{fid}/versions/1/submit").status_code == 200
    assert t.post(ah, f"/admin/supplier-formats/{fid}/decision", {"action": "approve", "version": 1}).status_code == 200
    jid, j = t.run_import(t.csv_bytes(ROWS, HDR), "ui.csv", expect_format=f"{fid}@v1")
    recs = t.get(vh, f"/vendor/me/catalogue/jobs/{jid}/records?status=new").json()["records"]
    print("progress", j["progress"])
    print("records", [(r["index"], r["image_count"], r["image_url"]) for r in recs])
    json.dump({"run": t.RUN, "vid": vid, "aid": aid, "jid": jid, "fid": fid,
               "vtoken": vh["Authorization"].split()[1], "atoken": ah["Authorization"].split()[1]}, open(STATE, "w"))
    print("STATE", STATE, jid)


def cleanup():
    st = json.load(open(STATE))
    M, ids = t.MDB, [st["vid"]]
    print("products", M.products.delete_many({"vendor_id": {"$in": ids}}).deleted_count)
    jobs = [j["id"] for j in M.catalogue_import_jobs.find({"vendor_id": {"$in": ids}})]
    M.catalogue_upload_chunks.delete_many({"job_id": {"$in": jobs}})
    M.product_import_records.delete_many({"job_id": {"$in": jobs}})
    print("jobs", M.catalogue_import_jobs.delete_many({"id": {"$in": jobs}}).deleted_count)
    fids = [f["id"] for f in M.supplier_formats.find({"vendor_id": {"$in": ids}})]
    M.supplier_format_versions.delete_many({"format_id": {"$in": fids}})
    print("formats", M.supplier_formats.delete_many({"id": {"$in": fids}}).deleted_count)
    M.supplier_format_samples.delete_many({"uploaded_by": {"$in": [st["vid"], st["aid"]]}})
    print("users", M.users.delete_many({"id": {"$in": [st["vid"], st["aid"]]}}).deleted_count)


if __name__ == "__main__":
    cleanup() if sys.argv[1:] == ["cleanup"] else setup()
