"""Android SMS Gateway — webhooks, customer verification and admin control.

Routes (all behind the /api ingress prefix):

  POST /api/v1/sms-gateway/incoming      ← gateway app forwards received SMS
  GET  /api/v1/sms-gateway/status        ← gateway app's delivery-status ping
  POST /api/me/mobile/sms-verify/start   → mint a challenge for the composer
  GET  /api/me/mobile/sms-verify/state   → poll the result (never trusts the app)
  POST /api/me/mobile/sms-verify/cancel  → drop the pending challenge
  GET  /api/verification/methods         → which methods the app may offer
  GET  /api/admin/sms-gateway/config     → admin panel status + checklist
  PATCH/api/admin/sms-gateway/config
  POST /api/admin/sms-gateway/test-send  → provider configuration test
  GET  /api/admin/sms-gateway/log        → recent provider / webhook events

The app can never declare a number verified. Only this module, after an
authenticated forwarded SMS matches an unexpired, unused challenge whose
sender equals the number being claimed, writes `phone_verified`.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from core import otply, sms_gateway
from core.db import db
from core.security import get_current_user, require_admin_role
from core.utils import now_utc, serialize_user

logger = logging.getLogger("sms_gateway")
router = APIRouter()

#: "SC LOGIN <challenge>" — case-insensitive, tolerant of extra whitespace
#: because some keyboards capitalise or add a trailing newline.
CHALLENGE_RE = re.compile(
    rf"^{sms_gateway.MESSAGE_PREFIX}\s+([A-Za-z0-9_-]{{8,64}})\s*$",
    re.IGNORECASE,
)


class StartRequest(BaseModel):
    mobile: str = Field(..., description="10-digit Indian mobile number to verify")


# ════════════════════ customer-originated verification ════════════════════

@router.post("/me/mobile/sms-verify/start")
async def start_sms_verification(
    payload: StartRequest,
    user: Dict[str, Any] = Depends(get_current_user),
):
    """Mint a challenge. The reply tells the app WHAT to put in the composer —
    it is not, and can never be, proof of anything."""
    try:
        mobile = sms_gateway.normalise_mobile(payload.mobile)
    except sms_gateway.SmsGatewayError as e:
        raise HTTPException(status_code=e.status, detail=e.message)

    clash = await db.users.find_one(
        {"phone": mobile, "id": {"$ne": user["id"]}}, {"_id": 0, "email": 1},
    )
    if clash:
        raise HTTPException(
            status_code=409,
            detail="This number is already on another Slangcart account. Sign in to that account instead.",
        )

    # One pending challenge per person keeps the audit trail readable.
    await db.sms_gateway_challenges.update_many(
        {"user_id": user["id"], "status": "pending", "purpose": {"$ne": "sim_bind"}},
        {"$set": {"status": "superseded", "closed_at": now_utc().isoformat()}},
    )
    try:
        return await sms_gateway.start_challenge(user, mobile)
    except sms_gateway.SmsGatewayError as e:
        raise HTTPException(status_code=e.status, detail=e.message)


@router.get("/me/mobile/sms-verify/state")
async def sms_verification_state(user: Dict[str, Any] = Depends(get_current_user)):
    """What the backend knows — the app polls this after the SMS is sent."""
    row = await db.sms_gateway_challenges.find_one(
        {"user_id": user["id"], "purpose": {"$ne": "sim_bind"}},
        {"_id": 0, "id": 1, "mobile": 1, "status": 1, "expires_at": 1,
         "verified_at": 1, "last_failure": 1, "created_at": 1},
        sort=[("created_at", -1)],
    )
    if not row:
        return {"status": "none"}
    status = row["status"]
    if status == "pending" and row.get("expires_at", "") <= now_utc().isoformat():
        status = "expired"
    fresh = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    return {
        "status": status,
        "mobile": row.get("mobile"),
        "expires_at": row.get("expires_at"),
        "verified_at": row.get("verified_at"),
        "reason": row.get("last_failure"),
        "user": serialize_user(fresh) if status == "verified" else None,
    }


@router.post("/me/mobile/sms-verify/cancel")
async def cancel_sms_verification(user: Dict[str, Any] = Depends(get_current_user)):
    """The customer closed the composer without sending."""
    res = await db.sms_gateway_challenges.update_many(
        {"user_id": user["id"], "status": "pending", "purpose": {"$ne": "sim_bind"}},
        {"$set": {"status": "cancelled", "closed_at": now_utc().isoformat()}},
    )
    return {"ok": True, "cancelled": res.modified_count}


@router.get("/verification/methods")
async def verification_methods():
    """Which mobile-verification methods the app may offer right now.

    WhatsApp (OTPly) and the SMS gateway are independent: either, both or
    neither can be live, and neither one's success satisfies the other.
    """
    cfg = await sms_gateway.get_config()
    sms_ready = await sms_gateway.is_available()
    # Configured AND switched on — an admin turning OTPly off must actually
    # stop it, and the app must stop offering it.
    whatsapp_ready = _otply_ready() and await sms_gateway.otply_allowed()
    return {
        "whatsapp_otp": {
            "available": whatsapp_ready,
            "configured": _otply_ready(),
            "enabled": bool(cfg.get("otply_enabled", True)),
        },
        # Both methods off → verification is LOCKED, never bypassed.
        "locked": not whatsapp_ready and not sms_ready,
        "locked_message": (
            "Mobile verification is temporarily unavailable. You can keep shopping — "
            "please try again later."
        ) if (not whatsapp_ready and not sms_ready) else None,
        # Dual policy: when on, one successful method is not enough.
        "require_both": bool(cfg.get("require_both", False)),
        "sms_gateway": {
            "available": sms_ready,
            # "fallback" → show only when WhatsApp is unavailable or failed
            # "always"   → show next to the WhatsApp code
            "policy": cfg.get("policy", "fallback"),
            "send_to": cfg.get("sim_number") if sms_ready else None,
        },
    }


# ════════════════════════════ webhooks ════════════════════════════

@router.post("/v1/sms-gateway/incoming")
async def incoming_sms(
    request: Request,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    """The gateway app forwards a received SMS here.

    Documented payload: {"type","sender","message","timestamp"} with the
    forwarding secret in X-API-Key. The reply body is read by the gateway as
    an optional auto-reply (`sms_text`), so it must never carry a secret.
    """
    try:
        sms_gateway.check_incoming_key(x_api_key)
    except sms_gateway.SmsGatewayError as e:
        await _bump("failed_webhooks")
        raise HTTPException(status_code=e.status, detail=e.message)

    try:
        payload = await request.json()
    except Exception:
        await _bump("failed_webhooks")
        raise HTTPException(status_code=400, detail="Body must be JSON")
    if not isinstance(payload, dict):
        await _bump("failed_webhooks")
        raise HTTPException(status_code=400, detail="Body must be a JSON object")

    if str(payload.get("type") or "") != "incoming_sms":
        await _bump("failed_webhooks")
        raise HTTPException(status_code=400, detail="Unsupported event type")

    raw_sender = str(payload.get("sender") or "")
    message = str(payload.get("message") or "")
    if not raw_sender or not message:
        await _bump("failed_webhooks")
        raise HTTPException(status_code=400, detail="sender and message are required")

    # Timestamps arrive in milliseconds. A wildly out-of-range value means a
    # replayed or hand-crafted event.
    ts_raw = payload.get("timestamp")
    try:
        ts_ms = int(ts_raw)
    except (TypeError, ValueError):
        await _bump("failed_webhooks")
        raise HTTPException(status_code=400, detail="timestamp must be a unix time in milliseconds")
    now = now_utc()
    skew = abs((now.timestamp() * 1000 - ts_ms) / 1000)
    if ts_ms <= 0 or skew > sms_gateway.MAX_EVENT_SKEW_SECONDS:
        await _bump("failed_webhooks")
        raise HTTPException(status_code=400, detail="timestamp is outside the accepted window")

    fingerprint = sms_gateway.event_fingerprint(payload)
    try:
        await db.sms_gateway_events.insert_one({
            "event_id": fingerprint,
            "sender_raw": raw_sender[-14:],
            "received_at": now.isoformat(),
            "gateway_timestamp": ts_ms,
            "is_challenge": bool(CHALLENGE_RE.match(message.strip())),
        })
    except DuplicateKeyError:
        # The same forwarded SMS arriving twice must be a no-op, not a second
        # verification. Answer 200 so the gateway stops retrying.
        logger.info("sms gateway: duplicate forwarded event ignored")
        return JSONResponse({})

    await db.settings.update_one(
        {"id": sms_gateway.SETTINGS_ID},
        {"$set": {"last_incoming_at": now.isoformat()}},
        upsert=True,
    )

    try:
        sender = sms_gateway.normalise_mobile(raw_sender)
    except sms_gateway.SmsGatewayError:
        # Not an Indian mobile (short code, promo sender). Accept and ignore.
        return JSONResponse({})

    if await db.sms_gateway_events.count_documents({
        "sender_raw": raw_sender[-14:],
        "received_at": {"$gte": (now - timedelta(hours=1)).isoformat()},
    }) > sms_gateway.MAX_INCOMING_PER_SENDER_HOUR:
        logger.warning("sms gateway: sender over the hourly incoming limit")
        return JSONResponse({})

    match = CHALLENGE_RE.match(message.strip())
    if not match:
        return JSONResponse({})      # ordinary SMS — nothing to do, no reply

    claimed = await sms_gateway.claim_challenge(sender, match.group(1), fingerprint)
    if not claimed:
        await sms_gateway.record_failure(sender, "challenge_mismatch")
        await _bump("failed_matches")
        # Never say WHY in the reply: that body can be sent back as an SMS.
        return JSONResponse({})

    if claimed.get("purpose") == "sim_bind":
        # Sender + challenge match is only HALF of SIM Binding: the gateway
        # cannot tell which handset sent it. The bound installation must now
        # confirm the SIM is still inside it (core.binding.confirm).
        from core import binding
        await binding.on_sms_matched(claimed, fingerprint)
        return JSONResponse({})

    verified = await _mark_number_verified(claimed)
    if not verified:
        await db.sms_gateway_challenges.update_one(
            {"id": claimed["id"]},
            {"$set": {"status": "conflict", "last_failure": "number_taken",
                      "last_failure_at": now.isoformat()}},
        )
        return JSONResponse({})

    await db.settings.update_one(
        {"id": sms_gateway.SETTINGS_ID},
        {"$set": {"last_verified_at": now.isoformat()}},
        upsert=True,
    )
    await db.audit_logs.insert_one({
        "id": fingerprint[:24],
        "actor_id": claimed["user_id"],
        "action": "mobile.verified_by_sms_gateway",
        "entity": "user",
        "entity_id": claimed["user_id"],
        "details": {"method": "sms_gateway", "challenge_id": claimed["id"]},
        "timestamp": now.isoformat(),
    })

    cfg = await sms_gateway.get_config()
    if cfg.get("auto_reply"):
        # The gateway sends this text back to the customer from the same SIM.
        return JSONResponse({"sms_text": "Slangcart: your mobile number is verified. You can return to the app."})
    return JSONResponse({})


@router.get("/v1/sms-gateway/status")
async def delivery_status_unsigned():
    """Old unsigned address — refused so nobody can fake delivery updates."""
    await _bump("failed_webhooks")
    raise HTTPException(status_code=401, detail="Unauthorized")


@router.get("/v1/sms-gateway/status/{token}")
async def delivery_status(
    token: str,
    id: str = "",
    status: str = "",
    timestamp: Optional[int] = None,
    error: Optional[str] = None,
):
    """Delivery state of an OUTGOING SMS. Sent once, never retried, and it
    says nothing about customer verification. The secret token in the path is
    added by send_sms to every message's callback URL."""
    try:
        sms_gateway.check_status_token(token)
    except sms_gateway.SmsGatewayError as e:
        await _bump("failed_webhooks")
        raise HTTPException(status_code=e.status, detail=e.message)
    allowed = {"sending", "sent", "delivered", "failed", "expired"}
    if not id or status not in allowed:
        raise HTTPException(status_code=400, detail="id and a valid status are required")
    # Only messages this server actually sent can be updated — no new rows.
    res = await db.sms_gateway_messages.update_one(
        {"sms_id": str(id)[:80]},
        {"$set": {
            "status": status,
            "error": (error or "")[:200] or None,
            "status_at": now_utc().isoformat(),
            "gateway_timestamp": timestamp,
        }},
    )
    return {"ok": bool(res.matched_count)}


# ════════════════════════════ admin ════════════════════════════

@router.get("/admin/sms-gateway/config")
async def admin_get_config(_: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    cfg = await sms_gateway.get_config()
    backend = _public_base()
    last_msg = await db.sms_gateway_messages.find_one({}, {"_id": 0}, sort=[("created_at", -1)])
    return {
        "enabled": cfg.get("enabled", False),
        "sim_number": cfg.get("sim_number", ""),
        "policy": cfg.get("policy", "fallback"),
        "auto_reply": cfg.get("auto_reply", False),
        # Never the key itself — only whether the server has one.
        "otply_enabled": cfg.get("otply_enabled", True),
        "require_both": cfg.get("require_both", False),
        "api_key_set": sms_gateway.api_key_configured(),
        "incoming_key_set": sms_gateway.incoming_key_configured(),
        "incoming_webhook_url": f"{backend}/api/v1/sms-gateway/incoming" if backend else "/api/v1/sms-gateway/incoming",
        # Added automatically (with its secret token) to every SMS we send;
        # nothing to paste into the gateway app.
        "status_webhook_url": "added automatically to each SMS (secured)",
        "status_webhook_secured": bool(sms_gateway.status_token()),
        "available": await sms_gateway.is_available(),
        "last_incoming_at": cfg.get("last_incoming_at"),
        "last_verified_at": cfg.get("last_verified_at"),
        "last_send_code": cfg.get("last_send_code"),
        "last_send_at": cfg.get("last_send_at"),
        "failed_webhooks": cfg.get("failed_webhooks", 0),
        "failed_matches": cfg.get("failed_matches", 0),
        "verified_total": await db.sms_gateway_challenges.count_documents({"status": "verified"}),
        "pending_total": await db.sms_gateway_challenges.count_documents({"status": "pending"}),
        "last_outgoing": last_msg,
        "whatsapp_otp_available": _otply_ready(),
    }


@router.patch("/admin/sms-gateway/config")
async def admin_patch_config(
    patch: Dict[str, Any] = Body(...),
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    try:
        cfg = await sms_gateway.save_config(patch)
    except sms_gateway.SmsGatewayError as e:
        raise HTTPException(status_code=e.status, detail=e.message)
    return {"ok": True, "config": {k: v for k, v in cfg.items() if k != "id"}}


@router.post("/admin/sms-gateway/test-send")
async def admin_test_send(
    payload: Dict[str, Any] = Body(...),
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Send one real SMS to prove the gateway phone is reachable.

    This tests the OUTGOING path and the provider credentials only. It does
    NOT verify any customer, and the response says so explicitly.
    """
    mobile = str(payload.get("mobile") or "")
    message = str(payload.get("message") or "Slangcart gateway test. No action needed.")
    backend = _public_base()
    hook = f"{backend}/api/v1/sms-gateway/status" if backend.startswith("https://") else None
    try:
        res = await sms_gateway.send_sms(mobile, message, status_webhook=hook)
    except sms_gateway.SmsGatewayError as e:
        raise HTTPException(status_code=e.status, detail=e.message)
    await db.audit_logs.insert_one({
        "id": f"smstest-{res.get('sms_id') or now_utc().timestamp()}",
        "actor_id": admin.get("id"),
        "actor_email": admin.get("email"),
        "action": "sms_gateway.test_send",
        "entity": "sms",
        "entity_id": res.get("sms_id"),
        "details": {"queued": True},
        "timestamp": now_utc().isoformat(),
    })
    return {
        **res,
        "note": "Queued to the gateway phone. 'queued' is not delivery, and this "
                "does not verify any customer number.",
    }


@router.get("/admin/sms-gateway/log")
async def admin_log(
    limit: int = 50,
    _: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    limit = max(1, min(int(limit or 50), 200))
    events = await db.sms_gateway_log.find({}, {"_id": 0}).sort("at", -1).to_list(limit)
    incoming = await db.sms_gateway_events.find(
        {}, {"_id": 0, "event_id": 0},
    ).sort("received_at", -1).to_list(limit)
    challenges = await db.sms_gateway_challenges.find(
        {}, {"_id": 0, "challenge_hash": 0},
    ).sort("created_at", -1).to_list(limit)
    return {"provider_events": events, "incoming": incoming, "challenges": challenges}


# ───────────────────────────── helpers ─────────────────────────────

def _public_base() -> str:
    """The HTTPS base URL the gateway phone must call. Read from the
    environment — never hardcoded, so preview and production each report
    their own address for the admin to paste into the Android app."""
    import os
    for key in ("EXPO_BACKEND_URL", "APP_URL", "PUBLIC_BACKEND_URL"):
        value = (os.environ.get(key) or "").strip().rstrip("/")
        if value.startswith("https://"):
            return value
    return ""


def _otply_ready() -> bool:
    try:
        otply._api_key()
        return True
    except Exception:
        return False


async def _bump(field: str) -> None:
    await db.settings.update_one(
        {"id": sms_gateway.SETTINGS_ID},
        {"$inc": {field: 1}, "$set": {f"{field}_at": now_utc().isoformat()}},
        upsert=True,
    )


async def _mark_number_verified(claimed: Dict[str, Any]) -> bool:
    """Write the verified number onto the SAME account. False on a clash."""
    mobile = claimed["mobile"]
    user_id = claimed["user_id"]
    clash = await db.users.find_one({"phone": mobile, "id": {"$ne": user_id}}, {"_id": 0, "id": 1})
    if clash:
        return False
    try:
        await db.users.update_one(
            {"id": user_id},
            {"$set": {
                "phone": mobile,
                "phone_verified": True,
                "phone_verified_at": now_utc().isoformat(),
                "phone_verified_method": "sms_gateway",
            }},
        )
    except DuplicateKeyError:
        return False
    return True
