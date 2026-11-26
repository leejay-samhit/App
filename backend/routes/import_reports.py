"""Import result reports + Vendor Product Import History (Nov 2026).

Every import row has exactly ONE primary outcome in `product_import_records`:
new · updated · unchanged · rejected · duplicate · pending_review · error.
Reports stream from that collection as CSV, Excel or JSON. Ownership is
checked on the server: a vendor only ever reaches rows whose job belongs to
their own vendor id; admins (super_admin / products_manager) reach all.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from core import supplier_formats as sf
from core.db import db
from core.security import require_admin_role
from core.utils import now_utc
from routes.backup import _backup_audit, require_vendor_user

router = APIRouter()
ADMIN_ROLES = ("super_admin", "products_manager")
COLUMNS = [("import_id", "Import ID"), ("row", "Row"), ("product_id", "Product ID"), ("supplier_sku", "Supplier SKU"),
           ("name", "Product Name"), ("status", "Primary Import Status"), ("prev_price", "Previous Price"),
           ("new_price", "New Price"), ("prev_stock", "Previous Stock"), ("new_stock", "New Stock"),
           ("changed_fields", "Changed Fields"), ("rejection_reason", "Rejection Reason"),
           ("validation_error", "Validation Error"), ("moderation_status", "Moderation Status"),
           ("moderation_reasons", "Moderation Reasons"), ("supplier", "Supplier Name"), ("format_version", "Format Version"),
           ("imported_at", "Import Date and Time")]
STATUS_LABEL = {"new": "NEW", "updated": "UPDATED", "unchanged": "UNCHANGED", "rejected": "REJECTED",
                "duplicate": "DUPLICATE", "pending_review": "PENDING REVIEW", "error": "ERROR (retryable)"}


def _row(job: Dict[str, Any], r: Dict[str, Any]) -> Dict[str, Any]:
    fmt = job.get("format") or {}
    reason = r.get("rejection_reason")
    if r["status"] == "unchanged":
        reason = "No update was necessary"
    elif reason == "validation":
        reason = "Failed validation"
    elif reason == "moderation":
        reason = "Rejected by moderation"
    new = r["status"] == "new" or r.get("action") == "created"
    return {"import_id": job["id"], "row": r["index"] + 1, "product_id": r.get("product_id"), "supplier_sku": r.get("supplier_sku"),
            "name": r.get("name"), "status": STATUS_LABEL.get(r["status"], r["status"]),
            "prev_price": None if new else r.get("prev_price"), "new_price": r.get("new_price"),
            "prev_stock": None if new else r.get("prev_stock"), "new_stock": r.get("new_stock"),
            "changed_fields": ", ".join(r.get("changed_fields") or []), "rejection_reason": reason,
            "validation_error": r.get("validation_error"), "moderation_status": r.get("moderation_status"),
            "moderation_reasons": "; ".join(r.get("moderation_reasons") or []),
            "supplier": fmt.get("supplier"), "format_version": f"{fmt.get('id')} (v{fmt.get('schema_version')})" if fmt else None,
            "imported_at": r.get("applied_at") or job.get("completed_at") or r.get("created_at")}


async def _rows(job: Dict[str, Any]) -> AsyncIterator[Dict[str, Any]]:
    async for r in db.product_import_records.find({"job_id": job["id"]}, {"_id": 0, "prev_values": 0}).sort("index", 1):
        yield _row(job, r)


async def _report(job: Dict[str, Any], fmt: str, actor: Dict[str, Any]):
    if job["status"] not in ("completed", "rolled_back", "failed"):
        raise HTTPException(status_code=409, detail="The report is ready once the import has run")
    await _backup_audit("json.report_downloaded", actor, job["id"], {"vendor_id": job["vendor_id"], "format": fmt})
    await db.catalogue_import_jobs.update_one({"id": job["id"]}, {"$push": {"history": {
        "at": now_utc().isoformat(), "event": "report_downloaded", "by": actor["id"], "role": actor.get("role"), "format": fmt}}})
    base = f"import-{job['id'][:8]}-report"
    if fmt == "json":
        async def gen():
            yield '{"import_id": %s, "summary": %s, "records": [' % (json.dumps(job["id"]), json.dumps(job.get("progress") or {}))
            first = True
            async for row in _rows(job):
                yield ("" if first else ",") + json.dumps(row, default=str, ensure_ascii=False)
                first = False
            yield "]}"
        return StreamingResponse(gen(), media_type="application/json",
                                 headers={"Content-Disposition": f'attachment; filename="{base}.json"'})
    if fmt == "csv":
        async def gen():
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow([h for _, h in COLUMNS])
            yield "\ufeff" + buf.getvalue()
            async for row in _rows(job):
                buf.seek(0); buf.truncate()
                w.writerow([sf.safe_cell("" if row[k] is None else row[k]) for k, _ in COLUMNS])
                yield buf.getvalue()
        return StreamingResponse(gen(), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{base}.csv"'})
    if fmt == "xlsx":
        import openpyxl
        wb = openpyxl.Workbook(write_only=True)
        ws = wb.create_sheet("Import report")
        ws.append([h for _, h in COLUMNS])
        async for row in _rows(job):
            ws.append([sf.safe_cell(row[k]) for k, _ in COLUMNS])
        fd, path = tempfile.mkstemp(prefix="slc-report-", suffix=".xlsx")
        os.close(fd)
        wb.save(path)
        return FileResponse(path, filename=f"{base}.xlsx", background=BackgroundTask(os.remove, path),
                            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    raise HTTPException(status_code=400, detail="format must be csv, xlsx or json")


@router.get("/vendor/me/catalogue/jobs/{job_id}/report")
async def vendor_report(job_id: str, format: str = "csv", vendor: Dict[str, Any] = Depends(require_vendor_user)):
    job = await db.catalogue_import_jobs.find_one({"id": job_id, "vendor_id": vendor["id"]}, {"_id": 0, "history": 0})
    if not job:
        raise HTTPException(status_code=404, detail="No such import")
    return await _report(job, format, vendor)


@router.get("/admin/catalogue/jobs/{job_id}/report")
async def admin_report(job_id: str, format: str = "csv", admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    job = await db.catalogue_import_jobs.find_one({"id": job_id}, {"_id": 0, "history": 0})
    if not job:
        raise HTTPException(status_code=404, detail="No such import")
    return await _report(job, format, admin)


async def _records_page(q: Dict[str, Any], status: Optional[str], skip: int, limit: int) -> Dict[str, Any]:
    if status:
        q["status"] = status
    rows = await db.product_import_records.find(q, {"_id": 0, "prev_values": 0}).sort("index", 1).skip(max(skip, 0)).limit(min(max(limit, 1), 200)).to_list(None)
    return {"records": rows, "total": await db.product_import_records.count_documents(q)}


@router.get("/vendor/me/catalogue/jobs/{job_id}/records")
async def vendor_records(job_id: str, status: Optional[str] = None, skip: int = 0, limit: int = 50,
                         vendor: Dict[str, Any] = Depends(require_vendor_user)):
    if not await db.catalogue_import_jobs.find_one({"id": job_id, "vendor_id": vendor["id"]}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="No such import")
    return await _records_page({"job_id": job_id, "vendor_id": vendor["id"]}, status, skip, limit)


@router.get("/admin/catalogue/jobs/{job_id}/records")
async def admin_records(job_id: str, status: Optional[str] = None, skip: int = 0, limit: int = 50,
                        _: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    return await _records_page({"job_id": job_id}, status, skip, limit)


@router.get("/admin/catalogue/history")
async def admin_history(vendor: Optional[str] = None, supplier: Optional[str] = None, import_id: Optional[str] = None,
                        product_id: Optional[str] = None, format_id: Optional[str] = None, status: Optional[str] = None,
                        moderation: Optional[str] = None, reason: Optional[str] = None, date_from: Optional[str] = None,
                        date_to: Optional[str] = None, skip: int = 0, limit: int = 30,
                        _: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    """Vendor Product Import History — searchable, paginated."""
    q: Dict[str, Any] = {}

    def rx(v: str) -> Dict[str, Any]:
        return {"$regex": re.escape(v.strip()[:60]), "$options": "i"}
    if vendor:
        q["$or"] = [{"vendor_id": vendor.strip()}, {"vendor_name": rx(vendor)}]
    if supplier:
        q["format.supplier"] = rx(supplier)
    if import_id:
        q["id"] = {"$regex": "^" + re.escape(import_id.strip()[:36])}
    if format_id:
        q["format.id"] = {"$regex": "^" + re.escape(format_id.strip()[:40])}
    if status:
        q["status"] = status
    if date_from or date_to:
        q["created_at"] = {**({"$gte": date_from} if date_from else {}), **({"$lte": date_to + "T23:59:59"} if date_to else {})}
    rq: Dict[str, Any] = {}
    if product_id:
        rq["product_id"] = product_id.strip()
    if moderation:
        rq["moderation_status"] = moderation
    if reason:
        rq["$or"] = [{"rejection_reason": rx(reason)}, {"validation_error": rx(reason)}, {"moderation_reasons": rx(reason)}]
    if rq:
        ids = await db.product_import_records.distinct("job_id", rq)
        q["id"] = {"$in": ids[:5000], **({"$regex": q["id"]["$regex"]} if "id" in q else {})}
    proj = {"_id": 0, "findings": 0, "record_errors": 0, "approvals.password": 0, "approvals.binding": 0, "lease_owner": 0}
    rows = await db.catalogue_import_jobs.find(q, proj).sort("created_at", -1).skip(max(skip, 0)).limit(min(max(limit, 1), 100)).to_list(None)
    for r in rows:
        h = r.pop("history", None) or []
        r["downloads"] = sum(1 for e in h if e.get("event") == "report_downloaded")
        r["approved_by"] = [e.get("by") for e in h if e.get("event") in ("approved", "second_approval")]
    return {"jobs": rows, "total": await db.catalogue_import_jobs.count_documents(q)}
