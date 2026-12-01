"""Android SMS Gateway — provider client, config and challenge lifecycle.

Jun-2027. A dedicated Android phone with a live SIM runs the "SMS Gateway API"
app (https://sms-gateway-api-simpapp.web.app/documentation). Two independent
directions are supported, and they must never be confused:

  OUTGOING   POST {BASE}/api_v2_sms_send with `Authorization: Bearer <key>`
             → {"smsId", "status": "queued", ...}. `queued` means the phone
             accepted the job, NOT that the SMS was delivered; the final state
             arrives later on the delivery-status callback.

  INCOMING   The gateway app forwards every SMS it receives to our webhook as
             POST {"type","sender","message","timestamp"} with the forwarding
             secret in `X-API-Key`. This is the ONLY thing that can prove a
             customer controls a number: the customer sends
             "SC LOGIN <challenge>" from their own handset.

Security rules enforced here
---------------------------
* Both provider secrets live in the backend environment only. The Expo app
  never sees either of them and never talks to the gateway.
* A challenge is stored as an HMAC-SHA256 hash with a server pepper, never in
  plain text; the plaintext is returned exactly once to the authenticated
  owner so their SMS composer can be prefilled.
* Ten-minute expiry, single use, atomic claim, per-user and per-number rate
  limits, and a unique index on the forwarded-event fingerprint so a replayed
  webhook can never verify anything twice.
* Verification is recorded against the SAME account id, so wallet, orders,
  KYC and chat history are untouched.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from datetime import timedelta
from typing import Any, Dict, Optional, Tuple

import httpx

from core.db import db
from core.utils import now_utc

logger = logging.getLogger("sms_gateway")
# httpx logs full request URLs at INFO; keep provider traffic out of the logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

GATEWAY_BASE = "https://europe-west1-sms-gateway-api-simpapp.cloudfunctions.net"
SEND_V2_PATH = "/api_v2_sms_send"

CHALLENGE_TTL_SECONDS = 600          # 10 minutes to open the composer and send
CHALLENGE_BYTES = 9                  # → 12 url-safe chars, easy to type by hand
MAX_STARTS_PER_USER_HOUR = 5
MAX_STARTS_PER_NUMBER_HOUR = 5
MAX_INCOMING_PER_SENDER_HOUR = 20
REQUEST_TIMEOUT_SECONDS = 20.0
MESSAGE_PREFIX = "SC LOGIN"
#: How far a forwarded `timestamp` may sit from our clock before we treat the
#: event as stale. The gateway sends milliseconds since epoch.
MAX_EVENT_SKEW_SECONDS = 3600

SETTINGS_ID = "sms_gateway"

#: Provider status codes, mapped to something an admin can act on.
PROVIDER_ERRORS: Dict[int, Tuple[str, str]] = {
    400: ("bad_request", "The gateway rejected the request (number or message format)."),
    401: ("unauthorized", "The gateway API key is invalid, or the trial has expired."),
    402: ("subscription_required", "The gateway subscription is not active. Activate the trial or PRO in the app."),
    404: ("no_active_device", "No gateway phone is signed in. Open the SMS Gateway app on the phone."),
    405: ("method_not_allowed", "The gateway rejected the HTTP method."),
    500: ("provider_error", "The gateway had an internal error. Try again shortly."),
    503: ("device_token_expired", "The gateway phone's token expired. Open the app on the phone, then retry."),
}


class SmsGatewayError(Exception):
    """User-safe message + machine code, mirrors core.otply.OtpError."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ───────────────────────────── numbers ─────────────────────────────

def normalise_mobile(raw: str) -> str:
    """Bare 10-digit Indian mobile, or raise. Mirrors core.otply."""
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    if digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) != 10 or digits[0] not in "6789":
        raise SmsGatewayError("invalid_mobile", "Enter a valid 10-digit Indian mobile number.")
    return digits


def to_e164(mobile10: str) -> str:
    return f"+91{mobile10}"


# ───────────────────────────── secrets ─────────────────────────────

def _api_key() -> str:
    key = (os.environ.get("SMS_GATEWAY_API_KEY") or "").strip()
    if not key:
        raise SmsGatewayError(
            "provider_unconfigured",
            "The SMS gateway is not configured on the server.",
            status=503,
        )
    return key


def incoming_key_configured() -> bool:
    return bool((os.environ.get("SMS_GATEWAY_INCOMING_KEY") or "").strip())


def api_key_configured() -> bool:
    return bool((os.environ.get("SMS_GATEWAY_API_KEY") or "").strip())


def check_incoming_key(presented: Optional[str]) -> None:
    """Constant-time check of the forwarding secret from the gateway app."""
    expected = (os.environ.get("SMS_GATEWAY_INCOMING_KEY") or "").strip()
    if not expected:
        raise SmsGatewayError("webhook_unconfigured", "Unauthorized", status=401)
    if not presented or not hmac.compare_digest(presented.strip(), expected):
        raise SmsGatewayError("unauthorized", "Unauthorized", status=401)


def status_token() -> str:
    """Secret path token for delivery-status callbacks (the gateway sends
    those without any header, so the secret travels in the URL we hand it).
    Derived from the forwarding secret; empty when that isn't configured."""
    key = (os.environ.get("SMS_GATEWAY_INCOMING_KEY") or "").strip()
    if not key:
        return ""
    return hmac.new(key.encode(), b"sms-status-v1", hashlib.sha256).hexdigest()[:40]


def check_status_token(presented: Optional[str]) -> None:
    expected = status_token()
    if not expected or not presented or not hmac.compare_digest(presented, expected):
        raise SmsGatewayError("unauthorized", "Unauthorized", status=401)


def _pepper() -> bytes:
    value = (os.environ.get("SMS_CHALLENGE_PEPPER") or "").strip()
    if not value:
        raise SmsGatewayError(
            "provider_unconfigured",
            "The SMS gateway is not configured on the server.",
            status=503,
        )
    return value.encode()


def hash_challenge(challenge: str) -> str:
    return hmac.new(_pepper(), challenge.strip().encode(), hashlib.sha256).hexdigest()


def event_fingerprint(payload: Dict[str, Any]) -> str:
    material = "|".join(str(payload.get(k, "")) for k in ("type", "sender", "message", "timestamp"))
    return hashlib.sha256(material.encode()).hexdigest()


# ───────────────────────────── config ─────────────────────────────

DEFAULT_CONFIG: Dict[str, Any] = {
    # WhatsApp codes (OTPly). Jun-2027: previously there was no way to turn
    # the provider off without pulling its key out of the environment.
    "otply_enabled": True,
    # Dual verification: require BOTH a WhatsApp code and proven number
    # possession before communication features open. Off by default — see the
    # Priority-4 finding: no compliant one-tap SIM provider is wired up yet,
    # so turning it on today would lock chat behind an SMS the customer pays for.
    "require_both": False,
    "enabled": False,
    "sim_number": "",            # the gateway phone's own number (destination)
    # "fallback"  → only offered when the WhatsApp code cannot be used
    # "always"    → offered alongside the WhatsApp code
    "policy": "fallback",
    "auto_reply": False,         # reply to a verified SMS from the same phone
}


async def get_config() -> Dict[str, Any]:
    row = await db.settings.find_one({"id": SETTINGS_ID}, {"_id": 0}) or {}
    cfg = {**DEFAULT_CONFIG, **{k: v for k, v in row.items() if k != "id"}}
    return cfg


async def save_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    clean: Dict[str, Any] = {}
    if "enabled" in patch:
        clean["enabled"] = bool(patch["enabled"])
    if "sim_number" in patch:
        raw = str(patch["sim_number"] or "").strip()
        clean["sim_number"] = to_e164(normalise_mobile(raw)) if raw else ""
    if "policy" in patch:
        policy = str(patch["policy"] or "").lower()
        if policy not in ("fallback", "always"):
            raise SmsGatewayError("bad_policy", "Policy must be 'fallback' or 'always'.")
        clean["policy"] = policy
    if "auto_reply" in patch:
        clean["auto_reply"] = bool(patch["auto_reply"])
    if "otply_enabled" in patch:
        clean["otply_enabled"] = bool(patch["otply_enabled"])
    if "require_both" in patch:
        clean["require_both"] = bool(patch["require_both"])
    if clean:
        clean["updated_at"] = now_utc().isoformat()
        await db.settings.update_one({"id": SETTINGS_ID}, {"$set": clean}, upsert=True)
    cfg = await get_config()
    if cfg.get("enabled") and not cfg.get("sim_number"):
        # Enabling without a destination number would hand customers a
        # composer with no recipient.
        await db.settings.update_one({"id": SETTINGS_ID}, {"$set": {"enabled": False}})
        raise SmsGatewayError(
            "sim_number_required",
            "Add the gateway phone's own number before switching the gateway on.",
        )
    return cfg


async def otply_allowed() -> bool:
    """Is the WhatsApp code provider switched on AND configured?"""
    cfg = await get_config()
    if not cfg.get("otply_enabled", True):
        return False
    return bool((os.environ.get("OTPLY_API_KEY") or "").strip())


async def is_available() -> bool:
    """Can a customer actually be offered SMS verification right now?"""
    cfg = await get_config()
    return bool(
        cfg.get("enabled")
        and cfg.get("sim_number")
        and api_key_configured()
        and incoming_key_configured()
    )


# ───────────────────────── rate limiting ─────────────────────────

async def _count_recent(query: Dict[str, Any], minutes: int = 60) -> int:
    since = (now_utc() - timedelta(minutes=minutes)).isoformat()
    return await db.sms_gateway_challenges.count_documents({**query, "created_at": {"$gte": since}})


# ───────────────────────── challenge lifecycle ─────────────────────

async def start_challenge(user: Dict[str, Any], mobile10: str,
                          extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Mint a single-use challenge and return what the composer needs.

    The plaintext challenge is returned ONCE, to the authenticated owner. Only
    its hash is stored.
    """
    cfg = await get_config()
    if not await is_available():
        raise SmsGatewayError(
            "gateway_unavailable",
            "SMS verification isn't available right now. Please use the WhatsApp code.",
            status=503,
        )

    if await _count_recent({"user_id": user["id"]}) >= MAX_STARTS_PER_USER_HOUR:
        raise SmsGatewayError("rate_limited", "Too many attempts. Please try again in an hour.", status=429)
    if await _count_recent({"mobile": mobile10}) >= MAX_STARTS_PER_NUMBER_HOUR:
        raise SmsGatewayError("rate_limited", "Too many attempts for this number. Try again in an hour.", status=429)

    challenge = secrets.token_urlsafe(CHALLENGE_BYTES)
    now = now_utc()
    challenge_id = secrets.token_hex(8)
    await db.sms_gateway_challenges.insert_one({
        "id": challenge_id,
        "user_id": user["id"],
        "mobile": mobile10,
        "challenge_hash": hash_challenge(challenge),
        "status": "pending",
        "attempts": 0,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=CHALLENGE_TTL_SECONDS)).isoformat(),
        "gateway_sim": cfg.get("sim_number"),
        # "number" = prove the mobile number; "sim_bind" = SIM Binding for
        # one installation (see core.binding — the SMS alone is not enough).
        "purpose": "number",
        **(extra or {}),
    })
    return {
        "challenge_id": challenge_id,
        "send_to": cfg["sim_number"],
        "message": f"{MESSAGE_PREFIX} {challenge}",
        "expires_at": (now + timedelta(seconds=CHALLENGE_TTL_SECONDS)).isoformat(),
        "expires_in": CHALLENGE_TTL_SECONDS,
    }


async def claim_challenge(sender10: str, challenge: str, event_id: str) -> Optional[Dict[str, Any]]:
    """Atomically consume a pending challenge for this sender.

    Returns the claimed row, or None when nothing matched (wrong sender,
    wrong/unknown challenge, expired, or already used).
    """
    now = now_utc().isoformat()
    return await db.sms_gateway_challenges.find_one_and_update(
        {
            "mobile": sender10,
            "challenge_hash": hash_challenge(challenge),
            "status": "pending",
            "expires_at": {"$gt": now},
            "mode": {"$ne": "mt_otp"},   # auto-read codes are never accepted as a customer-sent SMS
        },
        {"$set": {
            "status": "verified",
            "verified_at": now,
            "verified_sender": sender10,
            "event_id": event_id,
        }},
        return_document=True,
    )


async def record_failure(sender10: str, reason: str) -> None:
    """Count a mismatch against this sender's pending challenges (audit only)."""
    await db.sms_gateway_challenges.update_many(
        {"mobile": sender10, "status": "pending"},
        {"$inc": {"attempts": 1}, "$set": {"last_failure": reason, "last_failure_at": now_utc().isoformat()}},
    )


# ───────────────────────── outgoing SMS ─────────────────────────

async def send_sms(mobile: str, message: str, status_webhook: Optional[str] = None) -> Dict[str, Any]:
    """POST /api_v2_sms_send. `queued` ≠ delivered — see the status webhook."""
    mobile10 = normalise_mobile(mobile)
    text = (message or "").strip()
    if not 1 <= len(text) <= 1600:
        raise SmsGatewayError("bad_message", "An SMS must be between 1 and 1600 characters.")

    body: Dict[str, Any] = {"phoneNumber": to_e164(mobile10), "message": text}
    if status_webhook and status_webhook.startswith("https://") and status_token():
        body["serverWebhookUrl"] = f"{status_webhook.rstrip('/')}/{status_token()}"

    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{GATEWAY_BASE}{SEND_V2_PATH}",
                headers={"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"},
                json=body,
            )
    except httpx.TimeoutException:
        await _log_provider_event("send", 0, "timeout")
        raise SmsGatewayError("provider_timeout", "The SMS gateway did not respond. Try again.", status=504)
    except httpx.HTTPError:
        await _log_provider_event("send", 0, "network_error")
        raise SmsGatewayError("provider_unreachable", "Could not reach the SMS gateway.", status=502)

    if resp.status_code != 200:
        code, friendly = PROVIDER_ERRORS.get(
            resp.status_code, ("provider_error", "The SMS gateway returned an unexpected error."),
        )
        await _log_provider_event("send", resp.status_code, code)
        raise SmsGatewayError(code, friendly, status=502 if resp.status_code >= 500 else 400)

    try:
        data = resp.json()
    except ValueError:
        await _log_provider_event("send", resp.status_code, "bad_json")
        raise SmsGatewayError("provider_error", "The SMS gateway sent an unreadable reply.", status=502)

    sms_id = str(data.get("smsId") or "")
    await db.sms_gateway_messages.update_one(
        {"sms_id": sms_id},
        {"$set": {
            "sms_id": sms_id,
            "mobile": mobile10,
            "status": str(data.get("status") or "queued"),
            "created_at": now_utc().isoformat(),
            "chars": len(text),
        }},
        upsert=True,
    )
    await _log_provider_event("send", 200, "queued")
    return {"sms_id": sms_id, "status": data.get("status") or "queued"}


async def _log_provider_event(kind: str, http_status: int, code: str) -> None:
    """Durable, redacted provider log — never message bodies or secrets."""
    await db.sms_gateway_log.insert_one({
        "kind": kind,
        "http_status": http_status,
        "code": code,
        "at": now_utc().isoformat(),
    })
    await db.settings.update_one(
        {"id": SETTINGS_ID},
        {"$set": {f"last_{kind}_code": code, f"last_{kind}_at": now_utc().isoformat()}},
        upsert=True,
    )
