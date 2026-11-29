"""Campaign engine (Nov 2026) — festivals, seasons and important days as DATA.

One `campaigns` collection. A campaign = calendar entry + theme tokens +
per-screen backgrounds + banner + product rules + regions + intensity.
Admins add events at any time (no app update). Movable festival dates are
entered per year and must be marked verified before they can go live.

Activation reuses the existing branding mechanism (colours/gradient written to
settings{id:"branding"} with the pre-festival backup, `theme_version` bump) so
the whole app re-themes exactly like the existing festival themes; ending /
expiry restores the saved brand palette. Backgrounds, banner and products are
served by `/campaigns/active`, resolved per customer pincode (state / pincode
targeting) with a national fallback. Prices, wallet and payments are never touched.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.db import db

log = logging.getLogger("campaigns")
IST = timezone(timedelta(hours=5, minutes=30))
COLL = "campaigns"
SCREENS = ("shop", "services", "dashboard", "friends", "profile", "product", "notifications")
# Screens that always stay plain (money, security, checkout).
PLAIN_SCREENS = ("checkout", "cart", "wallet", "payment", "kyc", "verification")

_FIXED = [  # id, name, kind, month, "MM-DD" (fixed Gregorian date) or None (movable — admin enters each year), states
    ("new_year", "New Year", "day", 1, "01-01", []), ("sankranti", "Sankranti", "festival", 1, "01-14", ["Andhra Pradesh", "Telangana", "Karnataka"]),
    ("pongal", "Pongal", "festival", 1, "01-14", ["Tamil Nadu"]), ("republic_day", "Republic Day", "day", 1, "01-26", []),
    ("winter_sale", "Winter Sale", "season", 1, None, []), ("valentines_day", "Valentine's Day", "day", 2, "02-14", []),
    ("wedding_season", "Wedding Season", "season", 2, None, []), ("womens_day", "International Women's Day", "day", 3, "03-08", []),
    ("holi", "Holi", "festival", 3, None, []), ("ugadi", "Ugadi", "festival", 3, None, ["Andhra Pradesh", "Telangana", "Karnataka"]),
    ("gudi_padwa", "Gudi Padwa", "festival", 3, None, ["Maharashtra"]), ("eid_al_fitr", "Eid al-Fitr", "festival", 3, None, []),
    ("consumer_rights_day", "World Consumer Rights Day", "day", 3, "03-15", []), ("summer_sale", "Summer Sale", "season", 4, None, []),
    ("baisakhi", "Baisakhi", "festival", 4, "04-13", ["Punjab", "Haryana"]), ("vishu", "Vishu", "festival", 4, "04-14", ["Kerala"]),
    ("tamil_new_year", "Tamil New Year", "festival", 4, "04-14", ["Tamil Nadu"]), ("akshaya_tritiya", "Akshaya Tritiya", "festival", 4, None, []),
    ("world_health_day", "World Health Day", "day", 4, "04-07", []), ("earth_day", "Earth Day", "day", 4, "04-22", []),
    ("mahavir_jayanti", "Mahavir Jayanti", "festival", 4, None, []), ("good_friday", "Good Friday", "festival", 4, None, []),
    ("mothers_day", "Mother's Day", "day", 5, None, []), ("summer_essentials", "Summer Essentials", "season", 5, None, []),
    ("buddha_purnima", "Buddha Purnima", "festival", 5, None, []), ("school_holidays", "School Holidays", "season", 5, None, []),
    ("fathers_day", "Father's Day", "day", 6, None, []), ("environment_day", "World Environment Day", "day", 6, "06-05", []),
    ("yoga_day", "International Yoga Day", "day", 6, "06-21", []), ("eid_al_adha", "Eid al-Adha", "festival", 6, None, []),
    ("monsoon_ready", "Monsoon Ready", "season", 7, None, []), ("rath_yatra", "Rath Yatra", "festival", 7, None, ["Odisha"]),
    ("guru_purnima", "Guru Purnima", "festival", 7, None, []), ("independence_day", "Independence Day", "day", 8, "08-15", []),
    ("raksha_bandhan", "Raksha Bandhan", "festival", 8, None, []), ("onam", "Onam", "festival", 8, None, ["Kerala"]),
    ("janmashtami", "Krishna Janmashtami", "festival", 8, None, []), ("photography_day", "World Photography Day", "day", 8, "08-19", []),
    ("ganesh_chaturthi", "Ganesh Chaturthi", "festival", 9, None, []), ("teachers_day", "Teachers' Day", "day", 9, "09-05", []),
    ("literacy_day", "International Literacy Day", "day", 9, "09-08", []), ("tourism_day", "World Tourism Day", "day", 9, "09-27", []),
    ("back_to_school", "Back to School", "season", 6, None, []), ("gandhi_jayanti", "Gandhi Jayanti", "day", 10, "10-02", []),
    ("navratri", "Navratri", "festival", 10, None, []), ("dussehra", "Dussehra", "festival", 10, None, []),
    ("world_food_day", "World Food Day", "day", 10, "10-16", []), ("deepavali", "Diwali Mega Sale", "festival", 10, None, []),
    ("childrens_day", "Children's Day", "day", 11, "11-14", []), ("mens_day", "International Men's Day", "day", 11, "11-19", []),
    ("guru_nanak_jayanti", "Guru Nanak Jayanti", "festival", 11, None, []), ("human_rights_day", "Human Rights Day", "day", 12, "12-10", []),
    ("christmas", "Christmas", "festival", 12, "12-25", []), ("year_end_sale", "Year-End Sale", "season", 12, None, []),
    ("harvest_season", "Harvest Season", "season", 11, None, []), ("home_cleaning", "Home Cleaning Season", "season", 10, None, []),
]
SEASON_CATEGORIES = {
    "summer_sale": ["Fruits", "Beverages", "Ice Cream", "Fans", "Coolers", "Summer Clothing", "Personal Care"],
    "monsoon_ready": ["Umbrellas", "Raincoats", "Footwear", "Cleaning", "Mosquito Protection"],
    "winter_sale": ["Warm Clothing", "Blankets", "Heaters", "Hot Beverages"],
    "deepavali": ["Decorations", "Pooja Essentials", "Sweets", "Snacks", "Gifts", "Clothing", "Lighting"],
}


def _now() -> float:
    return time.time()


async def seed_catalogue() -> int:
    """Insert catalogue entries that don't exist yet (never overwrites admin edits)."""
    n = 0
    for cid, name, kind, month, fixed, states in _FIXED:
        res = await db[COLL].update_one({"id": cid}, {"$setOnInsert": {
            "id": cid, "name": name, "kind": kind, "month": month, "fixed_date": fixed, "dates": [],
            "regions": {"states": states, "pincodes": []}, "intensity": 1, "colors": {}, "gradient": {},
            "backgrounds": {}, "banner": {"title": name, "subtitle": ""},
            "products": {"mode": "categories", "categories": SEASON_CATEGORIES.get(cid, []), "product_ids": []},
            "status": "draft", "priority": 50 if kind == "festival" else 30, "version": 1, "history": [],
            "created_at": _now(), "builtin": True}}, upsert=True)
        n += 1 if res.upserted_id else 0
    await db[COLL].create_index("id", unique=True)
    await db[COLL].create_index([("status", 1), ("priority", -1)])
    return n


def window_for(c: Dict[str, Any], at: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The verified date window that contains `at` (IST), or the next upcoming one."""
    at = (at or datetime.now(timezone.utc)).astimezone(IST)
    wins = [dict(w) for w in (c.get("dates") or []) if w.get("verified")]
    if c.get("fixed_date"):
        mm, dd = c["fixed_date"].split("-")
        for y in (at.year - 1, at.year, at.year + 1):
            d = f"{y}-{mm}-{dd}"
            wins.append({"start": d, "end": d, "verified": True, "recurring": True})
    best = None
    for w in wins:
        s = datetime.fromisoformat(w["start"]).replace(tzinfo=IST)
        e = datetime.fromisoformat(w["end"]).replace(tzinfo=IST) + timedelta(days=1)
        if s <= at < e:
            return {**w, "live": True}
        if s > at and (best is None or w["start"] < best["start"]):
            best = w
    return {**best, "live": False} if best else None


def _region_ok(c: Dict[str, Any], state: Optional[str], pincode: Optional[str]) -> bool:
    r = c.get("regions") or {}
    pins, states = r.get("pincodes") or [], r.get("states") or []
    if not pins and not states:
        return True
    return bool((pincode and pincode in pins) or (state and state in states))


async def _eligible_products(c: Dict[str, Any], limit: int = 30) -> List[Dict[str, Any]]:
    rules = c.get("products") or {}
    approved = [u["id"] async for u in db.users.find({"is_vendor": True, "vendor_status": "approved", "is_blocked": {"$ne": True}}, {"_id": 0, "id": 1})]
    q: Dict[str, Any] = {"vendor_id": {"$in": approved}, "is_blocked": {"$ne": True}, "is_hidden": {"$ne": True},
                         "price": {"$gt": 0}, "$or": [{"stock": {"$gt": 0}}, {"stock": {"$exists": False}}]}
    if rules.get("mode") == "manual":
        q["id"] = {"$in": (rules.get("product_ids") or [])[:200]}
    elif rules.get("categories"):
        q["category"] = {"$in": rules["categories"]}
    else:
        return []
    return await db.products.find(q, {"_id": 0, "id": 1, "name": 1, "price": 1, "mrp": 1, "image_url": 1, "category": 1, "vendor_id": 1}) \
        .limit(limit).to_list(limit)


def public_view(c: Dict[str, Any]) -> Dict[str, Any]:
    return {k: c.get(k) for k in ("id", "name", "kind", "intensity", "colors", "gradient", "backgrounds", "banner", "version", "priority")}


async def resolve(pincode: Optional[str] = None) -> Dict[str, Any]:
    """Primary (highest priority) live campaign for this customer + secondary ones as promo sections."""
    state = None
    if pincode:
        p = await db.pincodes.find_one({"pincode": str(pincode)}, {"_id": 0, "state": 1})
        state = (p or {}).get("state")
    live = []
    async for c in db[COLL].find({"status": "active"}).sort("priority", -1):
        if _region_ok(c, state, pincode) and ((window_for(c) or {}).get("live") or c.get("activated_manually")):
            live.append(c)
    if not live:
        return {"campaign": None, "secondary": [], "plain_screens": list(PLAIN_SCREENS)}
    primary = live[0]
    return {"campaign": {**public_view(primary), "products": await _eligible_products(primary)},
            "secondary": [{"id": c["id"], "name": c["name"], "banner": c.get("banner")} for c in live[1:3]],
            "plain_screens": list(PLAIN_SCREENS)}


# ── Activation reuses the existing branding palette mechanism ───────

async def _apply_palette(c: Dict[str, Any]) -> None:
    from core.festival_themes import DEFAULT_PALETTE, DEFAULT_GRADIENT
    st = await db.settings.find_one({"id": "branding"}) or {}
    base_c = dict(st.get("pre_festival_colors") or {}) if (st.get("festival") or {}).get("id") else dict(st.get("colors") or DEFAULT_PALETTE)
    base_g = dict(st.get("pre_festival_gradient") or {}) if (st.get("festival") or {}).get("id") else dict(st.get("gradient") or DEFAULT_GRADIENT)
    colors = {**DEFAULT_PALETTE, **base_c, **{k: v for k, v in (c.get("colors") or {}).items() if v}}
    grad = {**DEFAULT_GRADIENT, **base_g, **{k: v for k, v in (c.get("gradient") or {}).items() if v}}
    await db.settings.update_one({"id": "branding"}, {"$set": {
        "colors": colors, "gradient": grad, "pre_festival_colors": base_c, "pre_festival_gradient": base_g,
        "festival": {"id": c["id"], "name": c["name"], "subtitle": (c.get("banner") or {}).get("subtitle") or "",
                     "icon": "star", "decor": {}, "artwork": {}, "banner_text": {}, "campaign": True},
        "theme_version": int(_now() * 1000)}}, upsert=True)


async def _restore_palette() -> None:
    st = await db.settings.find_one({"id": "branding"}) or {}
    if not (st.get("festival") or {}).get("campaign"):
        return                                  # a manual festival theme is in charge — leave it
    upd: Dict[str, Any] = {"theme_version": int(_now() * 1000)}
    if st.get("pre_festival_colors"):
        upd["colors"] = st["pre_festival_colors"]
    if st.get("pre_festival_gradient"):
        upd["gradient"] = st["pre_festival_gradient"]
    await db.settings.update_one({"id": "branding"}, {"$set": upd, "$unset": {"festival": "", "pre_festival_colors": "", "pre_festival_gradient": ""}})


async def _bust() -> None:
    try:
        from routes.branding import bust_branding_cache  # type: ignore
        bust_branding_cache()
    except Exception:
        pass


async def set_status(cid: str, status: str, actor: Optional[Dict[str, Any]], *, manual: bool = False) -> Dict[str, Any]:
    c = await db[COLL].find_one({"id": cid})
    if not c:
        raise LookupError("No such campaign")
    if status == "active" and not manual:
        w = window_for(c)
        if not w:
            raise ValueError("No verified date is set. Add and verify this year's dates, or use Activate now with an end date.")
        if not w.get("live"):
            status = "scheduled"               # goes live automatically on its start date (IST)
    snap = {k: c.get(k) for k in ("colors", "gradient", "backgrounds", "banner", "products", "regions", "intensity", "dates", "status")}
    await db[COLL].update_one({"id": cid}, {"$set": {"status": status, "activated_manually": manual if status == "active" else False,
                                                     "updated_at": _now(), "updated_by": (actor or {}).get("id")},
                                            "$inc": {"version": 1},
                                            "$push": {"history": {"$each": [{"at": _now(), "by": (actor or {}).get("id"), "status": status, "snapshot": snap}], "$slice": -20}}})
    await sync_palette()
    return await db[COLL].find_one({"id": cid}, {"_id": 0})


async def sync_palette() -> None:
    """The app palette follows the highest-priority live NATIONAL campaign (regional
    ones only change banner / backgrounds / products, so nobody gets another region's colours)."""
    top = None
    async for c in db[COLL].find({"status": "active"}).sort("priority", -1):
        r = c.get("regions") or {}
        if not (r.get("states") or r.get("pincodes")) and ((window_for(c) or {}).get("live") or c.get("activated_manually")):
            top = c
            break
    st = await db.settings.find_one({"id": "branding"}) or {}
    cur = (st.get("festival") or {})
    if cur.get("id") and not cur.get("campaign"):
        return                     # a manual festival theme (e.g. Deepavali) is in charge — never replace or erase it
    if top and any((top.get("colors") or {}).values()):
        if cur.get("id") != top["id"] or cur.get("version") != top.get("version"):
            await _apply_palette(top)
            await db.settings.update_one({"id": "branding"}, {"$set": {"festival.version": top.get("version")}})
    else:
        await _restore_palette()
    await _bust()


async def tick() -> None:
    """Expire campaigns whose window ended (manual ones end at manual_end); keep palette in sync."""
    now = datetime.now(timezone.utc)
    async for c in db[COLL].find({"status": "active"}):
        if c.get("activated_manually"):
            end = c.get("manual_end")
            if end and datetime.fromisoformat(end).replace(tzinfo=IST) + timedelta(days=1) <= now.astimezone(IST):
                await set_status(c["id"], "ended", None)
        elif not (window_for(c, now) or {}).get("live"):
            await set_status(c["id"], "ended", None)      # its window is over → restore normal look
    async for c in db[COLL].find({"status": "scheduled"}):
        if (window_for(c, now) or {}).get("live"):
            await set_status(c["id"], "active", None)
    await sync_palette()


async def scheduler() -> None:
    from core.batch_jobs import acquire_lease
    owner = uuid.uuid4().hex
    await seed_catalogue()
    while True:
        try:
            if await acquire_lease("campaign_scheduler", owner, ttl=120):
                await tick()
        except Exception as e:  # noqa: BLE001
            log.warning("campaign scheduler: %s", e)
        await asyncio.sleep(60)
