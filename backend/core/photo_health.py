"""Photo health summary for admins — twice a day (09:00 and 20:00 India time).

Read-only checks (nothing is deleted or changed):
  • failed photo links   — source URLs that could not be fetched / were invalid;
  • broken product photos — products whose /api/img/<file> no longer exists;
  • unused photos        — library photos older than the grace period that no
                           product, banner, layout or profile uses (cleanup candidates);
  • waiting for review / not yet registered.
Each run is stored in `photo_health_reports` under its slot id, so with several
server workers only one sends the summary (duplicate slot → skipped).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from pymongo.errors import DuplicateKeyError

from core import image_library as lib
from core.db import db

log = logging.getLogger("photo_health")
IST = timezone(timedelta(hours=5, minutes=30))
SLOTS = ((9, 0, "9 AM"), (20, 0, "8 PM"))
GRACE_DAYS = 7
REPORTS = "photo_health_reports"
PAGE = 500
UNUSED_SCAN_LIMIT = 5000


def _keys(p: Dict[str, Any]) -> List[str]:
    out = []
    for u in [p.get("image_url")] + list(p.get("images") or []):
        if isinstance(u, str) and u.startswith("/api/img/"):
            out.append(u[len("/api/img/"):].split("?")[0])
    return out


async def _broken_products() -> Dict[str, Any]:
    count, checked, samples, last = 0, 0, [], None
    while True:
        q = {"_id": {"$gt": last}} if last else {}
        rows = await db.products.find(q, {"_id": 1, "id": 1, "name": 1, "vendor_id": 1, "image_url": 1, "images": 1}) \
            .sort("_id", 1).limit(PAGE).max_time_ms(30000).to_list(PAGE)
        if not rows:
            break
        last = rows[-1]["_id"]
        keys = {k for p in rows for k in _keys(p)}
        have = {d["_id"] for d in await db.product_image_files.find({"_id": {"$in": list(keys)}}, {"_id": 1}).to_list(None)} if keys else set()
        for p in rows:
            checked += 1
            missing = [k for k in _keys(p) if k not in have]
            if missing:
                count += 1
                if len(samples) < 10:
                    samples.append({"product_id": p.get("id"), "name": (p.get("name") or "")[:80], "vendor_id": p.get("vendor_id"),
                                    "missing": len(missing)})
        await asyncio.sleep(0)
    return {"count": count, "checked": checked, "samples": samples}


async def _unused() -> Dict[str, Any]:
    cutoff = time.time() - GRACE_DAYS * 86400
    n, size, scanned, samples = 0, 0, 0, []
    async for r in db[lib.LIB].find({"library_created": True, "created_at": {"$lt": cutoff}, "status": {"$nin": ["rejected", "trashed", "deleted"]}},
                                    {"_id": 0, "id": 1, "ref": 1, "stored_bytes": 1}).limit(UNUSED_SCAN_LIMIT):
        scanned += 1
        if await db.products.find_one(lib.ref_query(r["ref"]), {"_id": 1}) or await lib.referenced_elsewhere(r["ref"]):
            continue
        n += 1
        size += int(r.get("stored_bytes") or 0)
        if len(samples) < 10:
            samples.append({"image_id": r["id"], "bytes": r.get("stored_bytes")})
    return {"count": n, "bytes": size, "scanned": scanned, "scan_limit_reached": scanned >= UNUSED_SCAN_LIMIT,
            "grace_days": GRACE_DAYS, "samples": samples}


async def compute() -> Dict[str, Any]:
    t0 = time.time()
    day = time.time() - 86400
    failed = await db.image_assets.count_documents({"ok": False})
    failed_new = await db.image_assets.count_documents({"ok": False, "updated_at": {"$gt": day}})
    failed_samples = await db.image_assets.find({"ok": False}, {"_id": 0, "source_url": 1, "error": 1}) \
        .sort("updated_at", -1).limit(10).to_list(10)
    files = await db.product_image_files.estimated_document_count()
    registered = await db[lib.LIB].estimated_document_count()
    return {
        "failed_links": {"count": failed, "new_24h": failed_new, "samples": failed_samples},
        "broken_products": await _broken_products(),
        "unused": await _unused(),
        "pending_review": await db[lib.LIB].count_documents({"status": "pending_review"}),
        "unregistered": max(0, files - registered),
        "seconds": round(time.time() - t0, 2),
    }


def _n(k: int, one: str, many: str) -> str:
    return f"{k} {one if k == 1 else many}"


def _body(s: Dict[str, Any]) -> str:
    parts = [f"{_n(s['failed_links']['count'], 'failed photo link', 'failed photo links')} ({s['failed_links']['new_24h']} in the last 24 h)",
             _n(s['broken_products']['count'], "product with a missing photo", "products with a missing photo"),
             _n(s['unused']['count'], "unused photo ready to review", "unused photos ready to review")]
    if s["pending_review"]:
        parts.append(_n(s["pending_review"], "look-alike waiting", "look-alikes waiting"))
    if s["unregistered"]:
        parts.append(_n(s["unregistered"], "photo not registered", "photos not registered"))
    return " · ".join(parts) + "."


async def run(slot: str, label: str, *, notify: bool = True) -> Optional[Dict[str, Any]]:
    try:
        await db[REPORTS].insert_one({"_id": slot, "status": "running", "started_at": time.time(), "label": label})
    except DuplicateKeyError:
        return None                       # another worker already ran this slot
    try:
        s = await compute()
    except Exception as e:  # noqa: BLE001
        await db[REPORTS].update_one({"_id": slot}, {"$set": {"status": "failed", "error": "The check could not finish (database busy or unavailable).", "finished_at": time.time()}})
        log.warning("photo health %s failed: %s", slot, e)
        return None
    healthy = not (s["failed_links"]["count"] or s["broken_products"]["count"] or s["unused"]["count"] or s["pending_review"])
    await db[REPORTS].update_one({"_id": slot}, {"$set": {"status": "completed", "summary": s, "healthy": healthy,
                                                           "finished_at": time.time()}})
    if notify:
        from core.notifications import create_notification
        title = f"Photo health · {label}" + (" · all good" if healthy else "")
        body = "No photo problems found." if healthy else _body(s)
        async for a in db.users.find({"role": "admin", "is_blocked": {"$ne": True}}, {"_id": 0, "id": 1}):
            try:
                await create_notification(a["id"], "admin", title, body, extra={"action_url": "/admin/image-library",
                                                                                "photo_health_slot": slot}, push=False)
            except Exception as e:  # noqa: BLE001
                log.warning("photo health notify %s: %s", a["id"], e)
    return await db[REPORTS].find_one({"_id": slot})


def due_slot(now: datetime) -> Optional[tuple]:
    """The slot to run now (within 3 h after its time), or None."""
    local = now.astimezone(IST)
    for h, m, label in SLOTS:
        at = local.replace(hour=h, minute=m, second=0, microsecond=0)
        if at <= local < at + timedelta(hours=3):
            return f"{at:%Y-%m-%d}@{h:02d}:{m:02d}", label
    return None


async def scheduler() -> None:
    await db[REPORTS].create_index([("started_at", -1)])
    while True:
        try:
            slot = due_slot(datetime.now(timezone.utc))
            if slot and not await db[REPORTS].find_one({"_id": slot[0]}, {"_id": 1}):
                r = await run(*slot)
                if r and slot[1] == SLOTS[0][2]:
                    await unlink_broken()                      # confirmed-broken links only
                    await notify_vendors(slot[0])          # vendors: once a day, morning slot only
            from core.photo_cleanup import purge_due
            await purge_due()                              # finish 7-day undo windows
        except Exception as e:  # noqa: BLE001
            log.warning("photo health scheduler: %s", e)
        await asyncio.sleep(60)


async def notify_vendors(slot: str) -> int:
    """Tell each vendor how many of their products have a missing photo (only when > 0)."""
    from core.notifications import create_notification
    from core.photo_cleanup import vendor_broken_page
    sent = 0
    async for v in db.users.find({"is_vendor": True, "vendor_status": "approved", "is_blocked": {"$ne": True}}, {"_id": 0, "id": 1}):
        try:
            n = (await vendor_broken_page(v["id"], limit=1))["count"]
            if not n:
                continue
            await create_notification(
                v["id"], "vendor", "Some product photos are missing",
                f"{n} of your product{'s' if n != 1 else ''} need{'s' if n == 1 else ''} a new photo. Tap to upload replacements.",
                extra={"action_url": "/vendor/missing-photos", "photo_health_slot": slot})
            sent += 1
        except Exception as e:  # noqa: BLE001
            log.warning("vendor photo notify %s: %s", v["id"], e)
    return sent


async def unlink_broken(*, dry_run: bool = False, recheck_delay: float = 2.0, limit: int = 2000) -> Dict[str, Any]:
    """Remove ONLY confirmed-broken photo links from products.

    A link counts as permanently broken only when its /api/img file is gone,
    still gone on a second check, and there is no kept original to restore it
    from (those are left for an admin to restore). External/temporary/auth
    fetch failures are never touched here. Each removal is audited, the
    product is flagged for its vendor's Missing Photos list and the vendor sees
    the usual placeholder until a new photo goes through normal approval."""
    found: List[Dict[str, Any]] = []
    last = None
    while len(found) < limit:
        q = {"_id": {"$gt": last}} if last else {}
        rows = await db.products.find(q, {"_id": 1, "id": 1, "vendor_id": 1, "image_url": 1, "images": 1}) \
            .sort("_id", 1).limit(PAGE).to_list(PAGE)
        if not rows:
            break
        last = rows[-1]["_id"]
        keys = {k for p in rows for k in _keys(p)}
        have = {d["_id"] for d in await db.product_image_files.find({"_id": {"$in": list(keys)}}, {"_id": 1}).to_list(None)} if keys else set()
        for p in rows:
            gone = [k for k in _keys(p) if k not in have]
            if gone:
                found.append({"product": p, "keys": gone})
        await asyncio.sleep(0)
    if found and recheck_delay:
        await asyncio.sleep(recheck_delay)
    removed, kept_recoverable = [], 0
    for f in found:
        p = f["product"]
        for k in f["keys"]:
            if await db.product_image_files.find_one({"_id": k}, {"_id": 1}):
                continue                                         # came back — temporary
            ref = f"/api/img/{k}"
            row = await db[lib.LIB].find_one({"key": k}, {"_id": 0, "id": 1})
            if row and await db[lib.ORIGINALS].find_one({"image_id": row["id"]}, {"_id": 1}):
                kept_recoverable += 1                            # restorable — admin decides
                continue
            removed.append({"product_id": p["id"], "vendor_id": p.get("vendor_id"), "ref": ref})
            if dry_run:
                continue
            upd: Dict[str, Any] = {"$pull": {"images": {"$regex": f"^/api/img/{k}(\\?|$)"}}}
            await db.products.update_one({"_id": p["_id"]}, upd)
            await db.products.update_one({"_id": p["_id"], "image_url": {"$regex": f"^/api/img/{k}(\\?|$)"}},
                                         [{"$set": {"image_url": {"$ifNull": [{"$arrayElemAt": ["$images", 0]}, ""]}}}])
            await db[lib.FLAGS].update_one({"product_id": p["id"]}, {"$set": {
                "product_id": p["id"], "vendor_id": p.get("vendor_id"), "image_id": row["id"] if row else None,
                "status": "needs_replacement", "kind": "broken_link",
                "reason": "Photo file no longer exists", "at": time.time()}}, upsert=True)
            await lib.audit(row["id"] if row else k, "broken_link_removed", None,
                            product_id=p["id"], ref=ref, reason="file missing on two checks, no original to restore")
    return {"removed": removed, "kept_recoverable": kept_recoverable, "dry_run": dry_run}
