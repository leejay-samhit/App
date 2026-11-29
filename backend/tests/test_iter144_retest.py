# Iter144 retest: image cache drop after reject, decisions persisted, overview counts,
# catalogue-reset error paths (wrong PIN via API; missing-backup 400 via isolated unit call — never resets dev).
import asyncio
import os
import sys

import pytest
import requests
from dotenv import dotenv_values

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
BASE = dotenv_values("/app/frontend/.env")["EXPO_PUBLIC_BACKEND_URL"].rstrip("/") + "/api"
PW = os.environ.get("ADMIN_PASSWORD") or dotenv_values("/app/backend/.env").get("ADMIN_PASSWORD")
APPROVED, REJECTED, REPLACED = "img_675a71fd090e721a594c5ea8", "img_6024852b99e5d017c199ef8c", "img_839a0b854e085b3581768ff2"
ALT = "img_9bf3e67b01913c28f52de373"
S = requests.Session()


@pytest.fixture(scope="module")
def H():
    r = S.post(f"{BASE}/auth/login", json={"email": "support@slangcart.com", "password": PW})
    if r.status_code != 200:
        pytest.skip("admin login failed")
    d = r.json()
    return {"Authorization": "Bearer " + (d.get("access_token") or d.get("token"))}


def item(H, i):
    r = S.get(f"{BASE}/admin/image-library/items/{i}", headers=H)
    assert r.status_code == 200
    return r.json()


# Image library decisions (done through the UI in this run)
def test_approved_stays(H):
    d = item(H, APPROVED)
    assert d["image"]["status"] == "approved" and d["file_exists"] is True
    assert S.get(BASE.replace("/api", "") + d["image"]["ref"]).status_code == 200


def test_rejected_file_deleted_and_cache_dropped(H):
    d = item(H, REJECTED)
    im = d["image"]
    assert im["status"] == "rejected" and im.get("file_deleted") is True and d["file_exists"] is False
    assert d["references"]["count"] == 0
    for suffix in ("", "?w=360", "?w=360&q=72", "?w=720"):
        assert S.get(BASE.replace("/api", "") + im["ref"] + suffix).status_code == 404, suffix


def test_reject_alternative_now_used_by_product(H):
    d = item(H, ALT)
    assert d["image"]["status"] == "approved"
    assert d["references"]["count"] == 2 and d["references"]["vendor_count"] == 2


def test_replacement_requested_photo_still_served(H):
    d = item(H, REPLACED)
    assert d["image"]["status"] == "needs_replacement" and d["file_exists"] is True
    assert d["references"]["count"] == 1
    assert S.get(BASE.replace("/api", "") + d["image"]["ref"] + "?w=360").status_code == 200


def test_overview_counts_consistent(H):
    o = S.get(f"{BASE}/admin/image-library/overview", headers=H).json()
    lst = S.get(f"{BASE}/admin/image-library/items", headers=H, params={"status": "rejected", "limit": 30}).json()
    assert o["by_status"]["rejected"] == lst["total"]
    assert o["by_status"]["pending_review"] == 0
    assert o["needs_replacement_products"] >= 1


# Cache helper unit check
def test_drop_photo_unit():
    from routes import images as im
    k, other = "a" * 40 + ".jpg", "b" * 40 + ".jpg"
    for v in (f"{k}|0|78", f"{k}|360|72", f"{other}|360|72"):
        im._cache_put(v, b"x" * 10, "image/jpeg")
    im.drop_photo(k)
    assert not any(x.startswith(k) for x in im._CACHE) and f"{other}|360|72" in im._CACHE
    im.drop_photo(other)


# Catalogue reset error paths (never succeeds on dev)
def test_catalogue_reset_wrong_pin_401(H):
    pre = S.get(f"{BASE}/admin/system/reset-shop-catalogue/preview", headers=H).json()["delete"]["products"]
    r = S.post(f"{BASE}/admin/system/reset-shop-catalogue", headers=H,
               json={"danger_pin": "13579086", "confirm_phrase": "RESET SHOP", "backup_downloaded": True})
    assert r.status_code == 401 and "Invalid Danger PIN" in r.text
    assert S.get(f"{BASE}/admin/system/reset-shop-catalogue/preview", headers=H).json()["delete"]["products"] == pre


def test_catalogue_reset_requires_auth():
    r = S.post(f"{BASE}/admin/system/reset-shop-catalogue", json={"danger_pin": "1", "confirm_phrase": "RESET SHOP"})
    assert r.status_code in (401, 403)


class _Never:
    def __getattr__(self, n):
        raise AssertionError(f"touched live collection method {n}")


class _FakeJobs:
    async def find_one(self, *a, **k):
        return None


class _FakeDB:
    backup_file_jobs = _FakeJobs()

    def __getattr__(self, n):
        return _Never()

    def __getitem__(self, n):
        return _Never()


def test_catalogue_reset_no_recent_backup_400_isolated(monkeypatch):
    from fastapi import HTTPException
    from routes import data_safety as ds
    import core.danger as dg

    async def yes(*a, **k):
        return True
    monkeypatch.setattr(dg, "get_danger_pin_hash", yes)
    monkeypatch.setattr(dg, "verify_danger_pin", yes)
    monkeypatch.setattr(ds, "db", _FakeDB())
    with pytest.raises(HTTPException) as e:
        asyncio.run(ds.catalogue_reset({"danger_pin": "x", "confirm_phrase": "RESET SHOP", "backup_downloaded": True}, {"id": "t"}))
    assert e.value.status_code == 400 and "No complete backup from the last 24 hours" in e.value.detail
