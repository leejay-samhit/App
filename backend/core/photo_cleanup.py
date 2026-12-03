"""Safe photo cleanup with a 7-day undo window, and broken product photos.

Cleanup (admin):
  candidates → photos the image library itself created, older than the grace
  period, used by no product, banner, layout or profile (checked live).
  trash      → status "trashed" + purge_after = now + 7 days. The FILE IS KEPT,
               so Restore is instant and lossless.
  restore    → back to the status it had before.
  purge      → runs from the scheduler: only photos whose 7 days have passed AND
               that are still unused are deleted for good (file + original);
               anything used again is restored automatically. Every step is audited.

Broken photos (vendor): products whose /api/img/<file> no longer exists, or
that an admin flagged "needs a new photo". `replace_photo` stores the new
image (deduplicated) and swaps only the missing links.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from core import image_library as lib
from core.db import db

UNDO_DAYS = 7
GRACE_DAYS = 7


async def _unused(row: Dict[str, Any]) -> bool:
    ref = row.get("ref")
    if not ref:
        return False
    if await db.products.find_one(lib.ref_query(ref), {"_id": 1}):
        return False
    return not await lib.referenced_elsewhere(ref)


async def candidates(limit: int = 200, scan: int = 5000) -> Dict[str, Any]:
    cutoff = time.time() - GRACE_DAYS * 86400
    items, scanned = [], 0
    async for r in db[lib.LIB].find({"library_created": True, "created_at": {"$lt": cutoff},
                                     "status": {"$nin": ["rejected", "trashed", "deleted"]}},
                                    {"_id": 0, "id": 1, "ref": 1, "stored_bytes": 1, "created_at": 1, "first_source_url": 1}).limit(scan):
        scanned += 1
        if await _unused(r):
            items.append(r)
            if len(items) >= limit:
                break
    return {"items": items, "scanned": scanned, "grace_days": GRACE_DAYS, "undo_days": UNDO_DAYS}


async def trash(ids: List[str], admin: Dict[str, Any]) -> Dict[str, Any]:
    now = time.time()
    done, skipped = [], []
    for image_id in ids[:200]:
        r = await db[lib.LIB].find_one({"id": image_id})
        why = None
        if not r:
            why = "not found"
        elif r.get("status") in ("trashed", "deleted", "rejected"):
            why = f"already {r['status']}"
        elif not r.get("library_created"):
            why = "stored before the image library existed — ownership uncertain"
        elif (r.get("created_at") or now) > now - GRACE_DAYS * 86400:
            why = f"newer than {GRACE_DAYS} days"
        elif not await _unused(r):                    # recalculated right now, never a stale count
            why = "in use again"
        if why:
            skipped.append({"id": image_id, "reason": why})
            continue
        res = await db[lib.LIB].update_one({"id": image_id, "status": r["status"]}, {"$set": {
            "status": "trashed", "status_before_trash": r["status"], "trashed_at": now,
            "trashed_by": admin["id"], "purge_after": now + UNDO_DAYS * 86400, "updated_at": now}})
        if res.modified_count:
            done.append(image_id)
            await lib.audit(image_id, "trashed", admin, purge_after=now + UNDO_DAYS * 86400, bytes=r.get("stored_bytes"))
    return {"trashed": done, "skipped": skipped, "undo_days": UNDO_DAYS}


async def restore(ids: List[str], admin: Optional[Dict[str, Any]], reason: str = "restored by admin") -> List[str]:
    done = []
    for image_id in ids[:200]:
        r = await db[lib.LIB].find_one({"id": image_id, "status": "trashed"})
        if not r:
            continue
        await db[lib.LIB].update_one({"id": image_id, "status": "trashed"}, {
            "$set": {"status": r.get("status_before_trash") or "approved", "updated_at": time.time()},
            "$unset": {"trashed_at": "", "trashed_by": "", "purge_after": "", "status_before_trash": ""}})
        await lib.audit(image_id, "restored", admin, reason=reason)
        done.append(image_id)
    return done


async def trash_list(limit: int = 200) -> List[Dict[str, Any]]:
    return await db[lib.LIB].find({"status": "trashed"}, {"_id": 0, "id": 1, "ref": 1, "stored_bytes": 1, "trashed_at": 1,
                                                          "purge_after": 1}).sort("trashed_at", -1).limit(limit).to_list(limit)


async def purge_due(now: Optional[float] = None) -> Dict[str, int]:
    """Permanently delete photos whose undo window has passed (scheduler)."""
    now = now or time.time()
    purged = revived = 0
    async for r in db[lib.LIB].find({"status": "trashed", "purge_after": {"$lt": now}}).limit(500):
        if not await _unused(r):
            await restore([r["id"]], None, reason="used again before the undo window ended")
            revived += 1
            continue
        res = await db[lib.LIB].update_one({"id": r["id"], "status": "trashed"}, {"$set": {
            "status": "deleted", "file_deleted": True, "deleted_at": now, "updated_at": now}})
        if not res.modified_count:
            continue
        await db.product_image_files.delete_one({"_id": r["key"]})
        for s in r.get("original_sha256s") or []:
            if not await db[lib.LIB].count_documents({"original_sha256s": s, "id": {"$ne": r["id"]}, "status": {"$ne": "deleted"}}):
                await db[lib.ORIGINALS].delete_one({"_id": s, "image_id": r["id"]})
        try:
            from routes.images import drop_photo
            drop_photo(r["key"])
        except Exception:
            pass
        await lib.audit(r["id"], "rejected", None, reason=f"unused photo removed after the {UNDO_DAYS}-day undo window",
                        file_deleted=True, cleanup=True)
        purged += 1
    return {"purged": purged, "revived": revived}


# ── Broken product photos (vendor side) ─────────────────────────────

def _keys(p: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for u in [p.get("image_url")] + list(p.get("images") or []):
        if isinstance(u, str) and u.startswith("/api/img/"):
            k = u[len("/api/img/"):].split("?")[0]
            if k not in out:                  # cover repeated in the gallery counts once
                out.append(k)
    return out


async def vendor_broken(vendor_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    return (await vendor_broken_page(vendor_id, limit))["items"]


async def vendor_broken_page(vendor_id: str, limit: int = 200) -> Dict[str, Any]:
    """Newest products first; `count` is the true total, `items` the first `limit`."""
    out: List[Dict[str, Any]] = []
    total = 0
    flagged = {f["product_id"]: f for f in await db[lib.FLAGS].find({"vendor_id": vendor_id, "status": "needs_replacement"},
                                                                    {"_id": 0}).to_list(1000)}
    last = None
    while True:
        q: Dict[str, Any] = {"vendor_id": vendor_id}
        if last:
            q["_id"] = {"$lt": last}
        rows = await db.products.find(q, {"_id": 1, "id": 1, "name": 1, "image_url": 1, "images": 1}).sort("_id", -1).limit(500).to_list(500)
        if not rows:
            break
        last = rows[-1]["_id"]
        keys = {k for p in rows for k in _keys(p)}
        have = {d["_id"] for d in await db.product_image_files.find({"_id": {"$in": list(keys)}}, {"_id": 1}).to_list(None)} if keys else set()
        for p in rows:
            missing = [f"/api/img/{k}" for k in _keys(p) if k not in have]
            no_cover = not p.get("image_url")
            if missing or no_cover or p["id"] in flagged:
                total += 1
                if len(out) < limit:
                    out.append({"product_id": p["id"], "name": p.get("name") or "", "missing": len(missing) + (1 if no_cover else 0),
                                "cover_missing": no_cover or (p.get("image_url") in missing),
                                "reason": (flagged[p["id"]].get("reason") if flagged[p["id"]].get("kind") == "broken_link" else "An admin asked for a new photo") if p["id"] in flagged
                                else "Photo file no longer exists" if missing else "No photo added yet"})
    return {"items": out, "count": total}


async def replace_photo(vendor_id: str, product_id: str, data_url: str) -> Dict[str, Any]:
    from core.catalogue_images import check_data_url
    from core.image_store import store_bytes
    p = await db.products.find_one({"id": product_id, "vendor_id": vendor_id}, {"_id": 0, "id": 1, "image_url": 1, "images": 1})
    if not p:
        raise LookupError("Product not found")
    raw, ctype, err = check_data_url(data_url)
    if err:
        raise ValueError(f"This photo can't be used: {err}.")
    ref = await store_bytes(raw, ctype, original=raw, vendor_id=vendor_id)
    keys = _keys(p)
    have = {d["_id"] for d in await db.product_image_files.find({"_id": {"$in": keys}}, {"_id": 1}).to_list(None)} if keys else set()
    gone = {f"/api/img/{k}" for k in keys if k not in have}
    flag = await db[lib.FLAGS].find_one({"product_id": product_id, "status": "needs_replacement"})
    cover = p.get("image_url")
    new_cover = ref if (not cover or cover in gone or flag) else cover
    gallery = [u for u in (p.get("images") or []) if u not in gone]
    await db.products.update_one({"id": product_id, "vendor_id": vendor_id},
                                 {"$set": {"image_url": new_cover, "images": gallery, "updated_at": time.time()}})
    if flag:
        await db[lib.FLAGS].update_one({"_id": flag["_id"]}, {"$set": {"status": "replaced", "replaced_with": ref,
                                                                        "replaced_at": time.time()}})
    try:
        from routes.products_public import bust_products_public_caches
        bust_products_public_caches()
    except Exception:
        pass
    return {"ok": True, "image_url": new_cover, "removed_missing": len(gone)}
