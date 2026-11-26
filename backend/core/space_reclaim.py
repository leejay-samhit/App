"""Free the space taken by old backup copies WITHOUT stalling the database.

Production (shared Atlas cluster) held gigabytes of prepared backup files and
snapshot chunks. One `delete_many` over all of them ran past the driver's
socket timeout (HTTP 500 on "Clear prepared backup files" / "Clean up old
snapshots") and pinned the cluster CPU. Deletion now runs in the background,
a few chunk documents at a time along the `(…, seq)` index, with a short
pause between batches, and reports progress in `space_reclaim_jobs`.
"""
import asyncio
import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.db import db
from core.utils import now_utc

log = logging.getLogger("space_reclaim")
BATCH = 8          # chunk docs (~4–6 MB each) per delete
PAUSE = 0.25       # seconds between batches — keeps the cluster responsive


#: The lookup index each chunk collection needs. Without it every filtered
#: read is a full scan of gigabytes (production, before Free backup storage).
_INDEX = {"backup_file_chunks": "ix_filechunk_lookup", "db_snapshot_chunks": "ix_snapchunk_lookup",
          "backup_restore_chunks": "ix_restorechunk_lookup"}


class NotIndexed(Exception):
    pass


async def indexed(coll_name: str) -> bool:
    want = _INDEX.get(coll_name)
    if not want:
        return True
    try:
        return want in await db[coll_name].index_information()
    except Exception:
        return False


async def delete_by_seq(coll_name: str, base: Dict[str, Any]) -> int:
    """Delete every doc matching `base` in small `seq` ranges (index-covered).
    Refuses to run on an unindexed chunk collection instead of scanning it."""
    if not await indexed(coll_name):
        raise NotIndexed(f"{coll_name} has no lookup index yet — use Admin → Data backups → "
                         "Free backup storage once")
    coll = db[coll_name]
    removed = 0
    while True:
        first = await coll.find(base, {"_id": 0, "seq": 1}).sort("seq", 1).limit(1).max_time_ms(20000).to_list(1)
        if not first:
            return removed
        lo = first[0].get("seq")
        q = {**base, "seq": {"$lte": lo + BATCH - 1}} if isinstance(lo, int) else base
        for attempt in range(4):
            try:
                removed += (await coll.delete_many(q)).deleted_count
                break
            except Exception as e:                  # transient timeout → back off, retry
                if attempt == 3:
                    raise
                log.warning("reclaim %s retry %s: %s", coll_name, attempt + 1, e)
                await asyncio.sleep(2 ** attempt)
        await asyncio.sleep(PAUSE)


async def start(kind: str, targets: List[Tuple[str, Dict[str, Any]]], meta: Optional[Dict[str, Any]] = None) -> str:
    """Run `delete_by_seq` over every (collection, filter) target in the background."""
    rid = str(uuid.uuid4())
    await db.space_reclaim_jobs.insert_one({
        "id": rid, "kind": kind, "status": "running", "targets": len(targets), "targets_done": 0,
        "removed": 0, "started_at": now_utc().isoformat(), "updated_at": now_utc().isoformat(), **(meta or {})})

    async def _run() -> None:
        removed = 0
        try:
            for i, (coll, base) in enumerate(targets):
                removed += await delete_by_seq(coll, base)
                await db.space_reclaim_jobs.update_one({"id": rid}, {"$set": {
                    "targets_done": i + 1, "removed": removed, "updated_at": now_utc().isoformat()}})
            await db.space_reclaim_jobs.update_one({"id": rid}, {"$set": {
                "status": "done", "removed": removed, "finished_at": now_utc().isoformat()}})
        except NotIndexed as e:
            log.warning("space reclaim %s skipped: %s", rid, e)
            await db.space_reclaim_jobs.update_one({"id": rid}, {"$set": {
                "status": "needs_free_storage", "removed": removed, "error": str(e), "finished_at": now_utc().isoformat()}})
        except Exception as e:
            log.warning("space reclaim %s failed: %s", rid, str(e)[:300])
            await db.space_reclaim_jobs.update_one({"id": rid}, {"$set": {
                "status": "failed", "removed": removed, "error": str(e)[:300], "finished_at": now_utc().isoformat()}})
    asyncio.create_task(_run())
    return rid


async def active(kind: str) -> Optional[Dict[str, Any]]:
    """A running clean-up of this kind that is still alive (a server restart
    kills the task; anything silent for 15 minutes is treated as dead)."""
    from datetime import timedelta
    cutoff = (now_utc() - timedelta(minutes=15)).isoformat()
    return await db.space_reclaim_jobs.find_one(
        {"kind": kind, "status": "running", "updated_at": {"$gte": cutoff}}, {"_id": 0})


async def status(rid: str) -> Optional[Dict[str, Any]]:
    return await db.space_reclaim_jobs.find_one({"id": rid}, {"_id": 0})
