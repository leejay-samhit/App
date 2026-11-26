# Iteration 141 — create/cleanup an approved vendor with 0 products (vendor dashboard empty state check).
# usage: python ui_seed_iter141_empty_vendor.py seed|cleanup
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import test_iter139_supplier_formats as T  # noqa: E402

OUT = "/tmp/ui141_empty_vendor.json"

if sys.argv[1] == "seed":
    uid, h = T._user("vendor", "uiv0")
    json.dump({"id": uid, "tok": h["Authorization"][7:]}, open(OUT, "w"))
    print(uid)
else:
    d = json.load(open(OUT))
    T.MDB.products.delete_many({"vendor_id": d["id"]})
    print("deleted users", T.MDB.users.delete_many({"id": d["id"]}).deleted_count)
