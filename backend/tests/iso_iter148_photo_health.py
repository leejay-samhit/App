# Isolated photo-health tests:  DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter148_photo_health.py -q
import asyncio
import os
import sys
import time
from datetime import datetime, timezone

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core.db import db  # noqa: E402
from core import photo_health as ph  # noqa: E402

LOOP = asyncio.new_event_loop()


def run(c):
    return LOOP.run_until_complete(c)


async def seed():
    assert db.name == "referral_ecom_iso_img"
    for c in await db.list_collection_names():
        await db[c].delete_many({})
    await db.users.insert_many([{"id": "a1", "role": "admin"}, {"id": "a2", "role": "admin"}, {"id": "c1", "role": "customer"}])
    await db.product_image_files.insert_one({"_id": "ok.jpg", "data": b"x"})
    await db.products.insert_many([
        {"id": "p1", "name": "Good", "image_url": "/api/img/ok.jpg"},
        {"id": "p2", "name": "Broken", "image_url": "/api/img/gone.jpg", "images": ["/api/img/ok.jpg"]},
        {"id": "p3", "name": "External", "image_url": "https://x/y.jpg"},
    ] + [{"id": f"q{i}", "image_url": "/api/img/ok.jpg"} for i in range(1200)])
    await db.image_assets.insert_many([{"source_url": "https://bad/1.jpg", "ok": False, "error": "404", "updated_at": time.time()},
                                       {"source_url": "https://good/1.jpg", "ok": True}])
    old = time.time() - 30 * 86400
    await db.image_library.insert_many([
        {"id": "img_unused", "key": "unused.jpg", "ref": "/api/img/unused.jpg", "library_created": True, "created_at": old, "status": "active", "stored_bytes": 1000},
        {"id": "img_used", "key": "ok.jpg", "ref": "/api/img/ok.jpg", "library_created": True, "created_at": old, "status": "active", "stored_bytes": 10},
        {"id": "img_new", "key": "new.jpg", "ref": "/api/img/new.jpg", "library_created": True, "created_at": time.time(), "status": "active"},
        {"id": "img_rev", "key": "rev.jpg", "ref": "/api/img/rev.jpg", "library_created": True, "created_at": time.time(), "status": "pending_review"},
    ])


def test_summary_counts_and_single_send_per_slot():
    async def go():
        await seed()
        r = await ph.run("2026-11-29@09:00", "9 AM")
        s = r["summary"]
        assert s["failed_links"]["count"] == 1 and s["failed_links"]["new_24h"] == 1
        assert s["broken_products"]["count"] == 1 and s["broken_products"]["checked"] == 1203
        assert s["broken_products"]["samples"][0]["product_id"] == "p2"
        assert s["unused"]["count"] == 1 and s["unused"]["samples"][0]["image_id"] == "img_unused"
        assert s["pending_review"] == 1 and r["healthy"] is False
        assert await db.notifications.count_documents({"kind": "admin"}) == 2          # both admins, not the customer
        n = await db.notifications.find_one({"user_id": "a1"})
        assert n["action_url"] == "/admin/image-library" and "1 failed photo link (" in n["body"]
        # second worker / second tick for the same slot → nothing sent again
        assert await ph.run("2026-11-29@09:00", "9 AM") is None
        assert await db.notifications.count_documents({"kind": "admin"}) == 2
        assert await db.image_library.count_documents({}) == 4 and await db.products.count_documents({}) == 1203   # read-only
    run(go())


def test_due_slot_ist():
    utc = timezone.utc
    assert ph.due_slot(datetime(2026, 11, 29, 3, 30, tzinfo=utc)) == ("2026-11-29@09:00", "9 AM")     # 09:00 IST
    assert ph.due_slot(datetime(2026, 11, 29, 14, 30, tzinfo=utc)) == ("2026-11-29@20:00", "8 PM")    # 20:00 IST
    assert ph.due_slot(datetime(2026, 11, 29, 3, 29, tzinfo=utc)) is None                             # 08:59 IST
    assert ph.due_slot(datetime(2026, 11, 29, 7, 0, tzinfo=utc)) is None                              # 12:30 IST
