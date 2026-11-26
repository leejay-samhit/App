# Iteration 140 — UI seed/cleanup helper for Supplier Formats + Import Report frontend tests.
# usage: python ui_seed_iter140_supplier_formats.py seed|cleanup
import json
import os
import sys

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
import test_iter139_supplier_formats as T  # noqa: E402

OUT = "/tmp/ui140_seed.json"


def _fmt(h, sup, name, header, mapping, rows, test=True, submit=True):
    sid = T.post(h, "/vendor/me/supplier-formats/samples", {"filename": f"{name}.csv", "data": T.b64(T.csv_bytes(rows, header))}).json()["id"]
    r = T.post(h, "/vendor/me/supplier-formats", {"sample_id": sid, "supplier_name": sup, "format_name": name, "mapping": mapping})
    assert r.status_code == 200, r.text
    fid = r.json()["format"]["id"]
    if test:
        rep = T.post(h, f"/vendor/me/supplier-formats/{fid}/versions/1/test").json()["report"]
        assert rep["passed"], rep
    if submit:
        assert T.post(h, f"/vendor/me/supplier-formats/{fid}/versions/1/submit").status_code == 200
    return fid


def seed():
    S = T.S
    S["vid"], S["vh"] = T._user("vendor", "uiv")
    S["aid"], S["ah"] = T._user("super_admin", "uia")
    S["pid"], S["ph"] = T._user("products_manager", "uia2")
    R = T.RUN
    rules = []
    for value, action in ((f"replica{R}", "flag"), (f"tiger skin{R}", "reject")):
        rules.append(T.post(S["ah"], "/admin/moderation/rules", {"kind": "keyword", "value": value, "action": action}).json()["id"])
    # F1: approved CSV format used for the imports
    f1 = _fmt(S["vh"], f"Metro {R}", "Daily", ("Item Code", "Product Name", "SKU", "Selling Price", "MRP", "Qty", "Brand"),
              T._mapping(), T.ROWS[:3])
    assert T.post(S["ah"], f"/admin/supplier-formats/{f1}/decision", {"action": "approve", "version": 1}).status_code == 200
    T.S["fid"] = f1
    j1, _ = T.run_import(T.csv_bytes(T._rows()), "daily.csv", expect_format=f"{f1}@v1")
    rows = T._rows()
    rows[1] = ("A2", "Toor Dal 1kg", "SKU-2", "170", "180", "", "Tata")
    j2, _ = T.run_import(T.csv_bytes(rows), "daily2.csv", expect_format=f"{f1}@v1")
    # F2: vendor draft (untested) → test + submit via vendor UI, approve via admin UI
    f2 = _fmt(S["vh"], f"Reliance {R}", "Weekly", ("Code", "Title", "Price", "Stock"),
              {"supplier_product_id": "Code", "name": "Title", "selling_price": "Price", "stock": "Stock"},
              [("C1", "Sugar 1kg", "45", "9"), ("C2", "Salt 1kg", "20", "8")], test=False, submit=False)
    # F3: pending approval → request changes in admin UI
    f3 = _fmt(S["vh"], f"Dmart {R}", "Monthly", ("PID", "Item", "Rate", "Units"),
              {"supplier_product_id": "PID", "name": "Item", "selling_price": "Rate", "stock": "Units"},
              [("P1", "Atta 5kg", "250", "4"), ("P2", "Ghee 1l", "600", "3")])
    # F4: draft → withdraw dialog in vendor UI
    f4 = _fmt(S["vh"], f"Spencer {R}", "Adhoc", ("Ref", "Label", "Amount", "Count"),
              {"supplier_product_id": "Ref", "name": "Label", "selling_price": "Amount", "stock": "Count"},
              [("R1", "Oil 1l", "150", "4"), ("R2", "Tea 250g", "120", "3")], test=False, submit=False)
    d = {"run": R, "vid": S["vid"], "aid": S["aid"], "pid": S["pid"], "vtok": S["vh"]["Authorization"][7:],
         "atok": S["ah"]["Authorization"][7:], "ptok": S["ph"]["Authorization"][7:], "pw": T.PW, "rules": rules,
         "f1": f1, "f2": f2, "f3": f3, "f4": f4, "j1": j1, "j2": j2}
    json.dump(d, open(OUT, "w"), indent=1)
    print(json.dumps({k: v for k, v in d.items() if "tok" not in k}, indent=1))


def cleanup():
    d = json.load(open(OUT))
    M = T.MDB
    ids = [d["vid"]]
    jobs = [j["id"] for j in M.catalogue_import_jobs.find({"vendor_id": d["vid"]})]
    M.catalogue_upload_chunks.delete_many({"job_id": {"$in": jobs}})
    M.product_import_records.delete_many({"job_id": {"$in": jobs}})
    M.catalogue_versions.delete_many({"job_id": {"$in": jobs}})
    M.catalogue_import_jobs.delete_many({"id": {"$in": jobs}})
    M.products.delete_many({"vendor_id": {"$in": ids}})
    fids = [f["id"] for f in M.supplier_formats.find({"vendor_id": d["vid"]})]
    M.supplier_format_versions.delete_many({"format_id": {"$in": fids}})
    M.supplier_formats.delete_many({"id": {"$in": fids}})
    M.supplier_format_samples.delete_many({"uploaded_by": {"$in": [d["vid"], d["aid"], d["pid"]]}})
    rid = d["rules"] + [r["id"] for r in M.moderation_rules.find({"value": {"$regex": f"^test_ui{d['run']}", "$options": "i"}})]
    M.moderation_rules.delete_many({"id": {"$in": rid}})
    print("users", M.users.delete_many({"id": {"$in": [d["vid"], d["aid"], d["pid"]]}}).deleted_count, "jobs", len(jobs), "formats", len(fids))


if __name__ == "__main__":
    {"seed": seed, "cleanup": cleanup}[sys.argv[1]]()
