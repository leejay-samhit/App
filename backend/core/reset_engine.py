"""Whole App Reset engine (Nov 2026 rewrite).

Why one reset used to delete only SOME photo records:
  the endpoint ran `delete_many({})` on every collection inside the HTTP
  request. `product_image_files` holds multi-MB photo documents (≈27.8k files,
  ≈5 GB), so that single delete ran for minutes. The request was cut off by
  the proxy / socket time-out (or the server hit its own limit) part-way
  through; a multi-document delete is not atomic, so everything removed up to
  that moment stayed removed and the rest survived. The exception was caught
  as a "skipped" warning and the API still answered "App reset to zero", so
  the admin had to press reset again — each press deleting another slice.

Now the reset is a persisted background job:
  • every collection is cleared in keyset pages of `_id` (index-only reads,
    `delete_many({_id: {$in: page}})`), small pages for photo collections;
  • transient errors are retried with backoff, progress is saved after every
    page, a lease prevents two resets at once, and Resume continues safely
    (deleting is idempotent);
  • after the last page every collection is COUNTED again; the job is only
    "completed" when every one is empty (users: only the super-admin left),
    otherwise "partially_completed" with the exact collections and reasons.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional

from core.batch_jobs import acquire_lease, describe, is_transient, release_lease, renew_lease, with_retry
from core.db import db

log = logging.getLogger("reset_engine")
JOBS = "reset_jobs"
LEASE = "whole_app_reset"
BIG_DOCS = {"product_image_files", "image_originals", "backup_file_chunks", "image_assets_blobs"}
PAGE = 1000
PAGE_BIG = 100
QUERY_MS = 30_000
STALE_AFTER = 120.0

# WEB-V2-003 (Dec 2026) — admin-managed categories and published legal pages
# are NEVER cleared by any reset (whole-app, shop catalogue or one account);
# nothing is re-seeded over them. The photo files those categories point at
# are kept too, so their icons/images still load after the reset.
CATEGORY_LEGAL_KEEP = ["service_categories", "service_subcategories", "shop_categories", "legal_pages"]


async def category_image_keys() -> List[str]:
    """Storage keys (/api/img/<key>) used by service/shop categories."""
    keys = set()
    for coll, fields in (("service_categories", ("icon_url", "banner_url")),
                         ("service_subcategories", ("icon_url", "image_url")),
                         ("shop_categories", ("image_url", "icon_url", "banner_url"))):
        async for d in db[coll].find({}, {"_id": 0, **{f: 1 for f in fields}}):
            for f in fields:
                v = str(d.get(f) or "")
                if v.startswith("/api/img/"):
                    keys.add(v.split("?", 1)[0].rsplit("/", 1)[-1])
    return sorted(keys)

_tasks: Dict[str, asyncio.Task] = {}
# Optional hook the server registers to finish the job (zero the admin's wallet, audit log…).
finalizers: List[Callable[[Dict[str, Any]], Awaitable[None]]] = []


def _q(job: Dict[str, Any], coll: str) -> Dict[str, Any]:
    if coll == "users":
        return {"id": {"$ne": job["keep_user_id"]}}
    if coll == "app_state":       # job locks live here and must survive their own reset
        return {"_id": {"$not": {"$regex": "^lease:"}}}
    keep = job.get("keep_image_keys") or []
    if keep and coll == "product_image_files":
        return {"_id": {"$nin": keep}}
    if keep and coll == "image_library":
        return {"key": {"$nin": keep}}
    return {}


async def _page(coll: str, q: Dict[str, Any], n: int) -> List[Any]:
    rows = await db[coll].find(q, {"_id": 1}).sort("_id", 1).limit(n).max_time_ms(QUERY_MS).to_list(n)
    return [r["_id"] for r in rows]


async def _delete(coll: str, ids: List[Any]) -> int:
    return (await db[coll].delete_many({"_id": {"$in": ids}})).deleted_count


async def _count(coll: str, q: Dict[str, Any]) -> int:
    return await db[coll].count_documents(q, maxTimeMS=QUERY_MS)


async def clear_collection(coll: str, q: Optional[Dict[str, Any]] = None, *, page: Optional[int] = None,
                           on_page: Optional[Callable[[int], Awaitable[None]]] = None,
                           on_retry=None) -> int:
    """Delete every document matching `q` from `coll` page by page (no single
    long-running delete, no full-table load). Returns how many were deleted."""
    q = q or {}
    n = page or (PAGE_BIG if coll in BIG_DOCS else PAGE)
    total = 0
    while True:
        ids = await with_retry(lambda: _page(coll, q, n), on_retry=on_retry)
        if not ids:
            return total
        done = await with_retry(lambda: _delete(coll, ids), on_retry=on_retry)
        total += done
        if on_page:
            await on_page(done)
        await asyncio.sleep(0)


def public(job: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not job:
        return None
    job = {k: v for k, v in job.items() if k != "_id"}
    if job.get("status") == "running" and time.time() - (job.get("heartbeat") or 0) > STALE_AFTER:
        job["status"] = "interrupted"
        job["last_error"] = job.get("last_error") or "The reset worker stopped (server restart). Resume finishes the remaining records."
    cols = job.get("collections") or {}
    job["records_discovered"] = sum(c.get("discovered", 0) for c in cols.values())
    job["records_deleted"] = sum(c.get("deleted", 0) for c in cols.values())
    job["records_remaining"] = sum(c.get("remaining", 0) for c in cols.values())
    return job


async def latest() -> Optional[Dict[str, Any]]:
    return public(await db[JOBS].find_one({}, sort=[("started_at", -1)]))


async def get(job_id: str) -> Optional[Dict[str, Any]]:
    return public(await db[JOBS].find_one({"id": job_id}))


async def running_job() -> Optional[Dict[str, Any]]:
    j = await latest()
    return j if j and j["status"] == "running" else None


async def start(*, actor: Dict[str, Any], keep_user_id: str, keep_collections: List[str], meta: Dict[str, Any]) -> Dict[str, Any]:
    if await running_job():
        raise RuntimeError("A whole app reset is already running")
    keep_collections = sorted(set(keep_collections) | set(CATEGORY_LEGAL_KEEP))
    names = sorted(c for c in await db.list_collection_names()
                   if c not in set(keep_collections) and not c.startswith("system."))
    # Users last: if anything fails part-way the logins still work for a retry.
    names = [c for c in names if c != "users"] + ["users"]
    now = time.time()
    job = {"id": str(uuid.uuid4()), "kind": "whole_app", "status": "running", "started_at": now, "heartbeat": now,
           "by": actor.get("id"), "by_email": actor.get("email"), "keep_user_id": keep_user_id,
           "kept_collections": sorted(keep_collections), "order": names, "current": None, "retries": 0,
           "resumes": 0, "errors": [], "last_error": None, "verification": None, "stage": "discovering",
           "keep_image_keys": await category_image_keys(), **meta}
    cols: Dict[str, Dict[str, int]] = {}
    for c in names:
        try:
            n = await _count(c, _q(job, c))
        except Exception:  # noqa: BLE001
            n = await db[c].estimated_document_count()
        cols[c] = {"discovered": n, "deleted": 0, "remaining": n}
    job["collections"] = cols
    job["stage"] = "deleting"
    await db[JOBS].insert_one(dict(job))
    launch(job["id"])
    return public(job)


async def resume(job_id: str, actor: Dict[str, Any]) -> Dict[str, Any]:
    j = await get(job_id)
    if not j:
        raise LookupError("No such reset")
    if j["status"] == "running":
        raise RuntimeError("This reset is still running")
    if j["status"] == "completed":
        raise ValueError("This reset already completed")
    await db[JOBS].update_one({"id": job_id}, {"$set": {"status": "running", "heartbeat": time.time(), "resumed_by": actor.get("id")},
                                               "$inc": {"resumes": 1}})
    launch(job_id)
    return await get(job_id)


def launch(job_id: str) -> None:
    t = _tasks.get(job_id)
    if t and not t.done():
        return
    _tasks[job_id] = asyncio.create_task(run(job_id))


async def run(job_id: str) -> None:
    owner = f"{job_id}:{uuid.uuid4().hex[:8]}"
    if not await acquire_lease(LEASE, owner, ttl=STALE_AFTER):
        return          # another worker owns the reset — never overwrite its status

    async def on_retry(e: BaseException, attempt: int) -> None:
        await db[JOBS].update_one({"id": job_id}, {"$inc": {"retries": 1}, "$set": {"last_error": f"retry {attempt}: {describe(e)}"}})

    try:
        job = await db[JOBS].find_one({"id": job_id})
        errors: List[Dict[str, str]] = []
        for coll in job["order"]:
            q = _q(job, coll)
            await db[JOBS].update_one({"id": job_id}, {"$set": {"current": coll, "heartbeat": time.time()}})

            async def on_page(n: int, coll: str = coll) -> None:
                await db[JOBS].update_one({"id": job_id}, {"$inc": {f"collections.{coll}.deleted": n,
                                                                    f"collections.{coll}.remaining": -n},
                                                           "$set": {"heartbeat": time.time()}})
                if not await renew_lease(LEASE, owner, ttl=STALE_AFTER):
                    raise RuntimeError("lost the reset lock")
            try:
                await clear_collection(coll, q, on_page=on_page, on_retry=on_retry)
            except Exception as e:  # noqa: BLE001 — record and keep going; verification decides the status
                if str(e) == "lost the reset lock":
                    raise
                errors.append({"collection": coll, "error": describe(e)})
                log.warning("reset %s: %s failed: %s", job_id, coll, e)
        # ── Final verification against real counts ──
        await db[JOBS].update_one({"id": job_id}, {"$set": {"stage": "verifying", "current": None, "heartbeat": time.time()}})
        left: Dict[str, int] = {}
        for coll in job["order"]:
            try:
                n = await with_retry(lambda coll=coll: _count(coll, _q(job, coll)), on_retry=on_retry)
            except Exception as e:  # noqa: BLE001
                errors.append({"collection": coll, "error": f"could not verify: {describe(e)}"})
                n = -1
            await db[JOBS].update_one({"id": job_id}, {"$set": {f"collections.{coll}.remaining": max(n, 0)}})
            if n:
                left[coll] = n
        kept_admin = await db.users.count_documents({"id": job["keep_user_id"]})
        ok = not left and kept_admin == 1
        verification = {"passed": ok, "collections_checked": len(job["order"]), "not_empty": left,
                        "super_admin_kept": kept_admin == 1, "at": time.time()}
        status = "completed" if ok else "partially_completed"
        await db[JOBS].update_one({"id": job_id}, {"$set": {"stage": "finishing", "verification": verification, "errors": errors[-50:]}})
        job = await db[JOBS].find_one({"id": job_id})
        for fin in finalizers:
            try:
                await fin(public(job))
            except Exception as e:  # noqa: BLE001
                errors.append({"collection": "-", "error": f"finalise: {describe(e)}"})
                status = "partially_completed"
        await db[JOBS].update_one({"id": job_id}, {"$set": {
            "status": status, "stage": "done", "finished_at": time.time(), "heartbeat": time.time(), "errors": errors[-50:],
            "last_error": (errors[-1]["error"] if errors else None)}})
    except asyncio.CancelledError:
        await db[JOBS].update_one({"id": job_id}, {"$set": {"status": "interrupted", "last_error": "worker stopped"}})
        raise
    except Exception as e:  # noqa: BLE001
        await db[JOBS].update_one({"id": job_id}, {"$set": {
            "status": "interrupted" if is_transient(e) else "failed", "last_error": describe(e), "heartbeat": time.time()}})
    finally:
        await release_lease(LEASE, owner)
