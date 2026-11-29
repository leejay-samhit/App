"""Catalogue image intake: validate embedded base64 photos and move them out
of the product document into permanent image storage (core/image_store).

A data: URI is accepted only when ALL of these hold:
  • header `data:image/<type>;base64,` and strict base64 body
  • decoded size 100 B … 5 MB
  • real file signature is JPEG / PNG / WEBP / GIF (declared type is not trusted)
  • Pillow can open + verify it, each side 16 … 10,000 px
Accepted photos are downscaled/re-encoded (existing `_normalise_bytes`) and
stored content-addressed (SHA-1), so the same photo imported twice is stored
once. A rejected photo is dropped with a reason — the product still imports
and the apps show their normal placeholder.
"""
from __future__ import annotations

import base64
import binascii
import io
import re
from typing import Any, Dict, List, Optional, Tuple

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MIN_IMAGE_BYTES = 100
MIN_SIDE, MAX_SIDE = 16, 10_000
ALLOWED = {"image/jpeg", "image/png", "image/webp", "image/gif"}
_OWN = re.compile(r"^https?://[^/]+(/api/img/([A-Za-z0-9]+\.[a-z]{3,4}))(?:\?.*)?$")
_HEAD = re.compile(r"^data:(image/[a-z0-9.+\-]+);base64,", re.I)


def check_data_url(src: str) -> Tuple[Optional[bytes], str, str]:
    """(raw_bytes, sniffed_type, error). error == "" when valid."""
    from core.image_store import _sniff
    m = _HEAD.match(src or "")
    if not m:
        return None, "", "not a base64 image (data:image/...;base64,)"
    body = re.sub(r"\s+", "", src[m.end():])
    if len(body) > (MAX_IMAGE_BYTES * 4) // 3 + 8:
        return None, "", "image is larger than 5 MB"
    try:
        raw = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        return None, "", "image data is not valid base64"
    if len(raw) < MIN_IMAGE_BYTES:
        return None, "", "image is too small or empty"
    if len(raw) > MAX_IMAGE_BYTES:
        return None, "", "image is larger than 5 MB"
    sniffed = _sniff(raw)
    if sniffed not in ALLOWED:
        return None, "", f"unsupported image type ({sniffed or 'unknown'}); use JPEG, PNG, WEBP or GIF"
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as img:
            w, h = img.size
            img.verify()
    except Exception:
        return None, "", "image file is corrupted"
    if min(w, h) < MIN_SIDE or max(w, h) > MAX_SIDE:
        return None, "", f"image size {w}×{h}px is outside {MIN_SIDE}–{MAX_SIDE}px"
    return raw, sniffed, ""


async def store_embedded_images(body: Dict[str, Any], *, dry_run: bool = False) -> Dict[str, Any]:
    """Rewrite data: URIs in `image_url` / `images` to permanent refs IN PLACE.

    Returns {"stored": n, "rejected": [{"field", "reason"}]}. URLs that are not
    data: URIs are left for the existing persist pipeline.
    """
    from core.image_store import _normalise_bytes, store_bytes
    report: Dict[str, Any] = {"stored": 0, "rejected": []}

    async def one(src: Any, field: str) -> Optional[Any]:
        if isinstance(src, str) and src.startswith(("http://", "https://")):
            # Our own exported photo link → keep the local ref when this server
            # already holds that file (no self-download, no duplicate).
            m = _OWN.match(src)
            if m:
                from core.image_store import FILES
                from core.db import db
                if await db[FILES].find_one({"_id": m.group(2)}, {"_id": 1}):
                    return m.group(1)
            return src
        if not isinstance(src, str) or not src.startswith("data:"):
            return src
        raw, _ctype, err = check_data_url(src)
        if err:
            report["rejected"].append({"field": field, "reason": err})
            return None
        from core.image_library import validate
        _meta, verr = validate(raw)
        if verr:
            report["rejected"].append({"field": field, "reason": verr})
            return None
        if dry_run:
            report["stored"] += 1
            return src
        data, ctype, _ext = _normalise_bytes(raw)
        if data is None:
            report["rejected"].append({"field": field, "reason": "image could not be converted"})
            return None
        report["stored"] += 1
        return await store_bytes(data, ctype, original=raw, vendor_id=body.get("vendor_id"))

    if "image_url" in body:
        body["image_url"] = await one(body.get("image_url"), "cover")
        if body["image_url"] is None:
            body.pop("image_url")
    if isinstance(body.get("images"), list):
        out: List[Any] = []
        for i, src in enumerate(body["images"]):
            ref = await one(src, f"images[{i}]")
            if ref is not None:
                out.append(ref)
        body["images"] = out
        if "image_url" not in body and out and isinstance(out[0], str):
            body["image_url"] = out[0]                 # a product keeps a cover
    return report
