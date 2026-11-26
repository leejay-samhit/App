# Iteration 139 — UI seed/cleanup helper for JSON gateway frontend tests (vendor + admin + jobs).
# usage: python ui_seed_iter139_gateway.py seed|cleanup
import json
import os
import sys

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
import test_iter138_json_gateway as T  # noqa: E402

OUT = "/tmp/ui139_seed.json"


def seed():
    vid, vh = T._user("vendor", "uiv")
    aid, ah = T._user("super_admin", "uia")
    a2, a2h = T._user("products_manager", "uia2")
    jobs = {}
    # A: pending admin review (to approve via admin UI)
    jobs["A"] = T.upload(vh, {"format": "slangcart.vendor-catalogue", "version": 2, "products": T.products(3, f"uiA{T.RUN}")})
    # B: approved → pending vendor confirmation (to confirm via vendor UI)
    jobs["B"] = T.upload(vh, {"format": "slangcart.vendor-catalogue", "version": 2, "products": T.products(2, f"uiB{T.RUN}")})
    # C: rejected (unknown format)
    jobs["C"] = T.upload(vh, {"items": [{"title": "x"}]})
    T.wait(vh, jobs["C"], {"rejected", "quarantined", "validation_failed", "pending_admin_review"})
    # D: replace pending admin review (to test 2-admin flow in UI)
    jobs["D"] = T.upload(vh, {"format": "slangcart.vendor-catalogue", "version": 2, "products": T.products(2, f"uiD{T.RUN}")}, mode="replace")
    st = {}
    for k, j in jobs.items():
        st[k] = T.wait(vh, j, {"pending_admin_review", "rejected", "quarantined", "validation_failed"})["status"]
    r = T.decide(a2h, jobs["B"])
    st["B_after"] = r.json().get("status")
    json.dump({"run": T.RUN, "vid": vid, "aid": aid, "a2": a2, "vtok": vh["Authorization"][7:], "atok": ah["Authorization"][7:],
               "a2tok": a2h["Authorization"][7:], "pw": T.PW, "jobs": jobs, "status": st}, open(OUT, "w"), indent=1)
    print(open(OUT).read())


def cleanup():
    d = json.load(open(OUT))
    ids = [d["vid"], d["aid"], d["a2"]]
    jobs = [j["id"] for j in T.MDB.catalogue_import_jobs.find({"vendor_id": d["vid"]})]
    T.MDB.catalogue_upload_chunks.delete_many({"job_id": {"$in": jobs}})
    T.MDB.catalogue_versions.delete_many({"job_id": {"$in": jobs}})
    T.MDB.catalogue_import_jobs.delete_many({"id": {"$in": jobs}})
    T.MDB.products.delete_many({"vendor_id": d["vid"]})
    print("users deleted", T.MDB.users.delete_many({"id": {"$in": ids}}).deleted_count, "jobs", len(jobs))


if __name__ == "__main__":
    {"seed": seed, "cleanup": cleanup}[sys.argv[1]]()
