# Iteration 141 — photo recovery: lost stored files come back from their original source link.
import time
import uuid

import tests.test_iter139_supplier_formats as h
from tests.test_iter139_supplier_formats import MDB, PW, get, post

RUN = uuid.uuid4().hex[:6]
SRC = f"https://httpbin.org/image/jpeg?t={RUN}"


def _wait(hd, rid, until):
    for _ in range(120):
        r = get(hd, f"/admin/photos/recovery/runs/{rid}").json()
        if r.get("status") in until:
            return r
        time.sleep(1)
    raise AssertionError(r)


def test_recover_lost_photo_same_key_without_touching_product():
    aid, ah = h._user("super_admin", f"pr{RUN}")
    vid, vh = h._user("vendor", f"pv{RUN}")
    try:
        # store the photo once through the API path (real download + storage)
        pid = f"t141-{RUN}"
        MDB.products.insert_one({"id": pid, "vendor_id": vid, "name": f"Peeler {RUN}", "price": 15, "image_url": SRC, "images": []})
        r = post(ah, "/admin/products/repair-images", {"product_ids": [pid]})
        assert r.status_code == 200, r.text
        for _ in range(60):
            p = MDB.products.find_one({"id": pid})
            if p["image_url"].startswith("/api/img/"):
                break
            time.sleep(1)
        ref = p["image_url"]
        key = ref.split("/api/img/")[1]
        before = dict(p)
        MDB.product_image_files.delete_one({"_id": key})                      # simulate the lost file
        assert get({}, ref.replace("/api", "", 1)).status_code == 404
        rid = post(ah, "/admin/photos/recovery/scan").json()["run_id"]
        s = _wait(ah, rid, {"scanned", "failed"})
        assert s["status"] == "scanned" and s["counts"]["recoverable"] >= 1, s
        assert post(ah, "/admin/photos/recovery/run", {"password": "wrong"}).status_code == 401
        assert post(vh, "/admin/photos/recovery/scan").status_code == 403
        rid = post(ah, "/admin/photos/recovery/run", {"password": PW}).json()["run_id"]
        r = _wait(ah, rid, {"completed", "failed"})
        assert r["status"] == "completed" and r["counts"]["restored_same_key"] >= 1, r
        img = get({}, ref.replace("/api", "", 1))
        assert img.status_code == 200 and img.headers["content-type"].startswith("image/")
        after = MDB.products.find_one({"id": pid})
        assert after["image_url"] == before["image_url"] and after["images"] == before["images"]   # product untouched
    finally:
        MDB.users.delete_many({"id": {"$in": [aid, vid]}})
        MDB.products.delete_many({"id": f"t141-{RUN}"})


def test_recover_from_shopify_store_by_handle_and_rollback():
    import requests as rq
    d = rq.get("https://www.allbirds.com/products.json?limit=1", timeout=20).json()["products"][0]
    aid, ah = h._user("super_admin", f"ps{RUN}")
    pid = f"t141s-{RUN}"
    k1, k2 = "c" * 40 + ".jpg", "d" * 40 + ".jpg"
    try:
        MDB.products.insert_one({"id": pid, "vendor_id": f"v-{RUN}", "name": "Shoe", "price": 1, "image_url": f"/api/img/{k1}",
                                 "images": [f"https://network-pay-1.emergent.host/api/img/{k1}", f"/api/img/{k2}"],
                                 "catalogue_extensions": {"shopify_handle": d["handle"]}})
        assert post(ah, "/admin/photos/recovery/scan", {"shopify_domain": "http://localhost"}).status_code == 400
        rid = post(ah, "/admin/photos/recovery/run", {"password": PW, "shopify_domain": "www.allbirds.com"}).json()["run_id"]
        r = _wait(ah, rid, {"completed", "failed"})
        assert r["status"] == "completed" and r["counts"]["restored_new_key"] >= 2, r
        p = MDB.products.find_one({"id": pid})
        assert p["image_url"] != f"/api/img/{k1}" and get({}, p["image_url"].replace("/api", "", 1)).status_code == 200
        assert p["images"][1] != f"/api/img/{k2}"
        rb = post(ah, f"/admin/photos/recovery/runs/{rid}/rollback", {"password": PW}).json()
        assert rb["restored"] == 1 and MDB.products.find_one({"id": pid})["image_url"] == f"/api/img/{k1}"
    finally:
        MDB.users.delete_many({"id": aid})
        MDB.products.delete_many({"id": pid})
        MDB.photo_recovery_log.delete_many({"product_id": pid})


def test_link_file_shopify_csv_recovers_by_handle():
    import base64
    import csv as _csv
    import io as _io
    import requests as rq
    d = rq.get("https://www.allbirds.com/products.json?limit=1", timeout=20).json()["products"][0]
    srcs = [i["src"] for i in sorted(d["images"], key=lambda i: i["position"])][:2]
    buf = _io.StringIO(); w = _csv.writer(buf)
    w.writerow(["Handle", "Title", "Image Src", "Image Position"])
    w.writerow([d["handle"], "Shoe", srcs[1], 2]); w.writerow([d["handle"], "", srcs[0], 1])     # out of order on purpose
    raw = buf.getvalue().encode()
    aid, ah = h._user("super_admin", f"pl{RUN}")
    pid = f"t141l-{RUN}"
    k1, k2 = "e" * 40 + ".jpg", "f" * 40 + ".jpg"
    try:
        MDB.products.insert_one({"id": pid, "vendor_id": f"v-{RUN}", "name": "Shoe", "price": 1, "image_url": f"/api/img/{k1}",
                                 "images": [f"/api/img/{k1}", f"/api/img/{k2}"], "catalogue_extensions": {"shopify_handle": d["handle"]}})
        uid = post(ah, "/admin/photos/recovery/link-file/start", {"size": len(raw), "filename": "products_export.csv"}).json()["upload_id"]
        assert post(ah, f"/admin/photos/recovery/link-file/{uid}/piece", {"seq": 0, "data": base64.b64encode(raw).decode()}).status_code == 200
        r = post(ah, f"/admin/photos/recovery/link-file/{uid}/complete").json()
        assert r["handles"] >= 1 and r["matched_products"] >= 1, r
        assert MDB.photo_link_map.find_one({"_id": d["handle"]})["srcs"] == [s.split("?")[0] for s in srcs]
        rid = post(ah, "/admin/photos/recovery/run", {"password": PW}).json()["run_id"]
        res = _wait(ah, rid, {"completed", "failed"})
        assert res["status"] == "completed", res
        p = MDB.products.find_one({"id": pid})
        assert p["image_url"] != f"/api/img/{k1}" and p["images"][0] == p["image_url"] and p["images"][1] != f"/api/img/{k2}"
        for ref in p["images"]:
            assert get({}, ref.replace("/api", "", 1)).status_code == 200
    finally:
        MDB.users.delete_many({"id": aid})
        MDB.products.delete_many({"id": pid})
        MDB.photo_recovery_log.delete_many({"product_id": pid})
        MDB.photo_link_map.delete_many({"_id": d["handle"]})
