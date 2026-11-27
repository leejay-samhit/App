"""Vendor JSON Verification Gateway + durable import engine (Nov 2026).

Replaces the phone-driven flow (whole file parsed on the phone, 5 products
per HTTP request, photos fetched inside each request). Now:

  upload (2 MB resumable pieces, immutable, SHA-256)
  → verify  [worker]  structure scan · format detection · per-record adapter
                      validation · security findings · change preview
  → admin approval (password re-auth; Replace needs a SECOND, different admin)
  → vendor confirmation (checksum + approvals re-checked)
  → execute [worker]  500-record batches, bulk writes, unchanged rows skipped,
                      photos deferred to the existing background repair,
                      checkpoints + leases so a restart resumes, Replace staged
                      and published only after the full file is staged, with
                      the previous catalogue archived for rollback.

Jobs live in Mongo (`catalogue_import_jobs`), so closing the app, the browser
or restarting the server never loses an accepted job.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import tempfile
import time
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from pymongo import DeleteOne, ReturnDocument, UpdateOne
from pymongo.errors import BulkWriteError

from core import json_formats as jf
from core import json_scan as js
from core import moderation as mod
from core import supplier_formats as sf
from core.db import db
from core.security import require_admin_role, verify_password
from core.utils import now_utc
from routes.backup import _backup_audit, require_vendor_user

log = logging.getLogger("catalogue_jobs")
router = APIRouter()

PIECE = 2 * 1024 * 1024
BATCH = 500
LEASE_SECONDS = 180
APPROVAL_TTL_HOURS = 48
MAX_ATTEMPTS = 3
ADMIN_ROLES = ("super_admin", "products_manager")   # admin sub-roles (users.admin_role)
_WORKER_ID = uuid.uuid4().hex[:12]
TERMINAL = {"validation_failed", "rejected", "quarantined", "completed", "failed", "rolled_back", "cancelled"}
PUBLIC = {"_id": 0, "approvals.password": 0}


def _now() -> str:
    return now_utc().isoformat()


async def _event(job: Dict[str, Any], event: str, actor: Optional[Dict[str, Any]], details: Dict[str, Any]) -> None:
    """Hash-chained audit row (shared tamper-evident chain) + job history."""
    who = actor or {"id": "system", "role": "worker"}
    await _backup_audit(f"json.{event}", who, job["id"], {"vendor_id": job.get("vendor_id"),
                                                        "sha256": job.get("sha256"), **details})
    await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$push": {"history": {
        "at": _now(), "event": event, "by": who.get("id"), "role": who.get("role"), **details}}})


async def _notify(user_ids: List[str], title: str, body: str, job_id: str) -> None:
    """Informational only — a failed notification never stops the job."""
    try:
        from core.notifications import create_notification
        for uid in user_ids:
            await create_notification(uid, "catalogue_import", title, body, extra={"job_id": job_id})
    except Exception as e:
        log.warning("import notification skipped: %s", type(e).__name__)


async def _admin_ids() -> List[str]:
    return [u["id"] async for u in db.users.find({"role": "admin", "$or": [{"admin_role": {"$in": list(ADMIN_ROLES)}}, {"admin_role": None}]}, {"_id": 0, "id": 1}).limit(20)]


async def _job_for_vendor(job_id: str, vendor: Dict[str, Any]) -> Dict[str, Any]:
    job = await db.catalogue_import_jobs.find_one({"id": job_id, "vendor_id": vendor["id"]}, PUBLIC)
    if not job:                                   # same answer for "not yours" and "missing" (no IDOR oracle)
        raise HTTPException(status_code=404, detail="No such import")
    return job


# ───────────────────────────── upload ─────────────────────────────

@router.post("/vendor/me/catalogue/jobs")
async def create_job(payload: Dict[str, Any] = Body(...), vendor: Dict[str, Any] = Depends(require_vendor_user)):
    size = int(payload.get("size") or 0)
    mode = str(payload.get("mode") or "merge").lower()
    if mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode must be merge or replace")
    if not 0 < size <= js.MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File must be between 1 byte and 100 MB")
    active = await db.catalogue_import_jobs.count_documents({"vendor_id": vendor["id"], "status": {"$nin": list(TERMINAL)}})
    if active >= 3:
        raise HTTPException(status_code=429, detail="You already have 3 imports in progress — finish or cancel one first")
    since = (now_utc() - timedelta(days=1)).isoformat()
    if await db.catalogue_import_jobs.count_documents({"vendor_id": vendor["id"], "created_at": {"$gte": since}}) >= 20:
        raise HTTPException(status_code=429, detail="Daily upload limit reached (20 files)")
    name = os.path.basename(str(payload.get("filename") or "catalogue.json"))[:120]
    job = {"id": str(uuid.uuid4()), "vendor_id": vendor["id"], "vendor_name": vendor.get("shop_name") or vendor.get("name"),
           "uploader_id": vendor["id"], "uploader_role": vendor.get("role"), "filename": name, "size": size,
           "mode": mode, "status": "uploading", "created_at": _now(), "updated_at": _now(), "approvals": [],
           "attempts": 0, "history": []}
    await db.catalogue_import_jobs.insert_one(dict(job))
    await _event(job, "upload_started", vendor, {"size": size, "mode": mode})
    return {"job_id": job["id"], "piece_bytes": PIECE}


@router.post("/vendor/me/catalogue/jobs/{job_id}/piece")
async def upload_piece(job_id: str, payload: Dict[str, Any] = Body(...), vendor: Dict[str, Any] = Depends(require_vendor_user)):
    job = await _job_for_vendor(job_id, vendor)
    if job["status"] != "uploading":
        raise HTTPException(status_code=409, detail="This upload is already complete")
    seq = int(payload.get("seq", -1))
    try:
        data = base64.b64decode(payload.get("data") or "", validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Bad piece encoding")
    if seq < 0 or not data or len(data) > PIECE or seq * PIECE >= job["size"]:
        raise HTTPException(status_code=400, detail="Bad piece")
    # deterministic _id → a retried piece overwrites itself (resumable upload)
    await db.catalogue_upload_chunks.replace_one({"_id": f"{job_id}:{seq}"},
                                                 {"job_id": job_id, "seq": seq, "data": data, "len": len(data)}, upsert=True)
    return {"ok": True, "seq": seq}


@router.get("/vendor/me/catalogue/jobs/{job_id}/pieces")
async def uploaded_pieces(job_id: str, vendor: Dict[str, Any] = Depends(require_vendor_user)):
    await _job_for_vendor(job_id, vendor)
    return {"have": [r["seq"] async for r in db.catalogue_upload_chunks.find({"job_id": job_id}, {"_id": 0, "seq": 1})]}


@router.post("/vendor/me/catalogue/jobs/{job_id}/complete")
async def complete_upload(job_id: str, vendor: Dict[str, Any] = Depends(require_vendor_user)):
    job = await _job_for_vendor(job_id, vendor)
    if job["status"] != "uploading":
        raise HTTPException(status_code=409, detail="Already complete")
    rows = await db.catalogue_upload_chunks.find({"job_id": job_id}, {"_id": 0, "seq": 1, "len": 1}).sort("seq", 1).to_list(None)
    if [r["seq"] for r in rows] != list(range(len(rows))) or sum(r["len"] for r in rows) != job["size"]:
        raise HTTPException(status_code=400, detail="Upload incomplete — some pieces are missing")
    digest = hashlib.sha256()
    async for ch in db.catalogue_upload_chunks.find({"job_id": job_id}).sort("seq", 1):
        digest.update(ch["data"])
    sha = digest.hexdigest()
    first = await db.catalogue_upload_chunks.find_one({"job_id": job_id, "seq": 0}, {"_id": 0, "data": 1})
    try:
        ftype = sf.sniff(bytes(first["data"][:4096]), job["size"])
    except sf.SupplierFileError as e:
        await db.catalogue_import_jobs.update_one({"id": job_id}, {"$set": {
            "status": "validation_failed", "sha256": sha, "structure_score": 0, "updated_at": _now(),
            "findings": [js.finding("critical", e.code, e.message)], "risk": js.summarise([js.finding("critical", e.code, e.message)])}})
        await _event({**job, "sha256": sha}, "verified", None, {"status": "validation_failed", "reason": e.code})
        raise HTTPException(status_code=400, detail=e.message)
    await db.catalogue_import_jobs.update_one({"id": job_id}, {"$set": {"file_type": ftype}})
    dup = await db.catalogue_import_jobs.find_one({"vendor_id": vendor["id"], "sha256": sha, "id": {"$ne": job_id},
                                                   "status": {"$nin": ["validation_failed", "rejected", "cancelled", "failed"]}},
                                                  {"_id": 0, "id": 1, "status": 1})
    await db.catalogue_import_jobs.update_one({"id": job_id}, {"$set": {
        "status": "scanning", "sha256": sha, "uploaded_at": _now(), "updated_at": _now(),
        "duplicate_of": dup["id"] if dup else None}})
    job["sha256"] = sha
    await _event(job, "upload_completed", vendor, {"duplicate_of": dup["id"] if dup else None})
    return {"ok": True, "status": "scanning", "sha256": sha, "duplicate_of": dup["id"] if dup else None}


# ───────────────────────────── file access (worker) ─────────────────────────────

async def _materialise(job: Dict[str, Any]) -> str:
    """Write the immutable uploaded bytes to a temp file and re-verify SHA-256."""
    fd, path = tempfile.mkstemp(prefix=f"slc-import-{job['id'][:8]}-", suffix="." + (job.get("file_type") or "json"))
    digest = hashlib.sha256()
    with os.fdopen(fd, "wb") as f:
        async for ch in db.catalogue_upload_chunks.find({"job_id": job["id"]}).sort("seq", 1):
            f.write(ch["data"]); digest.update(ch["data"])
    if digest.hexdigest() != job.get("sha256"):
        os.remove(path)
        raise RuntimeError("stored file no longer matches its checksum")
    ftype = job.get("file_type") or "json"
    if ftype == "json":
        return path
    fd2, out = tempfile.mkstemp(prefix=f"slc-import-{job['id'][:8]}-rows-", suffix=".json")
    os.close(fd2)
    try:
        await asyncio.to_thread(sf.to_json_array, path, ftype, out)
    except Exception:
        os.remove(out)
        raise
    finally:
        os.remove(path)
    return out


def _items(path: str, fmt: Dict[str, Any]):
    import ijson
    f = open(path, "rb")
    prefix = "item" if jf.items_path(fmt) is None else f"{jf.items_path(fmt)}.item"
    return f, ijson.items(f, prefix, use_float=True)


def _hash(internal: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(internal, sort_keys=True, default=str).encode()).hexdigest()[:32]


# ───────────────────────────── verify (worker) ─────────────────────────────

async def _verify(job: Dict[str, Any]) -> None:
    import ijson
    t0 = time.monotonic()
    timings: Dict[str, float] = {}
    path = None
    try:
        path = await _materialise(job)
        with open(path, "rb") as f:
            try:
                scan = await asyncio.to_thread(lambda: js.structure_scan(ijson.parse(f)))
                parse_ok = True
            except Exception as e:
                scan, parse_ok = {"header": {"_keys": []}, "is_array": False, "findings": [
                    js.finding("critical", "malformed_json", f"not valid JSON: {type(e).__name__}")]}, False
        timings["structure_scan_s"] = round(time.monotonic() - t0, 2)
        findings = list(scan["findings"])
        fmt = None
        if parse_ok and not any(x["severity"] == "critical" for x in findings):
            try:
                fmt = await _detect(path, scan, job.get("file_type") or "json", job["vendor_id"])
            except jf.FormatError as e:
                findings.append(js.finding("critical", e.code, e.message))
        timings["format_detection_s"] = round(time.monotonic() - t0 - sum(timings.values()), 2)
        if job.get("duplicate_of"):
            prev = await db.catalogue_import_jobs.find_one({"id": job["duplicate_of"]}, {"_id": 0, "status": 1, "created_at": 1})
            if prev:
                findings.append(js.finding("low", "duplicate_file",
                    f"The same file (identical SHA-256) was uploaded before as import {job['duplicate_of'][:8]} "
                    f"({prev['status'].replace('_', ' ')}). Products already imported are matched and shown as unchanged — no copies are created."))

        counts = {"total": 0, "valid": 0, "new": 0, "update": 0, "unchanged": 0, "rejected": 0}
        errors: List[Dict[str, Any]] = []
        change = hashlib.sha256()
        if fmt:
            from core.catalogue_images import store_embedded_images
            fh, it = _items(path, fmt)
            batch: List[tuple] = []

            async def _flush() -> None:
                cids = [b[1]["internal"].get("catalogue_id") for b in batch if b[1]["internal"].get("catalogue_id")]
                existing = {r["catalogue_id"]: r.get("source_hash") async for r in db.products.find(
                    {"vendor_id": job["vendor_id"], "catalogue_id": {"$in": cids}}, {"_id": 0, "catalogue_id": 1, "source_hash": 1})}
                from core.image_store import canonical_ref
                keys = set()
                for _, res in batch:
                    b = res["internal"]
                    for r in [b.get("image_url"), b.get("image")] + list(b.get("images") or []):
                        r = canonical_ref(r) if isinstance(r, str) else None
                        if r and r.startswith("/api/img/"):
                            keys.add(r[len("/api/img/"):].split("?")[0])
                if keys:
                    have = set(await db.product_image_files.distinct("_id", {"_id": {"$in": list(keys)}}))
                    counts["photos_referenced"] = counts.get("photos_referenced", 0) + len(keys)
                    counts["photos_missing"] = counts.get("photos_missing", 0) + len(keys - have)
                for idx, res in batch:
                    cid = res["internal"].get("catalogue_id")
                    h = _hash(res["internal"])
                    action = "new" if cid not in existing else ("unchanged" if existing[cid] == h else "update")
                    counts[action] += 1
                    change.update(f"{idx}:{cid}:{h}:{action}\n".encode())
                batch.clear()
            try:
                while True:
                    rec = await asyncio.to_thread(next, it, None)
                    if rec is None:
                        break
                    idx = counts["total"]
                    counts["total"] += 1
                    if counts["total"] > js.MAX_RECORDS:
                        findings.append(js.finding("critical", "too_many_records", f"more than {js.MAX_RECORDS} records"))
                        break
                    findings.extend(js.record_findings(rec, idx)[:5])
                    res = jf.adapt(fmt, rec)
                    if not res["errors"]:
                        rep = await store_embedded_images(res["internal"], dry_run=True)
                        res["warnings"] += [f"photo {r['field']} dropped: {r['reason']}" for r in rep["rejected"]]
                    if res["errors"]:
                        counts["rejected"] += 1
                        if len(errors) < 200:
                            errors.append({"index": idx, "name": str((res.get("internal") or {}).get("name")
                                                                     or (rec.get("name") if isinstance(rec, dict) else "") or "")[:80],
                                           "errors": res["errors"][:3]})
                        continue
                    counts["valid"] += 1
                    if res.get("derived_identity"):
                        counts["no_identifier"] = counts.get("no_identifier", 0) + 1
                    batch.append((idx, res))
                    if len(batch) >= BATCH:
                        await _flush()
                if batch:
                    await _flush()
            except Exception as e:
                findings.append(js.finding("critical", "malformed_json", f"file stopped parsing: {type(e).__name__}"))
                parse_ok = False
            finally:
                fh.close()
        timings["validation_scan_preview_s"] = round(time.monotonic() - t0 - sum(timings.values()), 2)
        if counts.get("photos_missing"):
            findings.append(js.finding("medium", "photo_files_missing",
                f"{counts['photos_missing']} of {counts['photos_referenced']} photos point to Slangcart photo links whose files are not "
                "stored here (e.g. a backup data file without its photo pack). Products import, but those photos will show as missing "
                "in the report until the photo pack or the original photo links are imported."))
        if counts.get("no_identifier"):
            findings.append(js.finding("low", "no_identifier",
                f"{counts['no_identifier']} products have no Supplier Product ID, SKU or barcode. They are identified by exact name + brand: "
                "re-importing this file updates them, and an existing product with the same name is sent to manual review instead of being copied."))
        if job.get("duplicate_of"):
            findings.append(js.finding("low", "duplicate_submission", f"same file as import {job['duplicate_of'][:8]}"))
        if fmt and counts["valid"] == 0:
            findings.append(js.finding("low", "no_valid_records", "no record in the file passed validation"))
        # cap stored findings, keep the worst first
        order = {s: i for i, s in enumerate(js.SEVERITIES)}
        findings.sort(key=lambda x: order[x["severity"]])
        risk = js.summarise(findings)
        score = js.structure_score(bool(fmt), risk, counts["rejected"], parse_ok)
        status = {100: "pending_admin_review", 70: "validation_failed", 50: "quarantined", 25: "rejected", 0: "rejected"}[score]
        if score == 100 and risk["counts"]["high"]:
            status = "quarantined"
        partial = False
        if (score == 70 and fmt and fmt.get("kind") == "supplier_v2" and counts["valid"]
                and counts["rejected"] * 2 <= counts["total"]):
            # Supplier files: bad rows are rejected individually and listed in the
            # import report; the admin must acknowledge them with a review note.
            findings.append(js.finding("medium", "rows_rejected",
                                       f"{counts['rejected']} of {counts['total']} rows fail validation — they are rejected and listed in the report"))
            risk = js.summarise(findings)
            status, partial = "pending_admin_review", True
        update = {"status": status, "structure_score": score, "risk": risk, "findings": findings[:300],
                  "format": ({**{k: fmt[k] for k in ("id", "name", "supplier", "schema_version", "adapter_version")},
                             "items_path": fmt.get("items_path")} if fmt else None),
                  "counts": counts, "record_errors": errors, "partial_accept": partial, "change_set_hash": change.hexdigest(),
                  "verify_timings": {**timings, "total_s": round(time.monotonic() - t0, 2)},
                  "verified_at": _now(), "updated_at": _now(), "lease_until": None}
        await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": update})
        job.update(update)
        await _event(job, "verified", None, {"status": status, "score": score, "risk": risk["level"],
                                             "format": update["format"]["id"] if fmt else None})
        if status == "pending_admin_review":
            await _notify([job["vendor_id"]], "Catalogue file checked", "Your file passed checks and is waiting for admin approval.", job["id"])
            await _notify(await _admin_ids(), "Catalogue file to review",
                          f"{job.get('vendor_name') or 'A vendor'} uploaded {counts['total']} products ({job['mode']}).", job["id"])
        else:
            await _notify([job["vendor_id"]], "Catalogue file not accepted",
                          f"Your file was {status.replace('_', ' ')} (structure score {score}%).", job["id"])
            if status == "quarantined":
                await _notify(await _admin_ids(), "Suspicious catalogue file", f"Import {job['id'][:8]} was quarantined.", job["id"])
    except sf.SupplierFileError as e:
        await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": {
            "status": "validation_failed", "structure_score": 0, "findings": [js.finding("critical", e.code, e.message)],
            "risk": js.summarise([js.finding("critical", e.code, e.message)]), "updated_at": _now(), "lease_until": None}})
        await _event(job, "verified", None, {"status": "validation_failed", "reason": e.code})
    finally:
        if path and os.path.exists(path):
            os.remove(path)


async def _detect(path: str, scan: Dict[str, Any], file_type: str, vendor_id: str) -> Dict[str, Any]:
    """Exactly one format may match the file's real structure: built-in
    Slangcart v1/v2 (JSON only), legacy registry formats (JSON only) or the
    vendor's approved Supplier Formats (+ admin formats shared with everyone)."""
    from routes.supplier_formats import active_definitions
    cache: Dict[Optional[str], List[Any]] = {}

    def sample_at(items_path: Optional[str]) -> List[Any]:
        if items_path not in cache:
            fh, it = _items(path, {"items_path": items_path})
            try:
                cache[items_path] = [r for _, r in zip(range(20), it)]
            except Exception:
                cache[items_path] = []
            finally:
                fh.close()
        return cache[items_path]

    keys = scan["header"].get("_keys", [])
    root = None if scan["is_array"] else "products"
    hits: List[Dict[str, Any]] = []
    if file_type == "json":
        b = jf._builtin_match(scan["header"], scan["is_array"], sample_at(root) if (scan["is_array"] or "products" in keys) else [])
        if b and not scan["is_array"]:
            # A file that declares the Slangcart catalogue format AND has the
            # structure of that version is canonical — supplier formats never
            # compete with it (a supplier format registered from a Slangcart
            # backup made Jio-style files "ambiguous" → 0 %).
            return {**b, "items_path": "products"}           # v1 and v2 backups keep records under "products"
        if b:
            hits.append(b)
        for f in await jf.registry():
            if f.get("builtin"):
                continue
            ip = f.get("items_path")
            if (ip is None) == scan["is_array"] and (ip is None or ip in keys) and jf._supplier_match(f, scan["header"], scan["is_array"], sample_at(ip)):
                hits.append(f)
    for e in await active_definitions(vendor_id):
        ip = e.get("items_path")
        if file_type == "json" and ((ip is None) != scan["is_array"] or (ip is not None and ip not in keys)):
            continue
        smp = sample_at(ip)
        cols = list(smp[0].keys()) if smp and isinstance(smp[0], dict) else []
        if sf.matches(e["defn"], file_type, ip, cols, smp):
            hits.append(e)
    if not hits:
        raise jf.FormatError("unknown_format", "This file does not match any registered Slangcart or approved supplier format."
                             + ("" if file_type == "json" else " CSV and Excel files need an approved Supplier Format."))
    if len(hits) > 1:
        raise jf.FormatError("ambiguous_format", "This file matches more than one format: " + ", ".join(h["id"] for h in hits))
    return hits[0]


# ───────────────────────────── approvals ─────────────────────────────

def _binding(job: Dict[str, Any]) -> Dict[str, Any]:
    return {"sha256": job.get("sha256"), "vendor_id": job["vendor_id"], "mode": job["mode"],
            "format_id": (job.get("format") or {}).get("id"), "adapter_version": (job.get("format") or {}).get("adapter_version"),
            "change_set_hash": job.get("change_set_hash")}


def _valid_approvals(job: Dict[str, Any]) -> List[Dict[str, Any]]:
    b, now = _binding(job), _now()
    return [a for a in job.get("approvals") or [] if a.get("binding") == b and a.get("expires_at", "") > now]


def _needed(job: Dict[str, Any]) -> int:
    return 2 if job["mode"] == "replace" else 1


async def _reauth(admin: Dict[str, Any], password: str) -> None:
    u = await db.users.find_one({"id": admin["id"]}, {"_id": 0, "password_hash": 1})
    if not u or not u.get("password_hash") or not verify_password(password or "", u["password_hash"]):
        raise HTTPException(status_code=401, detail="Re-enter your own admin password to confirm")


@router.get("/admin/catalogue/jobs")
async def admin_list(status: Optional[str] = None, _: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    q = {"status": status} if status else {}
    rows = await db.catalogue_import_jobs.find(q, {**PUBLIC, "findings": 0, "record_errors": 0, "history": 0}).sort("created_at", -1).to_list(200)
    summary = {r["_id"]: r["n"] async for r in db.catalogue_import_jobs.aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
    return {"jobs": rows, "by_status": summary}


@router.get("/admin/catalogue/jobs/{job_id}")
async def admin_get(job_id: str, _: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    job = await db.catalogue_import_jobs.find_one({"id": job_id}, PUBLIC)
    if not job:
        raise HTTPException(status_code=404, detail="No such import")
    job["approvals_valid"] = len(_valid_approvals(job))
    job["approvals_needed"] = _needed(job)
    return job


@router.post("/admin/catalogue/jobs/{job_id}/decision")
async def admin_decide(job_id: str, payload: Dict[str, Any] = Body(...),
                       admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    action = str(payload.get("action") or "")
    reason = str(payload.get("reason") or "").strip()[:500]
    job = await db.catalogue_import_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="No such import")
    if action in ("reject", "request_correction"):
        if not reason:
            raise HTTPException(status_code=400, detail="A reason is required")
        if job["status"] in TERMINAL or job["status"] in ("queued", "processing"):
            raise HTTPException(status_code=409, detail=f"Import is {job['status']}")
        new = "rejected" if action == "reject" else "correction_requested"
        res = await db.catalogue_import_jobs.update_one({"id": job_id, "status": job["status"]},
                                                        {"$set": {"status": new, "decision_reason": reason, "updated_at": _now()}})
        if not res.modified_count:
            raise HTTPException(status_code=409, detail="The import changed while you were reviewing — reload it")
        await _event(job, action, admin, {"reason": reason})
        await _notify([job["vendor_id"]], "Catalogue import " + ("rejected" if new == "rejected" else "needs changes"), reason, job_id)
        return {"ok": True, "status": new}
    if action != "approve":
        raise HTTPException(status_code=400, detail="action must be approve, reject or request_correction")
    await _reauth(admin, str(payload.get("password") or ""))
    if job["status"] not in ("pending_admin_review", "pending_second_approval"):
        raise HTTPException(status_code=409, detail=f"Import is {job['status']} — it can't be approved")
    ok_score = job.get("structure_score") == 100 or (job.get("structure_score") == 70 and job.get("partial_accept"))
    if not ok_score or job["risk"]["counts"]["critical"] or job["risk"]["counts"]["high"]:
        raise HTTPException(status_code=409, detail="Critical/high findings or a score below 100% can never be approved")
    if job["risk"]["counts"]["medium"] and len(reason) < 10:
        raise HTTPException(status_code=400, detail="Medium findings need a written review note (10+ characters)")
    if admin["id"] in (job["vendor_id"], job["uploader_id"]):
        raise HTTPException(status_code=403, detail="You can't approve your own upload")
    valid = _valid_approvals(job)
    if any(a["approver_id"] == admin["id"] for a in valid):
        raise HTTPException(status_code=403, detail="The second approval must come from a different admin")
    approval = {"approver_id": admin["id"], "approver_role": admin.get("admin_role") or "super_admin", "at": _now(), "note": reason,
                "expires_at": (now_utc() + timedelta(hours=APPROVAL_TTL_HOURS)).isoformat(), "binding": _binding(job)}
    valid.append(approval)
    status = "pending_vendor_confirmation" if len(valid) >= _needed(job) else "pending_second_approval"
    res = await db.catalogue_import_jobs.update_one(
        {"id": job_id, "status": job["status"], "sha256": job["sha256"]},
        {"$set": {"approvals": valid, "status": status, "updated_at": _now()}})
    if not res.modified_count:
        raise HTTPException(status_code=409, detail="The import changed while you were approving — reload it")
    await _event(job, "approved" if len(valid) == 1 else "second_approval", admin, {"status": status})
    if status == "pending_vendor_confirmation":
        await _notify([job["vendor_id"]], "Catalogue import approved", "Open Catalogue import and confirm to start.", job_id)
    else:
        await _notify([a for a in await _admin_ids() if a != admin["id"]], "Second approval needed",
                      f"Replace for {job.get('vendor_name') or 'a vendor'} needs a second admin.", job_id)
    return {"ok": True, "status": status, "approvals": len(valid), "needed": _needed(job)}


# ───────────────────────────── vendor side ─────────────────────────────

@router.get("/vendor/me/catalogue/jobs")
async def vendor_list(vendor: Dict[str, Any] = Depends(require_vendor_user)):
    rows = await db.catalogue_import_jobs.find({"vendor_id": vendor["id"]},
                                               {"_id": 0, "findings": 0, "record_errors": 0, "history": 0, "approvals": 0,
                                                "lease_owner": 0, "lease_until": 0, "change_set_hash": 0, "next_run_at": 0}
                                               ).sort("created_at", -1).to_list(50)
    return {"jobs": rows}


@router.get("/vendor/me/catalogue/jobs/{job_id}")
async def vendor_get(job_id: str, vendor: Dict[str, Any] = Depends(require_vendor_user)):
    job = await _job_for_vendor(job_id, vendor)
    job["approvals"] = [{"at": a["at"], "expires_at": a["expires_at"]} for a in job.get("approvals") or []]
    job["findings"] = [f for f in job.get("findings") or [] if f["severity"] != "info"][:50]
    return job


@router.post("/vendor/me/catalogue/jobs/{job_id}/confirm")
async def vendor_confirm(job_id: str, payload: Dict[str, Any] = Body(...), vendor: Dict[str, Any] = Depends(require_vendor_user)):
    job = await db.catalogue_import_jobs.find_one({"id": job_id, "vendor_id": vendor["id"]}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="No such import")
    if job["status"] != "pending_vendor_confirmation":
        raise HTTPException(status_code=409, detail=f"Import is {job['status']}")
    if payload.get("sha256") != job["sha256"] or str(payload.get("mode")) != job["mode"]:
        raise HTTPException(status_code=409, detail="This confirmation is for a different file or mode")
    if len(_valid_approvals(job)) < _needed(job):
        await db.catalogue_import_jobs.update_one({"id": job_id}, {"$set": {"status": "pending_admin_review", "approvals": []}})
        raise HTTPException(status_code=409, detail="The approval expired — it has gone back for review")
    if await db.catalogue_import_jobs.find_one({"vendor_id": vendor["id"], "status": {"$in": ["queued", "processing"]}}, {"_id": 1}):
        raise HTTPException(status_code=409, detail="Another import of yours is running — wait for it to finish")
    await db.catalogue_import_jobs.update_one({"id": job_id, "status": "pending_vendor_confirmation"}, {"$set": {
        "status": "queued", "confirmed_at": _now(), "updated_at": _now(), "phase": "start",
        "progress": {"processed": 0, "created": 0, "updated": 0, "unchanged": 0, "failed": 0}}})
    await _event(job, "vendor_confirmed", vendor, {"mode": job["mode"]})
    return {"ok": True, "status": "queued"}


@router.post("/vendor/me/catalogue/jobs/{job_id}/cancel")
async def vendor_cancel(job_id: str, vendor: Dict[str, Any] = Depends(require_vendor_user)):
    job = await _job_for_vendor(job_id, vendor)
    if job["status"] in TERMINAL or job["status"] in ("queued", "processing"):
        raise HTTPException(status_code=409, detail=f"Import is {job['status']}")
    await db.catalogue_import_jobs.update_one({"id": job_id}, {"$set": {"status": "cancelled", "updated_at": _now()}})
    await _event(job, "cancelled", vendor, {})
    return {"ok": True}


# ───────────────────────────── execute (worker) ─────────────────────────────

def _ownership(v: Dict[str, Any]) -> Dict[str, Any]:
    return {"vendor_id": v["id"], "vendor_email": v.get("email"), "store_pincode": v.get("pincode") or None,
            "store_location": v.get("location") or None, "store_city": v.get("city") or None,
            "store_state": v.get("state") or None, "store_district": v.get("district") or None,
            "delivery_radius_km": v.get("delivery_radius_km"), "delivery_radius_mode": v.get("delivery_radius_mode") or "pincode",
            "delivery_available": v.get("delivery_available", True), "delivery_pincodes": v.get("delivery_pincodes") or [],
            "restored_from_backup": True}


async def _prepare(res: Dict[str, Any]) -> Dict[str, Any]:
    from core.catalogue_images import store_embedded_images
    from core.image_compress import compress_product_payload
    from core.image_store import canonical_ref, normalize_gallery
    from core.variants import apply_variants_to_payload
    body = res["internal"]
    for f in ("image_url", "image"):
        if isinstance(body.get(f), str):
            body[f] = canonical_ref(body[f])
    if isinstance(body.get("images"), list):
        body["images"] = [canonical_ref(i) if isinstance(i, str) else i for i in body["images"]]
    await store_embedded_images(body, dry_run=False)
    body = compress_product_payload(body)
    if "images" in body:
        body["images"] = normalize_gallery(body.get("images"))
    imgs = [body.get("image")] + list(body.get("images") or [])
    if any(isinstance(i, str) and i.startswith(("http://", "https://")) for i in imgs):
        body["image_import_status"] = "pending"           # fetched by the background repair, not inline
    return apply_variants_to_payload(body, body["price"])


EMPTY = (None, "", [], {})
OUTCOMES = ("new", "updated", "unchanged", "rejected", "duplicate", "pending_review", "error")


def _record(job: Dict[str, Any], i: int, body: Optional[Dict[str, Any]], status: str, **kw: Any) -> Dict[str, Any]:
    body = body or {}
    return {"_id": f"{job['id']}:{i}", "job_id": job["id"], "vendor_id": job["vendor_id"], "index": i,
            "product_id": kw.get("product_id"), "supplier_sku": body.get("sku"), "barcode": body.get("barcode"),
            "name": (kw.get("name") or body.get("name") or "")[:200], "status": status, "action": kw.get("action"),
            "prev_price": kw.get("prev_price"), "new_price": body.get("price") if status not in ("rejected", "duplicate") else None,
            "prev_stock": kw.get("prev_stock"), "new_stock": body.get("stock") if status not in ("rejected", "duplicate") else None,
            "changed_fields": kw.get("changed") or [], "rejection_reason": kw.get("reason"), "validation_error": kw.get("verr"),
            "moderation_status": kw.get("mstatus") or ("not_checked" if status in ("rejected", "duplicate", "error") else "passed"),
            "moderation_reasons": kw.get("mreasons") or [], "prev_values": kw.get("prev_values"), "applied_at": kw.get("applied_at"),
            "key": kw.get("key"), "retryable": status == "error", "image_url": body.get("image_url") if isinstance(body.get("image_url"), str) and len(body.get("image_url")) < 500 else None,
            "image_count": len({i for i in [body.get("image_url")] + list(body.get("images") or []) if isinstance(i, str) and i}), "format_id": (job.get("format") or {}).get("id"),
            "created_at": _now()}


def _key(body: Dict[str, Any]) -> Optional[str]:
    return body.get("catalogue_id") or (f"sku:{body['sku']}" if body.get("sku") else None) or (f"bc:{body['barcode']}" if body.get("barcode") else None)


def _cap(v: Any) -> Any:
    return v if len(json.dumps(v, default=str)) <= 20_000 else {"__too_large__": True}


async def _resolve_format(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    fid = job["format"]["id"]
    if fid.startswith("sf_"):
        from routes.supplier_formats import lookup_version
        return await lookup_version(fid, job["vendor_id"])
    return next((f for f in await jf.registry(include_inactive=True) if f["id"] == fid), None)


async def _execute(job: Dict[str, Any]) -> None:
    from core.inventory import record_movement
    vendor = await db.users.find_one({"id": job["vendor_id"]}, {"_id": 0, "password_hash": 0})
    if not vendor:
        raise RuntimeError("vendor no longer exists")
    if len(_valid_approvals(job)) < _needed(job) and job.get("phase") == "start":
        raise PermissionError("approvals no longer valid")
    fmt = await _resolve_format(job)
    if not fmt or fmt["adapter_version"] != job["format"]["adapter_version"]:
        raise PermissionError("format/adapter changed, suspended or disabled since approval")
    if "items_path" in job["format"]:                    # where the records sit in THIS file (v1 object vs bare array)
        fmt = {**fmt, "items_path": job["format"]["items_path"]}
    t0 = time.monotonic()
    path = await _materialise(job)
    prog = dict(job.get("progress") or {})
    start_at = int(job.get("checkpoint") or 0)
    replace = job["mode"] == "replace"
    retry = set(job.get("retry_indices") or []) if job.get("phase") == "retry" else None
    own = _ownership(vendor)
    rules = await mod.rules(force=True)
    if retry:
        prog["error"] = max(0, prog.get("error", 0) - len(retry))
    seen: Dict[str, int] = {}
    if start_at and retry is None:                   # resume: rebuild the in-file duplicate index
        async for r in db.product_import_records.find({"job_id": job["id"], "index": {"$lt": start_at}, "key": {"$ne": None},
                                                        "status": {"$ne": "duplicate"}}, {"_id": 0, "key": 1, "index": 1}):
            seen[r["key"]] = r["index"]
    fh, it = _items(path, fmt)
    try:
        if job.get("phase") in ("start", "writing", "staging", "retry"):
            idx, batch = -1, []

            def bump(status: str) -> None:
                prog[status] = prog.get(status, 0) + 1
                legacy = {"new": "created", "rejected": "failed"}.get(status, status)
                if legacy != status:
                    prog[legacy] = prog.get(legacy, 0) + 1

            async def _write(batch: List[tuple]) -> None:
                applied = _now()
                stamp = {"restored_at": applied, "updated_at": applied, "restore_session": job["id"], "import_job_id": job["id"]}
                recs: List[Dict[str, Any]] = []
                fresh: List[tuple] = []
                for i, body, raw_name, errs in batch:
                    if errs:
                        recs.append(_record(job, i, body, "rejected", name=raw_name, reason="validation", verr="; ".join(errs[:3])))
                        continue
                    k = _key(body)
                    if k and k in seen and retry is None:
                        recs.append(_record(job, i, body, "duplicate", key=k, reason=f"same product as row {seen[k] + 1}"))
                        continue
                    if k:
                        seen[k] = i
                    fresh.append((i, body, k))
                rows: List[Dict[str, Any]] = []
                if not replace and fresh:
                    ors = [{"catalogue_id": {"$in": [b["catalogue_id"] for _, b, _ in fresh if b.get("catalogue_id")]}},
                           {"sku": {"$in": [b["sku"] for _, b, _ in fresh if b.get("sku")]}},
                           {"barcode": {"$in": [b["barcode"] for _, b, _ in fresh if b.get("barcode")]}},
                           {"name": {"$in": [b["name"] for _, b, _ in fresh if str(b.get("catalogue_id")).startswith("nm_")]}}]
                    rows = await db.products.find({"vendor_id": vendor["id"], "$or": ors}, {"_id": 0}).to_list(None)
                by: Dict[str, Dict[str, List[Dict[str, Any]]]] = {"catalogue_id": {}, "sku": {}, "barcode": {}, "name": {}}
                for r in rows:
                    for f in by:
                        if r.get(f):
                            by[f].setdefault(str(r[f]), []).append(r)
                ops, rec_ops_idx, moves = [], [], []
                for i, body, k in fresh:
                    mstatus, mreasons = mod.check_sync(body, rules)
                    if mstatus == "rejected":
                        recs.append(_record(job, i, body, "rejected", key=k, reason="moderation", mstatus="rejected", mreasons=mreasons))
                        continue
                    flag = {"is_published": False, "review_status": "pending", "review_reason": "moderation: " + "; ".join(mreasons)[:300],
                            "review_requested_at": applied} if mstatus == "flagged" else {}
                    h = _hash(body)
                    new_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{job['id']}:{i}"))   # idempotent on retry
                    if replace:
                        ops.append(UpdateOne({"_id": f"{job['id']}:{i}"}, {"$set": {"job_id": job["id"], "doc": {
                            "id": new_id, "stock": 0, **body, **own, **stamp, "import_hash": h, "created_at": applied, "is_published": False, **flag}}}, upsert=True))
                        recs.append(_record(job, i, body, "pending_review" if flag else "new", key=k, product_id=new_id, action="created",
                                            mstatus=mstatus, mreasons=mreasons, applied_at=applied))
                        rec_ops_idx.append(len(ops) - 1)
                        continue
                    match: List[Dict[str, Any]] = []
                    for f in ("catalogue_id", "sku", "barcode"):          # stable identifiers only — never the name
                        if body.get(f) and by[f].get(str(body[f])):
                            match = by[f][str(body[f])]
                            break
                    if not match and str(body.get("catalogue_id")).startswith("nm_") and by["name"].get(str(body.get("name"))):
                        other = by["name"][str(body["name"])][0]
                        recs.append(_record(job, i, body, "pending_review", key=k, action="none", mstatus=mstatus, mreasons=mreasons,
                                            product_id=other["id"], reason="possible duplicate: you already have a product with this exact name "
                                            "and the file has no Supplier ID, SKU or barcode — review manually (nothing was changed)"))
                        continue
                    if len(match) > 1:
                        recs.append(_record(job, i, body, "pending_review", key=k, action="none", mstatus=mstatus, mreasons=mreasons,
                                            reason=f"ambiguous match: {len(match)} of your products share this identifier — review manually"))
                        continue
                    if match:
                        row = match[0]
                        upd = {kk: v for kk, v in body.items() if v not in EMPTY}      # absent / empty never overwrite
                        changed = sorted(kk for kk, v in upd.items() if row.get(kk) != v and kk != "source_hash")
                        if not changed:
                            recs.append(_record(job, i, body, "unchanged", key=k, product_id=row["id"], prev_price=row.get("price"),
                                                prev_stock=row.get("stock"), mstatus=mstatus, mreasons=mreasons,
                                                reason="no update was necessary"))
                            continue
                        prev = {kk: _cap(row.get(kk)) for kk in changed}
                        for kk in flag:
                            prev.setdefault(kk, row.get(kk))
                        ops.append(UpdateOne({"id": row["id"], "vendor_id": vendor["id"]},
                                             {"$set": {**{kk: upd[kk] for kk in changed}, **stamp, "import_hash": h, **flag}}))
                        d = int(upd.get("stock", row.get("stock") or 0) or 0) - int(row.get("stock") or 0)
                        if d:
                            moves.append((row["id"], d, upd.get("stock")))
                        recs.append(_record(job, i, body, "pending_review" if flag else "updated", key=k, product_id=row["id"],
                                            action="updated", prev_price=row.get("price"), prev_stock=row.get("stock"), changed=changed,
                                            prev_values=prev, mstatus=mstatus, mreasons=mreasons, applied_at=applied))
                    else:
                        ops.append(UpdateOne({"id": new_id}, {"$setOnInsert": {
                            "id": new_id, "stock": 0, **body, **own, **stamp, "import_hash": h, "created_at": applied, "is_published": False, **flag}}, upsert=True))
                        if body.get("stock"):
                            moves.append((new_id, int(body["stock"]), body["stock"]))
                        recs.append(_record(job, i, body, "pending_review" if flag else "new", key=k, product_id=new_id, action="created",
                                            mstatus=mstatus, mreasons=mreasons, applied_at=applied))
                    rec_ops_idx.append(len(ops) - 1)
                failed_ops: set = set()
                if ops:
                    try:
                        await (db.catalogue_staging if replace else db.products).bulk_write(ops, ordered=False)
                    except BulkWriteError as e:
                        failed_ops = {w["index"] for w in e.details.get("writeErrors", [])}
                if failed_ops:                                   # record those rows as retryable technical errors
                    op_of = {}
                    j = 0
                    for r in recs:
                        if r["action"] in ("created", "updated"):
                            op_of[r["_id"]] = rec_ops_idx[j]
                            j += 1
                    for r in recs:
                        if op_of.get(r["_id"]) in failed_ops:
                            r.update(status="error", retryable=True, rejection_reason="write_failed")
                for r in recs:
                    bump(r["status"])
                if replace:
                    prog["staged"] = prog.get("staged", 0) + sum(1 for r in recs if r["action"] == "created" and r["status"] != "error")
                if recs:
                    await db.product_import_records.bulk_write([UpdateOne({"_id": r["_id"]}, {"$set": r}, upsert=True) for r in recs], ordered=False)
                sem = asyncio.Semaphore(20)
                bad = {r["product_id"] for r in recs if r["status"] == "error"}

                async def _mv(pid: str, d: int, after: Any) -> None:
                    async with sem:
                        await record_movement(pid, d, "catalogue_import", ref=job["id"], vendor_id=vendor["id"],
                                              actor_id=vendor["id"], stock_after=after)
                await asyncio.gather(*(_mv(pp, d, a) for pp, d, a in moves if pp not in bad))

            while True:
                rec = await asyncio.to_thread(next, it, None)
                if rec is None:
                    break
                idx += 1
                if retry is not None:
                    if idx not in retry:
                        continue
                elif idx < start_at:
                    continue
                res = jf.adapt(fmt, rec)
                raw_name = str(rec.get("name") or "")[:80] if isinstance(rec, dict) else ""
                if res["errors"]:
                    batch.append((idx, res.get("internal") or {}, raw_name, res["errors"]))
                else:
                    src_hash = _hash(res["internal"])          # before photos are moved to storage
                    body = await _prepare(res)
                    body["source_hash"] = src_hash
                    batch.append((idx, body, raw_name, None))
                prog["processed"] = max(prog.get("processed", 0), idx + 1)
                if len(batch) >= BATCH:
                    await _write(batch); batch = []
                    if retry is None:
                        await _checkpoint(job, idx + 1, prog, "staging" if replace else "writing")
            if batch:
                await _write(batch)
            done_phase = "staged" if replace else "done"
            await _checkpoint(job, idx + 1, prog, done_phase)
            job["phase"] = done_phase
        if replace:
            await _publish_replace(job, vendor, prog)
        timings = {"execute_s": round(time.monotonic() - t0, 2)}
        await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": {
            "status": "completed", "completed_at": _now(), "updated_at": _now(), "progress": prog, "retry_indices": [],
            "execute_timings": timings, "lease_until": None}})
        await _event(job, "completed", None, {"progress": prog, **timings})
        await _notify([vendor["id"]], "Catalogue import finished",
                      f"{prog.get('new', 0)} new, {prog.get('updated', 0)} updated, {prog.get('unchanged', 0)} unchanged, "
                      f"{prog.get('rejected', 0)} rejected, {prog.get('pending_review', 0)} for review. Download the report in Catalogue import.", job["id"])
        try:
            from routes.products_public import bust_products_public_caches
            bust_products_public_caches()
            from routes.product_images_repair import start_background_repair
            asyncio.create_task(start_background_repair(delay=5.0))
        except Exception:
            pass
    finally:
        fh.close()
        os.remove(path)


async def _checkpoint(job: Dict[str, Any], n: int, prog: Dict[str, Any], phase: str) -> None:
    await db.catalogue_import_jobs.update_one({"id": job["id"], "lease_owner": _WORKER_ID}, {"$set": {
        "checkpoint": n, "progress": prog, "phase": phase, "updated_at": _now(),
        "lease_until": (now_utc() + timedelta(seconds=LEASE_SECONDS)).isoformat()}})


async def _publish_replace(job: Dict[str, Any], vendor: Dict[str, Any], prog: Dict[str, Any]) -> None:
    """Archive the live catalogue, then swap in the fully staged one."""
    staged = await db.catalogue_staging.count_documents({"job_id": job["id"]})
    valid = prog.get("staged")
    if staged != valid:
        raise RuntimeError(f"staged {staged} records but {valid} passed — nothing published")
    if job.get("phase") == "staged":
        part, buf = 0, []
        await db.catalogue_versions.delete_many({"job_id": job["id"]})          # a retried archive starts clean
        async for p in db.products.find({"vendor_id": vendor["id"]}, {"_id": 0}):
            buf.append(p)
            if len(buf) >= 200:
                await db.catalogue_versions.insert_one({"job_id": job["id"], "vendor_id": vendor["id"], "part": part, "docs": buf})
                part, buf = part + 1, []
        if buf:
            await db.catalogue_versions.insert_one({"job_id": job["id"], "vendor_id": vendor["id"], "part": part, "docs": buf})
        archived = await db.products.count_documents({"vendor_id": vendor["id"]})
        await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": {"phase": "archived", "archived_products": archived}})
        job["phase"] = "archived"
    old_ids = [p["id"] async for p in db.products.find({"vendor_id": vendor["id"], "import_job_id": {"$ne": job["id"]}}, {"_id": 0, "id": 1})]
    await db.products.delete_many({"vendor_id": vendor["id"], "import_job_id": {"$ne": job["id"]}})
    for i in range(0, len(old_ids), 500):
        await db.cart_items.delete_many({"product_id": {"$in": old_ids[i:i + 500]}})
    ops = []
    async for s in db.catalogue_staging.find({"job_id": job["id"]}, {"_id": 0, "doc": 1}):
        ops.append(UpdateOne({"id": s["doc"]["id"]}, {"$setOnInsert": s["doc"]}, upsert=True))
        if len(ops) >= BATCH:
            await db.products.bulk_write(ops, ordered=False); ops = []
    if ops:
        await db.products.bulk_write(ops, ordered=False)
    prog.update(created=staged, replaced=len(old_ids))
    await db.catalogue_staging.delete_many({"job_id": job["id"]})
    await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": {"phase": "published", "progress": prog}})


@router.post("/admin/catalogue/jobs/{job_id}/rollback")
async def admin_rollback(job_id: str, payload: Dict[str, Any] = Body(...),
                         admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    await _reauth(admin, str(payload.get("password") or ""))
    job = await db.catalogue_import_jobs.find_one({"id": job_id}, {"_id": 0})
    if job and job["mode"] == "merge" and job["status"] == "completed":
        return await _rollback_merge(job, admin)
    if not job or job["mode"] != "replace" or job["status"] != "completed":
        raise HTTPException(status_code=409, detail="Only a completed import can be rolled back")
    vid = job["vendor_id"]
    await db.products.delete_many({"vendor_id": vid, "import_job_id": job_id})
    restored = 0
    async for part in db.catalogue_versions.find({"job_id": job_id}).sort("part", 1):
        ops = [UpdateOne({"id": d["id"]}, {"$setOnInsert": d}, upsert=True) for d in part["docs"] if d.get("id")]
        if ops:
            restored += (await db.products.bulk_write(ops, ordered=False)).upserted_count
    await db.catalogue_import_jobs.update_one({"id": job_id}, {"$set": {"status": "rolled_back", "rolled_back_at": _now(),
                                                                       "rolled_back_by": admin["id"], "restored_products": restored}})
    await _event(job, "rolled_back", admin, {"restored": restored})
    await _notify([vid], "Catalogue restored", "Your previous catalogue was put back by an admin.", job_id)
    return {"ok": True, "restored": restored}


async def _rollback_merge(job: Dict[str, Any], admin: Dict[str, Any]) -> Dict[str, Any]:
    """Undo a Merge record by record — only where it is still safe:
    * updated product → previous values back, if nothing touched it since
    * new product     → removed, if untouched since AND never ordered
    Anything else is skipped and listed with the reason."""
    from core.inventory import record_movement
    res = {"restored": 0, "removed": 0, "skipped": []}
    async for r in db.product_import_records.find({"job_id": job["id"], "action": {"$in": ["created", "updated"]},
                                                   "status": {"$ne": "error"}}, {"_id": 0}):
        p = await db.products.find_one({"id": r["product_id"], "vendor_id": job["vendor_id"]}, {"_id": 0, "id": 1, "updated_at": 1, "stock": 1})
        if not p:
            res["skipped"].append({"row": r["index"] + 1, "reason": "product no longer exists"}); continue
        if p.get("updated_at") != r.get("applied_at"):
            res["skipped"].append({"row": r["index"] + 1, "reason": "changed after the import"}); continue
        if r["action"] == "updated":
            prev = r.get("prev_values") or {}
            if any(isinstance(v, dict) and v.get("__too_large__") for v in prev.values()):
                res["skipped"].append({"row": r["index"] + 1, "reason": "previous value too large to keep"}); continue
            sets = {k: v for k, v in prev.items() if v is not None}
            unsets = {k: "" for k, v in prev.items() if v is None}
            await db.products.update_one({"id": p["id"]}, {**({"$set": {**sets, "updated_at": _now()}}), **({"$unset": unsets} if unsets else {})})
            d = int(prev.get("stock", p.get("stock")) or 0) - int(p.get("stock") or 0)
            if "stock" in prev and d:
                await record_movement(p["id"], d, "catalogue_import_rollback", ref=job["id"], vendor_id=job["vendor_id"], actor_id=admin["id"])
            res["restored"] += 1
        else:
            if await db.orders.find_one({"items.product_id": p["id"]}, {"_id": 1}):
                res["skipped"].append({"row": r["index"] + 1, "reason": "has orders — kept"}); continue
            await db.products.delete_one({"id": p["id"], "vendor_id": job["vendor_id"], "import_job_id": job["id"]})
            await db.cart_items.delete_many({"product_id": p["id"]})
            res["removed"] += 1
    await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": {
        "status": "rolled_back", "rolled_back_at": _now(), "rolled_back_by": admin["id"],
        "rollback_result": {"restored": res["restored"], "removed": res["removed"], "skipped": len(res["skipped"]),
                            "skipped_rows": res["skipped"][:500]}}})
    await _event(job, "rolled_back", admin, {"restored": res["restored"], "removed": res["removed"], "skipped": len(res["skipped"])})
    await _notify([job["vendor_id"]], "Catalogue import undone",
                  f"An admin undid import {job['id'][:8]}: {res['restored']} restored, {res['removed']} removed, {len(res['skipped'])} kept.", job["id"])
    return {"ok": True, "restored": res["restored"], "removed": res["removed"], "skipped": len(res["skipped"])}


@router.post("/admin/catalogue/jobs/{job_id}/retry-failed")
async def admin_retry_failed(job_id: str, admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    """Re-run only rows that hit a technical write error (validation and
    moderation rejections are final — they need a corrected file)."""
    job = await db.catalogue_import_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job or job["status"] != "completed" or job["mode"] != "merge":
        raise HTTPException(status_code=409, detail="Only a completed Merge can retry failed rows")
    idx = [r["index"] async for r in db.product_import_records.find({"job_id": job_id, "status": "error", "retryable": True}, {"_id": 0, "index": 1})]
    if not idx:
        raise HTTPException(status_code=409, detail="No rows are eligible for a retry")
    res = await db.catalogue_import_jobs.update_one({"id": job_id, "status": "completed"}, {"$set": {
        "status": "queued", "phase": "retry", "retry_indices": idx, "attempts": 0, "updated_at": _now()}})
    if not res.modified_count:
        raise HTTPException(status_code=409, detail="The import changed — reload it")
    await _event(job, "retry_requested", admin, {"rows": len(idx)})
    return {"ok": True, "rows": len(idx)}


# ───────────────────────────── worker loop ─────────────────────────────

async def _claim() -> Optional[Dict[str, Any]]:
    now = _now()
    lease = (now_utc() + timedelta(seconds=LEASE_SECONDS)).isoformat()
    return await db.catalogue_import_jobs.find_one_and_update(
        {"$or": [{"status": {"$in": ["scanning", "queued"]}, "$or": [{"lease_until": None}, {"lease_until": {"$lt": now}}]},
                 {"status": "processing", "lease_until": {"$lt": now}}],
         "next_run_at": {"$not": {"$gt": now}}},
        {"$set": {"lease_owner": _WORKER_ID, "lease_until": lease, "updated_at": now}},
        sort=[("updated_at", 1)], return_document=ReturnDocument.AFTER, projection={"_id": 0})


async def run_once() -> bool:
    job = await _claim()
    if not job:
        return False
    try:
        if job["status"] == "scanning":
            await _verify(job)
        else:
            if job["status"] == "queued":
                await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": {"status": "processing", "started_at": job.get("started_at") or _now()}})
                await _event(job, "execution_started" if not job.get("checkpoint") else "recovered", None, {"checkpoint": job.get("checkpoint") or 0})
                if not job.get("checkpoint"):
                    await _notify([job["vendor_id"]], "Catalogue import started", "You can close the app — it keeps running.", job["id"])
            await _execute(job)
    except PermissionError as e:
        await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": {"status": "failed", "error": str(e), "lease_until": None}})
        await _event(job, "failed", None, {"error": str(e)})
    except Exception as e:
        attempts = int(job.get("attempts") or 0) + 1
        log.exception("catalogue job %s failed (attempt %s)", job["id"], attempts)
        fail = attempts >= MAX_ATTEMPTS
        back = (now_utc() + timedelta(seconds=30 * 2 ** attempts)).isoformat()
        await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$set": {
            "attempts": attempts, "error": f"{type(e).__name__}: {str(e)[:200]}", "lease_until": None,
            **({"status": "failed"} if fail else {"next_run_at": back})}})
        await _event(job, "failed" if fail else "retry_scheduled", None, {"attempt": attempts, "error": type(e).__name__})
        if fail:
            await _notify([job["vendor_id"]] + await _admin_ids(), "Catalogue import failed",
                          "The previous catalogue is unchanged." if job["mode"] == "replace" and job.get("phase") != "archived"
                          else "Check the import report.", job["id"])
    return True


async def _purge_samples() -> None:
    """Retention: supplier sample files expire after 30 days unless a format
    version still references them."""
    used = set(await db.supplier_format_versions.distinct("sample_id"))
    old = [s["id"] async for s in db.supplier_format_samples.find({"expires_at": {"$lt": _now()}}, {"_id": 0, "id": 1}).limit(500)]
    gone = [i for i in old if i not in used]
    if gone:
        await db.supplier_format_samples.delete_many({"id": {"$in": gone}})


async def worker_loop() -> None:
    await asyncio.sleep(10)
    for coll, keys in ((db.catalogue_import_jobs, [("id", 1)]), (db.catalogue_import_jobs, [("vendor_id", 1), ("created_at", -1)]),
                       (db.catalogue_import_jobs, [("status", 1), ("lease_until", 1)]), (db.catalogue_upload_chunks, [("job_id", 1), ("seq", 1)]),
                       (db.catalogue_staging, [("job_id", 1)]), (db.catalogue_versions, [("job_id", 1), ("part", 1)]),
                       (db.product_import_records, [("job_id", 1), ("index", 1)]), (db.product_import_records, [("product_id", 1)]),
                       (db.product_import_records, [("job_id", 1), ("status", 1)]),
                       (db.supplier_formats, [("id", 1)]), (db.supplier_formats, [("vendor_id", 1), ("state", 1)]),
                       (db.supplier_format_versions, [("format_id", 1), ("version", 1)]), (db.supplier_format_versions, [("status", 1)]),
                       (db.supplier_format_samples, [("id", 1)]), (db.supplier_format_samples, [("uploaded_by", 1), ("created_at", 1)]),
                       (db.moderation_rules, [("active", 1)]),
                       (db.image_assets, [("ref", 1)]), (db.photo_recovery_log, [("run_id", 1)]),
                       (db.photo_recovery_runs, [("id", 1)]),
                       (db.products, [("vendor_id", 1), ("sku", 1)]), (db.products, [("vendor_id", 1), ("barcode", 1)])):
        try:
            await coll.create_index(keys)
        except Exception as e:
            log.warning("catalogue job index: %s", e)
    last_purge = 0.0
    while True:
        try:
            if time.monotonic() - last_purge > 3600:
                last_purge = time.monotonic()
                await _purge_samples()
            if not await run_once():
                await asyncio.sleep(3)
        except Exception as e:
            log.warning("catalogue worker tick: %s", e)
            await asyncio.sleep(10)


# ───────────────────────────── format registry admin ─────────────────────────────

@router.get("/admin/catalogue/formats")
async def list_formats(_: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    return {"formats": await jf.registry(include_inactive=True)}


@router.post("/admin/catalogue/formats")
async def register_format(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    """Register a supplier format. It becomes active only if every valid sample
    detects as this format and converts cleanly, and every invalid sample fails."""
    try:
        d = jf.validate_definition(payload.get("definition") or {})
    except jf.FormatError as e:
        raise HTTPException(status_code=400, detail=e.message)
    valid, invalid = payload.get("valid_samples") or [], payload.get("invalid_samples") or []
    if not valid or not invalid:
        raise HTTPException(status_code=400, detail="Provide at least one valid and one invalid sample file")
    others = [f for f in await jf.registry() if f["id"] != d["id"]]
    report = []
    for kind, samples in (("valid", valid), ("invalid", invalid)):
        for i, doc in enumerate(samples):
            head, is_arr, items = jf.header_of(doc)
            if not is_arr and d.get("items_path"):
                items = doc.get(d["items_path"]) if isinstance(doc, dict) else []
            ok = True
            try:
                hit = await jf.detect(head, is_arr, items or [], formats=others + [d])
                ok = hit["id"] == d["id"] and all(not jf.adapt(d, r)["errors"] for r in items)
            except jf.FormatError:
                ok = False
            report.append({"sample": f"{kind}[{i}]", "passed": ok if kind == "valid" else not ok})
    status = "active" if all(r["passed"] for r in report) else "rejected"
    await db.json_format_registry.update_one({"id": d["id"]}, {"$set": {**d, "status": status, "sample_report": report,
                                                                     "registered_by": admin["id"], "registered_at": _now()}}, upsert=True)
    await _backup_audit("json.format_registered", admin, d["id"], {"status": status})
    return {"ok": status == "active", "status": status, "report": report}
