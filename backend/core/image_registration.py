"""Register photos stored before the image library existed (Nov 2026 rewrite).

Why the old job failed with MongoDB error 50 (MaxTimeMSExpired on getMore):
  it kept ONE cursor open over the whole `product_image_files` collection
  for the entire run, projected `content_type` (so the server had to load
  every multi-MB photo document from disk just to read that field), and did
  a full decode + perceptual hash on the event loop between `getMore`s.
  On Atlas a getMore over those documents ran past the server time limit, the
  exception escaped to the outer handler, and the job ended "failed" with
  0 registered / 0 failed — the counters were never the cause. Every retry
  started from the first photo again, and because the "already running" check
  read a heartbeat that was never updated, a second job could start while the
  first was still going (different progress values on screen).

Now:
  • keyset pages of `_id` only (`{_id: {$gt: checkpoint}}`, sorted by `_id`,
    projection `{_id: 1}`) — answered from the `_id` index alone, no photo
    document is read to page, and no cursor lives longer than one page;
  • each unregistered photo is read on its own (bounded concurrency) and the
    decode / hash runs in a worker thread;
  • transient errors are retried with backoff; the checkpoint only moves after
    every write of the page has succeeded;
  • a lease guarantees one job at a time across workers; pause / resume /
    retry-failed continue from the saved checkpoint;
  • failures are recorded per photo with the reason (validation vs database).
"""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Any, Dict, List, Optional

from core import image_library as lib
from core.batch_jobs import acquire_lease, describe, is_transient, lease_holder, release_lease, renew_lease, with_retry
from core.db import db

JOBS = "image_jobs"
FAILS = "image_registration_failures"
FILES = "product_image_files"
KIND = "register"
LEASE = "image_registration"
QUERY_MS = 20_000
READ_MS = 30_000
STALE_AFTER = 90.0

BATCH = int(os.environ.get("IMAGE_REG_BATCH", "200"))
CONCURRENCY = int(os.environ.get("IMAGE_REG_CONCURRENCY", "4"))

_tasks: Dict[str, asyncio.Task] = {}
FINAL = ("completed", "completed_with_failures")
RESUMABLE = ("paused", "interrupted", "failed", "running")


async def ensure_indexes() -> None:
    await db[JOBS].create_index([("kind", 1), ("started_at", -1)])
    await db[JOBS].create_index("id", unique=True)
    await db[FAILS].create_index([("job_id", 1), ("_id", 1)])


def _public(job: Dict[str, Any]) -> Dict[str, Any]:
    job = {k: v for k, v in job.items() if k != "_id"}
    if job.get("status") == "running" and time.time() - (job.get("heartbeat") or 0) > STALE_AFTER:
        job["status"] = "interrupted"
        job.setdefault("last_error", "The worker stopped responding (server restart or crash). Resume continues from the checkpoint.")
    return job


async def _counts() -> Dict[str, int]:
    files = await db[FILES].estimated_document_count()
    registered = await db[lib.LIB].estimated_document_count()
    return {"stored_files": files, "registered": registered, "unregistered": max(0, files - registered)}


async def status() -> Dict[str, Any]:
    rows = await db[JOBS].find({"kind": KIND}, {"_id": 0}).sort("started_at", -1).limit(10).to_list(10)
    return {"current": _public(rows[0]) if rows else None, "history": [_public(r) for r in rows],
            "failures_open": await db[FAILS].count_documents({}), **(await _counts())}


async def start(actor_id: str, mode: str = "resume") -> Dict[str, Any]:
    """mode: "resume" (continue the last unfinished job or start a new one),
    "new" (fresh pass from the first photo — still skips registered ones) or
    "retry_failed" (only photos that failed before)."""
    last = await db[JOBS].find_one({"kind": KIND}, sort=[("started_at", -1)])
    if last and last["status"] == "running" and time.time() - (last.get("heartbeat") or 0) <= STALE_AFTER:
        raise RuntimeError("Registration is already running")
    now = time.time()
    if mode == "resume" and last and last["status"] in RESUMABLE + ("pause_requested",) and last.get("source") == "files":
        await db[JOBS].update_one({"id": last["id"]}, {"$set": {"status": "running", "heartbeat": now, "pause_requested": False,
                                                                 "resumed_at": now, "resumed_by": actor_id}, "$inc": {"resumes": 1}})
        job_id = last["id"]
    else:
        source = "failures" if mode == "retry_failed" else "files"
        if source == "failures" and not await db[FAILS].count_documents({}):
            raise ValueError("There are no failed photos to retry")
        job_id = str(uuid.uuid4())
        c = await _counts()
        await db[JOBS].insert_one({
            "id": job_id, "kind": KIND, "source": source, "status": "running", "by": actor_id,
            "started_at": now, "heartbeat": now, "checkpoint": None, "batch_size": BATCH,
            "total_discovered": await db[FAILS].count_documents({}) if source == "failures" else c["stored_files"],
            "registered_before": c["registered"],
            "checked": 0, "registered": 0, "already_registered": 0, "skipped": 0, "failed": 0,
            "skip_reasons": {}, "fail_reasons": {}, "retries": 0, "batches": 0, "resumes": 0,
            "last_error": None, "last_batch": None, "last_success_at": None,
            # legacy fields read by APK 1.48
            "total": c["stored_files"], "processed": 0, "new": 0,
        })
    launch(job_id)
    return await db[JOBS].find_one({"id": job_id}, {"_id": 0})


def launch(job_id: str) -> None:
    t = _tasks.get(job_id)
    if t and not t.done():
        return
    _tasks[job_id] = asyncio.create_task(run(job_id))


async def pause(job_id: str) -> None:
    await db[JOBS].update_one({"id": job_id, "status": "running"}, {"$set": {"pause_requested": True}})


async def _page(source: str, checkpoint: Optional[str], n: int) -> List[str]:
    coll = db[FAILS] if source == "failures" else db[FILES]
    q = {"_id": {"$gt": checkpoint}} if checkpoint else {}
    rows = await coll.find(q, {"_id": 1}).sort("_id", 1).limit(n).max_time_ms(QUERY_MS).to_list(n)
    return [r["_id"] for r in rows]


async def _read(key: str) -> Optional[Dict[str, Any]]:
    return await db[FILES].find_one({"_id": key}, {"data": 1, "content_type": 1}, max_time_ms=READ_MS)


async def _process(job_id: str, key: str, on_retry) -> str:
    """Returns "registered" | "skipped:<reason>" | "failed:<kind>:<reason>"."""
    try:
        doc = await with_retry(lambda: _read(key), on_retry=on_retry)
    except Exception as e:  # noqa: BLE001
        return f"failed:database:{describe(e)}"
    if not doc:
        return "skipped:file no longer exists"
    data = doc.get("data")
    if not data:
        return "skipped:record has no image data"
    raw = bytes(data)
    meta, why = await asyncio.to_thread(lib.validate, raw, 64 * 1024 * 1024)
    if not meta:
        return f"failed:validation:{why}"
    try:
        await with_retry(lambda: lib.register(key, raw, doc.get("content_type") or meta["mime"], origin="backfill", review=False),
                         on_retry=on_retry)
    except Exception as e:  # noqa: BLE001
        return f"failed:database:{describe(e)}"
    return "registered"


async def run(job_id: str) -> None:
    owner = f"{job_id}:{uuid.uuid4().hex[:8]}"
    if not await acquire_lease(LEASE, owner):
        # Another worker holds the lock. If it is working on a DIFFERENT job
        # (two "Start" taps raced), this duplicate is retired instead of being
        # left looking "running".
        holder = await lease_holder(LEASE) or ""
        if not holder.startswith(job_id):
            await db[JOBS].update_one({"id": job_id, "checked": 0}, {"$set": {
                "status": "superseded", "last_error": "Another registration job was already running", "heartbeat": time.time()}})
        return          # never overwrite the running job's status
    sem = asyncio.Semaphore(CONCURRENCY)

    async def on_retry(e: BaseException, attempt: int) -> None:
        await db[JOBS].update_one({"id": job_id}, {"$inc": {"retries": 1}, "$set": {"last_error": f"retry {attempt}: {describe(e)}"}})

    try:
        while True:
            job = await db[JOBS].find_one({"id": job_id})
            if not job:
                return
            if job.get("pause_requested"):
                await db[JOBS].update_one({"id": job_id}, {"$set": {"status": "paused", "pause_requested": False, "heartbeat": time.time()}})
                return
            source, cp, n = job.get("source", "files"), job.get("checkpoint"), int(job.get("batch_size") or BATCH)
            t0 = time.time()
            keys = await with_retry(lambda: _page(source, cp, n), on_retry=on_retry)
            if not keys:
                break
            known = set(await with_retry(lambda: db[lib.LIB].distinct("key", {"key": {"$in": keys}}), on_retry=on_retry))
            todo = [k for k in keys if k not in known]

            async def one(k: str) -> str:
                async with sem:
                    return await _process(job_id, k, on_retry)
            results = await asyncio.gather(*[one(k) for k in todo])

            inc: Dict[str, int] = {"checked": len(keys), "already_registered": len(keys) - len(todo), "batches": 1}
            fail_ops, ok_keys = [], list(known)
            for k, r in zip(todo, results):
                if r == "registered":
                    inc["registered"] = inc.get("registered", 0) + 1
                    ok_keys.append(k)
                elif r.startswith("skipped:"):
                    inc["skipped"] = inc.get("skipped", 0) + 1
                    reason = r[8:]
                    inc[f"skip_reasons.{reason}"] = inc.get(f"skip_reasons.{reason}", 0) + 1
                    ok_keys.append(k)
                else:
                    _, kind, reason = r.split(":", 2)
                    inc["failed"] = inc.get("failed", 0) + 1
                    inc[f"fail_reasons.{kind}"] = inc.get(f"fail_reasons.{kind}", 0) + 1
                    fail_ops.append((k, kind, reason))
            # Writes first, checkpoint last: a crash here repeats this page, which is harmless.
            for k, kind, reason in fail_ops:
                await with_retry(lambda k=k, kind=kind, reason=reason: db[FAILS].update_one(
                    {"_id": k}, {"$set": {"kind": kind, "reason": reason[:300], "job_id": job_id, "at": time.time()},
                                 "$inc": {"attempts": 1}}, upsert=True), on_retry=on_retry)
            if ok_keys:
                await with_retry(lambda: db[FAILS].delete_many({"_id": {"$in": ok_keys}}), on_retry=on_retry)
            now = time.time()
            # A retry pass pages through the failures table it is shrinking, so
            # its keyset checkpoint still only moves forward.
            await db[JOBS].update_one({"id": job_id}, {"$inc": {**inc, "processed": len(keys), "new": inc.get("registered", 0)},
                                                       "$set": {"checkpoint": keys[-1], "heartbeat": now, "last_success_at": now,
                                                                "last_batch": {"from": keys[0], "to": keys[-1], "size": len(keys),
                                                                               "seconds": round(now - t0, 2)}}})
            if not await renew_lease(LEASE, owner):
                await db[JOBS].update_one({"id": job_id}, {"$set": {"status": "interrupted", "last_error": "lost the job lock"}})
                return
            await asyncio.sleep(0)
        job = await db[JOBS].find_one({"id": job_id})
        final = "completed_with_failures" if job.get("failed") else "completed"
        c = await _counts()
        await db[JOBS].update_one({"id": job_id}, {"$set": {
            "status": final, "finished_at": time.time(), "heartbeat": time.time(),
            "verification": {**c, "open_failures": await db[FAILS].count_documents({})}}})
    except asyncio.CancelledError:
        await db[JOBS].update_one({"id": job_id}, {"$set": {"status": "interrupted", "last_error": "worker stopped"}})
        raise
    except Exception as e:  # noqa: BLE001
        await db[JOBS].update_one({"id": job_id}, {"$set": {
            "status": "interrupted" if is_transient(e) else "failed", "last_error": describe(e), "heartbeat": time.time(),
            "error": describe(e)}})
    finally:
        await release_lease(LEASE, owner)
        try:
            from routes.image_library import _OVERVIEW_CACHE
            _OVERVIEW_CACHE["data"] = None
        except Exception:
            pass
