"""Admin → Data safety (Nov 2026).

  • Restore test for a prepared full backup: the locked file is decrypted and
    restored into a separate scratch database, then every collection count,
    every product's image links and the image-library metadata are compared
    with what was packed. A backup is only marked "restore-verified" after
    that comparison passes.
  • Shop Catalogue Reset (all vendors): clears the shop catalogue only. The
    central image library, photo files, URL map, accounts, orders, carts,
    payments, wallets and every other operational record are kept.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import time
import uuid
from typing import Any, Dict, List

from fastapi import APIRouter, Body, Depends, HTTPException

from core.db import db
from core.security import require_admin_role

router = APIRouter(tags=["data-safety"])
log = logging.getLogger("data_safety")
SUPER = require_admin_role("super_admin")

# What Shop Catalogue Reset clears (whole collections) …
CATALOGUE_COLLECTIONS = [
    "products", "shop_categories", "products_master_cache", "product_import_records",
    "catalogue_versions", "catalogue_staging", "catalogue_upload_chunks", "catalogue_import_jobs",
    "product_image_flags",
]
# … and the catalogue-owned images it explicitly keeps.
IMAGE_COLLECTIONS = ["image_library", "product_image_files", "image_assets", "image_originals", "image_audit"]


def _scratch_db():
    name = f"{db.name}__restore_check"
    assert name.endswith("__restore_check")          # never the live database
    return db.client[name]


def _image_digest(rows: List[Dict[str, Any]]) -> str:
    h = hashlib.sha256()
    for r in sorted(rows, key=lambda x: str(x.get("id"))):
        h.update(json.dumps([r.get("id"), r.get("image_url"), r.get("images")], sort_keys=True, default=str).encode())
    return h.hexdigest()


async def _clear_scratch(sdb) -> None:
    for c in await sdb.list_collection_names():
        await sdb[c].delete_many({})


async def _restore_check(check_id: str, job: Dict[str, Any], password: str) -> None:
    from routes.backup import _decrypt_to_temp, _json_revive, _rm
    locked = plain = None
    sdb = _scratch_db()
    try:
        fd, locked = tempfile.mkstemp(prefix="slc-verify-", suffix=".slcbak")
        with os.fdopen(fd, "wb") as f:
            async for ch in db.backup_file_chunks.find({"job_id": job["id"]}).sort("seq", 1):
                f.write(ch["data"])
        plain = await asyncio.to_thread(_decrypt_to_temp, locked, password)
        await _clear_scratch(sdb)
        import ijson
        restored: Dict[str, int] = {}
        with open(plain, "rb") as fh:
            it = ijson.kvitems(fh, "collections", use_float=True)
            while True:
                nxt = await asyncio.to_thread(next, it, None)
                if nxt is None:
                    break
                name, rows = nxt
                docs = [_json_revive(r) for r in rows]
                for i in range(0, len(docs), 500):
                    await sdb[name].insert_many(docs[i:i + 500], ordered=False)
                restored[name] = await sdb[name].count_documents({})
                await db.backup_restore_checks.update_one({"id": check_id}, {"$set": {"progress": len(restored), "current": name}})
        packed = job.get("counts") or {}
        mismatches = []
        for name, n in packed.items():
            got = restored.get(name, 0)
            if int(n or 0) != got:
                mismatches.append({"collection": name, "packed": n, "restored": got})
        # Exact image links: every product's cover + gallery must match the live catalogue.
        live_rows = await db.products.find({}, {"_id": 0, "id": 1, "image_url": 1, "images": 1}).to_list(None)
        back_rows = await sdb.products.find({}, {"_id": 0, "id": 1, "image_url": 1, "images": 1}).to_list(None)
        links_ok = _image_digest(live_rows) == _image_digest(back_rows)
        lib_live = await db.image_library.count_documents({})
        lib_back = restored.get("image_library", 0)
        url_live = await db.image_assets.count_documents({})
        url_back = restored.get("image_assets", 0)
        binaries_included = [c for c in ("product_image_files", "image_originals") if restored.get(c)]
        ok = not mismatches and links_ok and not binaries_included
        result = {
            "status": "passed" if ok else "failed",
            "collections_restored": len(restored),
            "documents_restored": sum(restored.values()),
            "mismatches": mismatches[:50],
            "product_image_links_identical": links_ok,
            "products": {"live": len(live_rows), "restored": len(back_rows)},
            "image_library": {"live": lib_live, "restored": lib_back},
            "image_urls": {"live": url_live, "restored": url_back},
            "image_binaries_in_backup": binaries_included,
            "finished_at": time.time(),
        }
        await db.backup_restore_checks.update_one({"id": check_id}, {"$set": result})
        await db.backup_file_jobs.update_one({"id": job["id"]}, {"$set": {"restore_check": {
            "id": check_id, "status": result["status"], "at": time.time()}}})
    except Exception as e:  # noqa: BLE001
        msg = "wrong password" if "password" in type(e).__name__.lower() else (str(e) or type(e).__name__)
        await db.backup_restore_checks.update_one({"id": check_id}, {"$set": {"status": "failed", "error": msg[:300], "finished_at": time.time()}})
    finally:
        try:
            await _clear_scratch(sdb)
        except Exception:
            log.warning("restore check %s: scratch cleanup failed", check_id)
        _rm(locked, plain)


@router.post("/admin/backup/file/jobs/{job_id}/restore-check")
async def start_restore_check(job_id: str, payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(SUPER)):
    job = await db.backup_file_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job or job.get("status") != "ready" or job.get("scope") != "app":
        raise HTTPException(404, "No finished full-app backup with that id")
    if await db.backup_restore_checks.find_one({"status": "running", "started_at": {"$gt": time.time() - 1800}}):
        raise HTTPException(409, "A restore test is already running")
    check_id = str(uuid.uuid4())
    await db.backup_restore_checks.insert_one({"id": check_id, "job_id": job_id, "status": "running",
                                               "started_at": time.time(), "by": admin["id"], "progress": 0})
    asyncio.create_task(_restore_check(check_id, job, payload.get("password") or ""))
    return {"check_id": check_id, "status": "running"}


@router.get("/admin/backup/restore-checks/{check_id}")
async def restore_check_status(check_id: str, _: Dict[str, Any] = Depends(SUPER)):
    row = await db.backup_restore_checks.find_one({"id": check_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Not found")
    return row


@router.get("/admin/backup/latest-full")
async def latest_full_backup(_: Dict[str, Any] = Depends(SUPER)):
    job = await db.backup_file_jobs.find_one({"scope": "app"}, {"_id": 0, "manifest": 0, "failure_details": 0},
                                             sort=[("created_at", -1)])
    return {"job": job}


# ── Shop Catalogue Reset ────────────────────────────────────────────

async def _catalogue_preview() -> Dict[str, Any]:
    from routes.backup import safe_count
    delete = {c: await safe_count(c) for c in CATALOGUE_COLLECTIONS}
    keep_images = {c: await safe_count(c) for c in IMAGE_COLLECTIONS}
    keep_ops = {c: await safe_count(c) for c in ("users", "orders", "cart_items", "transactions", "wallet_topups",
                                                  "withdrawals", "tickets", "vendor_sales", "product_reviews", "stock_movements")}
    blocks = await db.shop_layout_blocks.count_documents({"product_ids.0": {"$exists": True}})
    return {"delete": delete, "layout_blocks_emptied": blocks, "keep_images": keep_images, "keep_operational": keep_ops}


@router.get("/admin/system/reset-shop-catalogue/preview")
async def catalogue_reset_preview(_: Dict[str, Any] = Depends(SUPER)):
    return await _catalogue_preview()


@router.post("/admin/system/reset-shop-catalogue")
async def catalogue_reset(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(SUPER)):
    from core.danger import get_danger_pin_hash, verify_danger_pin
    if not await get_danger_pin_hash():
        raise HTTPException(400, "Danger PIN not set. Please set it in Admin → Admin access.")
    # 5 wrong PINs in 15 minutes lock this destructive action for that admin.
    since = time.time() - 900
    fails = await db.security_events.count_documents({"type": "danger_pin_failed", "actor_id": admin["id"], "ts": {"$gt": since}})
    if fails >= 5:
        raise HTTPException(429, "Too many wrong Danger PIN attempts. Try again in 15 minutes.")
    if not await verify_danger_pin(payload.get("danger_pin") or ""):
        await db.security_events.insert_one({"type": "danger_pin_failed", "actor_id": admin["id"], "ts": time.time(), "action": "reset_shop_catalogue"})
        raise HTTPException(401, "Invalid Danger PIN")
    if (payload.get("confirm_phrase") or "").strip().upper() != "RESET SHOP":
        raise HTTPException(400, 'Type "RESET SHOP" to confirm')
    if not payload.get("backup_downloaded") and not payload.get("backup_skipped"):
        raise HTTPException(400, "Download the backup file first — restores are only possible from that file.")
    if payload.get("backup_downloaded") and not payload.get("backup_skipped"):
        # Don't take the screen's word for it: a finished full backup from the
        # last 24 hours must exist on the server.
        from datetime import datetime, timedelta, timezone
        since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        if not await db.backup_file_jobs.find_one({"scope": "app", "status": "ready", "created_at": {"$gte": since}}, {"_id": 1}):
            raise HTTPException(400, "No complete backup from the last 24 hours was found. Download one first.")
    before = await _catalogue_preview()
    summary: Dict[str, int] = {}
    for c in CATALOGUE_COLLECTIONS:
        summary[c] = (await db[c].delete_many({})).deleted_count
    summary["layout_blocks_emptied"] = (await db.shop_layout_blocks.update_many(
        {"product_ids.0": {"$exists": True}}, {"$set": {"product_ids": []}})).modified_count
    after_images = {c: await db[c].count_documents({}) for c in IMAGE_COLLECTIONS}
    images_intact = after_images == before["keep_images"]
    try:
        from routes.products_public import bust_products_public_caches
        bust_products_public_caches()
    except Exception:
        pass
    entry = {"id": str(uuid.uuid4()), "kind": "shop_catalogue", "at": time.time(), "by": admin["id"],
             "by_email": admin.get("email"), "summary": summary, "images_kept": after_images,
             "images_intact": images_intact, "backup_skipped": bool(payload.get("backup_skipped") and not payload.get("backup_downloaded"))}
    await db.reset_history.insert_one(dict(entry))
    return {"ok": True, **entry}


@router.get("/admin/system/reset-history")
async def reset_history(_: Dict[str, Any] = Depends(SUPER)):
    rows = await db.reset_history.find({}, {"_id": 0}).sort("at", -1).limit(30).to_list(30)
    return {"items": rows}
