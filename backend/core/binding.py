"""SIM Binding + Device Binding — two independent security controls.

Stages (each one separate, none satisfies another):

  1. NUMBER   — the account's mobile number was proven by OTPly (WhatsApp code)
                or, where allowed, by a customer-originated SMS.
  2. DEVICE   — THIS Slangcart installation holds a server-issued device
                secret (stored only as a SHA-256 hash here). A stolen access
                token without that secret is not this installation.
  3. SIM      — for THIS installation, the customer sent a one-time challenge
                by SMS from the registered number (gateway proves the sender
                number) AND this same installation, after the SMS arrived,
                re-read its own SIM subscriptions and the selected SIM was
                still present (salted subscription fingerprint match).

What this does NOT prove (stated, not hidden)
---------------------------------------------
The SMS gateway only sees {sender, message, timestamp}. It cannot say which
handset sent the SMS. Same-handset evidence therefore comes from the bound
installation's own SIM reading, which is client-reported. A genuine Slangcart
build on Handset A reports the SIM missing after it was moved to Handset B,
so SIMBIND-CRITICAL-001 is rejected — but a tampered build could lie. That is
why the result is recorded as `device_reported`, never as carrier-proven.

No IMEI / IMSI / ICCID / MSISDN is collected. The SIM fingerprint is
SHA-256(device_secret | subscriptionId | slot | mcc+mnc | carrierId) computed
on the handset, so it is meaningless on any other device or server.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.db import db
from core.utils import now_utc

POLICY_ID = "binding_policy"

DEFAULT_POLICY: Dict[str, Any] = {
    # Off by default: switching any of these on before the gateway phone and a
    # real Android build are tested would lock genuine customers out of chat.
    "sim_binding_enabled": False,
    "device_binding_enabled": False,
    "enforce_comm": False,
    "max_devices": 3,
    "sim_reverify_days": 30,
    "confirm_window_seconds": 600,
    "max_confirm_attempts": 5,
}

POLICY_LIMITS = {
    "max_devices": (1, 10),
    "sim_reverify_days": (1, 365),
    "confirm_window_seconds": (60, 1800),
    "max_confirm_attempts": (1, 10),
}

FP_LEN = 64  # hex SHA-256


class BindingError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ───────────────────────────── policy ─────────────────────────────

async def get_policy() -> Dict[str, Any]:
    row = await db.settings.find_one({"id": POLICY_ID}, {"_id": 0}) or {}
    return {**DEFAULT_POLICY, **{k: v for k, v in row.items() if k != "id"}}


async def save_policy(patch: Dict[str, Any], actor: Dict[str, Any]) -> Dict[str, Any]:
    clean: Dict[str, Any] = {}
    for key in ("sim_binding_enabled", "device_binding_enabled", "enforce_comm"):
        if key in patch:
            clean[key] = bool(patch[key])
    for key, (lo, hi) in POLICY_LIMITS.items():
        if key in patch:
            try:
                val = int(patch[key])
            except (TypeError, ValueError):
                raise BindingError("bad_value", f"{key} must be a whole number.")
            if not lo <= val <= hi:
                raise BindingError("bad_value", f"{key} must be between {lo} and {hi}.")
            clean[key] = val
    if clean:
        before = await get_policy()
        clean["updated_at"] = now_utc().isoformat()
        await db.settings.update_one({"id": POLICY_ID}, {"$set": clean}, upsert=True)
        await audit(None, None, "admin.policy_changed", actor_id=actor.get("id"), details={
            k: {"from": before.get(k), "to": v} for k, v in clean.items() if k != "updated_at"
        })
    return await get_policy()


# ───────────────────────────── helpers ─────────────────────────────

def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def mask_mobile(m: Optional[str]) -> str:
    m = m or ""
    return f"{m[:2]}••••••{m[-2:]}" if len(m) >= 6 else ("••••" if m else "")


async def audit(user_id: Optional[str], device_id: Optional[str], event: str,
                reason: Optional[str] = None, actor_id: Optional[str] = None,
                details: Optional[Dict[str, Any]] = None) -> None:
    """Append-only evidence log. Never secrets, fingerprints or full numbers."""
    await db.binding_audit.insert_one({
        "id": secrets.token_hex(10),
        "user_id": user_id,
        "device_id": device_id,
        "event": event,
        "reason": reason,
        "actor_id": actor_id,
        "details": details or {},
        "at": now_utc().isoformat(),
    })


def otply_verified(user: Dict[str, Any]) -> bool:
    """Number proven by the WhatsApp code (OTPly)."""
    if not user.get("phone") or not user.get("phone_verified"):
        return False
    if user.get("otply_verified_at"):
        return True
    # Rows verified before the method was recorded were OTP-only (the SMS
    # gateway always records its method).
    return (user.get("phone_verified_method") or "whatsapp_otp") == "whatsapp_otp"


def clean_sim(sim: Any) -> Dict[str, Any]:
    """Validate the handset's description of ONE selected SIM subscription."""
    if not isinstance(sim, dict):
        raise BindingError("bad_sim", "Select the SIM that holds your registered number.")
    fp = str(sim.get("sim_fp") or "").lower()
    if len(fp) != FP_LEN or any(c not in "0123456789abcdef" for c in fp):
        raise BindingError("bad_sim", "This SIM could not be read. Re-open the app and try again.")
    try:
        slot = int(sim.get("slot_index"))
    except (TypeError, ValueError):
        raise BindingError("bad_sim", "This SIM could not be read. Re-open the app and try again.")
    return {
        "sim_fp": fp,
        "slot_index": slot,
        "carrier": str(sim.get("carrier") or "")[:40],
        "mcc": str(sim.get("mcc") or "")[:3],
        "mnc": str(sim.get("mnc") or "")[:3],
        "is_esim": bool(sim.get("is_esim")),
    }


def present_fps(reading: Any) -> List[Dict[str, Any]]:
    """Subscriptions the handset reports as present RIGHT NOW."""
    if not isinstance(reading, dict) or reading.get("state") != "SIM_PRESENT":
        return []
    out = []
    for s in (reading.get("subs") or [])[:4]:
        try:
            out.append(clean_sim(s))
        except BindingError:
            continue
    return out


# ───────────────────────────── devices ─────────────────────────────

def parse_device_header(value: Optional[str]) -> Optional[tuple]:
    if not value or ":" not in value:
        return None
    device_id, secret = value.split(":", 1)
    device_id, secret = device_id.strip(), secret.strip()
    if not device_id or len(secret) < 32:
        return None
    return device_id, secret


async def device_from_header(user: Dict[str, Any], header: Optional[str]) -> Optional[Dict[str, Any]]:
    """The active device row this request proves it is, or None."""
    parsed = parse_device_header(header)
    if not parsed:
        return None
    device_id, secret = parsed
    row = await db.device_bindings.find_one(
        {"id": device_id, "user_id": user["id"], "status": "active"}, {"_id": 0},
    )
    if not row or not hmac.compare_digest(row.get("secret_hash", ""), _hash_secret(secret)):
        return None
    return row


async def register_device(user: Dict[str, Any], installation_id: str, platform: str,
                          model: str, sid: Optional[str]) -> Dict[str, Any]:
    installation_id = (installation_id or "").strip()[:64]
    if len(installation_id) < 16:
        raise BindingError("bad_installation", "This app installation could not be identified.")
    platform = (platform or "").lower()[:12]
    policy = await get_policy()
    now = now_utc().isoformat()

    # Same installation asking again (e.g. its stored secret was wiped): the
    # old row is REPLACED, and its SIM binding dies with it — a new secret is
    # a new proof, it does not inherit the old one.
    old = await db.device_bindings.find_one(
        {"user_id": user["id"], "installation_id": installation_id, "status": "active"}, {"_id": 0},
    )
    if old:
        await db.device_bindings.update_one(
            {"id": old["id"]}, {"$set": {"status": "replaced", "closed_at": now}},
        )
        await invalidate_sim(user["id"], old["id"], "device_replaced")
    else:
        active = await db.device_bindings.count_documents({"user_id": user["id"], "status": "active"})
        if active >= int(policy["max_devices"]):
            await audit(user["id"], None, "device.register_rejected", "device_limit")
            raise BindingError(
                "device_limit",
                f"You already have {active} authorised devices. Remove one in Settings or ask support.",
                status=409,
            )

    secret = secrets.token_urlsafe(32)
    row = {
        "id": secrets.token_hex(12),
        "user_id": user["id"],
        "installation_id": installation_id,
        "secret_hash": _hash_secret(secret),
        "platform": platform,
        "model": (model or "")[:60],
        "status": "active",
        "session_id": sid,
        "created_at": now,
        "last_seen_at": now,
    }
    await db.device_bindings.insert_one(dict(row))
    await audit(user["id"], row["id"], "device.registered", details={
        "platform": platform, "replaced": bool(old),
    })
    return {"device_id": row["id"], "device_secret": secret}


async def revoke_device(device_id: str, actor: Dict[str, Any], reason: str,
                        owner_id: Optional[str] = None, keep_sid: str = "") -> bool:
    """Remove a device. Nov 2026 — the login session that registered it is
    signed out too (its chat socket closes), unless it is the session doing
    the removing; before, a removed phone stayed signed in."""
    q: Dict[str, Any] = {"id": device_id, "status": "active"}
    if owner_id:
        q["user_id"] = owner_id
    row = await db.device_bindings.find_one_and_update(
        q, {"$set": {"status": "revoked", "closed_at": now_utc().isoformat(),
                     "revoked_by": actor.get("id"), "revoked_reason": reason[:120]}},
    )
    if not row:
        return False
    await invalidate_sim(row["user_id"], device_id, "device_revoked")
    sid = row.get("session_id") or ""
    signed_out = bool(sid and sid != keep_sid)
    if signed_out:
        from core.security import revoke_session
        await revoke_session(row["user_id"], sid)
    await audit(row["user_id"], device_id, "device.revoked", reason[:120], actor_id=actor.get("id"),
                details={"session_signed_out": signed_out})
    return True


# ───────────────────────────── SIM binding ─────────────────────────────

async def invalidate_sim(user_id: str, device_id: Optional[str], reason: str,
                         exclude_device: Optional[str] = None) -> int:
    q: Dict[str, Any] = {"user_id": user_id, "status": "active"}
    if device_id:
        q["device_id"] = device_id
    if exclude_device:
        q["device_id"] = {"$ne": exclude_device}
    now = now_utc().isoformat()
    res = await db.sim_device_bindings.update_many(
        q, {"$set": {"status": "invalid", "invalid_reason": reason, "invalid_at": now}},
    )
    # Pending SIM challenges for that device die too.
    cq: Dict[str, Any] = {"user_id": user_id, "purpose": "sim_bind",
                          "status": {"$in": ["pending", "sms_received"]}}
    if device_id:
        cq["device_id"] = device_id
    await db.sms_gateway_challenges.update_many(
        cq, {"$set": {"status": "invalidated", "last_failure": reason, "closed_at": now}},
    )
    if res.modified_count:
        await audit(user_id, device_id, "sim.invalidated", reason)
    return res.modified_count


async def active_sim(user: Dict[str, Any], device_id: str) -> Optional[Dict[str, Any]]:
    row = await db.sim_device_bindings.find_one(
        {"user_id": user["id"], "device_id": device_id, "status": "active"}, {"_id": 0},
    )
    if not row:
        return None
    if row.get("mobile") != user.get("phone"):
        await invalidate_sim(user["id"], device_id, "number_changed")
        return None
    if row.get("expires_at", "") <= now_utc().isoformat():
        await invalidate_sim(user["id"], device_id, "reverify_due")
        return None
    return row


async def on_sms_matched(claimed: Dict[str, Any], event_id: str) -> None:
    """Gateway delivered the right challenge from the right number.

    This is HALF the evidence. The challenge becomes `sms_received`; it is
    only turned into a binding by `confirm()` from the bound installation."""
    await db.sms_gateway_challenges.update_one(
        {"id": claimed["id"]},
        {"$set": {"status": "sms_received", "sms_received_at": now_utc().isoformat(),
                  "event_id": event_id}},
    )
    await audit(claimed["user_id"], claimed.get("device_id"), "sim.sms_matched",
                details={"challenge_id": claimed["id"]})


async def confirm(user: Dict[str, Any], device: Dict[str, Any], challenge_id: str,
                  reading: Any, session_id: Optional[str] = None) -> Dict[str, Any]:
    """Turn a gateway-matched, customer-SENT challenge into a SIM binding.

    Required, all together (fail closed): challenge of this account, this
    device and this login session; not expired, not used; the gateway's own
    originating-number metadata equals the registered number (never a number
    from the app, never the SMS text); the chosen SIM still in this phone.
    A code merely received/forwarded/read on a phone is never accepted."""
    policy = await get_policy()
    ch = await db.sms_gateway_challenges.find_one(
        {"id": challenge_id, "user_id": user["id"], "purpose": "sim_bind"}, {"_id": 0},
    )
    if not ch:
        raise BindingError("challenge_unknown", "This verification was not found. Start again.", 404)

    async def reject(reason: str, message: str, final: bool = True) -> None:
        upd: Dict[str, Any] = {"$inc": {"confirm_attempts": 1},
                               "$set": {"last_failure": reason, "last_failure_at": now_utc().isoformat()}}
        if final:
            upd["$set"]["status"] = "rejected"
        await db.sms_gateway_challenges.update_one({"id": ch["id"]}, upd)
        await audit(user["id"], device["id"], "sim.confirm_rejected", reason,
                    details={"challenge_id": ch["id"]})
        raise BindingError(reason, message, 409)

    if ch.get("device_id") != device["id"]:
        # Another installation (Handset B) holding Handset A's challenge id.
        await audit(user["id"], device["id"], "sim.confirm_rejected", "wrong_device",
                    details={"challenge_id": ch["id"]})
        raise BindingError("wrong_device", "This verification belongs to a different device.", 403)
    if ch.get("status") not in ("pending", "sms_received"):
        raise BindingError("challenge_closed", "This verification is closed. Start again.", 409)
    if ch.get("mode") == "mt_otp":
        # Gateway-texted code read on a phone: proves delivery, not SIM presence.
        await reject("received_code_not_sim_proof", "Please verify by sending an SMS from your SIM.")
    if not session_id or session_id != ch.get("session_id"):
        await audit(user["id"], device["id"], "sim.confirm_rejected", "wrong_session",
                    details={"challenge_id": ch["id"]})
        raise BindingError("wrong_session", "This verification belongs to another sign-in. Start again.", 403)
    # Retry limit: every confirm call counts. Early calls (SMS not here yet)
    # and a slot mix-up may be retried; the SIM missing from this phone never.
    if int(ch.get("confirm_attempts") or 0) >= int(policy["max_confirm_attempts"]):
        await reject("too_many_attempts", "Too many attempts. Start again.")
    if ch.get("status") == "pending":
        await reject("sms_not_received", "We haven't received your SMS yet.", final=False)
    received = ch.get("sms_received_at") or ""
    window_end = (datetime.fromisoformat(received) + timedelta(seconds=int(policy["confirm_window_seconds"]))) \
        if received else now_utc()
    if now_utc() > window_end:
        await reject("confirm_window_expired", "This verification expired. Start again.")
    if ch.get("mobile") != user.get("phone"):
        await reject("number_changed", "Your mobile number changed. Start again.")
    # Trusted evidence: the sender the GATEWAY saw, recorded server-side when
    # the challenge was claimed. Missing or different → never verified.
    if not ch.get("event_id") or not ch.get("verified_sender") or ch.get("verified_sender") != user.get("phone"):
        await reject("sender_not_registered_number",
                     "The SMS didn't come from your registered number. Send it from the SIM with that number.")

    present = present_fps(reading)
    if not present:
        await invalidate_sim(user["id"], device["id"], "sim_absent_at_confirm")
        await reject("sim_not_in_this_device",
                     "The registered SIM isn't in this phone. Put it back in this phone and try again.")
    match = next((s for s in present if s["sim_fp"] == ch.get("sim_fp")), None)
    if not match:
        await invalidate_sim(user["id"], device["id"], "sim_changed_at_confirm")
        await reject("sim_not_in_this_device",
                     "The selected SIM isn't in this phone any more. Put it back and try again.")
    if match["slot_index"] != ch.get("sim_slot"):
        await reject("sim_slot_changed", "The SIM moved to another slot. Put it back in the slot you chose.",
                     final=False)

    consumed = await db.sms_gateway_challenges.find_one_and_update(
        {"id": ch["id"], "status": "sms_received", "device_id": device["id"],
         "verified_sender": user.get("phone"), "mode": {"$ne": "mt_otp"}},
        {"$set": {"status": "consumed", "consumed_at": now_utc().isoformat()}},
    )
    if not consumed:
        raise BindingError("challenge_closed", "This verification was already used.", 409)

    now = now_utc()
    # A physical SIM can only be in one handset: binding it here ends any
    # binding of this account's number on other installations.
    await invalidate_sim(user["id"], None, "sim_bound_on_another_device", exclude_device=device["id"])
    await db.sim_device_bindings.update_many(
        {"user_id": user["id"], "device_id": device["id"], "status": "active"},
        {"$set": {"status": "superseded", "invalid_at": now.isoformat()}},
    )
    row = {
        "id": secrets.token_hex(12),
        "user_id": user["id"],
        "device_id": device["id"],
        "mobile": user.get("phone"),
        "sim_fp": match["sim_fp"],
        "slot_index": match["slot_index"],
        "carrier": match["carrier"],
        "mcc": match["mcc"],
        "mnc": match["mnc"],
        "is_esim": match["is_esim"],
        "status": "active",
        "evidence": "gateway_sender_match+device_reported_sim",
        "verified_sender": ch.get("verified_sender"),
        "slot_proven": True,
        "challenge_id": ch["id"],
        "verified_at": now.isoformat(),
        "expires_at": (now + timedelta(days=int(policy["sim_reverify_days"]))).isoformat(),
    }
    await db.sim_device_bindings.insert_one(dict(row))
    await audit(user["id"], device["id"], "sim.bound", details={
        "slot": match["slot_index"], "esim": match["is_esim"], "challenge_id": ch["id"],
    })
    row.pop("sim_fp", None)
    return row


async def heartbeat(user: Dict[str, Any], device: Dict[str, Any], reading: Any) -> Dict[str, Any]:
    """The installation reports its current SIMs (foreground resume / change event)."""
    await db.device_bindings.update_one({"id": device["id"]}, {"$set": {"last_seen_at": now_utc().isoformat()}})
    row = await active_sim(user, device["id"])
    if not row:
        return {"sim_bound": False}
    present = present_fps(reading)
    match = next((s for s in present if s["sim_fp"] == row["sim_fp"]), None)
    if not match:
        reason = "sim_removed" if not present else "sim_changed"
        await invalidate_sim(user["id"], device["id"], reason)
        return {"sim_bound": False, "reason": reason}
    if match["slot_index"] != row.get("slot_index"):
        await invalidate_sim(user["id"], device["id"], "sim_slot_changed")
        return {"sim_bound": False, "reason": "sim_slot_changed"}
    return {"sim_bound": True}


# ───────────────────────────── gate ─────────────────────────────

def _is_staff(user: Dict[str, Any]) -> bool:
    return user.get("role") == "admin" or bool(user.get("admin_role"))


async def evaluate(user: Dict[str, Any], device_header: Optional[str]) -> Dict[str, Any]:
    """Server-computed verification picture for THIS installation."""
    from core import sms_gateway  # local import: sms_gateway imports nothing from here

    policy = await get_policy()
    sms_cfg = await sms_gateway.get_config()
    device = await device_from_header(user, device_header)
    sim = await active_sim(user, device["id"]) if device else None
    last_invalid = None
    if device and not sim:
        last_invalid = await db.sim_device_bindings.find_one(
            {"user_id": user["id"], "device_id": device["id"], "status": "invalid"},
            {"_id": 0, "invalid_reason": 1, "invalid_at": 1}, sort=[("invalid_at", -1)],
        )
    otp_ok = otply_verified(user)
    number_ok = bool(user.get("phone") and user.get("phone_verified"))
    require_both = bool(sms_cfg.get("require_both"))
    need_sim = bool(policy["sim_binding_enabled"])
    need_device = bool(policy["device_binding_enabled"]) or need_sim

    missing: List[str] = []
    if require_both:
        if not otp_ok:
            missing.append("otply")
        sms_proven = bool(sim) or user.get("phone_verified_method") == "sms_gateway"
        if not sms_proven:
            missing.append("sms")
    elif not number_ok:
        missing.append("number")
    if need_device and not device:
        missing.append("device")
    if need_sim and not sim:
        missing.append("sim")

    enforced = bool(policy["enforce_comm"]) and not _is_staff(user)
    return {
        "enforced": enforced,
        "communication_allowed": (not enforced) or not missing,
        "missing": missing,
        "stages": {
            "otply": {"verified": otp_ok, "mobile": mask_mobile(user.get("phone"))},
            "number": {"verified": number_ok},
            "device": {"required": need_device, "bound": bool(device),
                       "device_id": device["id"] if device else None},
            "sim": {"required": need_sim, "bound": bool(sim),
                    "slot_index": sim.get("slot_index") if sim else None,
                    "carrier": sim.get("carrier") if sim else None,
                    "expires_at": sim.get("expires_at") if sim else None,
                    "last_invalid_reason": (last_invalid or {}).get("invalid_reason")},
        },
        "require_both": require_both,
        "evidence_level": "gateway_sender_verified" if sim else None,
    }


GATE_MESSAGES = {
    "number": "Verify your mobile number to use chat.",
    "otply": "Verify your mobile number with the WhatsApp code to use chat.",
    "sms": "Confirm your number by SMS from this phone to use chat.",
    "device": "Authorise this device to use chat.",
    "sim": "Confirm the SIM with your registered number is in this phone to use chat.",
}


async def comm_gate(user: Dict[str, Any], device_header: Optional[str]) -> Optional[Dict[str, Any]]:
    """None when allowed, otherwise the 403 detail. Chat WRITES only."""
    state = await evaluate(user, device_header)
    if state["communication_allowed"]:
        return None
    first = state["missing"][0]
    return {
        "code": "comm_verification_required",
        "message": GATE_MESSAGES.get(first, "Verification required to use chat."),
        "missing": state["missing"],
    }


async def ensure_indexes() -> None:
    await db.device_bindings.create_index("id", unique=True)
    await db.device_bindings.create_index([("user_id", 1), ("status", 1)])
    await db.sim_device_bindings.create_index("id", unique=True)
    await db.sim_device_bindings.create_index([("user_id", 1), ("device_id", 1), ("status", 1)])
    await db.binding_audit.create_index([("user_id", 1), ("at", -1)])
    await db.binding_audit.create_index("at")
    # Chat socket connect tickets (single use, removed by Mongo after expiry).
    await db.ws_tickets.create_index("hash", unique=True)
    await db.ws_tickets.create_index("expire_on", expireAfterSeconds=0)
    await revoke_received_code_bindings()


async def revoke_received_code_bindings() -> int:
    """Idempotent Dec 2026 fix: SIM bindings created from a gateway-texted code
    that was merely READ on the phone (forwardable) are not SIM proof. Mark
    them invalid so those customers re-verify by sending an SMS. Nothing is
    deleted; history stays; no account becomes verified by this."""
    q = {"status": "active", "evidence": {"$regex": "^gateway_code_received_on_device"}}
    users = await db.sim_device_bindings.distinct("user_id", q)
    now = now_utc().isoformat()
    res = await db.sim_device_bindings.update_many(q, {"$set": {
        "status": "invalid", "invalid_reason": "reverify_sender_required", "invalid_at": now}})
    await db.sms_gateway_challenges.update_many(
        {"purpose": "sim_bind", "mode": "mt_otp", "status": {"$in": ["pending", "sms_received"]}},
        {"$set": {"status": "invalidated", "last_failure": "received_code_not_sim_proof", "closed_at": now}})
    from core.notifications import create_notification
    for uid in users:
        await audit(uid, None, "sim.invalidated", "reverify_sender_required")
        try:
            await create_notification(
                uid, "security", "Please re-check your SIM",
                "We made SIM verification stronger: it now needs one SMS sent from your registered SIM. "
                "Your earlier check was cancelled for your safety — shopping, wallet and orders are not affected. "
                "Tap to verify again in under a minute.",
                extra={"action_url": "/secure-verification", "reason": "reverify_sender_required"})
        except Exception:  # noqa: BLE001 — the notice must never block the safety fix
            pass
    return res.modified_count
