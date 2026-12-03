"""Admin → Image library (Nov 2026).

Overview counts, library browser, look-alike review (approve / reject with an
approved alternative / request replacement), settings and the background
backfill that registers photos stored before the library existed.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from core import image_library as lib
from core.db import db
from core.security import require_admin_role

router = APIRouter(tags=["image-library"])
ADMIN = require_admin_role("super_admin", "products_manager")
_OVERVIEW_CACHE: Dict[str, Any] = {"at": 0.0, "data": None}


def _pub(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in ("_id", "phash_bands", "history")}


async def _shared_counts() -> Dict[str, int]:
    """Photos used by 2+ vendors (one aggregation, cached with the overview)."""
    pipe = [
        {"$project": {"vendor_id": 1, "imgs": {"$setUnion": [{"$ifNull": ["$images", []]}, [{"$ifNull": ["$image_url", ""]}]]}}},
        {"$unwind": "$imgs"},
        {"$match": {"imgs": {"$regex": "^/api/img/"}}},
        {"$group": {"_id": "$imgs", "vendors": {"$addToSet": "$vendor_id"}, "products": {"$sum": 1}}},
        {"$project": {"v": {"$size": "$vendors"}, "products": 1}},
        {"$group": {"_id": None, "shared": {"$sum": {"$cond": [{"$gt": ["$v", 1]}, 1, 0]}},
                    "refs": {"$sum": "$products"}, "used": {"$sum": 1}}},
    ]
    rows = await db.products.aggregate(pipe, allowDiskUse=True).to_list(1)
    r = rows[0] if rows else {}
    return {"shared_across_vendors": r.get("shared", 0), "product_references": r.get("refs", 0), "images_in_use": r.get("used", 0)}


@router.get("/admin/image-library/overview")
async def overview(_: Dict[str, Any] = Depends(ADMIN)):
    if _OVERVIEW_CACHE["data"] and time.time() - _OVERVIEW_CACHE["at"] < 30:
        return _OVERVIEW_CACHE["data"]
    by_status = {s: 0 for s in lib.STATUSES}
    async for r in db[lib.LIB].aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}}}]):
        by_status[r["_id"] or "approved"] = r["n"]
    sizes = await db[lib.LIB].aggregate([{"$group": {"_id": None, "o": {"$sum": "$original_bytes"}, "s": {"$sum": "$stored_bytes"}}}]).to_list(1)
    st = await db.app_state.find_one({"_id": "image_library_stats"}) or {}
    repeated = await db.image_assets.aggregate([{"$match": {"seen": {"$gt": 1}}},
                                                {"$group": {"_id": None, "urls": {"$sum": 1}, "repeats": {"$sum": {"$subtract": ["$seen", 1]}}}}]).to_list(1)
    rep = repeated[0] if repeated else {}
    data = {
        "unique_images": sum(by_status.values()),
        "stored_files": await db.product_image_files.estimated_document_count(),
        "registered_urls": await db.image_assets.estimated_document_count(),
        "failed_urls": await db.image_assets.count_documents({"ok": False}),
        "repeated_urls": rep.get("urls", 0),
        "repeated_url_hits": rep.get("repeats", 0),
        "exact_duplicates_prevented": int(st.get("content_duplicates", 0)),
        "url_reuses": int(st.get("url_reused", 0)),
        "new_images_processed": int(st.get("new_images", 0)),
        "by_status": by_status,
        "original_bytes": (sizes[0]["o"] if sizes else 0),
        "stored_bytes": (sizes[0]["s"] if sizes else 0),
        "compression_saved_bytes": max(0, (sizes[0]["o"] - sizes[0]["s"]) if sizes else 0),
        "needs_replacement_products": await db[lib.FLAGS].count_documents({"status": "needs_replacement"}),
        "unregistered_files": max(0, await db.product_image_files.estimated_document_count() - sum(by_status.values())),
        **(await _shared_counts()),
        "settings": await lib.get_settings(),
        "registration": (await _reg().status())["current"],
        "generated_at": time.time(),
    }
    data["not_used_by_products"] = max(0, data["unique_images"] - data["images_in_use"])
    _OVERVIEW_CACHE.update(at=time.time(), data=data)
    return data


async def _first_product(ref: str) -> Optional[Dict[str, Any]]:
    return await db.products.find_one(lib.ref_query(ref), {"_id": 0, "id": 1, "name": 1, "category": 1, "vendor_id": 1})


@router.get("/admin/image-library/items")
async def list_items(status: Optional[str] = None, q: Optional[str] = None,
                     page: int = Query(1, ge=1, le=10000), limit: int = Query(30, ge=1, le=60),
                     _: Dict[str, Any] = Depends(ADMIN)):
    query: Dict[str, Any] = {}
    if status:
        if status not in lib.STATUSES:
            raise HTTPException(400, "unknown status")
        query["status"] = status
    if q and q.strip():
        s = q.strip()[:120]
        ors: List[Dict[str, Any]] = [{"id": s}, {"key": {"$regex": "^" + re.escape(s)}}, {"first_source_url": s}]
        if re.fullmatch(r"[0-9a-fA-F]{64}", s):
            ors += [{"sha256": s.lower()}, {"original_sha256s": s.lower()}]
        asset = await db.image_assets.find_one({"source_url": s}, {"_id": 0, "ref": 1})
        if asset and asset.get("ref"):
            ors.append({"ref": asset["ref"]})
        refs = set()
        async for p in db.products.find({"$or": [{"name": {"$regex": re.escape(s), "$options": "i"}}, {"id": s}, {"vendor_id": s}]},
                                        {"_id": 0, "image_url": 1, "images": 1}).limit(60):
            for r in [p.get("image_url"), *(p.get("images") or [])]:
                if isinstance(r, str) and r.startswith("/api/img/"):
                    refs.add(r)
        if refs:
            ors.append({"ref": {"$in": list(refs)}})
        query["$or"] = ors
    total = await db[lib.LIB].count_documents(query)
    rows = await db[lib.LIB].find(query, {"_id": 0, "phash_bands": 0}).sort("created_at", -1) \
        .skip((page - 1) * limit).limit(limit).to_list(limit)

    async def enrich(r):
        refs = await lib.references(r["ref"], limit=1)
        r["references"] = refs["count"]
        r["vendor_count"] = refs["vendor_count"]
        r["product"] = refs["products"][0] if refs["products"] else None
        return r
    rows = await asyncio.gather(*[enrich(r) for r in rows])
    return {"items": rows, "total": total, "page": page, "limit": limit}


async def _alternatives(doc: Dict[str, Any], refs: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Approved photos that could stand in for this one: its look-alike
    candidates, other photos of the same products, and photos of products
    with the same name / catalogue id."""
    seen, out = {doc["ref"]}, []

    async def add(ref: str, why: str, similarity: Optional[float] = None, relation: Optional[str] = None):
        if ref in seen:
            return
        seen.add(ref)
        row = await db[lib.LIB].find_one({"ref": ref, "status": "approved"}, {"_id": 0, "phash_bands": 0})
        if not row or not await db.product_image_files.find_one({"_id": row["key"]}, {"_id": 1}):
            return
        u = await lib.references(ref, limit=1)
        out.append({**row, "reason": why, "similarity": similarity, "relation": relation, "references": u["count"],
                    "vendor_count": u["vendor_count"], "product": u["products"][0] if u["products"] else None})

    for c in doc.get("candidates") or []:
        await add(c["ref"], "looks alike", c.get("similarity"), c.get("relation"))
    names = set()
    for p in refs["products"][:20]:
        full = await db.products.find_one({"id": p["id"]}, {"_id": 0, "images": 1, "image_url": 1, "name": 1, "catalogue_id": 1})
        if not full:
            continue
        names.add(full.get("name"))
        for r in [full.get("image_url"), *(full.get("images") or [])]:
            if isinstance(r, str) and r.startswith("/api/img/"):
                await add(r, "other photo of the same product")
    for name in [n for n in names if n][:5]:
        async for p in db.products.find({"name": name}, {"_id": 0, "image_url": 1, "images": 1}).limit(10):
            for r in [p.get("image_url"), *(p.get("images") or [])]:
                if isinstance(r, str) and r.startswith("/api/img/"):
                    await add(r, "same product name, other listing")
        if len(out) >= 12:
            break
    return out[:12]


async def _get(image_id: str) -> Dict[str, Any]:
    doc = await db[lib.LIB].find_one({"id": image_id}, {"_id": 0, "phash_bands": 0})
    if not doc:
        raise HTTPException(404, "Image not found")
    return doc


@router.get("/admin/image-library/items/{image_id}")
async def item_detail(image_id: str, _: Dict[str, Any] = Depends(ADMIN)):
    doc = await _get(image_id)
    refs = await lib.references(doc["ref"])
    history = await db[lib.AUDIT].find({"image_id": image_id}, {"_id": 0}).sort("at", -1).limit(30).to_list(30)
    asset_urls = await db.image_assets.find({"ref": doc["ref"]}, {"_id": 0, "source_url": 1, "seen": 1}).limit(10).to_list(10)
    return {"image": doc, "references": refs, "alternatives": await _alternatives(doc, refs),
            "source_urls": asset_urls, "history": history,
            "file_exists": bool(await db.product_image_files.find_one({"_id": doc["key"]}, {"_id": 1}))}


@router.post("/admin/image-library/items/{image_id}/approve")
async def approve(image_id: str, payload: Dict[str, Any] = Body(default={}), admin: Dict[str, Any] = Depends(ADMIN)):
    doc = await _get(image_id)
    if doc["status"] == "rejected":
        raise HTTPException(409, "A rejected photo cannot be approved again; upload it again instead.")
    await db[lib.LIB].update_one({"id": image_id}, {"$set": {"status": "approved", "updated_at": time.time(),
                                                              "reviewed_by": admin["id"], "reviewed_at": time.time()}})
    await db[lib.FLAGS].delete_many({"image_id": image_id})
    await lib.audit(image_id, "approved", admin, note=(payload.get("note") or "")[:300], previous=doc["status"])
    _OVERVIEW_CACHE["data"] = None
    return {"ok": True, "status": "approved"}


@router.post("/admin/image-library/items/{image_id}/request-replacement")
async def request_replacement(image_id: str, payload: Dict[str, Any] = Body(default={}), admin: Dict[str, Any] = Depends(ADMIN)):
    doc = await _get(image_id)
    reason = (payload.get("reason") or "").strip()[:300]
    if not reason:
        raise HTTPException(400, "Please give a reason")
    await db[lib.LIB].update_one({"id": image_id}, {"$set": {"status": "needs_replacement", "updated_at": time.time()}})
    refs = await lib.references(doc["ref"], limit=5000)
    for p in refs["products"]:
        await db[lib.FLAGS].update_one({"product_id": p["id"]}, {"$set": {
            "product_id": p["id"], "vendor_id": p.get("vendor_id"), "image_id": image_id,
            "status": "needs_replacement", "reason": reason, "at": time.time()}}, upsert=True)
    await lib.audit(image_id, "replacement_requested", admin, reason=reason, products=refs["count"])
    _OVERVIEW_CACHE["data"] = None
    return {"ok": True, "status": "needs_replacement", "products_flagged": refs["count"]}


@router.post("/admin/image-library/items/{image_id}/reject")
async def reject(image_id: str, payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(ADMIN)):
    """Reject a photo. With `replacement_image_id` every product using it is
    switched to that approved photo; without one, the photo is taken off the
    products and they are flagged as needing a replacement. The file is
    deleted only when nothing references it any more, nothing else uses the
    link, and this library created it."""
    doc = await _get(image_id)
    reason = (payload.get("reason") or "").strip()[:300]
    if not reason:
        raise HTTPException(400, "Please give a rejection reason")
    if payload.get("confirm") is not True:
        raise HTTPException(400, "Confirm the change first")
    if doc["status"] == "rejected":
        raise HTTPException(409, "Already rejected")
    rep = None
    if payload.get("replacement_image_id"):
        rep = await db[lib.LIB].find_one({"id": payload["replacement_image_id"], "status": "approved"}, {"_id": 0})
        if not rep or rep["id"] == image_id or not await db.product_image_files.find_one({"_id": rep["key"]}, {"_id": 1}):
            raise HTTPException(400, "The replacement must be a different, approved photo that still exists")
    old = doc["ref"]
    updated, flagged = 0, 0
    async for p in db.products.find(lib.ref_query(old), {"_id": 0, "id": 1, "vendor_id": 1, "image_url": 1, "images": 1}):
        imgs = [x for x in (p.get("images") or [])]
        new_imgs: List[Any] = []
        for x in imgs:
            y = (rep["ref"] if rep else None) if x == old else x
            if y and y not in new_imgs:
                new_imgs.append(y)
        cover = p.get("image_url")
        if cover == old:
            cover = rep["ref"] if rep else (new_imgs[0] if new_imgs else "")
        await db.products.update_one({"id": p["id"]}, {"$set": {"images": new_imgs, "image_url": cover}})
        updated += 1
        if not rep:
            flagged += 1
            await db[lib.FLAGS].update_one({"product_id": p["id"]}, {"$set": {
                "product_id": p["id"], "vendor_id": p.get("vendor_id"), "image_id": image_id,
                "status": "needs_replacement", "reason": reason, "at": time.time()}}, upsert=True)
    # Re-importing the same link must not bring the rejected photo back.
    await db.image_assets.update_many({"ref": old}, {"$set": {"ok": False, "error": "rejected by an admin", "ref": None}})
    from core.image_store import forget_ref
    forget_ref(old)
    remaining = await db.products.count_documents(lib.ref_query(old))
    file_deleted, kept = False, ""
    if remaining:
        kept = f"still used by {remaining} product(s)"
    elif not doc.get("library_created"):
        kept = "stored before the image library existed — ownership uncertain, file kept"
    elif await lib.referenced_elsewhere(old):
        kept = "link is used outside the shop catalogue (banner / layout / profile)"
    else:
        await db.product_image_files.delete_one({"_id": doc["key"]})
        for s in doc.get("original_sha256s") or []:
            if not await db[lib.LIB].count_documents({"original_sha256s": s, "id": {"$ne": image_id}}):
                await db[lib.ORIGINALS].delete_one({"_id": s, "image_id": image_id})
        try:
            from routes.images import drop_photo
            drop_photo(doc["key"])
        except Exception:
            pass
        file_deleted = True
    await db[lib.LIB].update_one({"id": image_id}, {"$set": {
        "status": "rejected", "rejected_reason": reason, "replaced_by": rep["id"] if rep else None,
        "file_deleted": file_deleted, "kept_reason": kept or None,
        "updated_at": time.time(), "reviewed_by": admin["id"], "reviewed_at": time.time()}})
    await lib.audit(image_id, "rejected", admin, reason=reason, replacement=rep["id"] if rep else None,
                    products_updated=updated, products_flagged=flagged, file_deleted=file_deleted, kept=kept)
    try:
        from routes.products_public import bust_products_public_caches
        bust_products_public_caches()
    except Exception:
        pass
    _OVERVIEW_CACHE["data"] = None
    return {"ok": True, "status": "rejected", "products_updated": updated, "products_needing_replacement": flagged,
            "replacement": rep["id"] if rep else None, "file_deleted": file_deleted, "kept_reason": kept}


@router.get("/admin/image-library/settings")
async def get_settings(_: Dict[str, Any] = Depends(ADMIN)):
    return await lib.get_settings()


@router.put("/admin/image-library/settings")
async def put_settings(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    upd: Dict[str, Any] = {}
    if "threshold_bits" in payload:
        t = payload["threshold_bits"]
        if not isinstance(t, int) or not 0 <= t <= lib.MAX_THRESHOLD:
            raise HTTPException(400, f"threshold_bits must be 0–{lib.MAX_THRESHOLD}")
        upd["threshold_bits"] = t
    if "review_enabled" in payload:
        upd["review_enabled"] = bool(payload["review_enabled"])
    await db.app_settings.update_one({"_id": lib.SETTINGS_ID}, {"$set": upd}, upsert=True)
    await lib.audit("-", "settings_changed", admin, **upd)
    _OVERVIEW_CACHE["data"] = None
    return await lib.get_settings()


@router.get("/admin/image-library/flags")
async def flags(_: Dict[str, Any] = Depends(ADMIN)):
    rows = await db[lib.FLAGS].find({"status": "needs_replacement"}, {"_id": 0}).sort("at", -1).limit(200).to_list(200)
    for r in rows:
        r["product"] = await db.products.find_one({"id": r["product_id"]}, {"_id": 0, "id": 1, "name": 1, "category": 1})
    return {"items": rows}


# ── Registration of photos stored before the library (resumable) ────

def _reg():
    from core import image_registration
    return image_registration


@router.post("/admin/image-library/jobs/backfill")
async def start_backfill(payload: Dict[str, Any] = Body(default={}), admin: Dict[str, Any] = Depends(ADMIN)):
    mode = (payload or {}).get("mode") or "resume"
    if mode not in ("resume", "new", "retry_failed"):
        raise HTTPException(400, "mode must be resume, new or retry_failed")
    try:
        job = await _reg().start(admin["id"], mode)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    await lib.audit("-", f"registration_{mode}", admin, job_id=job["id"])
    return {"job_id": job["id"], "job": job}


@router.post("/admin/image-library/jobs/{job_id}/pause")
async def pause_backfill(job_id: str, admin: Dict[str, Any] = Depends(ADMIN)):
    if not await db[_reg().JOBS].find_one({"id": job_id, "kind": _reg().KIND}, {"_id": 1}):
        raise HTTPException(404, "No such registration job")
    await _reg().pause(job_id)
    await lib.audit("-", "registration_paused", admin, job_id=job_id)
    return {"ok": True}


@router.get("/admin/image-library/registration")
async def registration_status(_: Dict[str, Any] = Depends(ADMIN)):
    return await _reg().status()


@router.get("/admin/image-library/registration/failures")
async def registration_failures(_: Dict[str, Any] = Depends(ADMIN)):
    rows = await db[_reg().FAILS].find({}).sort("at", -1).limit(100).to_list(100)
    return {"items": [{"key": r["_id"], **{k: v for k, v in r.items() if k != "_id"}} for r in rows]}


@router.get("/admin/image-library/jobs")
async def jobs(_: Dict[str, Any] = Depends(ADMIN)):
    st = await _reg().status()
    return {"jobs": st["history"]}


# ── Photo health (twice-daily summary) ─────────────────────────────

@router.get("/admin/image-library/health")
async def photo_health_reports(_: Dict[str, Any] = Depends(ADMIN)):
    from core import photo_health
    rows = await db[photo_health.REPORTS].find({}).sort("started_at", -1).limit(14).to_list(14)
    for r in rows:
        r["slot"] = r.pop("_id")
    return {"latest": next((r for r in rows if r.get("status") == "completed"), None), "history": rows,
            "schedule": [s[2] for s in photo_health.SLOTS], "timezone": "Asia/Kolkata"}


@router.post("/admin/image-library/health/run")
async def photo_health_run_now(admin: Dict[str, Any] = Depends(ADMIN)):
    """Run the checks now for this admin's screen (no notifications sent)."""
    from core import photo_health
    r = await photo_health.run(f"manual-{int(time.time())}-{admin['id'][:8]}", "on demand", notify=False)
    if not r or r.get("status") != "completed":
        raise HTTPException(503, (r or {}).get("error") or "The photo health check could not finish. Please try again.")
    r["slot"] = r.pop("_id")
    return r


# ── Safe cleanup of unused photos (7-day undo) ─────────────────────

@router.get("/admin/image-library/cleanup/candidates")
async def cleanup_candidates(_: Dict[str, Any] = Depends(ADMIN)):
    from core import photo_cleanup
    return await photo_cleanup.candidates()


@router.get("/admin/image-library/cleanup/trash")
async def cleanup_trash(_: Dict[str, Any] = Depends(ADMIN)):
    from core import photo_cleanup
    return {"items": await photo_cleanup.trash_list(), "undo_days": photo_cleanup.UNDO_DAYS}


@router.post("/admin/image-library/cleanup/trash")
async def cleanup_move_to_trash(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(ADMIN)):
    from core import photo_cleanup
    ids = (payload or {}).get("image_ids")
    if payload.get("confirm") is not True:
        raise HTTPException(400, "Please confirm the removal")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        raise HTTPException(422, "Select at least one photo")
    out = await photo_cleanup.trash(ids, admin)
    _OVERVIEW_CACHE["data"] = None
    return out


@router.post("/admin/image-library/cleanup/restore")
async def cleanup_restore(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(ADMIN)):
    from core import photo_cleanup
    ids = (payload or {}).get("image_ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        raise HTTPException(422, "Select at least one photo")
    done = await photo_cleanup.restore(ids, admin)
    _OVERVIEW_CACHE["data"] = None
    return {"restored": done}


# ── Storage management (read-only reports) ─────────────────────────

ORPHAN_GRACE_DAYS = 7


@router.get("/admin/image-library/storage")
async def storage_report(_: Dict[str, Any] = Depends(ADMIN)):
    from routes.backup import safe_size
    inv = {}
    for c in ("product_image_files", "image_originals", "image_library", "image_assets", "image_audit"):
        inv[c] = {"records": await db[c].estimated_document_count(), "bytes": await safe_size(c)}
    backups = await db.backup_file_jobs.find({"scope": "photos"}, {"_id": 0, "id": 1, "status": 1, "created_at": 1,
                                                                    "docs_written": 1, "bytes_written": 1}) \
        .sort("created_at", -1).limit(20).to_list(20)
    dup = await db[lib.LIB].aggregate([
        {"$match": {"sha256": {"$type": "string"}}},
        {"$group": {"_id": "$sha256", "n": {"$sum": 1}, "ids": {"$push": "$id"}}},
        {"$match": {"n": {"$gt": 1}}}, {"$limit": 20}], allowDiskUse=True).to_list(20)
    # Orphan preview — read-only. Candidates must be created by the library,
    # older than the grace period, unused by every product and every config link.
    cutoff = time.time() - ORPHAN_GRACE_DAYS * 86400
    orphans, scanned = [], 0
    async for r in db[lib.LIB].find({"library_created": True, "created_at": {"$lt": cutoff}, "status": {"$nin": ["rejected", "trashed", "deleted"]}},
                                    {"_id": 0, "id": 1, "ref": 1, "stored_bytes": 1, "created_at": 1}).limit(500):
        scanned += 1
        if await db.products.find_one(lib.ref_query(r["ref"]), {"_id": 1}):
            continue
        if await lib.referenced_elsewhere(r["ref"]):
            continue
        orphans.append(r)
        if len(orphans) >= 50:
            break
    shared = await _shared_counts()
    deletions = await db[lib.AUDIT].find({"event": "rejected", "details.file_deleted": True}, {"_id": 0}) \
        .sort("at", -1).limit(30).to_list(30)
    return {
        "inventory": inv, "photo_backups": backups,
        "duplicate_groups": [{"sha256": d["_id"], "count": d["n"], "image_ids": d["ids"][:10]} for d in dup],
        "orphans": {"grace_days": ORPHAN_GRACE_DAYS, "scanned": scanned, "items": orphans,
                    "note": "Preview only. Legacy photos (stored before the library) are never listed — ownership is uncertain."},
        "shared": shared, "deletion_history": deletions, "generated_at": time.time(),
    }


_SUPER = require_admin_role("super_admin")


# ── Phase 1 (Dec 2026): optimise EXISTING photos towards 50 KB, safely ─────
# In place: the file keeps its key, so every product / vendor / category
# reference stays exactly as it is (nothing to rewrite, nothing can break).
# The previous bytes are saved in image_originals FIRST; the new bytes are
# decoded and checked (same aspect, same colours, pHash still matches) before
# they replace anything. "Restore original" puts the old bytes back.
@router.post("/admin/image-library/jobs/optimize")
async def optimize_existing(payload: Dict[str, Any] = Body(default={}), admin: Dict[str, Any] = Depends(_SUPER)):
    from bson.binary import Binary
    from core.image_store import FILES, TARGET_BYTES, _normalise_bytes
    limit = max(1, min(int(payload.get("limit") or 20), 50))   # small batches: each photo is CPU work
    dry = bool(payload.get("dry_run"))
    done, skipped, exceptions, saved = [], [], [], 0
    rows = await db[lib.LIB].find(
        {"stored_bytes": {"$gt": TARGET_BYTES}, "optimized_in_place": {"$ne": True}, "optimize_failed": {"$ne": True}},
        {"_id": 0, "id": 1, "key": 1, "stored_bytes": 1}).limit(limit).to_list(limit)
    for r in rows:
        async with lib.lock_for(r["key"]):
            f = await db[FILES].find_one({"_id": r["key"]})
            if not f:
                skipped.append({"id": r["id"], "reason": "file missing"}); continue
            old = bytes(f["data"])
            new, ctype, _ = await asyncio.to_thread(_normalise_bytes, old)
            if not new or len(new) >= len(old):
                if not dry:
                    await db[lib.LIB].update_one({"id": r["id"]}, {"$set": {"optimize_failed": True, "optimize_reason": "no saving"}})
                skipped.append({"id": r["id"], "reason": "no saving"}); continue
            m_old, _e1 = lib.validate(old, max_bytes=64 * 1024 * 1024)
            m_new, _e2 = lib.validate(new, max_bytes=64 * 1024 * 1024)
            h_old, h_new = lib.phash(old), lib.phash(new)
            ok = bool(m_old and m_new and h_old is not None and h_new is not None
                      and lib.hamming(h_old, h_new) <= 8          # same picture re-encoded: pHash barely moves
                      and abs(m_old["width"] / m_old["height"] - m_new["width"] / m_new["height"]) < 0.02
                      and lib.colour_dist(lib.colour_sig(old), lib.colour_sig(new)) <= 6)
            if not ok:
                if not dry:
                    await db[lib.LIB].update_one({"id": r["id"]}, {"$set": {"optimize_failed": True, "optimize_reason": "quality check failed"}})
                exceptions.append({"id": r["id"], "reason": "quality check failed"}); continue
            if dry:
                done.append({"id": r["id"], "from": len(old), "to": len(new)}); continue
            osha = lib.sha256(old)
            await db[lib.ORIGINALS].update_one({"_id": osha}, {"$setOnInsert": {
                "image_id": r["id"], "data": Binary(old), "bytes": len(old), "content_type": f.get("content_type"),
                "created_at": time.time(), "reason": "pre_optimize"}}, upsert=True)
            if not await db[lib.ORIGINALS].find_one({"_id": osha}, {"_id": 1}):
                skipped.append({"id": r["id"], "reason": "original not saved"}); continue
            await db[FILES].update_one({"_id": r["key"]}, {"$set": {"data": Binary(new), "bytes": len(new), "content_type": ctype}})
            await db[lib.LIB].update_one({"id": r["id"]}, {"$set": {
                "stored_bytes": len(new), "content_type": ctype, "width": m_new["width"], "height": m_new["height"],
                "optimized_in_place": True, "pre_optimize_sha256": osha, "pre_optimize_bytes": len(old),
                "size_exception": len(new) > TARGET_BYTES, "updated_at": time.time()},
                "$addToSet": {"original_sha256s": osha}})
            await lib.audit(r["id"], "optimized", admin, before=len(old), after=len(new))
            saved += len(old) - len(new)
            done.append({"id": r["id"], "from": len(old), "to": len(new)})
    if saved:
        await lib.bump("bytes_saved", saved)
    remaining = await db[lib.LIB].count_documents({"stored_bytes": {"$gt": TARGET_BYTES}, "optimized_in_place": {"$ne": True},
                                                   "optimize_failed": {"$ne": True}})
    return {"ok": True, "dry_run": dry, "optimized": done, "skipped": skipped, "exceptions": exceptions,
            "bytes_saved": saved, "remaining": remaining}


@router.post("/admin/image-library/items/{image_id}/restore-original")
async def restore_original(image_id: str, admin: Dict[str, Any] = Depends(_SUPER)):
    """Rollback of an in-place optimisation: the saved original bytes go back."""
    from core.image_store import FILES
    row = await db[lib.LIB].find_one({"id": image_id}, {"_id": 0, "key": 1, "pre_optimize_sha256": 1})
    if not row or not row.get("pre_optimize_sha256"):
        raise HTTPException(status_code=404, detail="No saved original for this photo")
    o = await db[lib.ORIGINALS].find_one({"_id": row["pre_optimize_sha256"]})
    if not o:
        raise HTTPException(status_code=404, detail="Saved original is missing")
    await db[FILES].update_one({"_id": row["key"]}, {"$set": {"data": o["data"], "bytes": o["bytes"],
                                                                "content_type": o.get("content_type") or "image/jpeg"}})
    await db[lib.LIB].update_one({"id": image_id}, {"$set": {"stored_bytes": o["bytes"], "optimized_in_place": False,
                                                              "optimize_failed": True, "optimize_reason": "restored by admin"}})
    await lib.audit(image_id, "optimize_rolled_back", admin)
    return {"ok": True}


@router.post("/admin/image-library/jobs/broken-links")
async def job_broken_links(payload: Dict[str, Any] = Body(default={}), admin: Dict[str, Any] = Depends(ADMIN)):
    """Preview (dry_run, default) or remove confirmed-broken product photo links."""
    from core import photo_health
    dry = payload.get("dry_run", True) is not False
    out = await photo_health.unlink_broken(dry_run=dry)
    if not dry:
        await lib.audit("broken-links-job", "broken_links_job", admin, removed=len(out["removed"]))
        _OVERVIEW_CACHE["data"] = None
    return out
