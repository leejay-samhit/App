# Iteration 141 — retest of iter131 fixes: rejected rows keep name/SKU; Barcode/MRP Rs suggestions.
# Requires /tmp/ui140_seed.json (python ui_seed_iter140_supplier_formats.py seed)
import csv
import io
import json
import os
import base64
import requests

BASE = os.environ.get("EXPO_BACKEND_URL", os.environ.get("EXPO_PUBLIC_BACKEND_URL")).rstrip("/") + "/api"
D = json.load(open("/tmp/ui140_seed.json"))
VH = {"Authorization": f"Bearer {D['vtok']}"}
AH = {"Authorization": f"Bearer {D['atok']}"}


# Fix 1: rejected record rows carry name + supplier_sku (vendor + admin views)
def test_rejected_records_have_name_and_sku():
    for h, base in ((VH, "/vendor/me/catalogue/jobs"), (AH, "/admin/catalogue/jobs")):
        r = requests.get(f"{BASE}{base}/{D['j1']}/records?status=rejected&skip=0&limit=50", headers=h, timeout=30)
        assert r.status_code == 200, r.text
        recs = r.json()["records"]
        print(base, [(x.get("index"), x.get("name"), x.get("supplier_sku"), x.get("validation_error") or x.get("rejection_reason")) for x in recs])
        assert recs
        for x in recs:
            assert x.get("name"), x


# Fix 1: CSV report rejected rows include name
def test_csv_report_rejected_rows_have_name():
    r = requests.get(f"{BASE}/vendor/me/catalogue/jobs/{D['j1']}/report?format=csv", headers=VH, timeout=30)
    assert r.status_code == 200, r.text
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    print(rows[0].keys())
    rej = [x for x in rows if "reject" in json.dumps(x).lower()]
    for x in rej:
        print(x)
    assert rej
    namekey = next(k for k in rows[0] if "name" in k.lower())
    assert all(x[namekey].strip() for x in rej)


# Fix 7: Barcode column -> barcode; 'MRP Rs' -> mrp low confidence unconfirmed
def test_suggestions_barcode_and_mrp_rs():
    data = "Item Code,Product Name,Barcode,Selling Price,MRP Rs,Qty\nA1,Rice,8901234567890,450,500,10\nA2,Dal,8901234567891,170,180,5\n"
    r = requests.post(f"{BASE}/vendor/me/supplier-formats/samples", headers=VH, timeout=30,
                      json={"filename": "TEST_bc.csv", "data": base64.b64encode(data.encode()).decode()})
    assert r.status_code == 200, r.text
    sug = r.json()["suggestions"]
    print(json.dumps(sug, indent=1))
    assert sug.get("barcode", {}).get("source") == "Barcode"
    assert sug.get("supplier_product_id", {}).get("source") != "Barcode"
    assert sug.get("mrp", {}).get("source") == "MRP Rs"
    assert sug["mrp"].get("confidence") == "low" and not sug["mrp"].get("confirmed")
