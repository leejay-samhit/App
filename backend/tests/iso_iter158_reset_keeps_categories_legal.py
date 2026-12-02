# WEB-V2-003 — every existing reset keeps the latest categories + legal pages. ISOLATED db.
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter158_reset_keeps_categories_legal.py -q
import asyncio
import io
import os
import sys
import time
import uuid

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from PIL import Image  # noqa: E402
from core import image_store, reset_engine  # noqa: E402
from core.db import db  # noqa: E402

LOOP = asyncio.new_event_loop()


def run(c):
    return LOOP.run_until_complete(c)


def png(c):
    b = io.BytesIO()
    Image.new("RGB", (64, 64), c).save(b, format="PNG")
    return b.getvalue()


def test_whole_app_reset_keeps_categories_legal_and_their_images():
    async def go():
        assert db.name == "referral_ecom_iso_img"
        for c in await db.list_collection_names():
            await db[c].delete_many({})
        cat_ref = await image_store.store_bytes(png((20, 92, 67)), "image/png")
        prod_ref = await image_store.store_bytes(png((200, 1, 1)), "image/png")
        await db.service_categories.insert_one({"id": "sc1", "name": "Plumber (edited)", "icon": "tool", "icon_url": cat_ref,
                                                "icon_type": "uploaded", "sort_order": 7, "active": False, "updated_at": "2026-12-02"})
        await db.shop_categories.insert_one({"id": "shc1", "name": "Mobiles v2", "sort_order": 3, "active": True})
        await db.legal_pages.insert_one({"kind": "privacy", "content_text": "Latest privacy v9", "version": 9, "updated_at": "2026-12-02"})
        await db.users.insert_many([{"id": "admin1", "email": "a@t.com", "role": "admin"}, {"id": "u2", "email": "b@t.com"}])
        await db.products.insert_one({"id": "p1", "image_url": prod_ref})
        await db.orders.insert_one({"id": "o1"})
        job = await reset_engine.start(actor={"id": "admin1"}, keep_user_id="admin1",
                                       keep_collections=["settings", "branding", "reset_jobs"], meta={})
        for _ in range(100):
            j = await reset_engine.get(job["id"])
            if j["status"] != "running":
                break
            await asyncio.sleep(0.1)
        assert j["status"] == "completed", (j["status"], j.get("verification"))
        assert await db.products.count_documents({}) == 0 and await db.orders.count_documents({}) == 0
        assert await db.users.count_documents({}) == 1
        sc = await db.service_categories.find_one({"id": "sc1"})
        assert sc["name"] == "Plumber (edited)" and sc["sort_order"] == 7 and sc["active"] is False and sc["icon_url"] == cat_ref
        assert (await db.shop_categories.find_one({"id": "shc1"}))["name"] == "Mobiles v2"
        lp = await db.legal_pages.find_one({"kind": "privacy"})
        assert lp["content_text"] == "Latest privacy v9" and lp["version"] == 9
        cat_key, prod_key = cat_ref.rsplit("/", 1)[-1], prod_ref.rsplit("/", 1)[-1]
        assert await db[image_store.FILES].find_one({"_id": cat_key}) is not None        # category image still loads
        assert await db[image_store.FILES].find_one({"_id": prod_key}) is None           # product photo was reset
        # startup seeding never overwrites the admin's categories
        import server
        await server.seed_service_categories()
        assert (await db.service_categories.find_one({"id": "sc1"}))["name"] == "Plumber (edited)"
        assert await db.service_categories.count_documents({}) == 1
    run(go())


def test_catalogue_reset_keeps_shop_categories():
    from routes import data_safety
    assert "shop_categories" not in data_safety.CATALOGUE_COLLECTIONS
    assert set(reset_engine.CATEGORY_LEGAL_KEEP) >= {"service_categories", "shop_categories", "legal_pages"}
