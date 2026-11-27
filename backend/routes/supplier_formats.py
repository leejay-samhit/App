"""Supplier Format Setup + approvals (Nov 2026).

Vendor:  /vendor/me/supplier-formats/...   (approved vendors only, own formats only)
Admin:   /admin/supplier-formats/...       (super_admin / products_manager)

Lifecycle of one VERSION:
  draft → testing (test report stored) → pending_approval (vendor submitted)
        → approved | rejected | changes_requested
An approved version becomes the format's `active_version`; the previous one is
marked `superseded` but stays usable for imports already bound to it. Editing an
approved format always creates a NEW version — the active one is never touched.
Format-level `state`: active | suspended | disabled.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import tempfile
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException

from core import moderation as mod
from core import supplier_formats as sf
from core.db import db
from core.security import get_current_user, require_admin_role
from core.utils import now_utc
from routes.backup import _backup_audit

router = APIRouter()
ADMIN_ROLES = ("super_admin", "products_manager")
SAMPLE_TTL_DAYS = 30
OPEN_STATUSES = ("draft", "testing", "pending_approval", "changes_requested")
UNAPPROVED_MSG = ("Supplier format registration is available only to approved vendors. "
                  "Please complete vendor approval to access this feature.")


def _now() -> str:
    return now_utc().isoformat()


async def require_format_vendor(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if not (bool(user.get("is_vendor")) and user.get("vendor_status") == "approved"):
        raise HTTPException(status_code=403, detail=UNAPPROVED_MSG)
    return user


async def _audit(action: str, actor: Dict[str, Any], target: str, details: Dict[str, Any]) -> None:
    await _backup_audit(f"supplier_format.{action}", actor, target, details)


async def _notify(uid: Optional[str], title: str, body: str) -> None:
    if not uid:
        return
    try:
        from core.notifications import create_notification
        await create_notification(uid, "supplier_format", title, body)
    except Exception:
        pass


# ───────────────────────────── samples ─────────────────────────────

async def _store_sample(payload: Dict[str, Any], actor: Dict[str, Any], owner_vendor_id: Optional[str]) -> Dict[str, Any]:
    try:
        data = base64.b64decode(payload.get("data") or "", validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Bad file encoding")
    if len(data) > sf.MAX_SAMPLE_BYTES:
        raise HTTPException(status_code=413, detail="Sample files must be 5 MB or smaller — a few hundred rows is enough")
    since = (now_utc() - timedelta(days=1)).isoformat()
    if await db.supplier_format_samples.count_documents({"uploaded_by": actor["id"], "created_at": {"$gte": since}}) >= 30:
        raise HTTPException(status_code=429, detail="Daily sample upload limit reached (30)")
    try:
        ftype = sf.sniff(data[:4096], len(data))
    except sf.SupplierFileError as e:
        raise HTTPException(status_code=400, detail=e.message)
    if ftype == "json":
        import json as _json
        from core import catalogue as _cat
        try:
            head = _json.loads(data)
        except Exception:
            head = None
        if isinstance(head, dict) and str(head.get("format") or "").startswith(("slangcart", _cat.FORMAT)):
            raise HTTPException(status_code=400, detail="This is a Slangcart catalogue file — import it directly from Catalogue import. "
                                                        "Supplier formats are only for files from other suppliers.")
    analysis = _analyse(data, ftype)
    name = os.path.basename(str(payload.get("filename") or f"sample.{ftype}"))[:120]
    doc = {"id": str(uuid.uuid4()), "owner_vendor_id": owner_vendor_id, "uploaded_by": actor["id"], "filename": name,
           "file_type": ftype, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "data": data,
           "items_path": analysis["items_path"], "fields": analysis["fields"], "total_rows": analysis["total_rows"],
           "created_at": _now(), "expires_at": (now_utc() + timedelta(days=SAMPLE_TTL_DAYS)).isoformat()}
    await db.supplier_format_samples.insert_one(dict(doc))
    await _audit("sample_uploaded", actor, doc["id"], {"file_type": ftype, "size": len(data), "owner_vendor_id": owner_vendor_id})
    doc.pop("data")
    return {**doc, "suggestions": sf.suggest_mapping(analysis["fields"]), "targets": _targets()}


def _analyse(data: bytes, ftype: str) -> Dict[str, Any]:
    fd, path = tempfile.mkstemp(prefix="slc-sample-", suffix=f".{ftype}")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        recs, ip, total = sf.load_sample(path, ftype)
    except sf.SupplierFileError as e:
        raise HTTPException(status_code=400, detail=e.message)
    finally:
        os.remove(path)
    if not recs:
        raise HTTPException(status_code=400, detail="The sample has no product rows")
    return {"records": recs, "items_path": ip, "total_rows": total, "fields": sf.discover_fields(recs, ftype)}


async def _sample_records(sample_id: str, owner_vendor_id: Optional[str], admin: bool) -> Dict[str, Any]:
    q: Dict[str, Any] = {"id": sample_id}
    if not admin:
        q["owner_vendor_id"] = owner_vendor_id
    s = await db.supplier_format_samples.find_one(q, {"_id": 0})
    if not s:
        raise HTTPException(status_code=404, detail="Sample not found — upload it again")
    s.update(_analyse(s.pop("data"), s["file_type"]))
    return s


def _targets() -> List[Dict[str, Any]]:
    return [{"key": k, "kind": v[1], "core_mandatory": k in sf.CORE_MANDATORY} for k, v in sf.TARGETS.items()]


# ───────────────────────────── formats + versions ─────────────────────────────

def _public_version(v: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v.get(k) for k in ("format_id", "version", "status", "file_type", "items_path", "mapping", "mandatory",
                                  "optional", "sample_id", "sample_filename", "test_report", "definition_hash",
                                  "created_by", "created_at", "updated_at", "submitted_at", "approved_by",
                                  "approved_at", "decision_reason", "supplier_name", "history")}


async def _create_format(payload: Dict[str, Any], actor: Dict[str, Any], vendor_id: Optional[str], admin: bool) -> Dict[str, Any]:
    supplier = str(payload.get("supplier_name") or "").strip()[:80]
    fname = str(payload.get("format_name") or "").strip()[:80]
    if len(supplier) < 2 or len(fname) < 2:
        raise HTTPException(status_code=400, detail="Supplier name and format name are required")
    if await db.supplier_formats.find_one({"vendor_id": vendor_id, "supplier_key": sf._norm(supplier),
                                           "name_key": sf._norm(fname), "state": {"$ne": "disabled"}}, {"_id": 1}):
        raise HTTPException(status_code=409, detail="You already have a format with this supplier and name — add a new version instead")
    fid = "sf_" + uuid.uuid4().hex[:12]
    fmt = {"id": fid, "vendor_id": vendor_id, "vendor_name": payload.get("_vendor_name"), "supplier_name": supplier,
           "supplier_key": sf._norm(supplier), "name": fname, "name_key": sf._norm(fname), "state": "active",
           "active_version": None, "latest_version": 0, "created_by": actor["id"], "created_by_admin": admin,
           "created_at": _now(), "updated_at": _now()}
    sample = await _sample_records(str(payload.get("sample_id") or ""), vendor_id, admin)
    v = _build_version(fmt, payload, sample, 1, actor)            # validates before anything is stored
    await db.supplier_formats.insert_one(dict(fmt, latest_version=1))
    await db.supplier_format_versions.insert_one(dict(v))
    v.pop("_id", None)
    await _audit("created", actor, fid, {"vendor_id": vendor_id, "supplier": supplier})
    fmt.pop("_id", None)
    return {"format": fmt, "version": _public_version(v)}


async def _new_version(fmt: Dict[str, Any], payload: Dict[str, Any], actor: Dict[str, Any]) -> Dict[str, Any]:
    if await db.supplier_format_versions.find_one({"format_id": fmt["id"], "status": {"$in": list(OPEN_STATUSES)}}, {"_id": 1}):
        raise HTTPException(status_code=409, detail="This format already has a version being edited — finish or withdraw it first")
    sample = await _sample_records(str(payload.get("sample_id") or ""), fmt["vendor_id"], actor.get("role") == "admin")
    v = _build_version(fmt, payload, sample, fmt["latest_version"] + 1, actor)
    await db.supplier_format_versions.insert_one(dict(v))
    await db.supplier_formats.update_one({"id": fmt["id"]}, {"$set": {"latest_version": v["version"], "updated_at": _now()}})
    v.pop("_id", None)
    return v


def _build_version(fmt: Dict[str, Any], payload: Dict[str, Any], sample: Dict[str, Any], n: int,
                   actor: Dict[str, Any]) -> Dict[str, Any]:
    try:
        mapping, mand = sf.validate_mapping(payload.get("mapping") or {}, payload.get("mandatory") or [],
                                            [f["path"] for f in sample["fields"]], {f["path"]: f["kind"] for f in sample["fields"]})
    except sf.SupplierFileError as e:
        raise HTTPException(status_code=400, detail=e.message)
    v = {"format_id": fmt["id"], "vendor_id": fmt["vendor_id"], "supplier_name": fmt["supplier_name"], "version": n,
         "status": "draft", "file_type": sample["file_type"], "items_path": sample["items_path"], "mapping": mapping,
         "mandatory": mand, "optional": sorted(set(mapping) - set(mand)), "sample_id": sample["id"],
         "sample_filename": sample["filename"], "test_report": None, "created_by": actor["id"],
         "created_at": _now(), "updated_at": _now(), "history": [{"at": _now(), "event": "created", "by": actor["id"]}]}
    v["definition_hash"] = sf.definition_hash(v)
    return v


async def _get_format(fid: str, vendor_id: Optional[str], admin: bool) -> Dict[str, Any]:
    q: Dict[str, Any] = {"id": fid}
    if not admin:
        q["vendor_id"] = vendor_id
    f = await db.supplier_formats.find_one(q, {"_id": 0})
    if not f:
        raise HTTPException(status_code=404, detail="No such supplier format")
    return f


async def _get_version(fid: str, n: int) -> Dict[str, Any]:
    v = await db.supplier_format_versions.find_one({"format_id": fid, "version": n}, {"_id": 0})
    if not v:
        raise HTTPException(status_code=404, detail="No such version")
    return v


async def _set_version(v: Dict[str, Any], expect: List[str], update: Dict[str, Any], event: str,
                       actor: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> None:
    res = await db.supplier_format_versions.update_one(
        {"format_id": v["format_id"], "version": v["version"], "status": {"$in": expect}},
        {"$set": {**update, "updated_at": _now()},
         "$push": {"history": {"at": _now(), "event": event, "by": actor["id"], **(extra or {})}}})
    if not res.modified_count:
        raise HTTPException(status_code=409, detail=f"This version is {v['status'].replace('_', ' ')} — reload it")


async def _detail(fmt: Dict[str, Any]) -> Dict[str, Any]:
    versions = await db.supplier_format_versions.find({"format_id": fmt["id"]}, {"_id": 0}).sort("version", -1).to_list(50)
    return {**fmt, "versions": [_public_version(v) for v in versions], "status": _format_status(fmt, versions)}


def _format_status(fmt: Dict[str, Any], versions: List[Dict[str, Any]]) -> str:
    if fmt.get("state") in ("suspended", "disabled"):
        return fmt["state"]
    latest = versions[0]["status"] if versions else "draft"
    if latest in OPEN_STATUSES or latest in ("rejected",):
        return latest if not fmt.get("active_version") else "approved"
    return "approved" if fmt.get("active_version") else latest


async def _edit_version(fid: str, n: int, payload: Dict[str, Any], actor: Dict[str, Any], vendor_id: Optional[str], admin: bool):
    fmt = await _get_format(fid, vendor_id, admin)
    v = await _get_version(fid, n)
    if v["status"] not in ("draft", "testing", "changes_requested"):
        raise HTTPException(status_code=409, detail="Only a draft or a version sent back for changes can be edited — create a new version")
    sample = await _sample_records(str(payload.get("sample_id") or v["sample_id"]), fmt["vendor_id"], admin)
    nv = _build_version(fmt, payload, sample, n, actor)
    await _set_version(v, ["draft", "testing", "changes_requested"], {k: nv[k] for k in (
        "file_type", "items_path", "mapping", "mandatory", "optional", "sample_id", "sample_filename", "definition_hash")}
        | {"status": "draft", "test_report": None}, "edited", actor)
    return await _detail(fmt)


async def _test_version(fid: str, n: int, actor: Dict[str, Any], vendor_id: Optional[str], admin: bool):
    fmt = await _get_format(fid, vendor_id, admin)
    v = await _get_version(fid, n)
    if v["status"] not in ("draft", "testing", "changes_requested"):
        raise HTTPException(status_code=409, detail="This version can no longer be tested")
    sample = await _sample_records(v["sample_id"], fmt["vendor_id"], True)
    rep = sf.test_definition(v, sample["records"], sample["total_rows"])
    # detection must pick THIS format on its own sample, and nothing else
    cols = [f["path"] for f in sample["fields"]]
    rep["detected_as_self"] = sf.matches(v, sample["file_type"], sample["items_path"], cols, sample["records"])
    others = await active_definitions(fmt["vendor_id"], exclude_format=fid)
    clash = [o["id"] for o in others if sf.matches(o["defn"], sample["file_type"], sample["items_path"], cols, sample["records"])]
    rep["conflicts_with"] = clash
    rep["passed"] = bool(rep["passed"] and rep["detected_as_self"] and not clash)
    rep["tested_at"] = _now()
    await _set_version(v, ["draft", "testing", "changes_requested"], {"status": "testing", "test_report": rep}, "tested", actor,
                       {"passed": rep["passed"]})
    await _audit("tested", actor, fid, {"version": n, "passed": rep["passed"]})
    return {"report": rep}


async def _activate(fmt: Dict[str, Any], v: Dict[str, Any], actor: Dict[str, Any], note: str) -> None:
    await _set_version(v, ["pending_approval", "testing"], {"status": "approved", "approved_by": actor["id"],
                                                             "approved_at": _now(), "decision_reason": note}, "approved", actor)
    if fmt.get("active_version"):
        await db.supplier_format_versions.update_one({"format_id": fmt["id"], "version": fmt["active_version"]},
                                                     {"$set": {"status": "superseded", "updated_at": _now()}})
    await db.supplier_formats.update_one({"id": fmt["id"]}, {"$set": {"active_version": v["version"], "state": "active",
                                                                      "approved_by": actor["id"], "updated_at": _now()}})


async def active_definitions(vendor_id: Optional[str], exclude_format: Optional[str] = None) -> List[Dict[str, Any]]:
    """Formats the import gateway may detect for this vendor: the vendor's own
    approved formats + admin formats published for everyone (vendor_id None)."""
    q: Dict[str, Any] = {"state": "active", "active_version": {"$ne": None}, "vendor_id": {"$in": [vendor_id, None]}}
    if exclude_format:
        q["id"] = {"$ne": exclude_format}
    out = []
    async for f in db.supplier_formats.find(q, {"_id": 0}):
        v = await db.supplier_format_versions.find_one({"format_id": f["id"], "version": f["active_version"]}, {"_id": 0, "history": 0})
        if v:
            out.append(entry_for(f, v))
    return out


def entry_for(f: Dict[str, Any], v: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": f"{f['id']}@v{v['version']}", "name": f["name"], "supplier": f["supplier_name"], "schema_version": v["version"],
            "adapter_version": v["definition_hash"], "items_path": v.get("items_path"), "file_type": v["file_type"],
            "kind": "supplier_v2", "builtin": False, "defn": v, "format_id": f["id"]}


async def lookup_version(entry_id: str, vendor_id: str) -> Optional[Dict[str, Any]]:
    """An import bound to `sf_x@v3` keeps working after v4 is approved
    (superseded), but not if the format was suspended/disabled."""
    m = re.fullmatch(r"(sf_[0-9a-f]{12})@v(\d+)", entry_id or "")
    if not m:
        return None
    f = await db.supplier_formats.find_one({"id": m.group(1), "vendor_id": {"$in": [vendor_id, None]}, "state": "active"}, {"_id": 0})
    if not f:
        return None
    v = await db.supplier_format_versions.find_one({"format_id": f["id"], "version": int(m.group(2)),
                                                    "status": {"$in": ["approved", "superseded"]}}, {"_id": 0, "history": 0})
    return entry_for(f, v) if v else None


# ───────────────────────────── vendor endpoints ─────────────────────────────

@router.post("/vendor/me/supplier-formats/samples")
async def vendor_sample(payload: Dict[str, Any] = Body(...), vendor: Dict[str, Any] = Depends(require_format_vendor)):
    return await _store_sample(payload, vendor, vendor["id"])


@router.get("/vendor/me/supplier-formats")
async def vendor_formats(vendor: Dict[str, Any] = Depends(require_format_vendor)):
    rows = await db.supplier_formats.find({"vendor_id": vendor["id"]}, {"_id": 0}).sort("created_at", -1).to_list(200)
    shared = await db.supplier_formats.find({"vendor_id": None, "state": "active", "active_version": {"$ne": None}},
                                            {"_id": 0, "id": 1, "name": 1, "supplier_name": 1, "active_version": 1}).to_list(100)
    return {"formats": [await _detail(f) for f in rows], "shared": shared}


@router.get("/vendor/me/supplier-formats/{fid}")
async def vendor_format(fid: str, vendor: Dict[str, Any] = Depends(require_format_vendor)):
    return await _detail(await _get_format(fid, vendor["id"], False))


@router.post("/vendor/me/supplier-formats")
async def vendor_create(payload: Dict[str, Any] = Body(...), vendor: Dict[str, Any] = Depends(require_format_vendor)):
    payload["_vendor_name"] = vendor.get("shop_name") or vendor.get("name")
    return await _create_format(payload, vendor, vendor["id"], False)


@router.post("/vendor/me/supplier-formats/{fid}/versions")
async def vendor_new_version(fid: str, payload: Dict[str, Any] = Body(...), vendor: Dict[str, Any] = Depends(require_format_vendor)):
    fmt = await _get_format(fid, vendor["id"], False)
    if fmt["state"] == "disabled":
        raise HTTPException(status_code=409, detail="This format was disabled by an admin")
    v = await _new_version(fmt, payload, vendor)
    await _audit("version_created", vendor, fid, {"version": v["version"]})
    return await _detail(fmt)


@router.put("/vendor/me/supplier-formats/{fid}/versions/{n}")
async def vendor_edit(fid: str, n: int, payload: Dict[str, Any] = Body(...), vendor: Dict[str, Any] = Depends(require_format_vendor)):
    return await _edit_version(fid, n, payload, vendor, vendor["id"], False)


@router.post("/vendor/me/supplier-formats/{fid}/versions/{n}/test")
async def vendor_test(fid: str, n: int, vendor: Dict[str, Any] = Depends(require_format_vendor)):
    return await _test_version(fid, n, vendor, vendor["id"], False)


@router.post("/vendor/me/supplier-formats/{fid}/versions/{n}/submit")
async def vendor_submit(fid: str, n: int, vendor: Dict[str, Any] = Depends(require_format_vendor)):
    fmt = await _get_format(fid, vendor["id"], False)
    v = await _get_version(fid, n)
    if not (v.get("test_report") or {}).get("passed"):
        raise HTTPException(status_code=409, detail="Run a test that passes before submitting")
    await _set_version(v, ["testing"], {"status": "pending_approval", "submitted_at": _now()}, "submitted", vendor)
    await _audit("submitted", vendor, fid, {"version": n})
    for a in [u["id"] async for u in db.users.find({"role": "admin", "admin_role": {"$in": [*ADMIN_ROLES, None]}}, {"_id": 0, "id": 1}).limit(20)]:
        await _notify(a, "Supplier format to approve", f"{fmt.get('vendor_name') or 'A vendor'} submitted {fmt['supplier_name']} · {fmt['name']} v{n}.")
    return await _detail(fmt)


@router.post("/vendor/me/supplier-formats/{fid}/versions/{n}/withdraw")
async def vendor_withdraw(fid: str, n: int, vendor: Dict[str, Any] = Depends(require_format_vendor)):
    fmt = await _get_format(fid, vendor["id"], False)
    v = await _get_version(fid, n)
    await _set_version(v, list(OPEN_STATUSES), {"status": "withdrawn"}, "withdrawn", vendor)
    return await _detail(fmt)


# ───────────────────────────── admin endpoints ─────────────────────────────

@router.post("/admin/supplier-formats/samples")
async def admin_sample(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    vid = payload.get("vendor_id") or None
    return await _store_sample(payload, admin, vid)


@router.get("/admin/supplier-formats")
async def admin_formats(status: Optional[str] = None, q: Optional[str] = None,
                        _: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    query: Dict[str, Any] = {}
    if q:
        rx = {"$regex": re.escape(q[:60]), "$options": "i"}
        query["$or"] = [{"supplier_name": rx}, {"name": rx}, {"vendor_name": rx}, {"id": q}, {"vendor_id": q}]
    rows = [await _detail(f) for f in await db.supplier_formats.find(query, {"_id": 0}).sort("updated_at", -1).to_list(300)]
    pending = await db.supplier_format_versions.count_documents({"status": "pending_approval"})
    if status:
        rows = [r for r in rows if r["status"] == status or any(v["status"] == status for v in r["versions"])]
    return {"formats": rows, "pending_approval": pending}


@router.get("/admin/supplier-formats/{fid}")
async def admin_format(fid: str, _: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    fmt = await _detail(await _get_format(fid, None, True))
    vendor = await db.users.find_one({"id": fmt.get("vendor_id")}, {"_id": 0, "id": 1, "name": 1, "shop_name": 1, "email": 1, "phone": 1}) if fmt.get("vendor_id") else None
    samples = {}
    for v in fmt["versions"][:3]:
        s = await db.supplier_format_samples.find_one({"id": v["sample_id"]}, {"_id": 0, "data": 0})
        if s:
            samples[str(v["version"])] = {k: s.get(k) for k in ("filename", "file_type", "size", "sha256", "items_path", "fields", "total_rows")}
    return {**fmt, "vendor": vendor, "samples": samples}


@router.post("/admin/supplier-formats")
async def admin_create(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    vid = payload.get("vendor_id") or None
    if vid:
        v = await db.users.find_one({"id": vid, "is_vendor": True}, {"_id": 0, "shop_name": 1, "name": 1})
        if not v:
            raise HTTPException(status_code=404, detail="No such vendor")
        payload["_vendor_name"] = v.get("shop_name") or v.get("name")
    return await _create_format(payload, admin, vid, True)


@router.post("/admin/supplier-formats/{fid}/versions")
async def admin_new_version(fid: str, payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    fmt = await _get_format(fid, None, True)
    await _new_version(fmt, payload, admin)
    return await _detail(fmt)


@router.put("/admin/supplier-formats/{fid}/versions/{n}")
async def admin_edit(fid: str, n: int, payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    return await _edit_version(fid, n, payload, admin, None, True)


@router.post("/admin/supplier-formats/{fid}/versions/{n}/test")
async def admin_test(fid: str, n: int, admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    return await _test_version(fid, n, admin, None, True)


@router.post("/admin/supplier-formats/{fid}/decision")
async def admin_decide(fid: str, payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    action = str(payload.get("action") or "")
    reason = str(payload.get("reason") or "").strip()[:500]
    fmt = await _get_format(fid, None, True)
    if action in ("suspend", "disable", "reactivate"):
        if action != "reactivate" and not reason:
            raise HTTPException(status_code=400, detail="A reason is required")
        if action == "reactivate" and fmt["state"] != "suspended":
            raise HTTPException(status_code=409, detail="Only a suspended format can be reactivated")
        state = {"suspend": "suspended", "disable": "disabled", "reactivate": "active"}[action]
        await db.supplier_formats.update_one({"id": fid}, {"$set": {"state": state, "state_reason": reason, "updated_at": _now()}})
        await _audit(action, admin, fid, {"reason": reason})
        await _notify(fmt.get("vendor_id"), f"Supplier format {state}", f"{fmt['supplier_name']} · {fmt['name']}: {reason or state}")
        return await _detail(await _get_format(fid, None, True))
    v = await _get_version(fid, int(payload.get("version") or 0))
    if action in ("reject", "request_changes"):
        if not reason:
            raise HTTPException(status_code=400, detail="Rejections need a reason and change requests need instructions")
        new = "rejected" if action == "reject" else "changes_requested"
        await _set_version(v, ["pending_approval"], {"status": new, "decision_reason": reason, "decided_by": admin["id"]},
                           action, admin, {"reason": reason})
        await _audit(action, admin, fid, {"version": v["version"], "reason": reason})
        await _notify(fmt.get("vendor_id"), "Supplier format " + ("rejected" if new == "rejected" else "needs changes"), reason)
        return await _detail(await _get_format(fid, None, True))
    if action not in ("approve", "activate"):
        raise HTTPException(status_code=400, detail="Unknown action")
    if not (v.get("test_report") or {}).get("passed"):
        raise HTTPException(status_code=409, detail="This version has no passing test — it can't be activated")
    if action == "approve":
        if v["status"] != "pending_approval":
            raise HTTPException(status_code=409, detail="Only a submitted version can be approved")
        if admin["id"] in (v["created_by"], fmt.get("vendor_id")):
            raise HTTPException(status_code=403, detail="You can't approve a format you created")
    else:  # admin-created formats: activate straight after a passing test
        if not fmt.get("created_by_admin") or v["status"] != "testing":
            raise HTTPException(status_code=409, detail="Vendor formats need the approve step after submission")
    await _activate(fmt, v, admin, reason)
    await _audit("approved", admin, fid, {"version": v["version"], "hash": v["definition_hash"]})
    await _notify(fmt.get("vendor_id"), "Supplier format approved", f"{fmt['supplier_name']} · {fmt['name']} v{v['version']} is ready to use.")
    return await _detail(await _get_format(fid, None, True))


# ───────────────────────────── moderation reference library ─────────────────────────────

@router.get("/admin/moderation/rules")
async def list_rules(_: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    return {"rules": await db.moderation_rules.find({}, {"_id": 0}).sort("created_at", -1).to_list(2000)}


@router.post("/admin/moderation/rules")
async def add_rule(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    kind = str(payload.get("kind") or "keyword")
    value = str(payload.get("value") or "").strip().lower()[:80]
    action = str(payload.get("action") or "flag")
    if kind not in ("keyword", "image_sha1") or action not in ("flag", "reject") or len(value) < 2:
        raise HTTPException(status_code=400, detail="kind keyword|image_sha1, action flag|reject and a value are required")
    if kind == "image_sha1":
        m = re.search(r"[0-9a-f]{40}", value)
        if not m:
            raise HTTPException(status_code=400, detail="Paste the photo link (/api/img/…) or its 40-character fingerprint")
        value = m.group(0)
    rule = {"id": str(uuid.uuid4()), "kind": kind, "value": value, "action": action,
            "reason": str(payload.get("reason") or "").strip()[:120] or ("restricted product" if kind == "keyword" else "blocked photo"),
            "active": True, "created_by": admin["id"], "created_at": _now()}
    await db.moderation_rules.insert_one(dict(rule))
    mod.invalidate()
    await _audit("moderation_rule_added", admin, rule["id"], {"kind": kind, "action": action})
    return rule


@router.post("/admin/moderation/rules/{rid}/deactivate")
async def deactivate_rule(rid: str, admin: Dict[str, Any] = Depends(require_admin_role(*ADMIN_ROLES))):
    res = await db.moderation_rules.update_one({"id": rid}, {"$set": {"active": False, "deactivated_by": admin["id"], "deactivated_at": _now()}})
    if not res.matched_count:
        raise HTTPException(status_code=404, detail="No such rule")
    mod.invalidate()
    await _audit("moderation_rule_deactivated", admin, rid, {})
    return {"ok": True}
