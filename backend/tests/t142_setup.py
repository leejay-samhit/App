# Iteration 142 helper — create/cleanup synthetic data for the photo-recovery UI test.
import csv
import io
import json
import sys
import uuid

import requests

sys.path.insert(0, "/app/backend")
import tests.test_iter139_supplier_formats as h  # noqa: E402
from tests.test_iter139_supplier_formats import MDB  # noqa: E402

STATE = "/tmp/t142_state.json"


def setup():
    run = uuid.uuid4().hex[:6]
    d = requests.get("https://www.allbirds.com/products.json?limit=1", timeout=20).json()["products"][0]
    srcs = [i["src"] for i in sorted(d["images"], key=lambda i: i["position"])][:2]
    buf = io.StringIO(); w = csv.writer(buf)
    w.writerow(["Handle", "Title", "Image Src", "Image Position"])
    w.writerow([d["handle"], "Shoe", srcs[1], 2]); w.writerow([d["handle"], "", srcs[0], 1])
    open("/tmp/t142_products_export.csv", "w").write(buf.getvalue())
    aid, ah = h._user("super_admin", f"ua{run}")
    mid, mh = h._user("products_manager", f"um{run}")
    pid = f"TEST_t142-{run}"
    k1, k2 = "a1" * 20 + ".jpg", "b2" * 20 + ".jpg"
    pre_existing = MDB.photo_link_map.find_one({"_id": d["handle"]}) is not None
    MDB.products.insert_one({"id": pid, "vendor_id": f"v-{run}", "name": f"TEST_ Shoe {run}", "price": 1,
                             "image_url": f"/api/img/{k1}", "images": [f"/api/img/{k1}", f"/api/img/{k2}"],
                             "catalogue_extensions": {"shopify_handle": d["handle"]}})
    st = {"run": run, "aid": aid, "ah": ah["Authorization"].split()[1], "mid": mid, "mh": mh["Authorization"].split()[1],
          "pid": pid, "handle": d["handle"], "srcs": srcs, "k1": k1, "k2": k2, "link_map_pre_existing": pre_existing,
          "aemail": f"{aid}@test.com"}
    json.dump(st, open(STATE, "w"))
    print(json.dumps(st, indent=1))


def cleanup():
    st = json.load(open(STATE))
    print("users", MDB.users.delete_many({"id": {"$in": [st["aid"], st["mid"]]}}).deleted_count)
    print("products", MDB.products.delete_many({"id": st["pid"]}).deleted_count)
    print("log", MDB.photo_recovery_log.delete_many({"product_id": st["pid"]}).deleted_count)
    if not st["link_map_pre_existing"]:
        print("link_map", MDB.photo_link_map.delete_many({"_id": st["handle"]}).deleted_count)
    print("runs", MDB.photo_recovery_runs.delete_many({"started_by": {"$in": [st["aid"], st["mid"]]}}).deleted_count)
    print("uploads", MDB.photo_link_uploads.delete_many({"by": {"$in": [st["aid"], st["mid"]]}}).deleted_count)


if __name__ == "__main__":
    {"setup": setup, "cleanup": cleanup}[sys.argv[1]]()
