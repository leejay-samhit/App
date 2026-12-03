# Iter161 — Image library phase 2 (overview/products/duplicates, READ-ONLY) + retired SIM auto-read (410).
# Run: ADMIN_PASSWORD=... EXPO_PUBLIC_BACKEND_URL=... pytest tests/test_iter161_image_lib_phase2_sim.py -v
import os
import time

import pytest
import requests

BASE_URL = os.environ.get("EXPO_PUBLIC_BACKEND_URL").rstrip("/")
ADMIN_EMAIL = "support@slangcart.com"
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD")


def _login(email, password):
    r = requests.post(f"{BASE_URL}/api/auth/login", json={"email": email, "password": password}, timeout=30)
    if r.status_code != 200:
        pytest.skip(f"login failed for {email}: {r.status_code} {r.text[:200]}")
    d = r.json()
    tok = d.get("token") or d.get("access_token")
    assert tok, d
    return tok


@pytest.fixture(scope="module")
def admin():
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {_login(ADMIN_EMAIL, ADMIN_PASSWORD)}"
    return s


@pytest.fixture(scope="module")
def buyer():
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {_login('testbuyer@test.com', 'Test@1234')}"
    return s


# --- Image library overview ---
class TestOverview:
    def test_overview_new_fields(self, admin):
        r = admin.get(f"{BASE_URL}/api/admin/image-library/overview", timeout=60)
        assert r.status_code == 200, r.text[:300]
        d = r.json()
        for k in ("stored_files", "physical_bytes", "files_over_target", "optimized_in_place", "unique_images",
                  "all_records", "target_bytes", "merges_done", "quality_exceptions", "not_used_by_products"):
            assert k in d, f"missing {k}"
            assert isinstance(d[k], int), f"{k} not int: {d[k]!r}"
        assert d["unique_images"] <= d["all_records"]
        assert d["files_over_target"] <= d["stored_files"]
        assert d["physical_bytes"] >= 0 and d["stored_files"] >= 0
        assert "_id" not in d
        print({k: d[k] for k in ("unique_images", "all_records", "stored_files", "physical_bytes", "files_over_target",
                                 "optimized_in_place", "quality_exceptions", "merges_done", "target_bytes",
                                 "unregistered_files", "not_used_by_products")})

    def test_overview_requires_admin(self, buyer):
        r = buyer.get(f"{BASE_URL}/api/admin/image-library/overview", timeout=30)
        assert r.status_code in (401, 403)

    def test_overview_unauth(self):
        r = requests.get(f"{BASE_URL}/api/admin/image-library/overview", timeout=30)
        assert r.status_code in (401, 403)


# --- Products view ---
class TestProducts:
    def test_products_page(self, admin):
        t = time.time()
        r = admin.get(f"{BASE_URL}/api/admin/image-library/products", params={"page": 1, "limit": 5}, timeout=60)
        print(f"products page took {time.time() - t:.2f}s")
        assert r.status_code == 200, r.text[:300]
        d = r.json()
        assert d["page"] == 1 and d["limit"] == 5
        assert isinstance(d["items"], list) and 0 < len(d["items"]) <= 5
        assert isinstance(d["total"], int) and d["total"] >= len(d["items"])
        it = d["items"][0]
        assert {"product", "photos", "approved", "has_issue"} <= set(it)
        assert it["product"].get("id")
        for ph in it["photos"]:
            assert ph["ref"].startswith("/api/img/")
            assert isinstance(ph["cover"], bool) and isinstance(ph["file_exists"], bool)
            assert "status" in ph
        assert sum(1 for p in it["photos"] if p["cover"]) <= 1

    def test_products_page2_differs(self, admin):
        a = admin.get(f"{BASE_URL}/api/admin/image-library/products", params={"page": 1, "limit": 5}, timeout=60).json()
        b = admin.get(f"{BASE_URL}/api/admin/image-library/products", params={"page": 2, "limit": 5}, timeout=60).json()
        ids_a = {x["product"]["id"] for x in a["items"]}
        ids_b = {x["product"]["id"] for x in b["items"]}
        assert not (ids_a & ids_b)

    def test_products_only_issues(self, admin):
        t = time.time()
        r = admin.get(f"{BASE_URL}/api/admin/image-library/products", params={"page": 1, "limit": 5, "only": "issues"}, timeout=90)
        print(f"issues page took {time.time() - t:.2f}s; n={len(r.json().get('items', []))}")
        assert r.status_code == 200, r.text[:300]
        d = r.json()
        assert isinstance(d["items"], list)
        for it in d["items"]:
            assert it["has_issue"] is True
            assert any(p["status"] != "approved" or not p["file_exists"] for p in it["photos"])

    def test_products_search(self, admin):
        first = admin.get(f"{BASE_URL}/api/admin/image-library/products", params={"page": 1, "limit": 1}, timeout=60).json()["items"][0]
        pid = first["product"]["id"]
        r = admin.get(f"{BASE_URL}/api/admin/image-library/products", params={"q": pid, "limit": 5}, timeout=60)
        assert r.status_code == 200
        assert pid in [x["product"]["id"] for x in r.json()["items"]]

    def test_products_bad_limit(self, admin):
        r = admin.get(f"{BASE_URL}/api/admin/image-library/products", params={"limit": 500}, timeout=30)
        assert r.status_code == 422


# --- Duplicates (read only — never merge on shared DB) ---
class TestDuplicates:
    def test_duplicates_list(self, admin):
        r = admin.get(f"{BASE_URL}/api/admin/image-library/duplicates", timeout=90)
        assert r.status_code == 200, r.text[:300]
        items = r.json()["items"]
        assert isinstance(items, list)
        print(f"duplicate groups: {len(items)}")
        for g in items:
            assert g["kind"] in ("exact", "same_photo") and len(g["images"]) > 1

    def test_merge_requires_confirm(self, admin):
        # Validation-only: no confirm flag → 400 before anything is touched
        r = admin.post(f"{BASE_URL}/api/admin/image-library/duplicates/merge", json={"keep_id": "x", "drop_id": "y"}, timeout=30)
        assert r.status_code == 400

    def test_merge_unknown_ids(self, admin):
        r = admin.post(f"{BASE_URL}/api/admin/image-library/duplicates/merge",
                       json={"keep_id": "TEST_nope1", "drop_id": "TEST_nope2", "confirm": True}, timeout=30)
        assert r.status_code == 404

    def test_undo_unknown(self, admin):
        r = admin.post(f"{BASE_URL}/api/admin/image-library/duplicates/merge/mrg_TEST_none/undo", timeout=30)
        assert r.status_code == 404

    def test_merge_forbidden_for_buyer(self, buyer):
        r = buyer.post(f"{BASE_URL}/api/admin/image-library/duplicates/merge", json={"confirm": True}, timeout=30)
        assert r.status_code in (401, 403)


# --- SIM auto-read retired ---
class TestSimRetired:
    @pytest.mark.parametrize("path", ["auto-start", "auto-confirm"])
    def test_retired_410(self, buyer, path):
        r = buyer.post(f"{BASE_URL}/api/sim-binding/{path}", json={}, timeout=30)
        assert r.status_code == 410, r.text[:300]
        body = r.json()
        det = body.get("detail", body)
        assert (det.get("code") if isinstance(det, dict) else None) == "auto_read_retired", body

    def test_retired_unauth(self):
        r = requests.post(f"{BASE_URL}/api/sim-binding/auto-start", json={}, timeout=30)
        assert r.status_code in (401, 403)

    def test_binding_status(self, buyer):
        r = buyer.get(f"{BASE_URL}/api/verification/binding-status", timeout=30)
        assert r.status_code == 200, r.text[:300]
        print(r.json())
