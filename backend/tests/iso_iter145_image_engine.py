# Isolated tests for the resumable photo registration and the batched Whole App
# Reset engine. Runs ONLY against its own throw-away database:
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter145_image_engine.py -q -s
# Scale: ISO_SCALE=full runs 46,636 registrations and a 27,812-photo reset.
import asyncio
import io
import os
import sys
import time

import pytest

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from bson.binary import Binary  # noqa: E402
from pymongo.errors import ExecutionTimeout, OperationFailure  # noqa: E402

from core.db import db  # noqa: E402
from core import image_library as lib, image_registration as reg, reset_engine as rst  # noqa: E402
from core.batch_jobs import acquire_lease, release_lease  # noqa: E402

FULL = os.environ.get("ISO_SCALE") == "full"
REG_SIZES = [1000, 10000] + ([46636] if FULL else [])
RESET_SIZES = [1000, 10000] + ([27812] if FULL else [])
LOOP = asyncio.new_event_loop()


def run(coro):
    return LOOP.run_until_complete(coro)


_BASE = {}


def jpeg(i: int) -> bytes:
    """Unique, valid JPEG per i (a few real images + a unique trailer after EOI)."""
    b = _BASE.get(i % 64)
    if b is None:
        b = _BASE[i % 64] = _jpeg(i % 64)
    return b + b"SLC" + str(i).encode()


def _jpeg(i: int) -> bytes:
    from PIL import Image
    im = Image.new("RGB", (16, 16), ((i * 37) % 256, (i * 91) % 256, (i * 13) % 256))
    im.putpixel((i % 16, (i // 16) % 16), ((i // 256) % 256, 0, 255))
    im.putpixel(((i // 7) % 16, 3), (0, (i // 65536) % 256, 0))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=95)
    return b.getvalue()


async def wipe_iso():
    assert db.name == "referral_ecom_iso_img"
    for c in await db.list_collection_names():
        await db[c].delete_many({})


async def seed_files(n: int, start: int = 0):
    import hashlib
    rows, keys = [], []
    for i in range(start, start + n):
        d = jpeg(i)
        k = hashlib.sha1(d).hexdigest() + ".jpg"
        keys.append(k)
        rows.append({"_id": k, "data": Binary(d), "content_type": "image/jpeg", "bytes": len(d), "created_at": time.time()})
        if len(rows) == 2000:
            await db.product_image_files.insert_many(rows, ordered=False)
            rows = []
    if rows:
        await db.product_image_files.insert_many(rows, ordered=False)
    return keys


async def wait(job_id, coll="image_jobs", timeout=900):
    t = time.time()
    while time.time() - t < timeout:
        j = await db[coll].find_one({"id": job_id})
        if j["status"] not in ("running",):
            return j
        await asyncio.sleep(0.3)
    raise AssertionError("timeout")


@pytest.fixture(autouse=True)
def fresh():
    run(wipe_iso())
    run(lib.ensure_indexes())
    run(reg.ensure_indexes())
    yield


@pytest.mark.parametrize("n", REG_SIZES)
def test_registration_scale(n):
    async def go():
        keys = await seed_files(n)
        t = time.time()
        job = await reg.start("tester", "new")
        j = await wait(job["id"])
        dt = time.time() - t
        assert j["status"] == "completed", j
        assert j["registered"] == n and j["checked"] == n and j["failed"] == 0
        assert await db.image_library.count_documents({}) == n
        assert j["checkpoint"] == sorted(keys)[-1]
        # second pass: idempotent, nothing re-registered
        j2 = await wait((await reg.start("tester", "new"))["id"])
        assert j2["registered"] == 0 and j2["already_registered"] == n
        assert await db.image_library.count_documents({}) == n
        assert await db.product_image_files.count_documents({}) == n      # no new files
        print(f"\n[registration] {n} photos in {dt:.1f}s ({n / dt:.0f}/s), batches={j['batches']}, retries={j['retries']}")
    run(go())


def test_already_registered_invalid_and_missing_data():
    async def go():
        await seed_files(300)
        await db.product_image_files.insert_many([
            {"_id": "f" * 40 + ".jpg", "data": Binary(b"<html>not an image</html>"), "content_type": "image/jpeg"},
            {"_id": "e" * 40 + ".jpg", "content_type": "image/jpeg"},                       # no bytes
        ])
        d = await db.product_image_files.find_one({"_id": {"$regex": "^[0-9a]"}})
        await lib.register(d["_id"], bytes(d["data"]), "image/jpeg", origin="upload")    # pre-registered
        j = await wait((await reg.start("tester", "new"))["id"])
        assert j["status"] == "completed_with_failures"
        assert j["already_registered"] == 1 and j["registered"] == 299
        assert j["failed"] == 1 and j["fail_reasons"] == {"validation": 1}
        assert j["skipped"] == 1 and j["skip_reasons"] == {"record has no image data": 1}
        f = await db.image_registration_failures.find_one({"_id": "f" * 40 + ".jpg"})
        assert f["kind"] == "validation" and "not an image" in f["reason"]
        # retry failed records only: still invalid → still recorded, nothing else touched
        j2 = await wait((await reg.start("tester", "retry_failed"))["id"])
        assert j2["checked"] == 1 and j2["failed"] == 1
    run(go())


def test_timeout_and_getmore_failure_are_retried():
    async def go():
        await seed_files(600)
        orig, calls = reg._page, {"n": 0}

        async def flaky(source, cp, n):
            calls["n"] += 1
            if calls["n"] in (2, 3):
                raise ExecutionTimeout("operation exceeded time limit", 50, {"code": 50, "codeName": "MaxTimeMSExpired"})
            if calls["n"] == 4:
                raise OperationFailure("Executor error during getMore :: caused by :: operation exceeded time limit", 50)
            return await orig(source, cp, n)
        reg._page = flaky
        try:
            j = await wait((await reg.start("tester", "new"))["id"])
        finally:
            reg._page = orig
        assert j["status"] == "completed" and j["registered"] == 600 and j["retries"] >= 3, j
    run(go())


def test_persistent_timeout_stops_as_interrupted_then_resumes_from_checkpoint():
    async def go():
        keys = sorted(await seed_files(1000))
        orig, calls = reg._page, {"n": 0}

        async def dies_after_two(source, cp, n):
            calls["n"] += 1
            if calls["n"] > 2:
                raise ExecutionTimeout("operation exceeded time limit", 50, {"code": 50})
            return await orig(source, cp, n)
        reg._page = dies_after_two
        reg.BATCH_OLD = reg.BATCH
        try:
            job = await reg.start("tester", "new")
            await db.image_jobs.update_one({"id": job["id"]}, {"$set": {"batch_size": 200}})
            j = await wait(job["id"])
        finally:
            reg._page = orig
        assert j["status"] == "interrupted" and "50" in j["last_error"], j
        assert j["registered"] == 400 and j["checkpoint"] == keys[399]
        assert j["failed"] == 0            # the screen must not read this as success: status is interrupted
        j2 = await wait((await reg.start("tester", "resume"))["id"])
        assert j2["id"] == job["id"] and j2["status"] == "completed"
        assert j2["registered"] == 1000 and j2["checked"] == 1000 and j2["already_registered"] == 0
        assert await db.image_library.count_documents({}) == 1000
    run(go())


def test_pause_and_resume_and_crash_mid_run():
    async def go():
        await seed_files(3000)
        job = await reg.start("tester", "new")
        await db.image_jobs.update_one({"id": job["id"]}, {"$set": {"batch_size": 100}})
        await asyncio.sleep(1.0)
        await reg.pause(job["id"])
        j = await wait(job["id"])
        assert j["status"] == "paused" and 0 < j["checked"] < 3000, j
        # resume, then simulate a worker crash (task cancelled)
        await reg.start("tester", "resume")
        await asyncio.sleep(0.8)
        reg._tasks[job["id"]].cancel()
        await asyncio.sleep(0.3)
        j = await db.image_jobs.find_one({"id": job["id"]})
        assert j["status"] == "interrupted"
        j = await wait((await reg.start("tester", "resume"))["id"])
        assert j["status"] == "completed" and j["checked"] + 0 >= 3000
        assert j["registered"] + j["already_registered"] == j["checked"]
        assert await db.image_library.count_documents({}) == 3000
        assert j["resumes"] == 2
    run(go())


def test_concurrent_registration_is_refused():
    async def go():
        await seed_files(2000)
        job = await reg.start("tester", "new")
        with pytest.raises(RuntimeError):
            await reg.start("tester", "new")
        # a second worker (another pod) cannot take the lease either
        assert not await acquire_lease(reg.LEASE, "other-pod")
        # two runners on the same job: only one does the work
        await asyncio.gather(reg.run(job["id"]), asyncio.sleep(0))
        j = await wait(job["id"])
        assert j["status"] == "completed"
        assert await db.image_library.count_documents({}) == 2000
    run(go())


def test_url_and_content_dedup_no_duplicate_files():
    async def go():
        from core import image_store
        d = jpeg(424242)
        r1 = await image_store.store_bytes(d, "image/jpeg", original=d)
        r2 = await image_store.store_bytes(d, "image/jpeg", original=d)
        assert r1 == r2
        assert await db.product_image_files.count_documents({}) == 1
        assert await db.image_library.count_documents({}) == 1
        # look-alike (re-encoded) goes to review, never auto-merged
        from PIL import Image
        im = Image.open(io.BytesIO(_jpeg(5))).resize((64, 64))
        b = io.BytesIO(); im.save(b, "JPEG", quality=95)
        base = await image_store.store_bytes(b.getvalue(), "image/jpeg")
        im2 = Image.open(io.BytesIO(b.getvalue()))
        b2 = io.BytesIO(); im2.save(b2, "JPEG", quality=60)
        other = await image_store.store_bytes(b2.getvalue(), "image/jpeg")
        assert other != base
        row = await db.image_library.find_one({"ref": other})
        assert row["status"] == "pending_review", row["status"]
    run(go())


# ── Whole App Reset ──────────────────────────────────────────────────

async def seed_app(n_photos: int):
    keys = await seed_files(n_photos)
    await db.users.insert_many([{"id": "seed-admin", "email": "admin@x"}] + [{"id": f"u{i}"} for i in range(500)])
    await db.products.insert_many([{"id": f"p{i}", "vendor_id": f"v{i % 3}", "image_url": f"/api/img/{keys[i % len(keys)]}"}
                                   for i in range(3000)])
    await db.orders.insert_many([{"id": f"o{i}"} for i in range(1500)])
    await db.wallet_ledger.insert_many([{"id": f"w{i}"} for i in range(1200)])
    await db.settings.insert_one({"id": "global"})
    await db.reset_history.insert_one({"id": "old"})
    await db.backup_file_jobs.insert_one({"id": "b1", "scope": "photos"})
    return keys


KEEP = ["settings", "branding", "reset_history", "reset_jobs", "backup_file_jobs", "backup_file_chunks"]


@pytest.mark.parametrize("n", RESET_SIZES)
def test_whole_reset_single_run_clears_everything(n):
    async def go():
        await seed_app(n)
        t = time.time()
        job = await rst.start(actor={"id": "seed-admin"}, keep_user_id="seed-admin", keep_collections=KEEP, meta={})
        j = await wait(job["id"], "reset_jobs")
        dt = time.time() - t
        assert j["status"] == "completed", j
        assert j["verification"]["passed"] and j["verification"]["super_admin_kept"]
        assert await db.product_image_files.count_documents({}) == 0
        assert await db.image_library.count_documents({}) == 0
        assert await db.products.count_documents({}) == 0
        assert await db.users.count_documents({}) == 1
        for c in ("settings", "reset_history", "backup_file_jobs"):
            assert await db[c].count_documents({}) == 1, c
        pj = rst.public(j)
        assert pj["records_remaining"] == 0 and pj["records_deleted"] == pj["records_discovered"]
        print(f"\n[reset] {n} photos + 6.2k other records in {dt:.1f}s; photo pages={-(-n // rst.PAGE_BIG)}")
    run(go())


def test_reset_retries_transient_and_reports_partial_then_resume():
    async def go():
        await seed_app(1000)
        orig, calls = rst._delete, {"n": 0, "fail_orders": True}

        async def flaky(coll, ids):
            calls["n"] += 1
            if calls["n"] in (2, 5):
                raise ExecutionTimeout("operation exceeded time limit", 50, {"code": 50})
            if coll == "orders" and calls["fail_orders"]:
                raise OperationFailure("not authorized on db to execute command", 13)      # permanent
            return await orig(coll, ids)
        rst._delete = flaky
        try:
            job = await rst.start(actor={"id": "seed-admin"}, keep_user_id="seed-admin", keep_collections=KEEP, meta={})
            j = await wait(job["id"], "reset_jobs")
            assert j["status"] == "partially_completed", j["status"]
            assert j["verification"]["not_empty"] == {"orders": 1500}
            assert j["retries"] >= 2 and any(e["collection"] == "orders" for e in j["errors"])
            assert await db.product_image_files.count_documents({}) == 0     # photos still fully cleared
            calls["fail_orders"] = False
            await rst.resume(job["id"], {"id": "seed-admin"})
            j = await wait(job["id"], "reset_jobs")
        finally:
            rst._delete = orig
        assert j["status"] == "completed" and j["resumes"] == 1
        assert await db.orders.count_documents({}) == 0
    run(go())


def test_reset_interrupted_mid_photos_resumes_and_repeat_request_refused():
    async def go():
        await seed_app(3000)
        job = await rst.start(actor={"id": "seed-admin"}, keep_user_id="seed-admin", keep_collections=KEEP, meta={})
        with pytest.raises(RuntimeError):
            await rst.start(actor={"id": "seed-admin"}, keep_user_id="seed-admin", keep_collections=KEEP, meta={})
        for _ in range(200):
            j = await db.reset_jobs.find_one({"id": job["id"]})
            if j["current"] == "product_image_files" and j["collections"]["product_image_files"]["deleted"] > 0:
                break
            await asyncio.sleep(0.02)
        rst._tasks[job["id"]].cancel()
        await asyncio.sleep(0.3)
        j = await db.reset_jobs.find_one({"id": job["id"]})
        assert j["status"] == "interrupted"
        left = await db.product_image_files.count_documents({})
        assert 0 < left < 3000
        await release_lease(rst.LEASE, "x")
        await rst.resume(job["id"], {"id": "seed-admin"})
        j = await wait(job["id"], "reset_jobs")
        assert j["status"] == "completed"
        assert await db.product_image_files.count_documents({}) == 0
        assert j["collections"]["product_image_files"]["deleted"] == 3000
    run(go())


def test_catalogue_clear_keeps_images():
    async def go():
        keys = await seed_app(500)
        for c in ("products", "shop_categories"):
            await rst.clear_collection(c, page=200)
        assert await db.products.count_documents({}) == 0
        assert await db.product_image_files.count_documents({}) == 500
        assert await db.product_image_files.find_one({"_id": keys[0]})
    run(go())
