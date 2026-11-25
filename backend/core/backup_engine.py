"""Full-application backup engine (Nov 2026 rewrite of the read path).

Root cause of "MongoDB read operation timed out while packing withdrawals"
-------------------------------------------------------------------------
The old packer kept ONE long-lived cursor per collection (`find().sort(_id)`,
batch 25) while the same coroutine wrote 4 MB chunks back to Mongo between
getMores. Any getMore that waited longer than the driver's 180 s socket
timeout (cluster busy with the multi-MB `shop_layout_blocks` /
`product_image_files` pages, pool pressure from the chunk writes) raised
`NetworkTimeout`; the error escaped the job as a 500 and the collection that
happened to be open (withdrawals, last alphabetically) got the blame. The old
code also turned a dead cursor into an empty array + warning and still called
the backup `ready`.

New read path
-------------
* keyset pages: short independent queries `{_id > last}` sorted by `_id`,
  `limit = 2 MB / avgObjSize`, `maxTimeMS = 60 s` — no cursor outlives a page;
* a timed-out page is retried (5×, back-off) with HALF the page size, down to
  one document, so one slow page can never sink the backup;
* `_id` brackets are walked per BSON type (number / string / objectId / date
  / …) because `$gt` never crosses types — mixed-id collections lose nothing;
* every discovered collection gets a manifest entry: category, expected count
  (before + after), exported count, sha256, indexes, options, status;
* overall result is SUCCESS only when every required collection is `ok`
  (or `live`: rows changed while reading but the export is within the before/
  after counts); otherwise INCOMPLETE — never a silent partial.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from typing import Any, AsyncIterator, Dict, List, Optional

from pymongo.errors import AutoReconnect, ConnectionFailure, ExecutionTimeout, NetworkTimeout, OperationFailure

log = logging.getLogger(__name__)

PAGE_BYTES = 2 * 1024 * 1024
MAX_PAGE = 500
QUERY_TIME_MS = 60_000
RETRIES = 5
ID_TYPES = ["number", "string", "objectId", "date", "object", "binData", "bool", "array"]
ENGINE_VERSION = 2

EXCLUDED_REASONS = {
    "db_snapshots": "backup-of-backups (snapshot index)",
    "db_snapshot_chunks": "backup-of-backups (snapshot bytes)",
    "backup_file_chunks": "backup-of-backups (prepared file bytes)",
    "backup_file_jobs": "backup job bookkeeping",
    "backup_restore_jobs": "restore job bookkeeping",
    "security_events": "high-volume security telemetry (kept in place, not portable)",
    "shop_layout_analytics": "derived analytics, rebuilt automatically",
    "gsmarena_brand_cache": "third-party cache, re-fetched",
    "products_master_cache": "derived cache, rebuilt automatically",
    "ledger_alerts": "derived alerts, recomputed",
    "backup_audit": "backup/restore audit chain (kept in place, never inside a backup)",
}
REFERENCE = {"pincodes": "reference data re-seeded on boot (opt-in)"}
# Field names never written to a downloadable file (reversible secrets).
_REDACT = re.compile(r"(password_recovery_ciphertext|secret|api_key|apikey|private_key|access_token|refresh_token)$", re.I)
_TRANSIENT = (ExecutionTimeout, NetworkTimeout, AutoReconnect, ConnectionFailure)


def classify(names: List[str], include_reference: bool) -> Dict[str, Dict[str, str]]:
    out = {}
    for n in sorted(names):
        if n.startswith("system."):
            out[n] = {"category": "system", "reason": "MongoDB internal"}
        elif n in EXCLUDED_REASONS:
            out[n] = {"category": "excluded", "reason": EXCLUDED_REASONS[n]}
        elif n in REFERENCE and not include_reference:
            out[n] = {"category": "reference_skipped", "reason": REFERENCE[n]}
        else:
            out[n] = {"category": "required", "reason": ""}
    return out


def redact(doc: Any, hits: set, path: str = "") -> Any:
    if isinstance(doc, dict):
        out = {}
        for k, v in doc.items():
            if isinstance(k, str) and _REDACT.search(k) and not k.endswith("_hash") and isinstance(v, str) and v:
                hits.add(path + k)
                out[k] = "[redacted]"
            else:
                out[k] = redact(v, hits, path + str(k) + ".")
        return out
    if isinstance(doc, list):
        return [redact(v, hits, path) for v in doc]
    return doc


async def _avg_size(db, name: str) -> int:
    try:
        st = await db.command("collstats", name)
        return int(st.get("avgObjSize") or 1024)
    except Exception:
        return 1024


async def count_safe(db, name: str, query: Dict[str, Any]) -> Optional[int]:
    for attempt in range(3):
        try:
            return await db[name].count_documents(query, maxTimeMS=QUERY_TIME_MS)
        except _TRANSIENT + (OperationFailure,):
            await asyncio.sleep(1 + attempt)
    return None


async def iter_pages(db, name: str, query: Dict[str, Any], stats: Dict[str, Any]) -> AsyncIterator[List[Dict[str, Any]]]:
    """Every document of `name` matching `query`, in short keyset pages."""
    avg = await _avg_size(db, name)
    page = max(1, min(MAX_PAGE, PAGE_BYTES // max(avg, 1)))
    for t in ID_TYPES:
        probe = {"$and": [query, {"_id": {"$type": t}}]} if query else {"_id": {"$type": t}}
        if not await db[name].find_one(probe, {"_id": 1}):
            continue
        last = None
        while True:
            idq: Dict[str, Any] = {"$type": t}
            if last is not None:
                idq["$gt"] = last
            q = {"$and": [query, {"_id": idq}]} if query else {"_id": idq}
            err: Optional[Exception] = None
            for attempt in range(RETRIES):
                try:
                    docs = await db[name].find(q).sort("_id", 1).limit(page) \
                        .max_time_ms(QUERY_TIME_MS).to_list(page)
                    err = None
                    break
                except _TRANSIENT + (OperationFailure,) as e:
                    if isinstance(e, OperationFailure) and e.code not in (50, 262, 96):  # time limit / transient
                        raise
                    err = e
                    stats["retries"] = stats.get("retries", 0) + 1
                    page = max(1, page // 2)
                    await asyncio.sleep(min(2 ** attempt, 10))
            if err is not None:
                raise err
            if not docs:
                break
            yield docs
            last = docs[-1]["_id"]
            if len(docs) < page:
                break


async def collection_meta(db, name: str) -> Dict[str, Any]:
    meta: Dict[str, Any] = {"indexes": [], "options": {}}
    try:
        meta["indexes"] = [
            {k: v for k, v in ix.items() if k not in ("v", "ns")}
            async for ix in db[name].list_indexes()
        ]
    except Exception as e:
        meta["indexes_error"] = str(e)[:200]
    try:
        async for c in await db.list_collections(filter={"name": name}):
            meta["options"] = c.get("options") or {}
    except Exception:
        pass
    return meta


def overall_status(entries: Dict[str, Dict[str, Any]]) -> str:
    req = [e for e in entries.values() if e["category"] == "required"]
    return "SUCCESS" if req and all(e["status"] in ("ok", "live") for e in req) else "INCOMPLETE"


def app_version() -> str:
    return os.environ.get("APP_VERSION") or os.environ.get("EXPO_PUBLIC_APP_VERSION") or "unknown"


async def restore_into(target_db, data: Dict[str, Any], revive) -> Dict[str, Any]:
    """Load a backup file into an EMPTY target database (isolated restore).

    Inserts documents with their original `_id`, recreates indexes, runs no
    business logic. Refuses a non-empty target so it can never overwrite.
    """
    if await target_db.list_collection_names():
        raise RuntimeError("target database is not empty — isolated restore refuses to overwrite")
    report: Dict[str, Any] = {"collections": {}}
    meta = (data.get("manifest") or {}).get("collections") or {}
    for name, docs in (data.get("collections") or {}).items():
        rows = [revive(d) for d in docs]
        for i in range(0, len(rows), 500):
            await target_db[name].insert_many(rows[i:i + 500], ordered=True)
        if not rows:
            await target_db.create_collection(name)
        for ix in (meta.get(name) or {}).get("indexes", []):
            if ix.get("name") == "_id_":
                continue
            keys = list(ix["key"].items())
            opts = {k: v for k, v in ix.items() if k in (
                "name", "unique", "sparse", "expireAfterSeconds", "partialFilterExpression",
                "weights", "default_language", "language_override", "collation")}
            if "_fts" in ix["key"]:            # text index: rebuild the key from its weights
                keys = [(k, v) for k, v in ix["key"].items() if k not in ("_fts", "_ftsx")] + \
                       [(f, "text") for f in (ix.get("weights") or {})]
            try:
                await target_db[name].create_index(keys, **opts)
            except Exception as e:
                report.setdefault("index_errors", []).append(f"{name}.{ix.get('name')}: {e}")
        report["collections"][name] = await target_db[name].count_documents({})
    return report


def sha256_json(docs_json: List[str]) -> str:
    h = hashlib.sha256()
    for s in docs_json:
        h.update(s.encode())
    return h.hexdigest()


__all__ = ["classify", "redact", "iter_pages", "collection_meta", "count_safe", "overall_status",
           "restore_into", "ENGINE_VERSION", "app_version", "json"]
