"""Routes for Device Binding + SIM Binding (all under /api).

  POST /devices/register                 → issue this installation's device secret
  GET  /devices                          → my authorised devices (masked)
  POST /devices/{device_id}/revoke       → remove one of my devices
  GET  /verification/binding-status      → server truth for THIS installation
  POST /sim-binding/start                → challenge bound to user+device+SIM
  GET  /sim-binding/state                → poll: pending / sms_received / ...
  POST /sim-binding/confirm              → same installation re-reads its SIM
  POST /sim-binding/heartbeat            → SIM change / foreground re-check
  GET  /admin/binding/config             PATCH /admin/binding/config
  GET  /admin/binding/users              → per-user stages, masked
  POST /admin/binding/devices/{id}/revoke
  POST /admin/binding/sim/{user_id}/invalidate
  GET  /admin/binding/audit

The device secret travels in `X-Slangcart-Device: <device_id>:<secret>`.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import jwt
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request

from core import binding, sms_gateway
from core.config import JWT_ALGORITHM, JWT_SECRET
from core.db import db
from core.rate_limit import limiter
from core.security import get_current_user, require_admin_role
from core.utils import now_utc

router = APIRouter()
DEVICE_HEADER = "X-Slangcart-Device"


def _err(e: Exception):
    if isinstance(e, (binding.BindingError, sms_gateway.SmsGatewayError)):
        return HTTPException(status_code=e.status, detail={"code": e.code, "message": e.message})
    raise e


def _sid(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None
    try:
        return jwt.decode(auth[7:], JWT_SECRET, algorithms=[JWT_ALGORITHM]).get("sid")
    except Exception:
        return None


async def _device(user: Dict[str, Any], header: Optional[str]) -> Dict[str, Any]:
    dev = await binding.device_from_header(user, header)
    if not dev:
        raise HTTPException(status_code=403, detail={
            "code": "device_not_bound",
            "message": "This device isn't authorised yet. Authorise it and try again.",
        })
    return dev


# ════════════════════════════ customer ════════════════════════════

@router.post("/devices/register")
@limiter.limit("10/hour")
async def register_device(request: Request, payload: Dict[str, Any] = Body(...),
                          user: Dict[str, Any] = Depends(get_current_user)):
    try:
        return await binding.register_device(
            user, str(payload.get("installation_id") or ""),
            str(payload.get("platform") or request.headers.get("x-client-platform") or ""),
            str(payload.get("model") or request.headers.get("x-device-name") or ""),
            _sid(request),
        )
    except Exception as e:
        raise _err(e)


@router.get("/devices")
async def my_devices(user: Dict[str, Any] = Depends(get_current_user),
                     x_device: Optional[str] = Header(default=None, alias=DEVICE_HEADER)):
    me = await binding.device_from_header(user, x_device)
    rows = await db.device_bindings.find(
        {"user_id": user["id"], "status": "active"},
        {"_id": 0, "secret_hash": 0, "installation_id": 0, "session_id": 0},
    ).sort("created_at", -1).to_list(20)
    for r in rows:
        r["this_device"] = bool(me and me["id"] == r["id"])
        r["sim_bound"] = bool(await binding.active_sim(user, r["id"]))
    return {"devices": rows}


@router.post("/devices/{device_id}/revoke")
async def revoke_my_device(device_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    ok = await binding.revoke_device(device_id, user, "removed_by_owner", owner_id=user["id"],
                                     keep_sid=str(user.get("_sid") or ""))
    if not ok:
        raise HTTPException(status_code=404, detail="Device not found.")
    return {"ok": True}


@router.get("/verification/binding-status")
async def binding_status(user: Dict[str, Any] = Depends(get_current_user),
                         x_device: Optional[str] = Header(default=None, alias=DEVICE_HEADER)):
    state = await binding.evaluate(user, x_device)
    policy = await binding.get_policy()
    state["sms_gateway_available"] = await sms_gateway.is_available()
    state["policy"] = {k: policy[k] for k in ("sim_binding_enabled", "device_binding_enabled", "enforce_comm")}
    return state


@router.post("/sim-binding/start")
@limiter.limit("10/hour")
async def sim_start(request: Request, payload: Dict[str, Any] = Body(...),
                    user: Dict[str, Any] = Depends(get_current_user),
                    x_device: Optional[str] = Header(default=None, alias=DEVICE_HEADER)):
    policy = await binding.get_policy()
    if not policy["sim_binding_enabled"]:
        raise HTTPException(status_code=409, detail={"code": "sim_binding_off",
                                                     "message": "SIM verification is switched off."})
    device = await _device(user, x_device)
    if (request.headers.get("x-client-platform") or "").lower() != "android" or device.get("platform") != "android":
        raise HTTPException(status_code=409, detail={
            "code": "platform_unsupported",
            "message": "SIM verification needs the Slangcart Android app.",
        })
    if not (user.get("phone") and user.get("phone_verified")):
        raise HTTPException(status_code=409, detail={
            "code": "number_unverified",
            "message": "Verify your mobile number with the WhatsApp code first.",
        })
    try:
        sim = binding.clean_sim(payload.get("sim"))
        present = binding.present_fps(payload.get("reading"))
        if not any(s["sim_fp"] == sim["sim_fp"] for s in present):
            raise binding.BindingError("sim_not_present", "That SIM isn't active in this phone.", 409)
        # One live SIM challenge per installation.
        await db.sms_gateway_challenges.update_many(
            {"user_id": user["id"], "purpose": "sim_bind", "device_id": device["id"],
             "status": {"$in": ["pending", "sms_received"]}},
            {"$set": {"status": "superseded", "closed_at": now_utc().isoformat()}},
        )
        started = await sms_gateway.start_challenge(user, user["phone"], extra={
            "purpose": "sim_bind",
            "device_id": device["id"],
            "session_id": _sid(request),
            "sim_fp": sim["sim_fp"],
            "sim_slot": sim["slot_index"],
            "confirm_attempts": 0,
        })
    except Exception as e:
        raise _err(e)
    await binding.audit(user["id"], device["id"], "sim.challenge_started",
                        details={"challenge_id": started["challenge_id"], "slot": sim["slot_index"]})
    return started


@router.get("/sim-binding/state")
async def sim_state(challenge_id: str, user: Dict[str, Any] = Depends(get_current_user),
                    x_device: Optional[str] = Header(default=None, alias=DEVICE_HEADER)):
    device = await _device(user, x_device)
    row = await db.sms_gateway_challenges.find_one(
        {"id": challenge_id, "user_id": user["id"], "purpose": "sim_bind", "device_id": device["id"]},
        {"_id": 0, "status": 1, "expires_at": 1, "last_failure": 1},
    )
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    status = row["status"]
    if status == "pending" and row.get("expires_at", "") <= now_utc().isoformat():
        status = "expired"
    return {"status": status, "reason": row.get("last_failure")}


@router.post("/sim-binding/confirm")
@limiter.limit("30/hour")
async def sim_confirm(request: Request, payload: Dict[str, Any] = Body(...),
                      user: Dict[str, Any] = Depends(get_current_user),
                      x_device: Optional[str] = Header(default=None, alias=DEVICE_HEADER)):
    device = await _device(user, x_device)
    try:
        row = await binding.confirm(user, device, str(payload.get("challenge_id") or ""), payload.get("reading"))
    except Exception as e:
        raise _err(e)
    return {"ok": True, "binding": row, "status": await binding.evaluate(user, x_device)}


@router.post("/sim-binding/heartbeat")
async def sim_heartbeat(payload: Dict[str, Any] = Body(...),
                        user: Dict[str, Any] = Depends(get_current_user),
                        x_device: Optional[str] = Header(default=None, alias=DEVICE_HEADER)):
    device = await _device(user, x_device)
    return await binding.heartbeat(user, device, payload.get("reading"))


# ════════════════════════════ admin ════════════════════════════

@router.get("/admin/binding/config")
async def admin_config(_: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    policy = await binding.get_policy()
    sms_cfg = await sms_gateway.get_config()
    return {
        **policy,
        "otply_enabled": sms_cfg.get("otply_enabled", True),
        "sms_gateway_enabled": sms_cfg.get("enabled", False),
        "sms_gateway_available": await sms_gateway.is_available(),
        "require_both": sms_cfg.get("require_both", False),
        "counts": {
            "active_devices": await db.device_bindings.count_documents({"status": "active"}),
            "active_sim_bindings": await db.sim_device_bindings.count_documents({"status": "active"}),
            "rejected_24h": await db.binding_audit.count_documents({
                "event": "sim.confirm_rejected",
                "at": {"$gte": (now_utc().replace(microsecond=0) - __import__("datetime").timedelta(hours=24)).isoformat()},
            }),
        },
        "evidence_note": "SIM binding = SMS sender match + the bound installation's own SIM reading. "
                         "The gateway cannot identify the sending handset; the SIM reading is device-reported.",
    }


@router.patch("/admin/binding/config")
async def admin_patch(patch: Dict[str, Any] = Body(...),
                      admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    try:
        return {"ok": True, "config": await binding.save_policy(patch, admin)}
    except Exception as e:
        raise _err(e)


@router.get("/admin/binding/users")
async def admin_users(q: str = "", limit: int = 30,
                      _: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    limit = max(1, min(int(limit or 30), 100))
    match: Dict[str, Any] = {"status": "active"}
    user_ids = None
    q = (q or "").strip()
    if q:
        import re
        rx = {"$regex": re.escape(q), "$options": "i"}
        found = await db.users.find({"$or": [{"phone": rx}, {"email": rx}, {"name": rx}]},
                                    {"_id": 0, "id": 1}).to_list(limit)
        user_ids = [u["id"] for u in found]
        match["user_id"] = {"$in": user_ids}
    devices = await db.device_bindings.find(
        match, {"_id": 0, "secret_hash": 0, "installation_id": 0, "session_id": 0},
    ).sort("last_seen_at", -1).to_list(limit)
    ids = list({d["user_id"] for d in devices})
    users = {u["id"]: u for u in await db.users.find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1, "phone": 1, "phone_verified": 1}).to_list(len(ids) or 1)}
    sims = {s["device_id"]: s for s in await db.sim_device_bindings.find(
        {"device_id": {"$in": [d["id"] for d in devices]}, "status": "active"},
        {"_id": 0, "sim_fp": 0}).to_list(limit)}
    out = []
    for d in devices:
        u = users.get(d["user_id"], {})
        s = sims.get(d["id"])
        out.append({
            "device_id": d["id"], "user_id": d["user_id"], "name": u.get("name"),
            "mobile": binding.mask_mobile(u.get("phone")), "phone_verified": bool(u.get("phone_verified")),
            "platform": d.get("platform"), "model": d.get("model"),
            "created_at": d.get("created_at"), "last_seen_at": d.get("last_seen_at"),
            "sim_bound": bool(s), "sim_slot": s.get("slot_index") if s else None,
            "sim_carrier": s.get("carrier") if s else None,
            "sim_expires_at": s.get("expires_at") if s else None,
        })
    return {"devices": out}


@router.post("/admin/binding/devices/{device_id}/revoke")
async def admin_revoke(device_id: str, payload: Dict[str, Any] = Body(default={}),
                       admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    ok = await binding.revoke_device(device_id, admin, str(payload.get("reason") or "revoked_by_admin"))
    if not ok:
        raise HTTPException(status_code=404, detail="Device not found or already revoked.")
    return {"ok": True}


@router.post("/admin/binding/sim/{user_id}/invalidate")
async def admin_reverify(user_id: str, admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    n = await binding.invalidate_sim(user_id, None, "admin_reverify")
    await binding.audit(user_id, None, "admin.sim_reverify_requested", actor_id=admin.get("id"))
    return {"ok": True, "invalidated": n}


@router.get("/admin/binding/audit")
async def admin_audit(limit: int = 50, user_id: str = "",
                      _: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    limit = max(1, min(int(limit or 50), 200))
    q = {"user_id": user_id} if user_id else {}
    rows = await db.binding_audit.find(q, {"_id": 0}).sort("at", -1).to_list(limit)
    return {"events": rows}
