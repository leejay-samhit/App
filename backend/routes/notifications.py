"""Notification routes — the signed-in user's own notification centre.

Every query is scoped to `user_id == current user`, so one account can never
read, change or delete another account's notifications (no IDOR).

  GET    /notifications/me                 — list (newest first, `before` cursor, `category` filter)
  GET    /notifications/me/unread-count    — badge count (per category too)
  POST   /notifications/me/read-all        — mark all (or one category) read
  POST   /notifications/me/{id}/read       — mark one read / unread
  DELETE /notifications/me/{id}            — hide one (soft delete, history kept)
  POST   /notifications/me/clear           — hide all READ notifications
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from core.db import db
from core.security import get_current_user

router = APIRouter(tags=["notifications"])

# Notification-centre filter → stored `kind` values.
CATEGORIES: Dict[str, list] = {
    "orders": ["order", "vendor", "service", "approval", "vendor_edit_approved", "vendor_edit_request", "catalogue_import", "supplier_format"],
    "payments": ["payout", "withdrawal", "wallet", "cashback", "referral"],
    "chat": ["chat"],
    "updates": ["announcement", "welcome", "account", "admin", "security", "ticket", "test"],
}


def category_of(kind: Optional[str]) -> str:
    for c, kinds in CATEGORIES.items():
        if kind in kinds:
            return c
    return "updates"


def _q(user: Dict[str, Any], category: Optional[str] = None, unread_only: bool = False) -> Dict[str, Any]:
    q: Dict[str, Any] = {"user_id": user["id"], "deleted": {"$ne": True}}
    if category:
        if category not in CATEGORIES:
            raise HTTPException(400, "Unknown category")
        if category == "updates":
            q["kind"] = {"$nin": [k for c, ks in CATEGORIES.items() if c != "updates" for k in ks]}
        else:
            q["kind"] = {"$in": CATEGORIES[category]}
    if unread_only:
        q["read"] = False
    return q


@router.get("/notifications/me")
async def my_notifications(
    user: Dict[str, Any] = Depends(get_current_user),
    unread_only: bool = False,
    category: Optional[str] = None,
    before: Optional[str] = Query(None, max_length=40),
    limit: int = Query(100, ge=1, le=100),
):
    q = _q(user, category, unread_only)
    if before:
        q["created_at"] = {"$lt": before}
    items = await db.notifications.find(q, {"_id": 0, "deleted": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    for it in items:
        it["category"] = category_of(it.get("kind"))
        if hasattr(it.get("created_at"), "isoformat"):      # a few old rows stored a date, not text
            it["created_at"] = it["created_at"].isoformat()
    return items


@router.get("/notifications/me/unread-count")
async def unread_count(user: Dict[str, Any] = Depends(get_current_user)):
    by: Dict[str, int] = {c: 0 for c in CATEGORIES}
    async for r in db.notifications.aggregate([{"$match": {"user_id": user["id"], "read": False, "deleted": {"$ne": True}}},
                                               {"$group": {"_id": "$kind", "n": {"$sum": 1}}}]):
        by[category_of(r["_id"])] += r["n"]
    return {"total": sum(by.values()), "by_category": by}


@router.post("/notifications/me/read-all")
async def read_all_notifications(category: Optional[str] = None, user: Dict[str, Any] = Depends(get_current_user)):
    res = await db.notifications.update_many(_q(user, category, unread_only=True), {"$set": {"read": True}})
    return {"ok": True, "updated": res.modified_count}


@router.post("/notifications/me/{notif_id}/read")
async def mark_one(notif_id: str, payload: Dict[str, Any] = Body(default={}), user: Dict[str, Any] = Depends(get_current_user)):
    raw = (payload or {}).get("read", True)
    if not isinstance(raw, bool):
        raise HTTPException(422, "read must be true or false")
    read = raw
    res = await db.notifications.update_one({"id": notif_id, "user_id": user["id"], "deleted": {"$ne": True}}, {"$set": {"read": read}})
    if not res.matched_count:
        raise HTTPException(404, "Notification not found")
    return {"ok": True, "read": read}


@router.delete("/notifications/me/{notif_id}")
async def delete_one(notif_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    # Soft delete: hidden from the user, history kept.
    res = await db.notifications.update_one({"id": notif_id, "user_id": user["id"], "deleted": {"$ne": True}},
                                            {"$set": {"deleted": True}})
    if not res.modified_count:
        raise HTTPException(404, "Notification not found")
    return {"ok": True}


@router.post("/notifications/me/clear")
async def clear_read(user: Dict[str, Any] = Depends(get_current_user)):
    """Only notifications the user has already read are removed."""
    res = await db.notifications.update_many({"user_id": user["id"], "read": True, "deleted": {"$ne": True}},
                                             {"$set": {"deleted": True}})
    return {"ok": True, "deleted": res.modified_count}
