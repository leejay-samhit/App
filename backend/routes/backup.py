"""Backup & Restore — Phase 4.

4A: VENDOR CATALOGUE portability (vendor-scoped, see /vendor/me/catalogue/*).
4B: FULL-APP file backup (admin-scoped, see /admin/backup/*) — one .json with
    users, products, orders, invoices, chat, services, wallet + transactions,
    layouts and settings, restorable into a fork or back into live.

Why: a vendor who opens a second shop (or migrates to a new login) had no way
to carry their catalogue across, and re-typing 100 SKUs with photos is a
non-starter. Admins also asked for a way to clone a catalogue between
environments (fork → live).

Design notes
------------
* CHUNKED. Product documents carry base64 cover images and galleries, so a
  200-SKU catalogue is tens of megabytes. Sending that in one response is
  exactly what makes Cloudflare give up ("could not parse response"), so both
  export and import are paged: the client walks `offset`/`limit` and stitches
  the file locally.
* The export is a plain, human-readable JSON envelope (see EXPORT_FORMAT) so
  it can be inspected, diffed and even hand-edited before a restore.
* Restores are ALWAYS re-stamped: a new product id, the importing vendor's
  id/email, and that vendor's own store location + delivery zone. A backup can
  therefore never smuggle another shop's delivery area into a new account.
* Restored products land UNPUBLISHED (owner's choice) so the vendor reviews
  price / stock before anything hits the public shop. Publishing stays
  admin-only, exactly like a manually created product.
"""
import asyncio
import base64
import json
import logging
import os
import uuid
from datetime import date, datetime, timedelta
from typing import Any, AsyncIterator, Dict, List, Optional

from bson import ObjectId
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pymongo import ReplaceOne

from core.danger import get_danger_pin_hash, verify_danger_pin
from core.db import db
from core.security import get_current_user, require_admin_role
from core.utils import now_utc

log = logging.getLogger("backup")

router = APIRouter()

EXPORT_FORMAT = "slangcart.vendor-catalogue"
EXPORT_VERSION = 1

# Fields that describe WHO/WHERE a product belongs to. They are dropped on
# export and re-stamped from the importing vendor on restore.
OWNERSHIP_FIELDS = {
    "_id", "id", "vendor_id", "vendor_email",
    "store_pincode", "store_location", "store_city", "store_state", "store_district",
    "delivery_radius_km", "delivery_radius_mode", "delivery_available", "delivery_pincodes",
    "created_at", "updated_at", "is_published",
    # Bookkeeping from a previous restore — meaningless in a new file.
    "restore_session", "restored_at", "restored_from_backup",
    # Engagement / analytics counters belong to the original listing.
    "interested_count", "views", "orders_count", "rating", "rating_count",
}


async def require_vendor_user(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    """Local copy of server.require_vendor — importing it would be circular."""
    if not (bool(user.get("is_vendor")) and user.get("vendor_status") == "approved"):
        raise HTTPException(status_code=403, detail="Vendor access only — your account is not an approved vendor")
    return user


def _strip_for_export(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in OWNERSHIP_FIELDS}


# ───────────────────────────── EXPORT ─────────────────────────────
# Nov 2026 — versioned through core/catalogue (schema registry). An APK that
# sends no `version` gets v1 (it labels the file v1 itself); the new screen
# asks for the current version.

@router.get("/catalogue/schemas")
async def catalogue_schemas(_: Dict[str, Any] = Depends(get_current_user)):
    from core.catalogue import registry_info
    return registry_info()


@router.get("/vendor/me/stock-movements")
async def vendor_stock_movements(
    product_id: str = Query(""),
    limit: int = Query(50, ge=1, le=200),
    vendor: Dict[str, Any] = Depends(require_vendor_user),
):
    """Stock history for the caller's own products only."""
    q: Dict[str, Any] = {"vendor_id": vendor["id"]}
    if product_id:
        q["product_id"] = product_id
    rows = await db.stock_movements.find(q, {"_id": 0, "vendor_id": 0}).sort("at", -1).to_list(limit)
    return {"movements": rows}


@router.get("/vendor/me/catalogue/export")
async def vendor_export_catalogue(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=25),
    version: Optional[int] = Query(None),
    vendor: Dict[str, Any] = Depends(require_vendor_user),
):
    """One page of the vendor's catalogue, images included.

    `limit` is capped at 25 because each product can carry several base64
    photos — the client keeps calling with a bumped `offset` until
    `has_more` is false and writes ONE file at the end.
    """
    from core import catalogue as cat
    ver = cat.LEGACY_DEFAULT_VERSION if version is None else version
    if ver not in cat.SCHEMAS:
        raise HTTPException(status_code=400, detail={
            "code": "unsupported_version",
            "message": f"Cannot export version {ver}. Supported: {sorted(cat.SCHEMAS)}"})
    q = {"vendor_id": vendor["id"]}
    total = await db.products.count_documents(q)
    # `id` is the unique tie-breaker so pages never overlap or skip rows.
    docs = await db.products.find(q, {"_id": 0}) \
        .sort([("created_at", 1), ("id", 1)]).skip(offset).limit(limit).to_list(limit)
    # Photos in permanent storage are exported as ABSOLUTE links so the file
    # can be restored on another Slangcart server (which copies them in).
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    proto = request.headers.get("x-forwarded-proto") or ("https" if "localhost" not in host else "http")
    base = f"{proto}://{host}" if host else ""

    def _abs(u: Any) -> Any:
        return f"{base}{u}" if base and isinstance(u, str) and u.startswith("/api/img/") else u

    out, lost = [], set()
    for d in docs:
        if d.get("image_url"):
            d["image_url"] = _abs(d["image_url"])
        if isinstance(d.get("images"), list):
            d["images"] = [_abs(u) for u in d["images"]]
        if not d.get("catalogue_id"):
            # Stable public id, persisted so later exports and re-imports agree.
            d["catalogue_id"] = cat.catalogue_id_for(vendor["id"], d["id"])
            await db.products.update_one({"id": d["id"], "catalogue_id": {"$exists": False}},
                                         {"$set": {"catalogue_id": d["catalogue_id"]}})
        rec, lost_fields = cat.export_record(d, ver)
        lost.update(lost_fields)
        out.append(rec)
    return {
        "format": EXPORT_FORMAT,
        "version": ver,
        "exported_at": now_utc().isoformat(),
        "vendor": {
            "email": vendor.get("email"),
            "shop_name": vendor.get("shop_name") or vendor.get("name"),
        },
        "tax_basis": "gst_inclusive",
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": (offset + len(docs)) < total,
        "fields_not_representable": sorted(lost),
        "products": out,
    }


# ───────────────────────────── IMPORT ─────────────────────────────

async def _prepare_records(products: List[Any], version: int, dry_run: bool) -> List[Dict[str, Any]]:
    """Migrate + validate + (unless dry_run) store embedded photos."""
    from core import catalogue as cat
    from core.catalogue_images import store_embedded_images
    out = []
    for idx, raw in enumerate(products):
        res = cat.to_internal(raw, version)
        res["index"] = idx
        res["name"] = (raw.get("name") if isinstance(raw, dict) else None) or f"record {idx + 1}"
        if not res["errors"]:
            rep = await store_embedded_images(res["internal"], dry_run=dry_run)
            for r in rep["rejected"]:
                res["warnings"].append(f"photo {r['field']} dropped: {r['reason']}")
            res["images_stored"] = rep["stored"]
        out.append(res)
    return out


def _file_version(payload: Dict[str, Any]) -> int:
    from core import catalogue as cat
    try:
        return cat.detect(payload.get("format"), payload.get("version"))
    except cat.CatalogueError as e:
        raise HTTPException(status_code=422, detail={"code": e.code, "message": e.message, **e.details})


def _check_chunk(products: Any) -> List[Any]:
    from core.catalogue import MAX_PRODUCTS_PER_CHUNK
    if not isinstance(products, list):
        raise HTTPException(status_code=400, detail="products must be a list")
    if len(products) > MAX_PRODUCTS_PER_CHUNK:
        raise HTTPException(status_code=413, detail=f"Send at most {MAX_PRODUCTS_PER_CHUNK} products per request")
    return products


@router.post("/vendor/me/catalogue/validate")
async def vendor_validate_catalogue(
    payload: Dict[str, Any] = Body(...),
    vendor: Dict[str, Any] = Depends(require_vendor_user),
):
    """Dry run: detect version, migrate and validate one chunk. Writes nothing."""
    version = _file_version(payload)
    products = _check_chunk(payload.get("products") or [])
    prepared = await _prepare_records(products, version, dry_run=True)
    ids = [p["internal"].get("catalogue_id") for p in prepared if not p["errors"] and p["internal"].get("catalogue_id")]
    existing = set()
    if ids:
        existing = {r["catalogue_id"] async for r in db.products.find(
            {"vendor_id": vendor["id"], "catalogue_id": {"$in": ids}}, {"_id": 0, "catalogue_id": 1})}
    # Records without an id (old v1 files) match by product name on import.
    names = [p["internal"]["name"] for p in prepared if not p["errors"] and not p["internal"].get("catalogue_id")]
    existing_names = set()
    if names:
        existing_names = {r["name"] async for r in db.products.find(
            {"vendor_id": vendor["id"], "name": {"$in": names}}, {"_id": 0, "name": 1})}
    will_update = sum(1 for p in prepared if not p["errors"] and (
        p["internal"].get("catalogue_id") in existing
        if p["internal"].get("catalogue_id") else p["internal"]["name"] in existing_names))
    return {
        "format": EXPORT_FORMAT, "version": version,
        "migrations": prepared[0]["migrations"] if prepared else [],
        "total": len(products),
        "valid": sum(1 for p in prepared if not p["errors"]),
        "will_update": will_update,
        "failed": [{"index": p["index"], "name": p["name"], "errors": p["errors"]} for p in prepared if p["errors"]],
        "warnings": [{"index": p["index"], "name": p["name"], "warnings": p["warnings"]} for p in prepared if p["warnings"]][:50],
    }


@router.post("/vendor/me/catalogue/import")
async def vendor_import_catalogue(
    payload: Dict[str, Any] = Body(...),
    vendor: Dict[str, Any] = Depends(require_vendor_user),
):
    """Restore a page of products into the CALLING vendor's account.

    Body:
      format, version: the file header (absent = legacy v1 client)
      products   : list of product records from the file (≤ 25)
      mode       : "merge" (default) | "replace"
      first_chunk: true on the first call — only then does "replace" wipe the
                   vendor's existing products.
      restore_session: an id the client keeps for the whole file; rows it
                   touched are never matched twice (duplicates in one file).

    Matching (merge): same shop + same `catalogue_id` → update. Records with
    no catalogue_id (very old files) fall back to the shop's product NAME.
    Ownership always comes from the caller, never from the file.
    """
    # Nov 2026 — direct imports bypassed review; every vendor import now goes
    # through the verification gateway (routes/catalogue_jobs.py).
    raise HTTPException(status_code=410, detail="Imports now need admin approval: use Catalogue import "
                        "(update the app if you don't see it).")
    version = _file_version(payload)
    products = _check_chunk(payload.get("products") or [])
    mode = (payload.get("mode") or "merge").lower()
    first_chunk = bool(payload.get("first_chunk"))
    session_id = str(payload.get("restore_session") or "").strip()[:64]
    if mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode must be 'merge' or 'replace'")

    wiped = 0
    if mode == "replace" and first_chunk:
        # Delete by QUERY so a large catalogue is fully replaced.
        mine = [m["id"] async for m in db.products.find(
            {"vendor_id": vendor["id"]}, {"_id": 0, "id": 1},
        ) if m.get("id")]
        res = await db.products.delete_many({"vendor_id": vendor["id"]})
        wiped = res.deleted_count
        for i in range(0, len(mine), 500):
            await db.cart_items.delete_many({"product_id": {"$in": mine[i:i + 500]}})

    from core.image_compress import compress_product_payload
    from core.image_store import merge_reports, persist_product_images, normalize_gallery
    from core.inventory import record_movement
    from core.variants import apply_variants_to_payload
    import time as _time

    prepared = await _prepare_records(products, version, dry_run=False)
    created = updated = 0
    duplicates: List[str] = []
    failed: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    skipped: List[str] = []                 # legacy field for older APKs
    name_matches: Dict[str, List[str]] = {}
    seen_ids: set = set()
    stamped_at = now_utc().isoformat()
    docs: List[Dict[str, Any]] = []
    movements: List[tuple] = []
    image_report: Dict[str, Any] = {"imported": 0, "reused": 0, "failed": 0, "failures": [], "deferred": 0}
    deadline = _time.monotonic() + RESTORE_IMAGE_BUDGET_SECONDS
    for item in prepared:
        name = item["name"]
        if item["errors"]:
            failed.append({"index": item["index"], "name": name, "errors": item["errors"]})
            skipped.append(f"{name}: {item['errors'][0]}")
            continue
        if item["warnings"]:
            warnings.append({"index": item["index"], "name": name, "warnings": item["warnings"]})
        body = item["internal"]
        name = body["name"]
        price = body["price"]
        cid = body.get("catalogue_id")
        if cid and cid in seen_ids:
            duplicates.append(name)
            skipped.append(f"{name}: duplicate in file")
            continue
        if cid:
            seen_ids.add(cid)
        body = compress_product_payload(body)
        if "images" in body:
            body["images"] = normalize_gallery(body.get("images"))
        if _time.monotonic() > deadline:
            body["image_import_status"] = "pending"
            image_report["deferred"] += 1
        else:
            try:
                rep = await persist_product_images(body)
                for f in rep.get("failures", []):
                    f.setdefault("product", name)
                merge_reports(image_report, rep)
            except Exception:
                body["image_import_status"] = "pending"
                image_report["deferred"] += 1
        image_report["imported"] += item.get("images_stored", 0)
        body = apply_variants_to_payload(body, price)
        ownership = {
            "vendor_id": vendor["id"],
            "vendor_email": vendor.get("email"),
            "store_pincode": vendor.get("pincode") or None,
            "store_location": vendor.get("location") or None,
            "store_city": vendor.get("city") or None,
            "store_state": vendor.get("state") or None,
            "store_district": vendor.get("district") or None,
            "delivery_radius_km": vendor.get("delivery_radius_km"),
            "delivery_radius_mode": vendor.get("delivery_radius_mode") or "pincode",
            "delivery_available": vendor.get("delivery_available", True),
            "delivery_pincodes": vendor.get("delivery_pincodes") or [],
            "restored_from_backup": True,
        }
        stamp = {"restored_at": stamped_at, "updated_at": stamped_at}
        if session_id:
            stamp["restore_session"] = session_id
        target = None
        if mode == "merge":
            if cid:
                q: Dict[str, Any] = {"vendor_id": vendor["id"], "catalogue_id": cid}
                row = await db.products.find_one(q, {"_id": 0, "id": 1, "stock": 1, "restore_session": 1})
                if row and session_id and row.get("restore_session") == session_id:
                    duplicates.append(name)              # same file, earlier chunk
                    skipped.append(f"{name}: duplicate in file")
                    continue
                target = row
            else:
                # Legacy files without ids: the shop's product NAME, each
                # existing row claimed at most once per restore session.
                if name not in name_matches:
                    q = {"vendor_id": vendor["id"], "name": name}
                    if session_id:
                        q["restore_session"] = {"$ne": session_id}
                    rows = await db.products.find(q, {"_id": 0, "id": 1, "stock": 1}).sort("id", 1).to_list(500)
                    name_matches[name] = rows
                pool = name_matches[name]
                target = pool.pop(0) if pool else None
        if target:
            # Never take a live product offline: publishing stays as it was.
            await db.products.update_one({"id": target["id"]}, {"$set": {**body, **ownership, **stamp}})
            delta = int(body.get("stock") or 0) - int(target.get("stock") or 0)
            if delta:
                movements.append((target["id"], delta, "catalogue_import"))
            updated += 1
            continue
        new_id = str(uuid.uuid4())
        docs.append({
            "id": new_id,
            **body,
            **ownership,
            **stamp,
            "created_at": now_utc().isoformat(),
            # Owner's choice: restored items are drafts until an admin publishes.
            "is_published": False,
        })
        if body.get("stock"):
            movements.append((new_id, int(body["stock"]), "catalogue_import"))

    if docs:
        await db.products.insert_many(docs)
        created = len(docs)
    for pid, delta, reason in movements:
        await record_movement(pid, delta, reason, ref=session_id or None, vendor_id=vendor["id"],
                              actor_id=vendor["id"])
    if docs or updated:
        try:
            from routes.products_public import bust_products_public_caches
            bust_products_public_caches()
        except Exception:
            pass
        if image_report.get("deferred"):
            try:
                import asyncio as _aio
                from routes.product_images_repair import start_background_repair
                _aio.create_task(start_background_repair(delay=5.0))
            except Exception:
                pass

    total = len(products)
    return {
        "ok": True, "format": EXPORT_FORMAT, "version": version,
        "migrations": prepared[0]["migrations"] if prepared else [],
        "total": total, "created": created, "updated": updated,
        "skipped_duplicates": len(duplicates), "failed": failed, "warnings": warnings[:50],
        "status": "complete" if not failed else ("partial" if (created or updated) else "failed"),
        "wiped": wiped, "skipped": skipped, "mode": mode,
        "images_imported": image_report["imported"],
        "images_reused": image_report["reused"],
        "images_failed": image_report["failed"],
        "images_deferred": image_report.get("deferred", 0),
        "image_failures": image_report["failures"][:25],
    }


# ══════════════════════ 4B — FULL APP BACKUP (admin) ══════════════════════
#
# One file → every collection that makes the app what it is: users, products,
# orders, invoices/POS sales, chat, services, wallet + transactions, layouts
# and settings. Restorable into a fork and back into live.
#
# Same chunking rule as the vendor catalogue: the client asks for a manifest,
# then pages each collection, then writes ONE file. A restore replays the file
# collection-by-collection so no single request is ever huge.

APP_EXPORT_FORMAT = "slangcart.app-backup"
_UNLOCKED_GONE = "Unlocked backup downloads are switched off. Use Prepare backup with a password."

# Never exported: derived, self-referential or machine-local data. Putting
# db_snapshots in a file backup would nest every previous snapshot inside it.
NEVER_EXPORT = {
    "backup_audit",
    "db_snapshots",
    "db_snapshot_chunks",
    # Jun 2027 — THE reason a full backup died at "6/87 tables · 2,929.8 MB".
    # `backup_file_chunks` holds the raw bytes of every PREVIOUSLY prepared
    # backup file (4 MB per document). It sorts 6th alphabetically, so the
    # pack reached it almost immediately and tried to fold gigabytes of old
    # backups into the new one — base64-inflated, straight through RAM, with
    # the failed attempt leaving its own chunks behind to make the next run
    # bigger still. A backup must never contain backups.
    "backup_file_chunks",
    "backup_file_jobs",
    "backup_restore_jobs",
    "backup_restore_chunks",
    "space_reclaim_jobs",
    "push_tokens",
    "catalogue_upload_chunks",   # raw vendor uploads (quarantine)
    "catalogue_staging",         # temporary Replace staging            # raw FCM device tokens — phones re-register on next open
    "security_events",
    "shop_layout_analytics",
    "gsmarena_brand_cache",
    "products_master_cache",
    "ledger_alerts",
    # Nov 2026 — image BINARIES never go in an app backup (photo files have
    # their own photo backup parts); one-time sign-in secrets never at all.
    "image_originals",
    "ws_tickets",
    "otp_codes",
}

# Reference/lookup data that is re-seeded on boot. Skipped by default because
# it dwarfs the real business data (19k+ pincode rows), opt in with
# ?include_reference=true.
REFERENCE_COLLECTIONS = {"pincodes"}

#: Jun 2026 — Per-chunk wall-clock budget for downloading product photos
#: during a restore. Keeps every request comfortably inside the 60 s edge
#: timeout; the remainder is finished by the background repair worker.
RESTORE_IMAGE_BUDGET_SECONDS = 22.0


def _json_safe(value: Any) -> Any:
    """Make a Mongo document JSON-serialisable without losing information.

    Jun 2026 — `_id` used to be stripped here.  That quietly destroyed the
    permanent image store: in `product_image_files` the `_id` IS the key
    behind every `/api/img/<key>` link, so a restored backup came back with
    every photo blank.  `_id` is now kept, and raw image bytes are
    base64-encoded instead of being str()'d into `"b'\\xff\\xd8...'"`.
    """
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, ObjectId):
        # Flagged so a restore can put a real ObjectId back.
        return {"$oid": str(value)}
    if isinstance(value, (bytes, bytearray)):
        return {"$b64": base64.b64encode(bytes(value)).decode("ascii")}
    return value


def _json_revive(value: Any) -> Any:
    """Inverse of :func:`_json_safe` — run on every document being restored."""
    if isinstance(value, dict):
        if len(value) == 1:
            if "$b64" in value and isinstance(value["$b64"], str):
                try:
                    return base64.b64decode(value["$b64"])
                except Exception:
                    return b""
            if "$oid" in value and isinstance(value["$oid"], str):
                try:
                    return ObjectId(value["$oid"])
                except Exception:
                    return value["$oid"]
        return {k: _json_revive(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_revive(v) for v in value]
    return value


async def _exportable_collections(include_reference: bool) -> List[str]:
    names = await db.list_collection_names()
    out = [
        n for n in sorted(names)
        if n not in NEVER_EXPORT and (include_reference or n not in REFERENCE_COLLECTIONS)
    ]
    return out


#: How long a single count is allowed to take before we fall back (ms).
_COUNT_TIME_LIMIT_MS = 4000


async def safe_count(name: str) -> int:
    """Count a collection without ever failing the whole request.

    Nov 2026 — `count_documents({})` runs a real aggregation, and on Atlas it
    exceeded the operation time limit on `product_image_files` (which holds
    multi-megabyte image binaries): "Executor error during getMore :: operation
    exceeded time limit", MaxTimeMSExpired. That exception propagated out of
    the manifest endpoint as a 500, which is why BOTH the File Backup &
    Snapshots → Restore screen and the whole Reset Center showed
    "Request failed with status code 500" — they each load the manifest first.

    An exact count is nice but never worth a dead screen, so a slow collection
    falls back to the instant metadata estimate, and a broken one reports 0.
    """
    try:
        return await db[name].count_documents({}, maxTimeMS=_COUNT_TIME_LIMIT_MS)
    except Exception as exc:
        try:
            est = await db[name].estimated_document_count()
            log.warning("count fell back to an estimate for %s: %s", name, exc)
            return int(est)
        except Exception as exc2:
            log.warning("could not count %s at all: %s", name, exc2)
            return 0


async def safe_size(name: str) -> int:
    """Stored bytes of a collection, from metadata only (never a scan).

    Jun 2027 — the Reset Centre could only show row counts, so an admin had
    no way to see that one table was gigabytes before starting a download.
    """
    try:
        st = await db.command("collstats", name)
        return int(st.get("size") or 0)
    except Exception:
        return 0


@router.get("/admin/backup/manifest")
async def admin_backup_manifest(
    include_reference: bool = Query(False),
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """What's in the database right now — the client uses this to plan the
    download and to show the admin a preview before anything happens."""
    names = await _exportable_collections(include_reference)
    collections = []
    for n in names:
        collections.append({"name": n, "count": await safe_count(n), "bytes": await safe_size(n)})
    return {
        "format": APP_EXPORT_FORMAT,
        "version": 1,
        "generated_at": now_utc().isoformat(),
        "include_reference": include_reference,
        "collections": collections,
        "total_documents": sum(c["count"] for c in collections),
        # Raw stored size. The packed JSON runs larger (base64 + field names),
        # which is why the app warns before a multi-gigabyte download.
        "total_bytes": sum(c["bytes"] for c in collections),
        "skipped": sorted(NEVER_EXPORT | (set() if include_reference else REFERENCE_COLLECTIONS)),
    }


@router.get("/admin/backup/dump")
async def admin_backup_dump(
    collection: str = Query(...),
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=1000),
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """One page of one collection. `limit` is deliberately client-tunable so
    the app can drop to 25 for image-heavy collections like `products`."""
    raise HTTPException(status_code=410, detail=_UNLOCKED_GONE)


# ══════════════════ 4C — SCOPED (per-account) BACKUP ═════════════════════
#
# Owner ask: "before resetting one user, create one backup of ALL data for
# that particular user, and the user can restore it back."
#
# There is no single field that marks ownership across 50+ collections, so
# instead of hardcoding a map we LINK UP on every id/email field a document
# could plausibly carry. Mongo simply ignores the branches a collection
# doesn't have, so this stays correct as new collections appear.
SCOPE_ID_FIELDS = [
    "user_id", "vendor_id", "buyer_id", "customer_id", "seller_id", "owner_id",
    "provider_id", "referrer_id", "from_user_id", "to_user_id", "actor_id",
    "created_by", "assigned_to", "target_user_id", "sender_id", "recipient_id",
    # Oct-2026 — rider-owned rows (dp_vendor_map, dp_remittances) were left
    # behind by a per-account clear, so a reset rider stayed mapped to shops
    # and his remittance history survived.
    "dp_id", "delivery_partner_id", "linked_user_id", "joiner_id",
    "original_user_id", "deposited_by",
]
SCOPE_EMAIL_FIELDS = ["user_email", "vendor_email", "email", "customer_email", "actor_email"]


def scope_query(user_id: str, email: Optional[str], collection: str) -> Dict[str, Any]:
    ors: List[Dict[str, Any]] = [{f: user_id} for f in SCOPE_ID_FIELDS]
    ors.append({"participants": user_id})          # chat threads
    ors.append({"user_ids": user_id})
    if email:
        ors.extend({f: email} for f in SCOPE_EMAIL_FIELDS)
    if collection == "users":
        ors.append({"id": user_id})
    return {"$or": ors}


async def _scope_target(user_id: str) -> Dict[str, Any]:
    u = await db.users.find_one({"id": user_id}, {"_id": 0})
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    return u


async def safe_count_q(name: str, query: Dict[str, Any]) -> int:
    """`safe_count` for a filtered count — same MaxTimeMSExpired protection.

    A filtered count has no metadata shortcut, so a slow collection reports 0
    rather than killing the account manifest with a 500.
    """
    try:
        return await db[name].count_documents(query, maxTimeMS=_COUNT_TIME_LIMIT_MS)
    except Exception as exc:
        log.warning("scoped count failed for %s: %s", name, exc)
        return 0


@router.get("/admin/backup/account/{user_id}/manifest")
async def account_backup_manifest(
    user_id: str,
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Everything the app holds about ONE account (customer or vendor)."""
    u = await _scope_target(user_id)
    email = (u.get("email") or "").lower() or None
    collections = []
    for name in await _exportable_collections(False):
        n = await safe_count_q(name, scope_query(user_id, email, name))
        if n:
            collections.append({"name": name, "count": n})
    return {
        "format": "slangcart.account-backup",
        "version": 1,
        "generated_at": now_utc().isoformat(),
        "account": {
            "id": u["id"], "email": u.get("email"), "name": u.get("name"),
            "is_vendor": bool(u.get("is_vendor")), "role": u.get("role"),
        },
        "collections": collections,
        "total_documents": sum(c["count"] for c in collections),
    }


@router.get("/admin/backup/account/{user_id}/dump")
async def account_backup_dump(
    user_id: str,
    collection: str = Query(...),
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=1000),
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    raise HTTPException(status_code=410, detail=_UNLOCKED_GONE)


# ══════════════════ 4D — ONE-SHOT STREAMED BACKUP FILE ═══════════════════
#
# Why this exists: the app used to fetch every page of every collection and
# stitch the file together in JS, then hand a ~120 MB string to
# FileSystem.writeAsStringAsync — which crashed Android with
# "java.lang.OutOfMemoryError: Failed to allocate a 126097912 byte
# allocation".  The server now streams the finished .json straight to disk,
# so neither side ever holds the whole backup in memory.
def _doc_json(doc: Dict[str, Any]) -> str:
    return json.dumps(_json_safe(doc), default=str, ensure_ascii=False)


#: How many docs a single cursor getMore fetches. Atlas shared clusters kill
#: a getMore that takes too long ("Executor error during getMore :: operation
#: exceeded time limit", MaxTimeMSExpired) — the production failure that made
#: full backups hang at "Packing on the server…" forever. A dead cursor used
#: to kill the whole streamed response; now each collection is fault-tolerant
#: and image-heavy collections fetch just a few big docs per round-trip.
_STREAM_BATCH = 25
_STREAM_BATCH_BIGDOCS = 3   # product_image_files etc. — multi-MB documents

#: Collections whose documents can be several MB apiece (raw bytes / base64).
_BIGDOC_COLLECTIONS = {"product_image_files", "image_assets", "backup_file_chunks"}


async def _backup_json_bytes(
    names: List[str],
    query_for,
    envelope: Dict[str, Any],
    progress: Optional[Dict[str, Any]] = None,
) -> AsyncIterator[bytes]:
    """Yield one complete backup JSON document page by page.

    Nov 2026 engine v2 (core/backup_engine.py): keyset pages with retry and
    adaptive page size instead of one long cursor; every discovered
    collection appears in the trailing `manifest` with expected/exported
    counts, sha256, indexes, options and a status. A collection that cannot
    be read is marked `failed` and the whole backup becomes INCOMPLETE — it
    is never reported as a successful full backup.
    """
    from core import backup_engine as eng
    import hashlib as _hl

    progress = progress if progress is not None else {}
    discovered = await db.list_collection_names()
    policy = eng.classify(discovered, bool(envelope.get("include_reference")))
    for n in names:                                 # anything we export is required
        policy.setdefault(n, {"category": "required", "reason": ""})["category"] = "required"
    entries: Dict[str, Dict[str, Any]] = {
        n: {**p, "status": "not_exported" if p["category"] != "required" else "pending"}
        for n, p in policy.items()
    }
    for n, e in entries.items():
        if e["category"] == "required" and n not in names:
            e["category"], e["reason"], e["status"] = "excluded", "not selected", "not_exported"
    if envelope.get("scope") == "app" and PHOTO_COLLECTION in entries and PHOTO_COLLECTION not in names:
        entries[PHOTO_COLLECTION].update(category="separate_file", status="separate_file",
                                         reason="product photos — saved as separate Photo backup parts")
    warnings: List[str] = []
    counts: Dict[str, int] = {}
    redacted: set = set()
    head = {k: v for k, v in envelope.items()}
    opening = json.dumps(head, ensure_ascii=False)[:-1]
    yield (opening + (", " if head else "") + '"collections": {').encode()
    for i, name in enumerate(names):
        progress["collection"] = name
        progress["collections_done"] = i
        e = entries[name]
        q = query_for(name)
        e["expected_before"] = await eng.count_safe(db, name, q)
        e.update(await eng.collection_meta(db, name))
        yield (("," if i else "") + json.dumps(name) + ":[").encode()
        rows, first, stats = 0, True, {}
        h = _hl.sha256()
        try:
            async for page in eng.iter_pages(db, name, q, stats):
                parts = []
                for doc in page:
                    js = _doc_json(eng.redact(doc, redacted, name + "."))
                    h.update(js.encode())
                    parts.append(("" if first else ",") + js)
                    first = False
                rows += len(page)
                progress["docs_written"] = progress.get("docs_written", 0) + len(page)
                yield "".join(parts).encode()
            e["expected_after"] = await eng.count_safe(db, name, q)
            b, a = e["expected_before"], e["expected_after"]
            if b is None or a is None:
                e["status"] = "unverified"
            elif rows == b == a:
                e["status"] = "ok"
            elif min(a, b) <= rows <= max(a, b):
                e["status"] = "live"          # rows changed while reading
            else:
                e["status"] = "count_mismatch"
        except Exception as exc:
            log.error("backup: %s failed after %d rows: %s", name, rows, exc)
            e["status"], e["error"] = "failed", f"{type(exc).__name__}: {str(exc)[:300]}"
            warnings.append(f"{name}: {e['error']}")
            progress.setdefault("failed", []).append(name)
        e["exported"], e["sha256"], e["retries"] = rows, h.hexdigest(), stats.get("retries", 0)
        counts[name] = rows
        progress["collections_done"] = i + 1
        progress["counts"] = counts
        yield b"]"
    yield b"}"
    if warnings:
        yield b', "warnings": ' + json.dumps(warnings, ensure_ascii=False).encode()
    yield b', "counts": ' + json.dumps(counts).encode()
    result = eng.overall_status(entries)
    manifest = {
        "backup_id": envelope.get("backup_id"),
        "engine_version": eng.ENGINE_VERSION,
        "app_version": eng.app_version(),
        "database": db.name,
        "environment": os.environ.get("APP_ENV") or "unknown",
        "created_at": envelope.get("exported_at"),
        "finished_at": now_utc().isoformat(),
        "collections_discovered": len(entries),
        "collections_exported": len(names),
        "collections": entries,
        "redacted_fields": sorted(redacted),
        "consistency": "per-collection before/after counts; not a point-in-time snapshot",
        "result": result,
    }
    yield b', "manifest": ' + json.dumps(_json_safe(manifest), default=str, ensure_ascii=False).encode()
    yield b"}"
    progress["warnings"] = warnings
    progress["counts"] = counts
    progress["manifest"] = manifest


def _attachment(name: str) -> Dict[str, str]:
    return {
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
    }


@router.get("/admin/backup/file")
async def admin_backup_file(
    include_reference: bool = Query(False),
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """The whole app as ONE streamed .json download."""
    raise HTTPException(status_code=410, detail=_UNLOCKED_GONE)


@router.get("/admin/backup/account/{user_id}/file")
async def account_backup_file(
    user_id: str,
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Everything about ONE account (customer or shop) as one streamed .json."""
    raise HTTPException(status_code=410, detail=_UNLOCKED_GONE)


# ══════════════════ 4E — SERVER-PACKED BACKUP FILES ═══════════════════
#
# Nov 2026 — the app used to hold a screen open while the server STREAMED a
# full backup; on Atlas the pack can take tens of minutes, a minimized app
# paused the JS side, and a dead cursor left the download hanging at
# "Packing on the server…" forever. Now the server packs the file in a
# BACKGROUND task (bytes kept in `backup_file_chunks`), the phone polls for
# progress and only downloads once the file is finished — fast, and immune
# to the app being closed in between.

_PREPARED_TTL_HOURS = 24
_FILE_CHUNK_BYTES = 4 * 1024 * 1024  # keep Mongo docs comfortably under 16 MB
#: How often the job document is refreshed while packing. Updating it on every
#: yielded part meant thousands of writes per collection, which is part of what
#: pinned the database at 100%.
_PROGRESS_EVERY_SECONDS = 2.0


async def _drop_job_chunks(job_id: str) -> int:
    # Small seq ranges — one delete over a multi-GB file timed out on Atlas.
    from core.space_reclaim import delete_by_seq
    try:
        return await delete_by_seq("backup_file_chunks", {"job_id": job_id})
    except Exception as e:                 # background cleanup must never crash a task
        log.warning("freeing chunks of %s skipped: %s", job_id, str(e)[:200])
        return 0


async def _pack_backup_file(job_id: str, names: List[str], query_for, envelope: Dict[str, Any], password: str) -> None:
    """Background task: run the same JSON stream into Mongo chunks.

    Jun 2027 hardening after the production "Backup failed" at 6/87 tables:
      * progress comes from the stream itself and is written at most every
        couple of seconds (it used to be one database write per emitted part);
      * the finished file is VERIFIED — chunk sequence, byte length and a
        SHA-256 taken while packing — before the job is called `ready`;
      * a failed or cancelled job deletes its own chunks immediately, so a
        bad attempt can never bloat the database or poison the next run.
    """
    import hashlib
    import time as _time
    from core.backup_crypto import Sealer

    buf = bytearray()
    seq = 0
    total_bytes = 0          # bytes of the LOCKED file as stored / downloaded
    digest = hashlib.sha256()
    progress: Dict[str, Any] = {"collections_done": 0, "docs_written": 0}
    last_push = 0.0

    async def _cancelled() -> bool:
        row = await db.backup_file_jobs.find_one({"id": job_id}, {"_id": 0, "status": 1})
        return (not row) or row.get("status") == "cancelled"

    async def _store(data: bytes) -> None:
        nonlocal seq, total_bytes
        from core.backup_engine import _TRANSIENT
        for attempt in range(5):
            try:
                # Deterministic _id: a retry after a timed-out-but-applied
                # write is a harmless duplicate-key, and no secondary index
                # is needed (production's job_id index never finished building).
                await db.backup_file_chunks.insert_one(
                    {"_id": f"{job_id}:{seq}", "job_id": job_id, "seq": seq, "data": data})
                break
            except DuplicateKeyError:
                break
            except _TRANSIENT:
                if attempt == 4:
                    raise
                await asyncio.sleep(2 ** attempt)
        digest.update(data)
        total_bytes += len(data)
        seq += 1

    async def _flush(final: bool = False) -> None:
        # Strictly greater than one chunk while packing, so the last sealed
        # segment (flagged final) always carries data.
        while len(buf) > _FILE_CHUNK_BYTES or (final and buf):
            # Checked per 4 MB chunk so Cancel stops the pack almost at once
            # instead of letting it keep writing for another progress tick.
            if await _cancelled():
                raise RuntimeError("cancelled by admin")
            take = min(len(buf), _FILE_CHUNK_BYTES)
            last = final and take == len(buf)
            sealed = await asyncio.to_thread(sealer.seal, bytes(buf[:take]), last)
            del buf[:take]
            await _store(sealed)

    try:
        # Nov 2026 — every file is password-locked (AES-256-GCM); the
        # password lives only in this task's memory and is never stored.
        sealer = await asyncio.to_thread(Sealer, password, {
            "backup_id": job_id, "scope": envelope.get("scope"), "created_at": envelope.get("exported_at")})
        password = ""
        await _store(sealer.preamble())
        async for part in _backup_json_bytes(names, query_for, envelope, progress):
            buf.extend(part)
            await _flush()
            now = _time.monotonic()
            if now - last_push >= _PROGRESS_EVERY_SECONDS:
                last_push = now
                await db.backup_file_jobs.update_one(
                    {"id": job_id},
                    {"$set": {
                        "bytes_written": total_bytes,
                        "collections_done": progress.get("collections_done", 0),
                        "docs_written": progress.get("docs_written", 0),
                        "current_collection": progress.get("collection"),
                        "progress_at": now_utc().isoformat(),
                    }},
                )
                if await _cancelled():
                    raise RuntimeError("cancelled by admin")
        await _flush(final=True)

        # ── Integrity check (VERIFYING) ─────────────────────────────────────
        await db.backup_file_jobs.update_one({"id": job_id}, {"$set": {"status": "verifying", "phase": "VERIFYING"}})
        chunks = await db.backup_file_chunks.count_documents({"job_id": job_id})
        if chunks != seq:
            raise RuntimeError(f"packed {seq} chunks but only {chunks} are stored")
        if total_bytes <= 0:
            raise RuntimeError("the packed file is empty")
        # Re-read every stored chunk: same bytes, same order, same SHA-256.
        check, n_seq, n_bytes = hashlib.sha256(), 0, 0
        async for ch in db.backup_file_chunks.find({"job_id": job_id}).sort("seq", 1):
            if ch["seq"] != n_seq:
                raise RuntimeError(f"chunk sequence broken at {n_seq}")
            check.update(ch["data"]); n_seq += 1; n_bytes += len(ch["data"])
        if check.hexdigest() != digest.hexdigest() or n_bytes != total_bytes:
            raise RuntimeError("stored file does not match the packed bytes (checksum)")
        manifest = progress.get("manifest") or {}
        result = manifest.get("result") or "INCOMPLETE"
        if envelope.get("scope") == "account" and result == "INCOMPLETE" and not progress.get("failed"):
            result = "SUCCESS"    # account scope: counts move with live data
        failed_cols = {n: e for n, e in (manifest.get("collections") or {}).items()
                       if e.get("category") == "required" and e.get("status") not in ("ok", "live")}

        await db.backup_file_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "result": result,
                "phase": result,
                "manifest": _json_safe(manifest),
                "collections_failed": sorted(failed_cols),
                "failure_details": {n: e.get("error") or e.get("status") for n, e in failed_cols.items()},
                "status": "ready" if result == "SUCCESS" else "incomplete",
                "finished_at": now_utc().isoformat(),
                "collections_done": len(names),
                "bytes_written": total_bytes,
                "docs_written": progress.get("docs_written", 0),
                "chunks": seq,
                "sha256": digest.hexdigest(),
                "counts": progress.get("counts") or {},
                "warnings": progress.get("warnings") or [],
                "current_collection": None,
                "verified": True,
            }},
        )
    except Exception as e:
        log.exception("backup pack %s failed", job_id)
        removed = 0
        try:
            removed = await _drop_job_chunks(job_id)
        except Exception:
            log.warning("could not clean up chunks for failed job %s", job_id)
        await db.backup_file_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "phase": "FAILED",
                "result": "FAILED",
                "status": "cancelled" if "cancelled" in str(e) else "failed",
                "error": str(e),
                "failed_on": progress.get("collection"),
                "chunks_discarded": removed,
                "finished_at": now_utc().isoformat(),
            }},
        )


PHOTO_COLLECTION = "product_image_files"
#: Raw image bytes per photo part (the locked file is ~1.35× this: base64 + JSON).
_PHOTO_PART_BYTES = 200 * 1024 * 1024


async def _release_chunks(job_ids: List[str]) -> None:
    try:
        await db.backup_file_chunks.delete_many({"job_id": {"$in": job_ids}})
    except Exception as e:
        log.warning("releasing old backup chunks failed: %s", e)


async def _photo_plan() -> Dict[str, Any]:
    """Split product photos into parts of ~400 MB by `_id` range."""
    coll = db[PHOTO_COLLECTION]
    try:
        st = await db.command("collstats", PHOTO_COLLECTION)
        total, avg, size = int(st.get("count") or 0), int(st.get("avgObjSize") or 150_000), int(st.get("size") or 0)
    except Exception:
        total, avg, size = await coll.estimated_document_count(), 150_000, 0
    per = max(50, _PHOTO_PART_BYTES // max(avg, 1))
    parts: List[Dict[str, Any]] = []
    k = 0
    while True:
        row = await coll.find({}, {"_id": 1}).sort("_id", 1).skip(k * per).limit(1).to_list(1)
        if not row:
            break
        parts.append({"part": k + 1, "from_id": row[0]["_id"], "to_id": None})
        if k:
            parts[k - 1]["to_id"] = row[0]["_id"]
        k += 1
    for p in parts:
        p["approx_count"] = per if p["to_id"] is not None else max(0, total - per * (len(parts) - 1))
        p["approx_mb"] = max(1, round(p["approx_count"] * avg * 1.37 / 1048576))
    return {"total": total, "per_part": per, "approx_mb_per_part": round(per * avg * 1.37 / 1048576),
            "size_mb": round(size / 1048576), "parts": parts}


@router.get("/admin/backup/photos/plan")
async def photo_backup_plan(_: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    plan = await _photo_plan()
    return {**plan, "parts": [{"part": p["part"], "approx_count": p["approx_count"], "approx_mb": p["approx_mb"]}
                              for p in plan["parts"]]}


@router.post("/admin/backup/file/prepare")
async def prepare_backup_file(
    payload: Dict[str, Any] = Body(default={}),
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Start packing a backup file on the server. Returns a job id the app
    polls; the finished file downloads in seconds. Works even if the app is
    closed while packing."""
    from core.backup_crypto import check_password
    try:
        password = check_password(payload.get("password") or "")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    scope = (payload.get("scope") or "app").lower()
    user_id = payload.get("user_id")
    if scope == "account":
        if not user_id:
            raise HTTPException(status_code=400, detail="user_id required for an account backup")
        u = await _scope_target(user_id)
        email = (u.get("email") or "").lower() or None
        names = await _exportable_collections(False)
        query_for = lambda n: scope_query(user_id, email, n)
        envelope = {
            "format": APP_EXPORT_FORMAT, "version": 1, "scope": "account",
            "account": {"id": u["id"], "email": u.get("email"), "name": u.get("name")},
            "exported_at": now_utc().isoformat(),
        }
        filename = f"slangcart-account-backup-{(u.get('email') or user_id).replace('@', '-at-')}-{now_utc().strftime('%Y%m%d-%H%M')}.slcbak"
    elif scope == "photos":
        plan = await _photo_plan()
        part = int(payload.get("part") or 0)
        if not 1 <= part <= len(plan["parts"]):
            raise HTTPException(status_code=400, detail=f"part must be 1–{len(plan['parts'])}")
        rng = plan["parts"][part - 1]
        idq: Dict[str, Any] = {"$gte": rng["from_id"]}
        if rng.get("to_id") is not None:
            idq["$lt"] = rng["to_id"]
        names = [PHOTO_COLLECTION]
        query_for = lambda _n: {"_id": idq}
        envelope = {
            "format": APP_EXPORT_FORMAT, "version": 1, "scope": "photos",
            "part": part, "parts_total": len(plan["parts"]),
            "exported_at": now_utc().isoformat(),
        }
        filename = f"slangcart-photos-part{part}of{len(plan['parts'])}-{now_utc().strftime('%Y%m%d-%H%M')}.slcbak"
    else:
        # Product photos (raw image bytes, ~8 GB live) go to separate Photo
        # backup parts — inlining them is what made the live file 8.3 GB and
        # pushed the database into timeouts.
        names = [n for n in await _exportable_collections(bool(payload.get("include_reference")))
                 if n != PHOTO_COLLECTION]
        query_for = lambda _n: {}
        envelope = {
            "format": APP_EXPORT_FORMAT, "version": 1, "scope": "app",
            "exported_at": now_utc().isoformat(),
            "include_reference": bool(payload.get("include_reference")),
        }
        filename = f"slangcart-full-backup-{now_utc().strftime('%Y%m%d-%H%M')}.slcbak"

    # Retention: prepared files are a cache, not history — drop anything old,
    # and ALWAYS free the bytes (Jun 2027: these used to be kept behind an
    # `expired` flag, which is how production ended up with gigabytes of old
    # backup chunks).
    # Photo parts are big: only one prepared photo part is kept at a time.
    cutoff = (now_utc() - timedelta(hours=_PREPARED_TTL_HOURS)).isoformat()
    ors: List[Dict[str, Any]] = [{"created_at": {"$lt": cutoff}}, {"status": {"$in": ["failed", "cancelled"]}}]
    if scope == "photos":
        ors.append({"scope": "photos", "status": {"$ne": "packing"}})
    old = await db.backup_file_jobs.find({"$or": ors}, {"_id": 0, "id": 1}).to_list(500)
    if old:
        old_ids = [o["id"] for o in old]
        await db.backup_file_jobs.delete_many({"id": {"$in": old_ids}})
        # Freeing gigabytes inline made the first tap time out with a 500 —
        # the bytes are now released in the background.
        asyncio.create_task(_release_chunks(old_ids))

    # One pack at a time. Two concurrent full packs on a large database is
    # exactly the 100% CPU / 100% memory picture from the Reset Centre.
    busy = await db.backup_file_jobs.find_one(
        {"status": "packing", "expired": {"$ne": True}},
        {"_id": 0, "id": 1, "created_at": 1, "progress_at": 1},
    )
    if busy:
        # A pod restart mid-pack used to leave a "packing" row behind that
        # blocked every future backup. A job that has not moved for five
        # minutes is dead — clear it and carry on.
        moved = busy.get("progress_at") or busy.get("created_at") or ""
        if moved > (now_utc() - timedelta(minutes=5)).isoformat():
            raise HTTPException(
                status_code=409,
                detail="A backup is already being packed. Wait for it to finish or cancel it first.",
            )
        await db.backup_file_jobs.update_one(
            {"id": busy["id"]},
            {"$set": {"status": "failed", "error": "packing stopped unexpectedly (server restart)"}},
        )
        asyncio.create_task(_drop_job_chunks(busy["id"]))

    job_id = str(uuid.uuid4())
    envelope["backup_id"] = job_id
    await _backup_audit("backup.started", admin, job_id, {"scope": scope, "collections": len(names)})
    await db.backup_file_jobs.insert_one({
        "id": job_id,
        "status": "packing",
        "phase": "RUNNING",
        "scope": scope,
        "filename": filename,
        "collections_total": len(names),
        "collections_done": 0,
        "bytes_written": 0,
        "created_by": admin["id"],
        "created_at": now_utc().isoformat(),
        "locked": True,
    })
    asyncio.create_task(_pack_backup_file(job_id, names, query_for, envelope, password))
    return {"job_id": job_id, "status": "packing", "collections_total": len(names)}


@router.get("/admin/backup/file/jobs/{job_id}")
async def backup_file_job_status(
    job_id: str,
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    job = await db.backup_file_jobs.find_one({"id": job_id, "expired": {"$ne": True}}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="No such backup job")
    if job.get("status") in ("packing", "verifying"):
        moved = job.get("progress_at") or job.get("created_at") or ""
        if moved < (now_utc() - timedelta(minutes=5)).isoformat():
            # The server restarted mid-pack (the task died with the process).
            await db.backup_file_jobs.update_one({"id": job_id}, {"$set": {
                "status": "failed", "phase": "FAILED", "result": "FAILED",
                "error": "packing stopped unexpectedly (server restart) — start a new backup"}})
            await _drop_job_chunks(job_id)
            job = await db.backup_file_jobs.find_one({"id": job_id}, {"_id": 0})
    job.pop("manifest", None)          # large; served by /manifest
    return job


@router.get("/admin/backup/file/jobs/{job_id}/manifest")
async def backup_file_job_manifest(
    job_id: str,
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    job = await db.backup_file_jobs.find_one({"id": job_id}, {"_id": 0, "manifest": 1, "result": 1, "sha256": 1})
    if not job:
        raise HTTPException(status_code=404, detail="No such backup job")
    return job


@router.get("/admin/backup/history")
async def backup_history(_: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    jobs = await db.backup_file_jobs.find({}, {"_id": 0, "manifest": 0}).sort("created_at", -1).to_list(20)
    audit = await db.backup_audit.find({}, {"_id": 0}).sort("at", -1).to_list(50)
    return {"jobs": jobs, "audit": audit}


async def _backup_audit(event: str, actor: Dict[str, Any], job_id: Optional[str], details: Dict[str, Any]) -> None:
    """Hash-chained (tamper-evident) audit row: each row stores the SHA-256 of
    the previous row, so deleting or editing one breaks the chain."""
    import hashlib as _hl
    from pymongo.errors import DuplicateKeyError
    try:
        await db.backup_audit.create_index(
            "seq", unique=True, name="seq_chain", partialFilterExpression={"seq": {"$exists": True}})
    except Exception as e:                       # never let the audit index sink a backup
        log.warning("backup audit index: %s", e)
    for _ in range(20):        # unique seq serialises concurrent writers
        last = await db.backup_audit.find_one({}, {"_id": 0, "seq": 1, "hash": 1}, sort=[("seq", -1)])
        row = {"seq": int((last or {}).get("seq", 0)) + 1, "event": event, "actor_id": actor.get("id"),
               "job_id": job_id, "details": details, "at": now_utc().isoformat(),
               "prev_hash": (last or {}).get("hash") or ""}
        row["hash"] = _hl.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()
        try:
            await db.backup_audit.insert_one(dict(row))
            return
        except DuplicateKeyError:
            await asyncio.sleep(0.05)
        except Exception as e:
            log.error("backup audit row not written (%s): %s", event, e)
            return
    log.error("backup audit row not written: %s", event)


@router.post("/admin/backup/file/jobs/{job_id}/cancel")
async def cancel_backup_file_job(
    job_id: str,
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Stop a pack that is taking too long and free its bytes straight away."""
    job = await db.backup_file_jobs.find_one({"id": job_id}, {"_id": 0, "status": 1})
    if not job:
        raise HTTPException(status_code=404, detail="No such backup job")
    await db.backup_file_jobs.update_one(
        {"id": job_id},
        {"$set": {"status": "cancelled", "finished_at": now_utc().isoformat()}},
    )
    asyncio.create_task(_drop_job_chunks(job_id))
    return {"ok": True, "status": "cancelled"}


@router.delete("/admin/backup/file/cache")
async def purge_backup_file_cache(
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Delete every prepared backup file still held in the database.

    Prepared files are a download cache, never history: the business data they
    contain is the live database itself. Production had accumulated gigabytes
    of them, which is what broke new backups.
    """
    # Nov 2026 — the bytes (gigabytes on production) are freed in the
    # background in small batches; deleting them inline returned a 500.
    from core import space_reclaim
    if not await space_reclaim.indexed("backup_file_chunks"):
        raise HTTPException(status_code=409, detail="Backup storage needs a one-time reset first: "
                            "Admin → Data backups → Snapshots → Free backup storage.")
    running = await space_reclaim.active("backup_files")
    if running:
        return {"ok": True, "started": True, "reclaim_id": running["id"], "already_running": True}
    jobs = await db.backup_file_jobs.find({"status": {"$ne": "packing"}}, {"_id": 0, "id": 1}).to_list(5000)
    ids = [j["id"] for j in jobs]
    if ids:
        await db.backup_file_jobs.delete_many({"id": {"$in": ids}})
    live = {j["id"] async for j in db.backup_file_jobs.find({}, {"_id": 0, "id": 1})}
    # distinct on the indexed job_id is an index-only scan
    targets = [("backup_file_chunks", {"job_id": j})
               for j in await db.backup_file_chunks.distinct("job_id") if j not in live]
    rid = await space_reclaim.start("backup_files", targets)
    return {"ok": True, "started": True, "reclaim_id": rid, "jobs_removed": len(ids), "files_to_free": len(targets)}


@router.get("/admin/space-reclaim/{rid}")
async def space_reclaim_status(rid: str, _: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    from core import space_reclaim
    row = await space_reclaim.status(rid)
    if not row:
        raise HTTPException(status_code=404, detail="No such clean-up")
    return row


@router.get("/admin/backup/file/jobs/{job_id}/download")
async def download_prepared_backup(
    job_id: str,
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Stream the finished file from its Mongo chunks — fast, because the
    packing already happened."""
    job = await db.backup_file_jobs.find_one({"id": job_id, "expired": {"$ne": True}})
    if not job:
        raise HTTPException(status_code=404, detail="No such backup job")
    if job.get("status") not in ("ready", "incomplete"):
        raise HTTPException(status_code=409, detail=f"Still packing ({job.get('status')})")
    await _backup_audit("backup.downloaded", admin, job_id, {"result": job.get("result")})

    async def _chunks() -> AsyncIterator[bytes]:
        async for ch in db.backup_file_chunks.find({"job_id": job_id, "expired": {"$ne": True}}).sort("seq", 1):
            yield bytes(ch["data"])

    headers = _attachment(job.get("filename") or f"slangcart-backup-{job_id}.slcbak")
    if job.get("sha256"):
        # Lets the admin (or a script) prove the saved file is byte-identical
        # to what the server packed.
        headers["X-Backup-Sha256"] = str(job["sha256"])
    if job.get("bytes_written"):
        headers["Content-Length"] = str(int(job["bytes_written"]))

    return StreamingResponse(_chunks(), media_type="application/octet-stream", headers=headers)


@router.post("/admin/backup/restore")
async def admin_backup_restore(_: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    """Nov 2026 — retired: restores now go through /admin/backup/restore-file/*,
    which only accepts password-locked files and decrypts them on the server."""
    raise HTTPException(status_code=410, detail="Only password-locked backup files can be restored. Update the app.")


async def _restore_page(collection: str, docs: List[Any], mode: str, first_chunk: bool,
                        admin: Dict[str, Any], wipe_filter: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Replay one page of one collection (a data replay — no commission,
    payout or notification logic runs; money is restored exactly as filed)."""
    if not collection or collection in NEVER_EXPORT:
        raise ValueError(f"{collection or 'unnamed'} cannot be restored")

    # Read the live Danger PIN BEFORE anything is deleted — a `wipe` of
    # `settings` empties the very row it lives in.
    live_pin = await get_danger_pin_hash() if collection == "settings" else None

    # Same for the acting admin's sessions: restoring `users` would otherwise
    # roll back `active_session_ids` and log the admin out mid-restore.
    live_sessions: Optional[Dict[str, Any]] = None
    if collection == "users":
        live_sessions = await db.users.find_one(
            {"id": admin["id"]},
            {"_id": 0, "active_session_ids": 1, "active_session_id": 1},
        )

    wiped = 0
    if mode == "wipe" and first_chunk:
        res = await db[collection].delete_many(wipe_filter or {})
        wiped = res.deleted_count

    # Jun 2026 — revive what the export encoded: real ObjectIds and real image
    # bytes.  `_id` is KEPT (it is the key behind `/api/img/<key>`), so a
    # restore can upsert on it and bring the permanent image store back.
    cleaned = [_json_revive(d) for d in docs if isinstance(d, dict)]

    if collection == "users":
        # The file's session data must not clobber whoever is logged in now.
        for d in cleaned:
            d.pop("active_session_ids", None)
            d.pop("active_session_id", None)

    # The Danger PIN lives in `settings`, and the admin had to type it to get
    # here. Restoring a file from another deployment (or one taken before the
    # PIN was changed) used to overwrite the live hash, so the VERY NEXT
    # collection came back 401 "Invalid Danger PIN" — the client walks
    # collections alphabetically and stops on the first error, which meant
    # `users`, `transactions`, `wallet_topups`, `withdrawals` and everything
    # else after `settings` was never restored, and the admin was locked out
    # of their own PIN. The live PIN is therefore always kept.
    if collection == "settings":
        for d in cleaned:
            d.pop("danger_pin_hash", None)

    # ── Jun 2026 — Permanent images on restore ────────────────────────────
    # A Shopify-CSV→JSON file carries `image_url` plus a whole `images`
    # array of Shopify-CDN links (sometimes as objects with an `Image
    # Position`).  Those links are not ours and stop resolving, so every
    # one is downloaded into permanent storage here, in file order, with
    # duplicates removed.  Prices, stock, descriptions, variants, GST and
    # categories are never touched.
    #
    # A chunk of 25 products can carry 300+ photos, which would blow past
    # the 60 s edge timeout.  So each chunk gets a TIME BUDGET: whatever is
    # downloaded inline is reported immediately, and anything left over is
    # marked `pending` and handed to the background repair worker — it is
    # never reported as restored and never silently dropped.
    image_report: Dict[str, Any] = {"imported": 0, "reused": 0, "failed": 0, "failures": [], "deferred": 0}
    if collection == "products" and cleaned:
        import time as _time
        from core.image_store import merge_reports, normalize_gallery, persist_product_images
        deadline = _time.monotonic() + RESTORE_IMAGE_BUDGET_SECONDS
        for d in cleaned:
            # Shape-normalise ALWAYS (cheap, no network): flattens Shopify
            # image objects, honours `Image Position`, drops duplicates.
            if "images" in d:
                d["images"] = normalize_gallery(d.get("images"))
            if _time.monotonic() > deadline:
                d["image_import_status"] = "pending"
                image_report["deferred"] += 1
                continue
            try:
                rep = await persist_product_images(d)
            except Exception as exc:          # never abort a restore on images
                log.warning("restore image persist failed for %s: %s", d.get("id"), exc)
                d["image_import_status"] = "pending"
                image_report["deferred"] += 1
                continue
            for f in rep.get("failures", []):
                f.setdefault("product", d.get("name") or d.get("id"))
            merge_reports(image_report, rep)

    inserted = 0
    upserted = 0
    replayed = 0
    if cleaned:
        if mode == "wipe":
            # A client that retries a chunk (flaky mobile upload) used to hit a
            # duplicate `_id` and get a 500 now that `_id` is restored. Upsert
            # on `_id` so a retry is simply a no-op.
            keyed = [d for d in cleaned if d.get("_id") is not None]
            plain = [d for d in cleaned if d.get("_id") is None]
            if keyed:
                r = await db[collection].bulk_write(
                    [ReplaceOne({"_id": d["_id"]}, d, upsert=True) for d in keyed],
                    ordered=False,
                )
                inserted += (r.upserted_count or 0)
                # A retried chunk matches rows already restored — counting
                # those again over-reported the restore summary.
                replayed += (r.matched_count or 0)
            if plain:
                await db[collection].insert_many(plain)
                inserted += len(plain)
        else:
            ops = []
            plain = []
            for d in cleaned:
                if d.get("id"):
                    # Mongo refuses to change an existing document's `_id`
                    # (error 66), so a row already present under a different
                    # `_id` made the whole restore 500 — and since the client
                    # walks collections in order, everything after `settings`
                    # was never restored. Match on `id`, leave `_id` alone.
                    body = {k: v for k, v in d.items() if k != "_id"}
                    ops.append(ReplaceOne({"id": d["id"]}, body, upsert=True))
                elif d.get("_id") is not None:
                    # Jun 2026 — collections with no `id` field (short_ids,
                    # image_assets, payout_keys, product_image_files…) used to
                    # be blind-inserted, so a second merge duplicated them or
                    # tripped a unique index.  `_id` is unique by definition.
                    ops.append(ReplaceOne({"_id": d["_id"]}, d, upsert=True))
                else:
                    plain.append(d)
            if ops:
                r = await db[collection].bulk_write(ops, ordered=False)
                # `modified_count` is 0 when the document is byte-identical, which
                # made a re-restore look like it had done nothing. Count matches.
                upserted = (r.upserted_count or 0) + (r.matched_count or 0)
            if plain:
                await db[collection].insert_many(plain)
                inserted = len(plain)

    if collection == "products":
        try:
            from routes.products_public import bust_products_public_caches
            bust_products_public_caches()
        except Exception:
            pass
        # Anything we ran out of time for is picked up by the background
        # repair worker, so the catalogue converges on permanent images
        # without the admin having to do anything.
        if image_report.get("deferred"):
            try:
                import asyncio as _aio
                from routes.product_images_repair import start_background_repair
                _aio.create_task(start_background_repair(delay=5.0))
            except Exception:
                pass

    if collection == "settings" and live_pin:
        # Put the admin's own PIN back whatever the file contained, so the
        # next collection in the walk still authenticates.
        await db.settings.update_one(
            {"id": "global"}, {"$set": {"danger_pin_hash": live_pin}}, upsert=True,
        )

    if collection == "users" and live_sessions:
        # Re-attach the acting admin's live sessions — ReplaceOne/wipe would
        # otherwise leave them logged out of the very restore they're running.
        await db.users.update_one(
            {"id": admin["id"]},
            {"$set": {
                "active_session_ids": live_sessions.get("active_session_ids") or [],
                "active_session_id": live_sessions.get("active_session_id"),
            }},
        )

    await db.audit_logs.insert_one({
        "id": str(uuid.uuid4()),
        "actor_id": admin.get("id"),
        "actor_email": admin.get("email"),
        "action": "backup.restore_file",
        "entity": "collection",
        "entity_id": collection,
        "details": {"mode": mode, "docs": len(cleaned), "wiped": wiped},
        "timestamp": now_utc().isoformat(),
    })
    return {
        "ok": True, "collection": collection, "mode": mode,
        "wiped": wiped, "inserted": inserted, "upserted": upserted,
        # Rows a retried chunk found already restored — counted separately so
        # the summary doesn't claim them as freshly inserted.
        "replayed": replayed,
        # Separate image success / failure counts so the restore report can
        # show exactly which photos did not come across and why.
        "images_imported": image_report["imported"],
        "images_reused": image_report["reused"],
        "images_failed": image_report["failed"],
        "images_deferred": image_report.get("deferred", 0),
        "image_failures": image_report["failures"][:25],
    }


# ══════════════════ 4F — RESTORE A PASSWORD-LOCKED FILE ══════════════════
#
# Nov 2026 — owner's choice: only locked files can be restored. The phone
# uploads the locked file in small pieces, the server checks the password and
# the whole file (every segment is authenticated, so tampering or a cut-short
# file is refused), shows a preview, and only then replays it. Decrypted data
# exists only in a temporary file for the duration of a check/apply.

_RESTORE_PIECE = 2 * 1024 * 1024
_RESTORE_MAX_FILE = 8 * 1024 * 1024 * 1024
_HEAVY_RESTORE = {"products", "products_master_cache", "chat_messages", "offline_sales", "product_image_files"}


_MAX_WRONG_PASSWORDS = 5
#: A check/apply that hasn't reported progress for this long died with the server.
_RESTORE_STALE_MINUTES = 20


async def _drop_restore_upload(upload_id: str, error: str) -> None:
    await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {"status": "failed", "error": error}})
    await db.backup_restore_chunks.delete_many({"upload_id": upload_id})


async def _expire_stale_restores() -> None:
    cutoff = (now_utc() - timedelta(minutes=_RESTORE_STALE_MINUTES)).isoformat()
    async for j in db.backup_restore_jobs.find(
            {"status": {"$in": ["checking", "applying"]}, "progress_at": {"$lt": cutoff}}, {"_id": 0, "id": 1, "status": 1}):
        await _drop_restore_upload(j["id"], f"{j['status']} stopped unexpectedly (server restart) — upload the file again")


async def _restore_job(upload_id: str) -> Dict[str, Any]:
    await _expire_stale_restores()
    job = await db.backup_restore_jobs.find_one({"id": upload_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="No such restore upload")
    return job


async def _assemble(upload_id: str) -> str:
    """Write the uploaded (still locked) pieces to a temp file."""
    import tempfile
    fd, path = tempfile.mkstemp(prefix="slc-restore-", suffix=".slcbak")
    with os.fdopen(fd, "wb") as f:
        async for ch in db.backup_restore_chunks.find({"upload_id": upload_id}).sort("seq", 1):
            f.write(ch["data"])
    return path


def _file_iter(path: str):
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                return
            yield b


def _decrypt_to_temp(locked: str, password: str) -> str:
    """Decrypt the whole file (verifies every segment). Returns plaintext path."""
    import tempfile
    from core.backup_crypto import open_stream
    _, plain = open_stream(_file_iter(locked), password)
    fd, path = tempfile.mkstemp(prefix="slc-plain-", suffix=".json")
    try:
        with os.fdopen(fd, "wb") as f:
            for b in plain:
                f.write(b)
    except Exception:
        _rm(path)
        raise
    return path


def _rm(*paths: Optional[str]) -> None:
    for p in paths:
        if p:
            try:
                os.remove(p)
            except OSError:
                pass


def _preview(plain_path: str) -> Dict[str, Any]:
    import ijson
    out: Dict[str, Any] = {"account": {}}
    counts: Dict[str, int] = {}
    cur = None
    with open(plain_path, "rb") as f:
        for prefix, event, value in ijson.parse(f):
            if prefix in ("format", "scope", "exported_at", "backup_id") and event == "string":
                out[prefix] = value
            elif prefix.startswith("account.") and event == "string" and prefix.count(".") == 1:
                out["account"][prefix[8:]] = value
            elif prefix == "manifest.result" and event == "string":
                out["result"] = value
            elif prefix == "collections" and event == "map_key":
                counts[value] = 0
                cur = f"collections.{value}.item"
            elif event == "start_map" and prefix == cur:
                counts[prefix[12:-5]] += 1
    if out.get("format") != APP_EXPORT_FORMAT:
        raise ValueError("This isn't a Slangcart backup file")
    out["collections"] = [{"name": n, "count": c} for n, c in sorted(counts.items())]
    out["total_documents"] = sum(counts.values())
    return out


RESTORE_BATCH = 500


def iter_collection_batches(plain_path: str, batch: int = RESTORE_BATCH):
    """Stream a backup file as (collection, rows, first, last) batches.

    Nov 2026 — replaces `ijson.kvitems`, which built each WHOLE collection as
    one Python list before restoring it (a large chat or product table could
    take hundreds of MB). Now at most `batch` rows are in memory at a time.
    `first` marks the first batch of a collection, `last` its final one (which
    may be empty)."""
    import ijson
    from ijson.common import ObjectBuilder
    name: Optional[str] = None
    rows: List[Any] = []
    first = True
    builder = None
    depth = 0
    with open(plain_path, "rb") as f:
        for prefix, event, value in ijson.parse(f, use_float=True):
            if builder is not None:
                builder.event(event, value)
                if event in ("start_map", "start_array"):
                    depth += 1
                elif event in ("end_map", "end_array"):
                    depth -= 1
                    if depth == 0:
                        rows.append(builder.value)
                        builder = None
                        if len(rows) >= batch:
                            yield name, rows, first, False
                            rows, first = [], False
                continue
            if prefix == "collections" and event in ("map_key", "end_map"):
                if name is not None:
                    yield name, rows, first, True
                name, rows, first = (value if event == "map_key" else None), [], True
                continue
            if name is not None and prefix == f"collections.{name}.item" and event in ("start_map", "start_array"):
                builder = ObjectBuilder()
                builder.event(event, value)
                depth = 1


@router.post("/admin/backup/restore-file/start")
async def restore_file_start(
    payload: Dict[str, Any] = Body(...),
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    size = int(payload.get("size") or 0)
    if size <= 0 or size > _RESTORE_MAX_FILE:
        raise HTTPException(status_code=400, detail="Invalid file size")
    cutoff = (now_utc() - timedelta(hours=_PREPARED_TTL_HOURS)).isoformat()
    old = [j["id"] async for j in db.backup_restore_jobs.find(
        {"created_at": {"$lt": cutoff}, "status": {"$ne": "applying"}}, {"_id": 0, "id": 1})]
    if old:
        await db.backup_restore_chunks.delete_many({"upload_id": {"$in": old}})
        await db.backup_restore_jobs.delete_many({"id": {"$in": old}})
    upload_id = str(uuid.uuid4())
    await db.backup_restore_jobs.insert_one({
        "id": upload_id, "status": "uploading", "size": size, "received": 0,
        "created_by": admin["id"], "created_at": now_utc().isoformat()})
    return {"upload_id": upload_id, "piece_bytes": _RESTORE_PIECE}


@router.post("/admin/backup/restore-file/{upload_id}/chunk")
async def restore_file_chunk(
    upload_id: str,
    payload: Dict[str, Any] = Body(...),
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    from core.backup_crypto import MAGIC
    job = await _restore_job(upload_id)
    if job["status"] != "uploading":
        raise HTTPException(status_code=409, detail="This upload is already finished")
    seq = int(payload.get("seq", -1))
    try:
        data = base64.b64decode(payload.get("data") or "", validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Bad piece encoding")
    if seq < 0 or not data or len(data) > _RESTORE_PIECE:
        raise HTTPException(status_code=400, detail="Bad piece")
    if seq == 0 and not data.startswith(MAGIC):
        await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {"status": "failed",
            "error": "not a locked backup"}})
        raise HTTPException(status_code=422, detail="This is not a password-locked Slangcart backup. "
                            "Only locked backups (.slcbak) can be restored.")
    await db.backup_restore_chunks.replace_one(
        {"_id": f"{upload_id}:{seq}"},
        {"upload_id": upload_id, "seq": seq, "data": data, "len": len(data)}, upsert=True)
    return {"ok": True, "seq": seq}


@router.post("/admin/backup/restore-file/{upload_id}/check")
async def restore_file_check(
    upload_id: str,
    payload: Dict[str, Any] = Body(...),
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Check the password at once, then verify + preview the whole file in
    the background (status → checked, with per-table counts)."""
    from core.backup_crypto import BadFile, WrongPassword, open_stream
    job = await _restore_job(upload_id)
    if job["status"] not in ("uploading", "checked", "check_failed"):
        raise HTTPException(status_code=409, detail=f"Upload is {job['status']}")
    rows = await db.backup_restore_chunks.find({"upload_id": upload_id}, {"_id": 0, "seq": 1, "len": 1}).sort("seq", 1).to_list(None)
    if [r["seq"] for r in rows] != list(range(len(rows))) or sum(r["len"] for r in rows) != job["size"]:
        raise HTTPException(status_code=400, detail="The upload is incomplete — some pieces are missing. Try again.")
    # WEB-V2-003 — "Keep today's categories & legal pages" (default ON): those
    # collections are not touched by the restore, and in Wipe mode the photo
    # files they use are not wiped either.
    keep_current = payload.get("keep_current", True) is not False
    from core.reset_engine import CATEGORY_LEGAL_KEEP, category_image_keys
    keep_colls = set(CATEGORY_LEGAL_KEEP) if keep_current else set()
    keep_keys = await category_image_keys() if keep_current else []
    password = str(payload.get("password") or "")
    locked = await _assemble(upload_id)
    try:
        await asyncio.to_thread(lambda: open_stream(_file_iter(locked), password))
    except WrongPassword:
        _rm(locked)
        await _backup_audit("restore.wrong_password", admin, upload_id, {})
        tries = int(job.get("wrong_passwords") or 0) + 1
        if tries >= _MAX_WRONG_PASSWORDS:
            await _drop_restore_upload(upload_id, "too many wrong passwords — upload the file again")
            raise HTTPException(status_code=429, detail="Too many wrong passwords. Upload the file again to retry.")
        await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {"wrong_passwords": tries}})
        raise HTTPException(status_code=401, detail=f"Wrong backup password ({_MAX_WRONG_PASSWORDS - tries} tries left)")
    except BadFile as e:
        _rm(locked)
        await _drop_restore_upload(upload_id, str(e))
        raise HTTPException(status_code=422, detail=str(e))
    await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {
        "status": "checking", "error": None, "progress_at": now_utc().isoformat()}})

    async def _run() -> None:
        plain = None
        try:
            plain = await asyncio.to_thread(_decrypt_to_temp, locked, password)
            prev = await asyncio.to_thread(_preview, plain)
            await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {"status": "checked", "preview": prev}})
        except Exception as e:
            await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {
                "status": "check_failed", "error": str(e) or type(e).__name__}})
        finally:
            _rm(locked, plain)
    asyncio.create_task(_run())
    return {"ok": True, "status": "checking"}


@router.get("/admin/backup/restore-file/{upload_id}")
async def restore_file_status(upload_id: str, _: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    return await _restore_job(upload_id)


@router.post("/admin/backup/restore-file/{upload_id}/apply")
async def restore_file_apply(
    upload_id: str,
    payload: Dict[str, Any] = Body(...),
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    from core.backup_crypto import BadFile, WrongPassword, open_stream
    job = await _restore_job(upload_id)
    if job["status"] != "checked":
        raise HTTPException(status_code=409, detail="Check the file with its password first")
    mode = (payload.get("mode") or "merge").lower()
    if mode not in ("merge", "wipe"):
        raise HTTPException(status_code=400, detail="mode must be 'merge' or 'wipe'")
    if not await get_danger_pin_hash():
        raise HTTPException(status_code=400, detail="Danger PIN not set. Set it in Admin → Admin access.")
    if not await verify_danger_pin(str(payload.get("danger_pin") or "")):
        raise HTTPException(status_code=401, detail="Invalid Danger PIN")
    if await db.backup_restore_jobs.find_one({"status": "applying"}, {"_id": 1}):
        raise HTTPException(status_code=409, detail="Another restore is running")
    account = (job.get("preview") or {}).get("scope") in ("account", "photos")
    if account:
        mode = "merge"              # never wipe whole tables from one account's / one photo part's file
    # WEB-V2-003 — "Keep today's categories & legal pages" (default ON): those
    # collections are not touched by the restore, and in Wipe mode the photo
    # files they use are not wiped either.
    keep_current = payload.get("keep_current", True) is not False
    from core.reset_engine import CATEGORY_LEGAL_KEEP, category_image_keys
    keep_colls = set(CATEGORY_LEGAL_KEEP) if keep_current else set()
    keep_keys = await category_image_keys() if keep_current else []
    password = str(payload.get("password") or "")
    locked = await _assemble(upload_id)
    try:
        await asyncio.to_thread(lambda: open_stream(_file_iter(locked), password))
    except (WrongPassword, BadFile) as e:
        _rm(locked)
        raise HTTPException(status_code=401 if isinstance(e, WrongPassword) else 422, detail=str(e))
    await db.backup_restore_jobs.update_one({"id": upload_id, "status": "checked"}, {"$set": {
        "status": "applying", "mode": mode, "keep_current": keep_current, "applied_by": admin["id"], "started_at": now_utc().isoformat(),
        "progress_at": now_utc().isoformat(),
        "progress": {"collections_done": 0, "docs": 0}}})
    await _backup_audit("restore.started", admin, upload_id, {"mode": mode, "scope": "account" if account else "app",
                                                               "keep_current": keep_current})

    def _wipe_filter(coll: str) -> Optional[Dict[str, Any]]:
        if keep_keys and coll == "product_image_files":
            return {"_id": {"$nin": keep_keys}}
        if keep_keys and coll == "image_library":
            return {"key": {"$nin": keep_keys}}
        return None

    async def _run() -> None:
        plain = None
        summary: Dict[str, Any] = {}
        failed: Dict[str, str] = {}
        try:
            plain = await asyncio.to_thread(_decrypt_to_temp, locked, password)
            it = iter_collection_batches(plain)
            done = docs_total = 0
            while True:
                nxt = await asyncio.to_thread(next, it, None)
                if nxt is None:
                    break
                name, rows, first, last = nxt
                if first:
                    summary[name] = 0
                if name in keep_colls:          # today's version kept on purpose
                    summary[name] = "kept current"
                    del rows
                    if last:
                        done += 1
                    continue
                if name not in failed:
                    try:
                        if first and last and not rows:
                            if mode == "wipe":
                                await _restore_page(name, [], "wipe", True, admin, _wipe_filter(name))
                        else:
                            step = 25 if name in _HEAVY_RESTORE else 200
                            for i in range(0, len(rows), step):
                                r = await _restore_page(name, rows[i:i + step], mode, first and i == 0, admin, _wipe_filter(name))
                                summary[name] += (r.get("inserted") or 0) + (r.get("upserted") or 0) + (r.get("replayed") or 0)
                            docs_total += len(rows)
                    except Exception as e:
                        log.exception("restore %s failed on %s", upload_id, name)
                        failed[name] = f"{type(e).__name__}: {str(e)[:200]}"
                del rows
                if last:
                    done += 1
                await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {
                    "progress": {"collections_done": done, "docs": docs_total, "collection": name},
                    "progress_at": now_utc().isoformat()}})
            status = "done" if not failed else "done_with_errors"
            await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {
                "status": status, "summary": summary, "failed": failed, "finished_at": now_utc().isoformat()}})
            await _backup_audit("restore.finished", admin, upload_id, {"status": status, "failed": sorted(failed)})
        except Exception as e:
            await db.backup_restore_jobs.update_one({"id": upload_id}, {"$set": {
                "status": "failed", "error": str(e) or type(e).__name__, "summary": summary,
                "failed": failed, "finished_at": now_utc().isoformat()}})
            await _backup_audit("restore.failed", admin, upload_id, {"error": str(e)[:200]})
        finally:
            _rm(locked, plain)
            await db.backup_restore_chunks.delete_many({"upload_id": upload_id})
    asyncio.create_task(_run())
    return {"ok": True, "status": "applying", "mode": mode}
