"""Admin service category CRUD + service analytics dashboard.

Extracted from server.py (2026-05-28). Houses all admin-side endpoints
for managing the `service_categories` collection plus the analytics view
that powers the Service Management dashboard.

Endpoints:
  GET    /admin/service-categories            — list with provider counts
  POST   /admin/service-categories            — create (super_admin / manager)
  PATCH  /admin/service-categories/{cat_id}   — update (super_admin / manager)
  DELETE /admin/service-categories/{cat_id}   — delete or soft-deactivate (super_admin)
  GET    /admin/service-analytics             — dashboard summary
"""
from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any, Dict, Optional

import base64
import binascii

from fastapi import APIRouter, Body, Depends, File, HTTPException, UploadFile

from core.db import db
from core.security import require_admin, require_admin_role
from core.utils import now_utc, audit_log as _audit_log
from models import ServiceCategoryCreate, ServiceCategoryUpdate


router = APIRouter()

# ── BUG-007 (Dec 2026) — category visuals live in persistent image storage ──
# Uploaded and AI-accepted images are content-validated (Pillow decode, not the
# filename or client MIME), stored once per identical content (sha1 key in the
# shared image store → automatic de-duplication) and referenced by URL. The
# category doc keeps icon_type / icon_url / icon_storage_key; base64 blobs are
# no longer written into category records.
_CAT_MIMES = {"image/png", "image/jpeg", "image/webp"}
_CAT_MAX_BYTES = 5 * 1024 * 1024
_ICON_NAME = re.compile(r"^[a-z0-9-]{1,40}$")


async def _store_category_image(raw: bytes) -> Dict[str, str]:
    from core import image_library, image_store
    meta, err = image_library.validate(raw, max_bytes=_CAT_MAX_BYTES)
    if not meta:
        raise HTTPException(status_code=400, detail=f"Image rejected: {err}")
    if meta["mime"] not in _CAT_MIMES:
        raise HTTPException(status_code=400, detail="Only PNG, JPG/JPEG or WEBP images are allowed")
    ref = await image_store.store_bytes(raw, meta["mime"])
    return {"url": ref, "storage_key": ref.rsplit("/", 1)[-1]}


async def _resolve_visual(value: Optional[str]) -> Optional[Dict[str, str]]:
    """'' → clear · '/api/img/<key>' → keep (must exist) · data URL / base64 → store."""
    v = (value or "").strip()
    if not v:
        return None
    if v.startswith("/api/img/"):
        key = v.split("?", 1)[0].rsplit("/", 1)[-1]
        from core import image_store
        if not await db[image_store.FILES].find_one({"_id": key}, {"_id": 1}):
            raise HTTPException(status_code=400, detail="That image is no longer in storage — upload it again")
        return {"url": f"/api/img/{key}", "storage_key": key}
    if v.startswith("data:"):
        v = v.split(",", 1)[-1]
    try:
        raw = base64.b64decode(v, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Image data is not valid")
    return await _store_category_image(raw)


async def _apply_visuals(update: Dict[str, Any], icon_source: Optional[str] = None) -> None:
    """Turn image_b64 / banner_b64 (data URL, stored ref or '') into stored refs, in place."""
    if "icon" in update and update["icon"] is not None and not _ICON_NAME.match(str(update["icon"])):
        raise HTTPException(status_code=400, detail="Unknown icon")
    if "image_b64" in update:
        r = await _resolve_visual(update.pop("image_b64"))
        update.update({"icon_url": r["url"] if r else None, "icon_storage_key": r["storage_key"] if r else None,
                       "icon_type": (icon_source or "uploaded") if r else "builtin", "image_b64": None})
    if "banner_b64" in update:
        r = await _resolve_visual(update.pop("banner_b64"))
        update.update({"banner_url": r["url"] if r else None, "banner_storage_key": r["storage_key"] if r else None,
                       "banner_b64": None})
    for k in ("icon_color", "icon_background", "background"):
        if update.get(k) and not re.match(r"^#[0-9A-Fa-f]{6}$", str(update[k])):
            label = {"icon_color": "Icon colour", "icon_background": "Icon background", "background": "Card background"}[k]
            raise HTTPException(status_code=400, detail=f"{label} must be a colour like #145C43")


_PUBLIC_HIDE = {"_id": 0, "image_b64": 0, "banner_b64": 0}


async def migrate_category_images() -> int:
    """Startup, idempotent, non-destructive: legacy base64 visuals → stored refs.
    The old base64 field is left in place as a backup (never sent to clients)."""
    n = 0
    async for c in db.service_categories.find(
            {"$or": [{"image_b64": {"$nin": [None, ""]}, "icon_url": {"$in": [None, ""]}},
                     {"banner_b64": {"$nin": [None, ""]}, "banner_url": {"$in": [None, ""]}}]}):
        upd: Dict[str, Any] = {}
        try:
            if c.get("image_b64") and not c.get("icon_url"):
                r = await _resolve_visual(c["image_b64"])
                if r:
                    upd.update({"icon_url": r["url"], "icon_storage_key": r["storage_key"], "icon_type": "uploaded"})
            if c.get("banner_b64") and not c.get("banner_url"):
                r = await _resolve_visual(c["banner_b64"])
                if r:
                    upd.update({"banner_url": r["url"], "banner_storage_key": r["storage_key"]})
        except HTTPException:
            continue
        if upd:
            await db.service_categories.update_one({"id": c["id"]}, {"$set": upd})
            n += 1
    return n


@router.post("/admin/service-categories/upload")
async def admin_upload_category_image(
    file: UploadFile = File(...),
    _: Dict[str, Any] = Depends(require_admin_role("super_admin", "manager")),
):
    """Device upload (PNG/JPG/JPEG/WEBP, ≤5 MB). Returns the stored ref; the
    category only changes when the admin presses Save."""
    raw = await file.read(_CAT_MAX_BYTES + 1)
    if len(raw) > _CAT_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Image is larger than 5 MB")
    return {"ok": True, **(await _store_category_image(raw))}


# ============================================================
# Service Categories — Admin CRUD
# ============================================================
@router.get("/admin/service-categories")
async def admin_list_service_categories(_: Dict[str, Any] = Depends(require_admin)):
    cats = await db.service_categories.find({}, _PUBLIC_HIDE).sort(
        [("sort_order", 1), ("name", 1)]
    ).to_list(200)
    for c in cats:
        c["provider_count"] = await db.users.count_documents({
            "is_service_provider": True,
            "$or": [{"category_id": c["id"]}, {"service_category": c["name"]}],
        })
        c.setdefault("icon_type", "uploaded" if c.get("icon_url") else "builtin")
    return {"categories": cats}


@router.post("/admin/service-categories")
async def admin_create_service_category(
    payload: ServiceCategoryCreate,
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin", "manager")),
):
    name = payload.name.strip()
    slug = (payload.slug or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"))[:40]
    # Reject duplicates by name or slug
    dup = await db.service_categories.find_one({"$or": [{"name": name}, {"slug": slug}]})
    if dup:
        raise HTTPException(status_code=400, detail=f"Category '{dup.get('name')}' already exists")
    if payload.icon and not _ICON_NAME.match(payload.icon):
        raise HTTPException(status_code=400, detail="Unknown icon")
    cid = str(uuid.uuid4())
    visuals: Dict[str, Any] = {}
    if payload.image_b64:
        visuals["image_b64"] = payload.image_b64
    if payload.banner_b64:
        visuals["banner_b64"] = payload.banner_b64
    for k in ("icon_color", "icon_background", "background"):
        if getattr(payload, k, None):
            visuals[k] = getattr(payload, k)
    await _apply_visuals(visuals, getattr(payload, "icon_source", None))
    doc = {
        "id": cid,
        "name": name,
        "slug": slug,
        "icon": payload.icon or "briefcase",
        "color": payload.color or "#2563EB",
        "sort_order": int(payload.sort_order or 0),
        "active": True if payload.active is None else bool(payload.active),
        "icon_type": "builtin", "icon_url": None, "icon_storage_key": None,
        "description": (payload.description or "").strip()[:500] if payload.description else None,
        "created_at": now_utc().isoformat(),
        "updated_at": now_utc().isoformat(),
        **visuals,
    }
    await db.service_categories.insert_one(doc)
    await _audit_log(admin, "service_category.create", "service_category", cid, {"name": name})
    doc.pop("_id", None)
    return {"ok": True, "category": doc}


@router.patch("/admin/service-categories/{cat_id}")
async def admin_update_service_category(
    cat_id: str,
    payload: ServiceCategoryUpdate,
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin", "manager")),
):
    existing = await db.service_categories.find_one({"id": cat_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Category not found")
    update = {k: v for k, v in payload.dict().items() if v is not None}
    src = update.pop("icon_source", None)
    await _apply_visuals(update, src)
    if "name" in update:
        update["name"] = update["name"].strip()
    if "slug" in update:
        update["slug"] = re.sub(r"[^a-z0-9]+", "-", update["slug"].lower()).strip("-")[:40]
    if not update:
        raise HTTPException(status_code=400, detail="No fields provided")
    if update.get("active") is False and existing.get("active", True):
        await _block_if_providers(existing)       # reassign first (Feature 4)
    update["updated_at"] = now_utc().isoformat()
    await db.service_categories.update_one({"id": cat_id}, {"$set": update})
    await _audit_log(admin, "service_category.update", "service_category", cat_id,
                     {k: v for k, v in update.items() if not str(k).endswith("_b64")})
    fresh = await db.service_categories.find_one({"id": cat_id}, _PUBLIC_HIDE)
    return {"ok": True, "category": fresh}


def _active_provider_q(cat: Dict[str, Any]) -> Dict[str, Any]:
    return {"is_service_provider": True, "$or": [{"category_id": cat["id"]}, {"service_category": cat.get("name")}]}


async def _block_if_providers(cat: Dict[str, Any]) -> None:
    n = await db.users.count_documents(_active_provider_q(cat))
    if n:
        raise HTTPException(status_code=409, detail={
            "code": "providers_assigned", "providers": n,
            "message": f"{n} active provider{'s' if n != 1 else ''} still use this category. Move them to another category first."})


@router.get("/admin/service-categories/{cat_id}/providers")
async def admin_category_providers(cat_id: str, _: Dict[str, Any] = Depends(require_admin)):
    """Providers currently assigned to this category (for reassignment)."""
    cat = await db.service_categories.find_one({"id": cat_id}, {"_id": 0, "id": 1, "name": 1})
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
    rows = await db.users.find(_active_provider_q(cat), {"_id": 0, "id": 1, "name": 1, "service_status": 1,
                                                         "service_subcategories": 1}).sort("name", 1).to_list(500)
    return {"providers": rows, "count": len(rows)}


@router.post("/admin/service-categories/{cat_id}/reassign")
async def admin_reassign_category_providers(
    cat_id: str,
    payload: Dict[str, Any] = Body(...),
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin", "manager")),
):
    """Move every active provider of this category to another ACTIVE category.
    Only the category link changes (category_id + service_category name) —
    profiles, IDs, ratings, radius and history stay as they are. Optionally
    switches the old category off in the same request."""
    src = await db.service_categories.find_one({"id": cat_id}, {"_id": 0})
    dst = await db.service_categories.find_one({"id": str(payload.get("to_category_id") or "")}, {"_id": 0})
    if not src or not dst:
        raise HTTPException(status_code=404, detail="Category not found")
    if dst["id"] == src["id"]:
        raise HTTPException(status_code=400, detail="Choose a different category")
    if not dst.get("active", True):
        raise HTTPException(status_code=400, detail="Move providers to an active category")
    res = await db.users.update_many(_active_provider_q(src), {"$set": {
        "category_id": dst["id"], "service_category": dst["name"],
        "category_reassigned_from": src["id"], "category_reassigned_at": now_utc().isoformat()}})
    left = await db.users.count_documents(_active_provider_q(src))
    if payload.get("deactivate_old") and not left:
        await db.service_categories.update_one({"id": src["id"]}, {"$set": {"active": False, "updated_at": now_utc().isoformat()}})
    await _audit_log(admin, "service_category.reassign", "service_category", src["id"],
                     {"to": dst["id"], "moved": res.modified_count, "deactivated": bool(payload.get("deactivate_old") and not left)})
    return {"ok": True, "moved": res.modified_count, "remaining": left,
            "deactivated": bool(payload.get("deactivate_old") and not left)}


@router.delete("/admin/service-categories/{cat_id}")
async def admin_delete_service_category(
    cat_id: str,
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    existing = await db.service_categories.find_one({"id": cat_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Category not found")
    await _block_if_providers(existing)
    # Pending applications only → switch off instead of deleting
    in_use = await db.users.count_documents({"$or": [
        {"is_service_provider": True, "category_id": cat_id},
        {"service_status": "pending", "category_id": cat_id},          # pending applications too
        {"is_service_provider": True, "service_category": existing.get("name")},
    ]})
    if in_use > 0:
        # Soft-delete instead of hard-delete to avoid orphaning providers
        await db.service_categories.update_one({"id": cat_id}, {"$set": {"active": False}})
        await _audit_log(admin, "service_category.deactivate", "service_category", cat_id, {"in_use": in_use})
        return {"ok": True, "deactivated": True, "providers_using": in_use}
    await db.service_categories.delete_one({"id": cat_id})
    await _audit_log(admin, "service_category.delete", "service_category", cat_id, {"name": existing.get("name")})
    return {"ok": True, "deleted": True}


# ============================================================
# Service Analytics — Admin dashboard
# ============================================================
@router.get("/admin/service-analytics")
async def admin_service_analytics(
    pincode: Optional[str] = None,
    admin: Dict[str, Any] = Depends(require_admin),
):
    """Compact analytics for the Service Management screen.

    Optional `pincode` query parameter filters provider counts and revenue
    to a single area — used by the admin's "live data filter" UI to spot
    coverage gaps and demand pockets by location.

    Returns:
      - provider counts by availability (available / busy / offline / unset)
      - top categories by provider count and recent activity (last 30d)
      - phone-reveal invoice totals (last 30d + lifetime)
      - service application counts by status
    """
    pin_filter: Dict[str, Any] = {}
    if pincode:
        pin_filter["service_pincode"] = pincode.strip()

    # Provider availability bucket (scoped by pincode when provided)
    avail_pipeline = [
        {"$match": {"is_service_provider": True, **pin_filter}},
        {"$group": {"_id": "$availability_status", "count": {"$sum": 1}}},
    ]
    avail_rows = await db.users.aggregate(avail_pipeline).to_list(20)
    avail = {"available": 0, "busy": 0, "offline": 0, "unset": 0}
    for r in avail_rows:
        key = (r.get("_id") or "unset")
        if key not in avail:
            key = "unset"
        avail[key] = int(r.get("count") or 0)

    # Top categories by provider count
    # Fast path (June 2026): batch both groupings up-front instead of N+1
    # count_documents per category (the previous loop made 200+ MongoDB
    # round-trips for analytics — slow under admin load).
    cats = await db.service_categories.find({}, {"_id": 0}).to_list(200)
    counts_by_id: Dict[str, int] = {}
    counts_by_name: Dict[str, int] = {}
    async for r in db.users.aggregate([
        {"$match": {"is_service_provider": True, **pin_filter}},
        {"$group": {"_id": "$category_id", "count": {"$sum": 1}}},
    ]):
        if r.get("_id"):
            counts_by_id[str(r["_id"])] = int(r.get("count") or 0)
    async for r in db.users.aggregate([
        {"$match": {"is_service_provider": True, "category_id": {"$in": [None, ""]}, **pin_filter}},
        {"$group": {"_id": "$service_category", "count": {"$sum": 1}}},
    ]):
        if r.get("_id"):
            counts_by_name[str(r["_id"])] = int(r.get("count") or 0)
    cat_rows = []
    for c in cats:
        cid = c.get("id")
        cnt = int(counts_by_id.get(cid, 0)) + int(counts_by_name.get(c.get("name"), 0))
        cat_rows.append({
            "id": cid, "name": c.get("name"),
            "icon": c.get("icon"), "color": c.get("color"),
            "provider_count": cnt,
            "active": bool(c.get("active", True)),
        })
    cat_rows.sort(key=lambda x: -x["provider_count"])

    # Phone-reveal invoices
    cutoff = (now_utc() - timedelta(days=30)).isoformat()
    last30_cursor = db.phone_reveal_invoices.find({"created_at": {"$gte": cutoff}})
    last30 = await last30_cursor.to_list(2000)
    lifetime_cnt = await db.phone_reveal_invoices.count_documents({})
    reveal_stats = {
        "count_30d":    len(last30),
        "amount_30d":   round(sum(float(r.get("total") or 0) for r in last30), 2),
        "fee_30d":      round(sum(float(r.get("fee") or 0) for r in last30), 2),
        "gst_30d":      round(sum(float(r.get("gst_amount") or 0) for r in last30), 2),
        "count_lifetime": lifetime_cnt,
    }

    # Service applications by status
    app_pipeline = [
        {"$group": {"_id": "$status", "count": {"$sum": 1}}},
    ]
    app_rows = await db.service_applications.aggregate(app_pipeline).to_list(20)
    apps = {"pending": 0, "approved": 0, "rejected": 0}
    for r in app_rows:
        s = (r.get("_id") or "pending").lower()
        apps[s] = int(r.get("count") or 0)

    return {
        "availability":  avail,
        "categories":    cat_rows,
        "reveal_stats":  reveal_stats,
        "applications":  apps,
        "generated_at":  now_utc().isoformat(),
    }
