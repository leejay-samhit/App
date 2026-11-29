# Isolated: safe photo cleanup (7-day undo) + vendor broken photos.
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter149_cleanup.py -q
import asyncio
import base64
import io
import os
import sys
import time

import pytest

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core.db import db  # noqa: E402
from core import image_library as lib, photo_cleanup as pc  # noqa: E402

LOOP = asyncio.new_event_loop()
OLD = time.time() - 30 * 86400
ADMIN = {"id": "a1", "email": "a@x"}


def run(c):
    return LOOP.run_until_complete(c)


def data_url(color=(10, 120, 60)):
    from PIL import Image
    im = Image.new("RGB", (400, 400), color)
    b = io.BytesIO(); im.save(b, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


async def seed():
    assert db.name == "referral_ecom_iso_img"
    for c in await db.list_collection_names():
        await db[c].delete_many({})
    await lib.ensure_indexes()
    for k in ("u1", "u2", "used", "legacy", "fresh"):
        await db.product_image_files.insert_one({"_id": f"{k}.jpg", "data": b"x" * 50, "content_type": "image/jpeg"})
    rows = [("u1", True, OLD), ("u2", True, OLD), ("used", True, OLD), ("legacy", False, OLD), ("fresh", True, time.time())]
    for k, created, at in rows:
        await db.image_library.insert_one({"id": f"img_{k}", "key": f"{k}.jpg", "ref": f"/api/img/{k}.jpg", "library_created": created,
                                           "created_at": at, "status": "approved", "stored_bytes": 50})
    await db.products.insert_many([
        {"id": "p_used", "vendor_id": "v1", "name": "Used", "image_url": "/api/img/used.jpg"},
        {"id": "p_broken", "vendor_id": "v1", "name": "Broken", "image_url": "/api/img/gone.jpg", "images": ["/api/img/used.jpg", "/api/img/gone2.jpg"]},
        {"id": "p_other", "vendor_id": "v2", "name": "Other vendor", "image_url": "/api/img/gone.jpg"},
    ])


def test_candidates_trash_undo_and_purge():
    async def go():
        await seed()
        c = await pc.candidates()
        assert sorted(i["id"] for i in c["items"]) == ["img_u1", "img_u2"]          # not used / legacy / fresh
        out = await pc.trash(["img_u1", "img_u2", "img_used", "img_legacy", "img_fresh"], ADMIN)
        assert sorted(out["trashed"]) == ["img_u1", "img_u2"]
        assert {s["id"] for s in out["skipped"]} == {"img_used", "img_legacy", "img_fresh"}
        assert await db.product_image_files.count_documents({}) == 5                 # files kept during undo
        assert await pc.restore(["img_u1"], ADMIN) == ["img_u1"]
        assert (await db.image_library.find_one({"id": "img_u1"}))["status"] == "approved"
        # before the window ends nothing is purged
        assert (await pc.purge_due())["purged"] == 0
        # u2 becomes used again during the window → revived, not deleted
        await pc.trash(["img_u1"], ADMIN)
        await db.products.insert_one({"id": "p_new", "image_url": "/api/img/u2.jpg"})
        r = await pc.purge_due(now=time.time() + 8 * 86400)
        assert r == {"purged": 1, "revived": 1}
        assert (await db.image_library.find_one({"id": "img_u2"}))["status"] == "approved"
        assert await db.product_image_files.find_one({"_id": "u2.jpg"})
        assert (await db.image_library.find_one({"id": "img_u1"}))["status"] == "deleted"
        assert not await db.product_image_files.find_one({"_id": "u1.jpg"})
        assert await db.product_image_files.count_documents({}) == 4
        assert await db.image_audit.count_documents({"event": "trashed"}) == 3
    run(go())


def test_vendor_broken_and_replace_only_own():
    async def go():
        await seed()
        items = await pc.vendor_broken("v1")
        assert [i["product_id"] for i in items] == ["p_broken"] and items[0]["missing"] == 2
        with pytest.raises(LookupError):
            await pc.replace_photo("v1", "p_other", data_url())                       # another vendor's product
        with pytest.raises(ValueError):
            await pc.replace_photo("v1", "p_broken", "data:image/jpeg;base64,AAAA")
        r = await pc.replace_photo("v1", "p_broken", data_url())
        p = await db.products.find_one({"id": "p_broken"})
        assert p["image_url"] == r["image_url"] != "/api/img/gone.jpg"
        assert p["images"] == ["/api/img/used.jpg"] and r["removed_missing"] == 2
        assert await pc.vendor_broken("v1") == []
        # same photo uploaded again for another product → reused, not stored twice
        await db.products.insert_one({"id": "p_b2", "vendor_id": "v1", "image_url": "/api/img/gone.jpg"})
        n = await db.product_image_files.count_documents({})
        r2 = await pc.replace_photo("v1", "p_b2", data_url())
        assert r2["image_url"] == r["image_url"] and await db.product_image_files.count_documents({}) == n
    run(go())
