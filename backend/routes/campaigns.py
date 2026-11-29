"""Campaign routes — public resolver + super-admin management."""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core import campaigns as cp
from core.db import db
from core.security import require_admin_role

router = APIRouter(tags=["campaigns"])
SUPER = require_admin_role("super_admin")
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@router.get("/campaigns/active")
async def active_campaign(pincode: Optional[str] = Query(None, max_length=10)):
    return await cp.resolve(pincode)


@router.get("/admin/campaigns")
async def list_campaigns(_: Dict[str, Any] = Depends(SUPER)):
    rows = await db[cp.COLL].find({}, {"_id": 0, "history": 0}).sort([("month", 1), ("name", 1)]).to_list(500)
    for r in rows:
        r["window"] = cp.window_for(r)
    return {"items": rows, "screens": list(cp.SCREENS)}


@router.get("/admin/campaigns/{cid}")
async def get_campaign(cid: str, _: Dict[str, Any] = Depends(SUPER)):
    c = await db[cp.COLL].find_one({"id": cid}, {"_id": 0})
    if not c:
        raise HTTPException(404, "Campaign not found")
    c["window"] = cp.window_for(c)
    return c


class CampaignIn(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=60)
    kind: Optional[str] = None
    month: Optional[int] = Field(None, ge=1, le=12)
    dates: Optional[List[Dict[str, Any]]] = None
    regions: Optional[Dict[str, List[str]]] = None
    intensity: Optional[int] = Field(None, ge=1, le=3)
    colors: Optional[Dict[str, str]] = None
    banner: Optional[Dict[str, str]] = None
    products: Optional[Dict[str, Any]] = None
    priority: Optional[int] = Field(None, ge=0, le=100)
    manual_end: Optional[str] = None


def _real_date(v: Any) -> bool:
    from datetime import date
    try:
        return bool(DATE.match(str(v))) and bool(date.fromisoformat(str(v)))
    except ValueError:
        return False


def _clean(p: CampaignIn) -> Dict[str, Any]:
    d = p.model_dump(exclude_none=True)
    if "colors" in d:
        d["colors"] = {k: v for k, v in d["colors"].items() if v}      # blank = keep the brand colour
    if "kind" in d and d["kind"] not in ("festival", "season", "day", "custom"):
        raise HTTPException(400, "Type must be festival, season, day or custom")
    for k, v in (d.get("colors") or {}).items():
        if k not in ("primary", "accent", "background", "surfaceMuted", "brand100") or (v and not HEX.match(v)):
            raise HTTPException(400, f"Colour {k} must be a hex colour like #4C1D95")
    for w in d.get("dates") or []:
        if not (_real_date(w.get("start")) and _real_date(w.get("end")) and str(w["start"]) <= str(w["end"])):
            raise HTTPException(400, "Each date needs a start and end like 2026-11-08, start before end")
        w["verified"] = bool(w.get("verified"))
        w["start"], w["end"] = str(w["start"]), str(w["end"])
    if "dates" in d:
        d["dates"] = [{k: w[k] for k in ("start", "end", "verified")} for w in d["dates"]][:10]
    if "manual_end" in d and not _real_date(d["manual_end"]):
        raise HTTPException(400, "End date must look like 2026-11-08")
    if "banner" in d:
        d["banner"] = {k: str(v)[:120] for k, v in d["banner"].items() if k in ("title", "subtitle", "cta")}
    if "regions" in d:
        d["regions"] = {"states": [s.strip()[:40] for s in d["regions"].get("states", []) if s.strip()][:40],
                        "pincodes": [s.strip() for s in d["regions"].get("pincodes", []) if re.fullmatch(r"\d{6}", s.strip())][:500]}
    if "products" in d:
        pr = d["products"]
        d["products"] = {"mode": "manual" if pr.get("mode") == "manual" else "categories",
                         "categories": [str(x)[:60] for x in pr.get("categories") or []][:30],
                         "product_ids": [str(x)[:60] for x in pr.get("product_ids") or []][:200]}
    return d


@router.post("/admin/campaigns")
async def create_campaign(payload: CampaignIn, admin: Dict[str, Any] = Depends(SUPER)):
    d = _clean(payload)
    if not d.get("name"):
        raise HTTPException(422, "Give the campaign a name")
    cid = re.sub(r"[^a-z0-9]+", "_", d["name"].lower()).strip("_")[:40] + "_" + str(int(time.time()))[-5:]
    doc = {"id": cid, "kind": "custom", "month": time.localtime().tm_mon, "dates": [], "regions": {"states": [], "pincodes": []},
           "intensity": 1, "colors": {}, "gradient": {}, "backgrounds": {}, "banner": {"title": d["name"]},
           "products": {"mode": "categories", "categories": [], "product_ids": []}, "status": "draft", "priority": 40,
           "version": 1, "history": [], "created_at": time.time(), "created_by": admin["id"], **d}
    await db[cp.COLL].insert_one(dict(doc))
    doc.pop("_id", None)
    return doc


@router.put("/admin/campaigns/{cid}")
async def update_campaign(cid: str, payload: CampaignIn, admin: Dict[str, Any] = Depends(SUPER)):
    d = _clean(payload)
    res = await db[cp.COLL].update_one({"id": cid}, {"$set": {**d, "updated_at": time.time(), "updated_by": admin["id"]}, "$inc": {"version": 1}})
    if not res.matched_count:
        raise HTTPException(404, "Campaign not found")
    c = await db[cp.COLL].find_one({"id": cid}, {"_id": 0, "status": 1})
    if c and c["status"] == "active":
        await cp.sync_palette()                    # live edits re-publish as one new version
    return await get_campaign(cid, admin)


@router.post("/admin/campaigns/{cid}/background")
async def set_background(cid: str, payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(SUPER)):
    """{screen, image (data URL) | null to remove, opacity 0.05–0.6}. Stored via the deduplicated image store."""
    from core.catalogue_images import check_data_url
    from core.image_store import store_bytes
    screen = payload.get("screen")
    if screen not in cp.SCREENS:
        raise HTTPException(400, f"Screen must be one of {', '.join(cp.SCREENS)}")
    if not await db[cp.COLL].find_one({"id": cid}, {"_id": 1}):
        raise HTTPException(404, "Campaign not found")
    if payload.get("image") is None:
        await db[cp.COLL].update_one({"id": cid}, {"$unset": {f"backgrounds.{screen}": ""}, "$inc": {"version": 1}})
        return {"ok": True}
    raw, ctype, err = check_data_url(str(payload["image"]))
    if err:
        raise HTTPException(400, f"This image can't be used: {err}.")
    ref = await store_bytes(raw, ctype, original=raw)
    opacity = min(0.6, max(0.05, float(payload.get("opacity") or 0.18)))
    await db[cp.COLL].update_one({"id": cid}, {"$set": {f"backgrounds.{screen}": {"image": ref, "opacity": opacity}}, "$inc": {"version": 1}})
    return {"ok": True, "image": ref, "opacity": opacity}


@router.post("/admin/campaigns/{cid}/status")
async def change_status(cid: str, payload: Dict[str, Any] = Body(...), admin: Dict[str, Any] = Depends(SUPER)):
    action = payload.get("action")
    mapping = {"activate": "active", "activate_now": "active", "pause": "paused", "end": "ended", "draft": "draft"}  # "activate" → "scheduled" when its dates are still ahead
    if action not in mapping:
        raise HTTPException(400, "Action must be activate, activate_now, pause, end or draft")
    if action == "activate_now":
        end = payload.get("end_date")
        from datetime import datetime as _dt
        if not (isinstance(end, str) and _real_date(end)):
            raise HTTPException(400, "Activate now needs an end date like 2026-11-08")
        if end < _dt.now(cp.IST).date().isoformat():
            raise HTTPException(400, "The end date is in the past")
        await db[cp.COLL].update_one({"id": cid}, {"$set": {"manual_end": end}})
    try:
        c = await cp.set_status(cid, mapping[action], admin, manual=action == "activate_now")
    except LookupError:
        raise HTTPException(404, "Campaign not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    from core.utils import audit_log
    await audit_log(admin, f"campaign.{action}", "campaign", cid, {"version": c.get("version")})
    c.pop("history", None)
    return c


@router.post("/admin/campaigns/{cid}/rollback")
async def rollback(cid: str, admin: Dict[str, Any] = Depends(SUPER)):
    c = await db[cp.COLL].find_one({"id": cid})
    if not c or len(c.get("history") or []) < 2:
        raise HTTPException(400, "There is no earlier version to go back to")
    snap = {k: v for k, v in (c["history"][-2].get("snapshot") or {}).items() if k != "status"}
    await db[cp.COLL].update_one({"id": cid}, {"$set": {**snap, "updated_at": time.time()}, "$inc": {"version": 1}})
    await cp.sync_palette()
    return await get_campaign(cid, admin)


@router.get("/admin/campaigns/{cid}/preview")
async def preview(cid: str, _: Dict[str, Any] = Depends(SUPER)):
    """What customers would get — computed, nothing is published."""
    c = await db[cp.COLL].find_one({"id": cid}, {"_id": 0})
    if not c:
        raise HTTPException(404, "Campaign not found")
    return {"campaign": {**cp.public_view(c), "products": await cp._eligible_products(c)}, "plain_screens": list(cp.PLAIN_SCREENS)}
