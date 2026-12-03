"""Central image library (Nov 2026).

One registry row per physical image file in `product_image_files`. It sits on
top of the existing content-addressed store (`/api/img/<sha1>.<ext>` — those
links never change) and adds what the store did not have:

  • permanent image id, SHA-256 of the stored file AND of every original
    upload that produced it (different URLs / re-encodes of the same bytes
    resolve to one asset — the file is never downloaded or stored twice);
  • validation of the real content (magic bytes + full decode + dimensions);
  • a perceptual hash (64-bit DCT pHash) with 8 indexed bands, so a new
    photo is compared only against the few library images that share a band,
    never against the whole library;
  • review status — a new photo that LOOKS LIKE an approved one (but is not
    byte-identical) is `pending_review`; brand-new unique photos are approved;
  • originals kept next to the optimised copy (`image_originals`);
  • audit history for every admin decision.

Shared-image safety: references are always counted live from `products`, a
file is only ever deleted by an explicit admin rejection, only when nothing
references it, and only when this library created it (files that predate the
library have uncertain ownership and are never deleted).
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import time
from typing import Any, Dict, List, Optional, Tuple

from pymongo.errors import DuplicateKeyError

from core.db import db

LIB = "image_library"
ORIGINALS = "image_originals"
AUDIT = "image_audit"
FLAGS = "product_image_flags"
SETTINGS_ID = "image_library"
STATUSES = ("pending_review", "approved", "rejected", "needs_replacement", "processing_failed")

DEFAULT_SETTINGS = {"review_enabled": True, "threshold_bits": 6}   # ≤6 of 64 bits ≈ ≥90 % alike
MAX_THRESHOLD = 12
MAX_ORIGINAL_KEEP = 8 * 1024 * 1024
MIN_DIM, MAX_DIM = 16, 12000
MAX_PIXELS = 60_000_000

_locks: Dict[str, asyncio.Lock] = {}


def lock_for(key: str) -> asyncio.Lock:
    """One in-flight job per URL / content hash in this process; the unique
    indexes make the same guarantee across processes."""
    lk = _locks.get(key)
    if lk is None:
        if len(_locks) > 5000:
            for k in [k for k, v in _locks.items() if not v.locked()][:2500]:
                _locks.pop(k, None)
        lk = _locks[key] = asyncio.Lock()
    return lk


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def image_id_for(key: str) -> str:
    return "img_" + key.split(".")[0][:24]


# ── Validation ──────────────────────────────────────────────────────

def validate(raw: bytes, max_bytes: int = 12 * 1024 * 1024) -> Tuple[Optional[Dict[str, Any]], str]:
    """Check the REAL content (never the extension / declared type).
    Returns (meta, "") or (None, reason)."""
    if not raw:
        return None, "empty file"
    if len(raw) > max_bytes:
        return None, f"file too large ({len(raw) // 1024} KB, limit {max_bytes // 1024 // 1024} MB)"
    from core.image_store import _sniff
    kind = _sniff(raw)
    if not kind:
        head = raw[:64].lstrip().lower()
        if head.startswith((b"<", b"{", b"%pdf")):
            return None, "not an image (web page, text or PDF)"
        return None, "unsupported or unknown file type"
    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = MAX_PIXELS
        with Image.open(io.BytesIO(raw)) as im:
            im.verify()                       # structure / checksum
        with Image.open(io.BytesIO(raw)) as im:
            im.load()                         # full decode: catches truncation
            w, h = im.size
            alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            fmt = (im.format or "").lower()
    except Exception as e:  # noqa: BLE001
        msg = str(e).lower()
        if "decompression bomb" in msg or "exceeds limit" in msg:
            return None, "image has too many pixels"
        if kind in ("image/avif", "image/heic"):
            return {"width": 0, "height": 0, "mime": kind, "format": kind.split("/")[1], "has_alpha": False}, ""
        return None, "corrupted or truncated image"
    if w < MIN_DIM or h < MIN_DIM:
        return None, f"image too small ({w}×{h}px, minimum {MIN_DIM}px)"
    if w > MAX_DIM or h > MAX_DIM:
        return None, f"image too large ({w}×{h}px, maximum {MAX_DIM}px)"
    return {"width": w, "height": h, "mime": kind, "format": fmt, "has_alpha": bool(alpha)}, ""


# ── Perceptual hash ─────────────────────────────────────────────────

_DCT = None


def _dct_matrix(n: int = 32):
    import numpy as np
    global _DCT
    if _DCT is None:
        k = np.arange(n)
        m = np.cos(np.pi * (2 * k[None, :] + 1) * k[:, None] / (2 * n))
        m[0] *= 1 / np.sqrt(2)
        _DCT = m * np.sqrt(2 / n)
    return _DCT


def phash(data: bytes) -> Optional[int]:
    """64-bit DCT perceptual hash: robust to resizing, re-compression and
    small colour shifts; very different photos land far apart."""
    try:
        import numpy as np
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            g = im.convert("L").resize((32, 32), Image.LANCZOS)
            px = np.asarray(g, dtype=np.float64)
        d = _dct_matrix() @ px @ _dct_matrix().T
        low = d[:8, :8].flatten()
        med = np.median(low[1:])
        bits = 0
        for i, v in enumerate(low):
            if v > med:
                bits |= 1 << i
        return bits
    except Exception:
        return None


# ── Phase 1 accuracy (Dec 2026) ─────────────────────────────────────────
# pHash alone matched unrelated products with a similar layout (a flashlight
# and a toner bottle on white). A suggestion now needs THREE agreeing signals:
# pHash distance, aspect ratio and a 4×4 colour layout. Percentages are only
# shown as a hint, never used as proof.
SAME_PHOTO_BITS = 3        # ≤3/64 bits + same shape + same colours → same photo, other size/compression
ASPECT_TOL = 0.03
COLOUR_TOL = 14.0          # mean |Δ| per channel (0-255) across the 4×4 grid
MIN_SIDE = 150             # smaller than this is not fit for a product page


def colour_sig(data: bytes) -> Optional[str]:
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB").resize((4, 4), Image.BOX)
        return bytes(c for px in im.getdata() for c in px).hex()
    except Exception:
        return None


def colour_dist(a: str, b: str) -> float:
    x, y = bytes.fromhex(a), bytes.fromhex(b)
    return sum(abs(i - j) for i, j in zip(x, y)) / max(len(x), 1)


async def _signals(r: Dict[str, Any]) -> Dict[str, Any]:
    """aspect + colour signature for a library row; computed once from the stored file if missing."""
    if r.get("csig") and r.get("aspect"):
        return r
    from core.image_store import FILES
    f = await db[FILES].find_one({"_id": r.get("key")}, {"data": 1})
    if not f:
        return r
    raw = bytes(f["data"])
    meta, _ = validate(raw, max_bytes=64 * 1024 * 1024)
    upd = {"csig": colour_sig(raw), "aspect": round(meta["width"] / max(meta["height"], 1), 4) if meta else None}
    await db[LIB].update_one({"id": r["id"]}, {"$set": upd})
    return {**r, **upd}


def bands(h: int) -> List[str]:
    return [f"{i}:{(h >> (8 * i)) & 0xFF:02x}" for i in range(8)]


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def similarity_pct(dist: int) -> float:
    return round(100.0 * (1 - dist / 64.0), 1)


# ── Settings / indexes ──────────────────────────────────────────────

async def get_settings() -> Dict[str, Any]:
    row = await db.app_settings.find_one({"_id": SETTINGS_ID}) or {}
    out = dict(DEFAULT_SETTINGS)
    out.update({k: row[k] for k in DEFAULT_SETTINGS if k in row})
    return out


async def ensure_indexes() -> None:
    lib = db[LIB]
    await lib.create_index("key", unique=True)
    await lib.create_index("sha256")
    await lib.create_index("original_sha256s")
    await lib.create_index("phash_bands")
    await lib.create_index([("status", 1), ("created_at", -1)])
    await db[AUDIT].create_index([("image_id", 1), ("at", -1)])
    await db[FLAGS].create_index("product_id", unique=True)
    # URL → image map: was un-indexed, so every repeated-URL check scanned the table.
    try:
        await db.image_assets.create_index("source_url", unique=True, name="ux_source_url")
    except Exception:
        await db.image_assets.create_index("source_url", name="ix_source_url")
    # Live reference counts (who uses this photo?).
    await db.products.create_index([("image_url", "hashed")], name="ix_prod_image_url_h")
    await db.products.create_index("images", name="ix_prod_images")


# ── Registration ────────────────────────────────────────────────────

async def find_by_original(orig_sha: str) -> Optional[Dict[str, Any]]:
    return await db[LIB].find_one(
        {"$or": [{"original_sha256s": orig_sha}, {"sha256": orig_sha}]},
        {"_id": 0, "history": 0},
    )


async def find_similar(h: int, exclude_key: str, threshold: int, limit: int = 5, *,
                       aspect: Optional[float] = None, csig: Optional[str] = None) -> List[Dict[str, Any]]:
    """Look-alikes that agree on ALL signals. Each carries `relation`:
    "same_photo" (tiny pHash distance) or "possible_variant" (needs a human).
    Candidates that disagree on shape or colour are dropped as unrelated."""
    cur = db[LIB].find(
        {"phash_bands": {"$in": bands(h)}, "status": "approved", "key": {"$ne": exclude_key}},
        {"_id": 0, "id": 1, "key": 1, "ref": 1, "phash": 1, "csig": 1, "aspect": 1, "width": 1, "height": 1, "stored_bytes": 1},
    ).limit(400)
    out = []
    async for r in cur:
        try:
            d = hamming(h, int(r["phash"], 16))
        except Exception:
            continue
        if d > threshold:
            continue
        r = await _signals(r)
        if aspect and r.get("aspect") and abs(aspect - r["aspect"]) / max(aspect, 1e-6) > ASPECT_TOL:
            continue                                   # different shape → not the same photograph
        cd = colour_dist(csig, r["csig"]) if csig and r.get("csig") else None
        if cd is None or cd > COLOUR_TOL:
            continue                                   # different colours / no colour proof → unrelated
        out.append({"image_id": r["id"], "ref": r["ref"], "distance": d, "similarity": similarity_pct(d),
                    "colour_diff": round(cd, 1), "width": r.get("width"), "height": r.get("height"),
                    "bytes": r.get("stored_bytes"),
                    "relation": "same_photo" if d <= SAME_PHOTO_BITS else "possible_variant"})
    out.sort(key=lambda x: (x["distance"], x["colour_diff"]))
    return out[:limit]


async def bump(stat: str, n: int = 1) -> None:
    await db.app_state.update_one({"_id": "image_library_stats"}, {"$inc": {stat: n}}, upsert=True)


async def audit(image_id: str, event: str, actor: Optional[Dict[str, Any]] = None, **details: Any) -> None:
    await db[AUDIT].insert_one({
        "image_id": image_id, "event": event, "at": time.time(),
        "actor_id": (actor or {}).get("id"), "actor_email": (actor or {}).get("email"),
        "details": details,
    })


async def register(key: str, data: bytes, ctype: str, *, original: Optional[bytes] = None,
                   source_url: Optional[str] = None, origin: str = "upload",
                   vendor_id: Optional[str] = None, review: bool = True) -> Dict[str, Any]:
    """Record a stored file in the library (idempotent per file key)."""
    ref = f"/api/img/{key}"
    orig_sha = sha256(original) if original else None
    existing = await db[LIB].find_one({"key": key}, {"_id": 0, "history": 0})
    if existing:
        if orig_sha and orig_sha not in (existing.get("original_sha256s") or []):
            await db[LIB].update_one({"key": key}, {"$addToSet": {"original_sha256s": orig_sha}})
        return existing
    # Full decode + DCT hash are CPU work: keep them off the event loop.
    (meta, _err), h = await asyncio.to_thread(lambda: (validate(data, max_bytes=64 * 1024 * 1024), phash(data)))
    meta = meta or {"width": 0, "height": 0, "mime": ctype, "format": "", "has_alpha": False}
    settings = await get_settings()
    csig = await asyncio.to_thread(colour_sig, data)
    aspect = round(meta["width"] / max(meta["height"], 1), 4) if meta.get("height") else None
    candidates: List[Dict[str, Any]] = []
    if review and settings["review_enabled"] and h is not None:
        candidates = await find_similar(h, key, int(settings["threshold_bits"]), aspect=aspect, csig=csig)
    # Auto-approval only when every check passes; anything uncertain → a human.
    reasons: List[str] = []
    if not _err and meta.get("width") and min(meta["width"], meta["height"]) < MIN_SIDE:
        reasons.append("low_resolution")
    if _err:
        reasons.append("unreadable")
    # A look-alike that agrees on every signal is shown to a human with its
    # relation ("same photo, other size/compression" or "possible variant") —
    # a match never proves which PRODUCT the photo belongs to, so it is never
    # auto-approved or auto-linked. Only clearly unique, readable photos are.
    if any(c["relation"] == "possible_variant" for c in candidates):
        reasons.append("possible_variant")
    if any(c["relation"] == "same_photo" for c in candidates):
        reasons.append("same_photo_variant")
    variant_of = next((c["image_id"] for c in candidates if c["relation"] == "same_photo"), None)
    status = "pending_review" if reasons else "approved"
    size_exception = len(data) > 50 * 1024
    now = time.time()
    doc = {
        "_id": image_id_for(key), "id": image_id_for(key), "key": key, "ref": ref,
        "sha256": sha256(data), "original_sha256s": [orig_sha] if orig_sha else [],
        "phash": f"{h:016x}" if h is not None else None, "phash_bands": bands(h) if h is not None else [],
        "width": meta["width"], "height": meta["height"], "content_type": ctype, "has_alpha": meta["has_alpha"],
        "stored_bytes": len(data), "original_bytes": len(original) if original else len(data),
        "compressed": bool(original) and len(data) < len(original),
        "origin": origin, "scope": "vendor" if vendor_id else "master", "owner_vendor_id": vendor_id,
        "first_source_url": source_url, "status": status, "candidates": candidates,
        "csig": csig, "aspect": aspect, "review_reasons": reasons, "variant_of": variant_of,
        "decision": "auto_approved" if status == "approved" else "needs_review",
        "size_exception": size_exception,
        "created_at": now, "updated_at": now, "library_created": origin != "backfill",
    }
    try:
        await db[LIB].insert_one(doc)
    except DuplicateKeyError:
        return await db[LIB].find_one({"key": key}, {"_id": 0, "history": 0}) or doc
    if original and original != data and len(original) <= MAX_ORIGINAL_KEEP:
        from bson.binary import Binary
        await db[ORIGINALS].update_one(
            {"_id": orig_sha},
            {"$setOnInsert": {"image_id": doc["id"], "data": Binary(original), "bytes": len(original), "created_at": now}},
            upsert=True,
        )
    if origin != "backfill":
        await bump("new_images")
        if doc["compressed"]:
            await bump("bytes_saved", len(original) - len(data))
        if status == "pending_review":
            await bump("lookalikes_flagged")
        await audit(doc["id"], "auto_approved" if status == "approved" else "sent_to_review", None,
                    status=status, origin=origin, reasons=reasons, variant_of=variant_of,
                    size_exception=size_exception, bytes=len(data),
                    candidates=[{k: c[k] for k in ("image_id", "distance", "colour_diff", "relation")} for c in candidates])
    doc.pop("_id", None)
    return doc


# ── References ──────────────────────────────────────────────────────

def ref_query(ref: str) -> Dict[str, Any]:
    return {"$or": [{"image_url": ref}, {"images": ref}]}


async def references(ref: str, limit: int = 50) -> Dict[str, Any]:
    q = ref_query(ref)
    total = await db.products.count_documents(q)
    vendors = await db.products.distinct("vendor_id", q) if total else []
    rows = await db.products.find(q, {"_id": 0, "id": 1, "name": 1, "category": 1, "vendor_id": 1}).limit(limit).to_list(limit)
    return {"count": total, "vendor_count": len([v for v in vendors if v]), "products": rows}


async def referenced_elsewhere(ref: str) -> bool:
    """Is the link used outside products (banners, layout, branding…)? Small
    config collections are searched in full; anything unknown counts as used."""
    import json
    for coll in ("promo_banners", "shop_layout_blocks", "branding", "shop_categories", "service_categories", "settings"):
        async for d in db[coll].find({}, {"_id": 0}).limit(2000):
            if ref in json.dumps(d, default=str):
                return True
    if await db.users.count_documents({"$or": [{"profile_image": ref}, {"shop_logo": ref}, {"shop_banner": ref}]}):
        return True
    return False
