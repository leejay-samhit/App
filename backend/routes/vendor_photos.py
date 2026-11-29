"""Vendor: products with missing photos + one-tap replacement (own products only)."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException

from core import photo_cleanup
from core.security import get_current_user

router = APIRouter(tags=["vendor-photos"])


async def _vendor(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    # Vendors are role "user" with is_vendor + vendor_status "approved" (same rule as server.require_vendor)
    if not (user.get("is_vendor") and user.get("vendor_status") == "approved"):
        raise HTTPException(403, "Only vendors can do this")
    return user


@router.get("/vendor/me/missing-photos")
async def missing_photos(vendor: Dict[str, Any] = Depends(_vendor)):
    return await photo_cleanup.vendor_broken_page(vendor["id"])


@router.post("/vendor/me/products/{product_id}/replace-photo")
async def replace_photo(product_id: str, payload: Dict[str, Any] = Body(...), vendor: Dict[str, Any] = Depends(_vendor)):
    image = (payload or {}).get("image")
    if not isinstance(image, str) or not image:
        raise HTTPException(422, "Choose a photo first")
    try:
        return await photo_cleanup.replace_photo(vendor["id"], product_id, image)
    except LookupError:
        raise HTTPException(404, "Product not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
