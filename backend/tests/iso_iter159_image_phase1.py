# Image Library Phase 1 — accuracy + 50 KB. ISOLATED db, real Pillow images.
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter159_image_phase1.py -q
import asyncio
import io
import os
import sys
import uuid

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from PIL import Image, ImageDraw  # noqa: E402
from core import image_library as lib, image_store  # noqa: E402
from core.db import db  # noqa: E402

LOOP = asyncio.new_event_loop()


def run(c):
    return LOOP.run_until_complete(c)


def photo(size=(1280, 1280), body=(30, 30, 30), accent=(240, 200, 0), fmt="JPEG", q=95, noise=True):
    """A product-shot-like image: white background, a centred object."""
    im = Image.new("RGB", (1000, 1000), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([380, 150, 620, 850], fill=body)
    d.ellipse([400, 120, 600, 260], fill=accent)
    if noise:
        import random
        rnd = random.Random(7)
        for _ in range(4000):
            x, y = rnd.randrange(1000), rnd.randrange(1000)
            d.point((x, y), fill=(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)))
    im = im.resize(size, Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, format=fmt, quality=q)
    return b.getvalue()


async def fresh():
    assert db.name == "referral_ecom_iso_img"
    for c in ("image_library", "product_image_files", "image_originals", "image_audit"):
        await db[c].delete_many({})


def test_new_uploads_are_small_and_suggestions_are_accurate():
    async def go():
        await fresh()
        # 1) big upload → ≤800 px WebP, under 50 KB
        big = photo()
        assert len(big) > 150_000
        ref = await image_store.store_bytes(*image_store._normalise_bytes(big)[:2], original=big)
        row = await db.image_library.find_one({"ref": ref})
        assert row["stored_bytes"] <= 50 * 1024 and max(row["width"], row["height"]) <= 800
        assert row["content_type"] == "image/webp" and row["status"] == "approved" and row["decision"] == "auto_approved"
        # 2) same photo at another size + compression → recognised as a variant, not unrelated
        small = photo(size=(679, 679), q=60)
        data, ct, _ = image_store._normalise_bytes(small)
        ref2 = await image_store.store_bytes(data, ct, original=small)
        r2 = await db.image_library.find_one({"ref": ref2})
        if r2["id"] != row["id"]:
            rel = [c["relation"] for c in r2["candidates"]]
            assert rel and rel[0] in ("same_photo", "possible_variant"), r2["candidates"]
        # 3) same layout, different product colours (flashlight vs toner) → NOT suggested
        toner = photo(body=(240, 170, 190), accent=(250, 240, 245))
        d3, c3, _ = image_store._normalise_bytes(toner)
        ref3 = await image_store.store_bytes(d3, c3, original=toner)
        r3 = await db.image_library.find_one({"ref": ref3})
        assert all(c["image_id"] != row["id"] for c in r3["candidates"]), r3["candidates"]
        # 4) tiny image → manual review, never auto-approved
        tiny = photo(size=(90, 90))
        ref4 = await image_store.store_bytes(tiny, "image/jpeg")
        r4 = await db.image_library.find_one({"ref": ref4})
        assert r4["status"] == "pending_review" and "low_resolution" in r4["review_reasons"]
        # every decision audited
        assert await db.image_audit.count_documents({"event": {"$in": ["auto_approved", "sent_to_review"]}}) >= 3
        # identical upload → no second file / record
        n_files, n_lib = await db.product_image_files.count_documents({}), await db.image_library.count_documents({})
        await image_store.store_bytes(*image_store._normalise_bytes(big)[:2], original=big)
        assert await db.product_image_files.count_documents({}) == n_files and await db.image_library.count_documents({}) == n_lib
    run(go())


def test_optimise_existing_in_place_keeps_refs_and_can_roll_back():
    async def go():
        await fresh()
        import httpx
        import server
        import uuid
        from core.security import create_access_token
        uid, sid = f"a-{uuid.uuid4().hex[:6]}", uuid.uuid4().hex
        await db.users.insert_one({"id": uid, "email": f"{uid}@t.com", "role": "admin", "admin_role": "super_admin",
                                   "active_session_ids": [sid], "is_blocked": False})
        h = {"Authorization": f"Bearer {create_access_token(uid, f'{uid}@t.com', 'admin', sid=sid)}"}
        old = photo(size=(1280, 1280), q=95)
        key = "a" * 40 + ".jpg"                                       # a legacy, un-optimised file
        from bson.binary import Binary
        await db.product_image_files.insert_one({"_id": key, "data": Binary(old), "bytes": len(old), "content_type": "image/jpeg"})
        await lib.register(key, old, "image/jpeg", origin="backfill")
        await db.products.insert_one({"id": "p-" + uid, "image_url": f"/api/img/{key}"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://t/api", timeout=60) as c:
            r = (await c.post("/admin/image-library/jobs/optimize", headers=h, json={"dry_run": True})).json()
            assert r["optimized"] and (await db.product_image_files.find_one({"_id": key}))["bytes"] == len(old)   # dry run changes nothing
            r = (await c.post("/admin/image-library/jobs/optimize", headers=h, json={})).json()
            assert r["optimized"][0]["to"] <= 50 * 1024, r
            f = await db.product_image_files.find_one({"_id": key})
            assert f["bytes"] <= 50 * 1024 and f["content_type"] == "image/webp"
            assert (await db.products.find_one({"id": "p-" + uid}))["image_url"] == f"/api/img/{key}"       # reference untouched
            assert (await c.get(f"http://t/api/img/{key}")).status_code == 200
            assert await db.image_originals.count_documents({"reason": "pre_optimize"}) == 1                 # original kept
            row = await db.image_library.find_one({"key": key})
            assert (await c.post(f"/admin/image-library/items/{row['id']}/restore-original", headers=h)).status_code == 200
            assert (await db.product_image_files.find_one({"_id": key}))["bytes"] == len(old)
            # idempotent: a second run doesn't touch it again
            assert (await c.post("/admin/image-library/jobs/optimize", headers=h, json={})).json()["optimized"] == []
    run(go())


def test_broken_link_removed_only_when_confirmed():
    from core import photo_health
    _db = db
    async def go():
        pid, vid = "p-" + uuid.uuid4().hex[:6], "v-" + uuid.uuid4().hex[:6]
        src = photo(accent=(10, 200, 90))
        good_ref = await image_store.store_bytes(*image_store._normalise_bytes(src)[:2], original=src)
        imgs = ["/api/img/gone-" + pid] + ([good_ref] if good_ref else [])
        await _db.products.insert_one({"id": pid, "vendor_id": vid, "name": "t", "image_url": imgs[0], "images": imgs})
        prev = await photo_health.unlink_broken(dry_run=True, recheck_delay=0)
        assert any(r["product_id"] == pid for r in prev["removed"])
        assert (await _db.products.find_one({"id": pid}))["image_url"] == imgs[0]      # dry run changes nothing
        await photo_health.unlink_broken(recheck_delay=0)
        p = await _db.products.find_one({"id": pid})
        assert imgs[0] not in p["images"] and p["image_url"] != imgs[0]
        if good_ref:
            assert good_ref in p["images"]                                              # healthy link kept
        f = await _db[lib.FLAGS].find_one({"product_id": pid})
        assert f["kind"] == "broken_link" and f["status"] == "needs_replacement"
        assert await _db[lib.AUDIT].find_one({"event": "broken_link_removed", "details.product_id": pid})
    run(go())


def test_merge_duplicate_repoints_products_and_undo_restores():
    from routes import image_library as R
    A = {"id": "adm", "email": "a@t"}
    async def go():
        s1, s2 = photo(accent=(200, 20, 20)), photo(accent=(20, 20, 200))
        r1 = await image_store.store_bytes(*image_store._normalise_bytes(s1)[:2], original=s1)
        r2 = await image_store.store_bytes(*image_store._normalise_bytes(s2)[:2], original=s2)
        k = await db[lib.LIB].find_one({"ref": r1}); d = await db[lib.LIB].find_one({"ref": r2})
        await db[lib.LIB].update_many({"id": {"$in": [k["id"], d["id"]]}}, {"$set": {"status": "approved"}})
        pid = "pm-" + uuid.uuid4().hex[:6]
        await db.products.insert_one({"id": pid, "name": "Merge test", "image_url": r2, "images": [r2, r1]})
        try:
            await R.merge_duplicate({"keep_id": k["id"], "drop_id": d["id"]}, A)
            assert False, "needs confirm"
        except Exception as e:
            assert getattr(e, "status_code", 0) == 400
        m = await R.merge_duplicate({"keep_id": k["id"], "drop_id": d["id"], "confirm": True}, A)
        p = await db.products.find_one({"id": pid})
        assert p["image_url"] == r1 and p["images"] == [r1]                       # no duplicate entry
        assert (await db[lib.LIB].find_one({"id": d["id"]}))["status"] == "trashed"
        assert await db.product_image_files.find_one({"_id": d["key"]})          # file kept for undo
        await R.undo_merge(m["merge_id"], A)
        p = await db.products.find_one({"id": pid})
        assert p["image_url"] == r2 and p["images"] == [r2, r1]
        assert (await db[lib.LIB].find_one({"id": d["id"]}))["status"] == "approved"
        # undo never overwrites a product edited after the merge
        pid2 = "pm2-" + uuid.uuid4().hex[:6]
        await db.products.insert_one({"id": pid2, "name": "Merge test 2", "image_url": r2, "images": [r2]})
        m2 = await R.merge_duplicate({"keep_id": k["id"], "drop_id": d["id"], "confirm": True}, A)
        await db.products.update_one({"id": pid2}, {"$set": {"images": [r1, "/api/img/new.webp"]}})
        u = await R.undo_merge(m2["merge_id"], A)
        assert pid2 in u["skipped_changed_since"]
        assert (await db.products.find_one({"id": pid2}))["images"] == [r1, "/api/img/new.webp"]
        v = await R.products_view(q="Merge test", page=1, limit=5, only="", _=A)
        assert v["items"][0]["approved"] == 2 and not v["items"][0]["has_issue"]
        o = await R.overview(A)
        assert o["stored_files"] >= 2 and "files_over_target" in o and o["unique_images"] <= o["all_records"]
    run(go())
