# Isolated campaign engine tests:  DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter150_campaigns.py -q
import asyncio
import os
import sys
from datetime import datetime, timezone

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core.db import db  # noqa: E402
from core import campaigns as cp  # noqa: E402

LOOP = asyncio.new_event_loop()


def run(c):
    return LOOP.run_until_complete(c)


async def seed():
    assert db.name == "referral_ecom_iso_img"
    for c in await db.list_collection_names():
        await db[c].delete_many({})
    await db.settings.insert_one({"id": "branding", "colors": {"primary": "#143D2E"}, "gradient": {}})
    await db.users.insert_many([{"id": "v1", "is_vendor": True, "vendor_status": "approved"}, {"id": "v2", "is_vendor": True, "vendor_status": "pending"}])
    await db.products.insert_many([
        {"id": "ok", "vendor_id": "v1", "category": "Sweets", "price": 100, "stock": 5},
        {"id": "nostock", "vendor_id": "v1", "category": "Sweets", "price": 100, "stock": 0},
        {"id": "unapproved", "vendor_id": "v2", "category": "Sweets", "price": 100, "stock": 5},
        {"id": "free", "vendor_id": "v1", "category": "Sweets", "price": 0, "stock": 5},
    ])
    await db.pincodes.insert_one({"pincode": "600001", "state": "Tamil Nadu"})


def test_catalogue_seed_is_idempotent_and_keeps_edits():
    async def go():
        await seed()
        n = await cp.seed_catalogue()
        assert n >= 50
        await db.campaigns.update_one({"id": "pongal"}, {"$set": {"banner.title": "Edited"}})
        assert await cp.seed_catalogue() == 0
        assert (await db.campaigns.find_one({"id": "pongal"}))["banner"]["title"] == "Edited"
        assert cp.window_for(await db.campaigns.find_one({"id": "deepavali"})) is None        # movable: no date until admin sets it
        # future verified dates → scheduled, then live automatically
        await db.campaigns.update_one({"id": "holi"}, {"$set": {"dates": [{"start": "2099-03-01", "end": "2099-03-02", "verified": True}]}})
        assert (await cp.set_status("holi", "active", {"id": "a"}))["status"] == "scheduled"
    run(go())


def test_activation_palette_region_products_and_restore():
    async def go():
        await seed()
        await cp.seed_catalogue()
        today = datetime.now(cp.IST).date().isoformat()
        await db.campaigns.update_one({"id": "deepavali"}, {"$set": {"dates": [{"start": today, "end": today, "verified": True}],
                                                                       "colors": {"primary": "#4C1D95"}, "products.categories": ["Sweets"]}})
        await cp.set_status("deepavali", "active", {"id": "a"})
        b = await db.settings.find_one({"id": "branding"})
        assert b["colors"]["primary"] == "#4C1D95" and b["pre_festival_colors"]["primary"] == "#143D2E"
        r = await cp.resolve("600001")
        assert r["campaign"]["id"] == "deepavali"
        assert [p["id"] for p in r["campaign"]["products"]] == ["ok"]                      # stock, approval, price checks
        assert await db.products.find_one({"id": "ok"}, {"_id": 0, "price": 1}) == {"price": 100}   # prices untouched
        # regional campaign: Pongal only for Tamil Nadu, higher priority
        await db.campaigns.update_one({"id": "pongal"}, {"$set": {"dates": [{"start": today, "end": today, "verified": True}], "priority": 90}})
        await cp.set_status("pongal", "active", {"id": "a"})
        assert (await cp.resolve("600001"))["campaign"]["id"] == "pongal"
        assert (await cp.resolve("110001"))["campaign"]["id"] == "deepavali"
        assert (await db.settings.find_one({"id": "branding"}))["colors"]["primary"] == "#4C1D95"   # regional never re-colours the app
        # expiry: window over → ended + brand palette restored
        await db.campaigns.update_many({}, {"$set": {"dates": [{"start": "2020-01-01", "end": "2020-01-02", "verified": True}]}})
        await cp.tick()
        assert await db.campaigns.count_documents({"status": "active"}) == 0
        b = await db.settings.find_one({"id": "branding"})
        assert b["colors"]["primary"] == "#143D2E" and "festival" not in b
        assert (await cp.resolve("600001"))["campaign"] is None
    run(go())


def test_fixed_date_window():
    c = {"fixed_date": "11-14"}
    w = cp.window_for(c, datetime(2026, 11, 14, 6, 0, tzinfo=timezone.utc))
    assert w["live"] and w["start"] == "2026-11-14"
    assert cp.window_for(c, datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc))["live"] is False
