"""Photo recovery (Nov 2026) — bring back product photos whose stored files
are missing (e.g. a catalogue restored from a data file without its photo
pack), WITHOUT touching anything else.

Where a lost photo can come from:
  * `image_assets` remembers the ORIGINAL source link of every photo we ever
    downloaded (source_url → /api/img/<key>). Re-downloading it reproduces the
    file; when the bytes hash to the same key, no product is changed at all.
  * A photo backup pack (.slcbak "photos" parts) restores files by key through
    the existing Reset Centre restore — nothing here is needed for that.

Flow (super_admin only): scan (read-only) → run (password re-entry, background,
bounded concurrency, resumable) → optional rollback of any product reference
that had to change. Only `product_image_files` / `image_assets` are written,
plus product image fields when a re-downloaded photo got a different key.
"""
from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException

from core.db import db
from core.image_store import FILES, REF_PREFIX, canonical_ref, persist_external_image
from core.security import require_admin_role
from core.utils import now_utc
from routes.backup import _backup_audit

router = APIRouter()
_KEY = re.compile(r"^/api/img/([0-9a-f]{40}\.[a-z0-9]{2,5})$")
_tasks: Dict[str, asyncio.Task] = {}
_DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")


def _clean_domain(d: Any) -> Optional[str]:
    d = str(d or "").strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if not d:
        return None
    if not _DOMAIN.match(d) or d.endswith((".local", ".internal", "localhost")):
        raise HTTPException(status_code=400, detail="Enter the shop's web address, e.g. mystore.myshopify.com")
    return d


async def _shopify_images(domain: str, handle: str) -> List[str]:
    """Original photo links of one product from the store's public product JSON."""
    import httpx
    if not re.fullmatch(r"[a-z0-9][a-z0-9\-]{0,250}", handle or ""):
        return []
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as c:
            r = await c.get(f"https://{domain}/products/{handle}.json", headers={"Accept": "application/json"})
        if r.status_code != 200:
            return []
        imgs = sorted((r.json().get("product") or {}).get("images") or [], key=lambda i: i.get("position") or 0)
        return [i["src"] for i in imgs if isinstance(i.get("src"), str) and i["src"].startswith("https://")]
    except Exception:
        return []
CONCURRENCY = 4


def _now() -> str:
    return now_utc().isoformat()


def _refs(p: Dict[str, Any]) -> List[str]:
    out = []
    for r in [p.get("image_url"), p.get("image")] + list(p.get("images") or []):
        if isinstance(r, str) and r:
            out.append(canonical_ref(r))
    return out


async def _missing_by_product(limit_products: Optional[int] = None):
    """Yield (product, [missing keys]) — read-only, batched."""
    last = None
    seen = 0
    while True:
        q: Dict[str, Any] = {"$or": [{"image_url": {"$regex": "/api/img/"}}, {"images": {"$regex": "/api/img/"}}]}
        if last:
            q["_id"] = {"$gt": last}
        batch = await db.products.find(q, {"_id": 1, "id": 1, "vendor_id": 1, "image_url": 1, "image": 1, "images": 1,
                                           "catalogue_extensions.shopify_handle": 1}
                                       ).sort("_id", 1).limit(500).to_list(None)
        if not batch:
            return
        last = batch[-1]["_id"]
        keys = {m.group(1) for p in batch for r in _refs(p) for m in [_KEY.match(r)] if m}
        have = set(await db[FILES].distinct("_id", {"_id": {"$in": list(keys)}})) if keys else set()
        for p in batch:
            miss = list(dict.fromkeys(m.group(1) for r in _refs(p) for m in [_KEY.match(r)] if m and m.group(1) not in have))
            if miss:
                yield p, miss
            seen += 1
            if limit_products and seen >= limit_products:
                return


async def _source_for(key: str) -> Optional[str]:
    a = await db.image_assets.find_one({"ref": REF_PREFIX + key, "ok": True}, {"_id": 0, "source_url": 1})
    src = (a or {}).get("source_url") or ""
    if src.startswith(("http://", "https://")) and "/api/img/" not in src:
        return src
    return None


async def _scan(run: Dict[str, Any]) -> None:
    c = {"products_affected": 0, "missing_photos": 0, "recoverable": 0, "no_source": 0, "shopify_products": 0}
    sample: List[Dict[str, Any]] = []
    srcs: Dict[str, Optional[str]] = {}
    async for p, miss in _missing_by_product():
        c["products_affected"] += 1
        h_ = (p.get("catalogue_extensions") or {}).get("shopify_handle")
        if h_:
            c["shopify_products"] += 1
            if await db.photo_link_map.find_one({"_id": h_}, {"_id": 1}):
                c["in_link_file"] = c.get("in_link_file", 0) + 1
        for k in miss:
            if k not in srcs:
                srcs[k] = await _source_for(k)
                c["missing_photos"] += 1
                c["recoverable" if srcs[k] else "no_source"] += 1
        if run.get("shopify_domain") and c["shopify_products"] <= 3 and (p.get("catalogue_extensions") or {}).get("shopify_handle"):
            got = await _shopify_images(run["shopify_domain"], p["catalogue_extensions"]["shopify_handle"])
            c["shopify_probe_ok"] = c.get("shopify_probe_ok", 0) + (1 if got else 0)
        if len(sample) < 20:
            sample.append({"product_id": p["id"], "missing": len(miss), "recoverable": sum(1 for k in miss if srcs[k])})
    await db.photo_recovery_runs.update_one({"id": run["id"]}, {"$set": {"status": "scanned", "counts": c, "sample": sample,
                                                                         "finished_at": _now()}})


async def _execute(run: Dict[str, Any]) -> None:
    c = {"restored_same_key": 0, "restored_new_key": 0, "failed": 0, "no_source": 0, "products_updated": 0}
    sem = asyncio.Semaphore(CONCURRENCY)
    done: Dict[str, Optional[str]] = {}
    failures: List[Dict[str, Any]] = []

    pos_src: Dict[str, str] = {}

    async def fix(key: str) -> None:
        async with sem:
            src = await _source_for(key) or pos_src.get(key)
            if not src:
                c["no_source"] += 1                         # not cached: a later product may carry its link
                return
            ref, err = await persist_external_image(src)
            if not ref:
                c["failed"] += 1
                done[key] = None
                if len(failures) < 200:
                    failures.append({"key": key, "source": src[:150], "reason": err[:120]})
                return
            new_key = ref[len(REF_PREFIX):]
            c["restored_same_key" if new_key == key else "restored_new_key"] += 1
            done[key] = new_key

    async for p, miss in _missing_by_product(run.get("limit_products")):
        handle = (p.get("catalogue_extensions") or {}).get("shopify_handle")
        linked = await db.photo_link_map.find_one({"_id": handle}, {"srcs": 1}) if handle else None
        if linked and linked.get("srcs"):
            order = list(dict.fromkeys(m.group(1) for r in _refs(p) for m in [_KEY.match(r)] if m))
            for i, k in enumerate(order):
                if i < len(linked["srcs"]):
                    pos_src.setdefault(k, linked["srcs"][i])
        elif run.get("shopify_domain") and handle:
            # same order as the product's own photos: cover first, then gallery
            order = list(dict.fromkeys(m.group(1) for r in _refs(p) for m in [_KEY.match(r)] if m))
            srcs = await _shopify_images(run["shopify_domain"], handle)
            for i, k in enumerate(order):
                if i < len(srcs):
                    pos_src.setdefault(k, srcs[i])
        await asyncio.gather(*(fix(k) for k in miss if k not in done))
        changes = {}
        for f in ("image_url", "image"):
            r = canonical_ref(p.get(f)) if isinstance(p.get(f), str) else None
            m = _KEY.match(r or "")
            if m and done.get(m.group(1)) and done[m.group(1)] != m.group(1):
                changes[f] = (p[f], REF_PREFIX + done[m.group(1)])
        if isinstance(p.get("images"), list):
            new_imgs, changed = [], False
            for r in p["images"]:
                m = _KEY.match(canonical_ref(r) if isinstance(r, str) else "")
                if m and done.get(m.group(1)) and done[m.group(1)] != m.group(1):
                    new_imgs.append(REF_PREFIX + done[m.group(1)]); changed = True
                else:
                    new_imgs.append(r)
            if changed:
                changes["images"] = (p["images"], new_imgs)
        if changes:
            await db.photo_recovery_log.insert_one({"run_id": run["id"], "product_id": p["id"], "at": _now(),
                                                    "old": {k: v[0] for k, v in changes.items()},
                                                    "new": {k: v[1] for k, v in changes.items()}})
            await db.products.update_one({"id": p["id"]}, {"$set": {k: v[1] for k, v in changes.items()}})
            c["products_updated"] += 1
        await db.photo_recovery_runs.update_one({"id": run["id"]}, {"$set": {"counts": c, "updated_at": _now()}})
    await db.photo_recovery_runs.update_one({"id": run["id"]}, {"$set": {"status": "completed", "counts": c,
                                                                         "failures": failures, "finished_at": _now()}})
    try:
        from routes.products_public import bust_products_public_caches
        bust_products_public_caches()
    except Exception:
        pass


def _spawn(run: Dict[str, Any], fn) -> None:
    async def wrap():
        try:
            await fn(run)
        except Exception as e:  # recorded, never crashes the server
            await db.photo_recovery_runs.update_one({"id": run["id"]}, {"$set": {"status": "failed", "error": str(e)[:300]}})
        finally:
            _tasks.pop(run["id"], None)
    _tasks[run["id"]] = asyncio.create_task(wrap())


@router.post("/admin/photos/recovery/scan")
async def scan(payload: Dict[str, Any] = Body(default={}), admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    if any(not t.done() for t in _tasks.values()):
        raise HTTPException(status_code=409, detail="A photo recovery task is already running")
    run = {"id": str(uuid.uuid4()), "kind": "scan", "status": "scanning", "started_by": admin["id"], "started_at": _now(),
           "shopify_domain": _clean_domain(payload.get("shopify_domain"))}
    await _mark_interrupted()
    await db.photo_recovery_runs.insert_one(dict(run))
    _spawn(run, _scan)
    return {"run_id": run["id"]}


@router.post("/admin/photos/recovery/run")
async def run_recovery(payload: Dict[str, Any] = Body(default={}), admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    from routes.catalogue_jobs import _reauth
    await _reauth(admin, str(payload.get("password") or ""))
    if any(not t.done() for t in _tasks.values()):
        raise HTTPException(status_code=409, detail="A photo recovery task is already running")
    lim = payload.get("limit_products")
    run = {"id": str(uuid.uuid4()), "kind": "repair", "status": "running", "started_by": admin["id"], "started_at": _now(),
           "limit_products": int(lim) if lim else None, "shopify_domain": _clean_domain(payload.get("shopify_domain"))}
    await _mark_interrupted()
    await db.photo_recovery_runs.insert_one(dict(run))
    await _backup_audit("photos.recovery_started", admin, run["id"], {"limit_products": run["limit_products"]})
    _spawn(run, _execute)
    return {"run_id": run["id"]}


async def _mark_interrupted() -> None:
    """Runs left 'scanning'/'running' by a server restart are closed honestly;
    a repair is safe to start again (restored photos are no longer missing)."""
    await db.photo_recovery_runs.update_many({"status": {"$in": ["scanning", "running"]}, "id": {"$nin": list(_tasks)}},
                                             {"$set": {"status": "interrupted", "finished_at": _now()}})


@router.get("/admin/photos/recovery/runs")
async def recent_runs(_: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    rows = await db.photo_recovery_runs.find({}, {"_id": 0, "failures": 0, "sample": 0}).sort("started_at", -1).limit(10).to_list(None)
    for r in rows:
        r["rolled_back"] = bool(r.get("kind") == "repair" and not await db.photo_recovery_log.find_one(
            {"run_id": r["id"], "rolled_back": {"$ne": True}}, {"_id": 1}))
    return {"runs": rows}


@router.get("/admin/photos/recovery/runs/{run_id}")
async def run_status(run_id: str, _: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    r = await db.photo_recovery_runs.find_one({"id": run_id}, {"_id": 0})
    if not r:
        raise HTTPException(status_code=404, detail="No such run")
    return r


@router.post("/admin/photos/recovery/runs/{run_id}/rollback")
async def rollback(run_id: str, payload: Dict[str, Any] = Body(default={}), admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    """Put back the previous photo references of products this run changed —
    only where the product still holds exactly what the run wrote."""
    from routes.catalogue_jobs import _reauth
    await _reauth(admin, str(payload.get("password") or ""))
    if not await db.photo_recovery_runs.find_one({"id": run_id, "kind": "repair"}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="No such repair run")
    restored = skipped = 0
    async for e in db.photo_recovery_log.find({"run_id": run_id, "rolled_back": {"$ne": True}}, {"_id": 1, "product_id": 1, "old": 1, "new": 1}):
        res = await db.products.update_one({"id": e["product_id"], **{k: v for k, v in e["new"].items()}}, {"$set": e["old"]})
        if res.modified_count:
            restored += 1
            await db.photo_recovery_log.update_one({"_id": e["_id"]}, {"$set": {"rolled_back": True}})
        else:
            skipped += 1
    await _backup_audit("photos.recovery_rolled_back", admin, run_id, {"restored": restored, "skipped": skipped})
    return {"restored": restored, "skipped_changed_since": skipped}


# ───────────────────────── photo link file (supplier / Shopify export) ─────────────────────────
# The store's own product export (Shopify product CSV: Handle, Image Src, Image
# Position — or products.json) gives every product's original photo links.
# They are matched to products by `catalogue_extensions.shopify_handle` and used
# in the same order as the product's photos. Nothing is guessed.
PIECE = 2 * 1024 * 1024
MAX_LINK_FILE = 200 * 1024 * 1024
_H = ("handle", "shopifyhandle", "producthandle", "slug", "urlhandle")
_SRC = ("imagesrc", "imageurl", "imagelink", "image", "src", "images", "photo", "photourl", "variantimage")
_POS = ("imageposition", "position", "imageindex")


def _n(x: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(x).lower())


@router.post("/admin/photos/recovery/link-file/start")
async def link_start(payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    size = int(payload.get("size") or 0)
    if not 0 < size <= MAX_LINK_FILE:
        raise HTTPException(status_code=400, detail="The file must be between 1 byte and 200 MB")
    uid = str(uuid.uuid4())
    await db.photo_link_uploads.insert_one({"_id": f"{uid}:meta", "upload_id": uid, "size": size, "by": admin["id"],
                                            "filename": str(payload.get("filename") or "")[:120], "at": _now()})
    return {"upload_id": uid, "piece_bytes": PIECE}


@router.post("/admin/photos/recovery/link-file/{uid}/piece")
async def link_piece(uid: str, payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    import base64
    meta = await db.photo_link_uploads.find_one({"_id": f"{uid}:meta", "by": admin["id"]})
    if not meta:
        raise HTTPException(status_code=404, detail="No such upload")
    seq = int(payload.get("seq", -1))
    try:
        data = base64.b64decode(payload.get("data") or "", validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Bad piece encoding")
    if not 0 <= seq < (meta["size"] + PIECE - 1) // PIECE or len(data) > PIECE:
        raise HTTPException(status_code=400, detail="Bad piece")
    await db.photo_link_uploads.update_one({"_id": f"{uid}:{seq}"}, {"$set": {"upload_id": uid, "seq": seq, "data": data}}, upsert=True)
    return {"ok": True}


def _parse_links(path: str, ftype: str) -> Dict[str, List[str]]:
    import json
    from core import supplier_formats as sf
    out: Dict[str, List[tuple]] = {}
    if ftype == "json":
        with open(path, "rb") as f:
            doc = json.load(f)
        rows = doc.get("products") if isinstance(doc, dict) else doc
        for p in rows or []:
            if not isinstance(p, dict) or not p.get("handle"):
                continue
            imgs = p.get("images") or []
            for i, im in enumerate(imgs):
                src = im.get("src") if isinstance(im, dict) else im
                pos = (im.get("position") if isinstance(im, dict) else None) or i + 1
                if isinstance(src, str):
                    out.setdefault(p["handle"], []).append((pos, src))
    else:
        rows = sf.iter_csv(path) if ftype == "csv" else sf.iter_xlsx(path)
        cols = None
        for r in rows:
            if cols is None:
                keys = {_n(k): k for k in r}
                cols = (next((keys[a] for a in _H if a in keys), None), next((keys[a] for a in _SRC if a in keys), None),
                        next((keys[a] for a in _POS if a in keys), None))
                if not cols[0] or not cols[1]:
                    raise HTTPException(status_code=400, detail="The file needs a Handle column and an Image Src (photo link) column")
            h, src = r.get(cols[0]), r.get(cols[1])
            if not h or not src:
                continue
            try:
                pos = float(r.get(cols[2])) if cols[2] and r.get(cols[2]) not in (None, "") else None
            except (TypeError, ValueError):
                pos = None                                  # not a number → keep file order
            for j, u in enumerate([x.strip() for x in re.split(r"[,\s|;]+", str(src)) if x.strip()]):
                out.setdefault(str(h).strip(), []).append((pos + j / 100 if pos is not None else len(out.get(str(h).strip(), [])) + 1, u))
    clean: Dict[str, List[str]] = {}
    for h, lst in out.items():
        urls = [u.split("?")[0] if "cdn.shopify.com" in u else u for _, u in sorted(lst, key=lambda t: t[0])]
        urls = [("https:" + u) if u.startswith("//") else u for u in urls]
        clean[h] = list(dict.fromkeys(u for u in urls if u.startswith("https://") and "/api/img/" not in u))[:30]
    return {h: v for h, v in clean.items() if v}


@router.post("/admin/photos/recovery/link-file/{uid}/complete")
async def link_complete(uid: str, admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    import os
    import tempfile
    from core import supplier_formats as sf
    meta = await db.photo_link_uploads.find_one({"_id": f"{uid}:meta", "by": admin["id"]})
    if not meta:
        raise HTTPException(status_code=404, detail="No such upload")
    n = (meta["size"] + PIECE - 1) // PIECE
    fd, path = tempfile.mkstemp(prefix="slc-links-")
    try:
        with os.fdopen(fd, "wb") as f:
            for seq in range(n):
                d = await db.photo_link_uploads.find_one({"_id": f"{uid}:{seq}"}, {"data": 1})
                if not d:
                    raise HTTPException(status_code=400, detail="Upload incomplete — some pieces are missing")
                f.write(d["data"])
        with open(path, "rb") as f:
            head = f.read(4096)
        try:
            ftype = sf.sniff(head, meta["size"])
            if ftype == "xlsx":
                os.rename(path, path + ".xlsx"); path += ".xlsx"
            links = _parse_links(path, ftype)
        except sf.SupplierFileError as e:
            raise HTTPException(status_code=400, detail=e.message)
    finally:
        if os.path.exists(path):
            os.remove(path)
        await db.photo_link_uploads.delete_many({"upload_id": uid})       # temporary upload pieces only
    from pymongo import UpdateOne
    ops = [UpdateOne({"_id": h}, {"$set": {"srcs": v, "upload_id": uid, "at": _now()}}, upsert=True) for h, v in links.items()]
    for i in range(0, len(ops), 1000):
        await db.photo_link_map.bulk_write(ops[i:i + 1000], ordered=False)
    matched = await db.products.count_documents({"catalogue_extensions.shopify_handle": {"$in": list(links)[:100000]}}) if links else 0
    await _backup_audit("photos.link_file_loaded", admin, uid, {"handles": len(links), "matched_products": matched})
    return {"handles": len(links), "photo_links": sum(len(v) for v in links.values()), "matched_products": matched}
