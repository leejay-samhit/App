"""Stock movement history (append-only).

Every stock change records who/why/how much and the resulting level, so a
vendor can see where stock went and disputes can be traced. Writes are
best-effort and NEVER break the business operation that caused them (the
atomic `$inc` on `products.stock` stays the source of truth).

Reasons: catalogue_import · order_placed · order_cancelled · order_rejected ·
return_restock · pos_sale · pos_void · manual_adjust
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from core.db import db
from core.utils import now_utc

log = logging.getLogger(__name__)


async def record_movement(product_id: str, delta: float, reason: str, *, ref: Optional[str] = None,
                          vendor_id: Optional[str] = None, actor_id: Optional[str] = None,
                          variant_id: Optional[str] = None, stock_after: Any = None) -> None:
    try:
        if stock_after is None or vendor_id is None:
            p = await db.products.find_one({"id": product_id}, {"_id": 0, "stock": 1, "vendor_id": 1})
            if p:
                stock_after = p.get("stock") if stock_after is None else stock_after
                vendor_id = vendor_id or p.get("vendor_id")
        await db.stock_movements.insert_one({
            "id": uuid.uuid4().hex,
            "product_id": product_id,
            "variant_id": variant_id,
            "vendor_id": vendor_id,
            "delta": delta,
            "reason": reason,
            "ref": ref,
            "actor_id": actor_id,
            "stock_after": stock_after,
            "at": now_utc().isoformat(),
        })
    except Exception as exc:          # history must never block a sale
        log.warning("stock movement not recorded (%s): %s", reason, exc)


async def ensure_indexes() -> None:
    await db.stock_movements.create_index([("product_id", 1), ("at", -1)])
    await db.stock_movements.create_index([("vendor_id", 1), ("at", -1)])
