"""
Push Notifications — Emergent managed push relay (SuprSend backend).

Endpoints:
  - POST /api/register-push    → relays device token to provider
  - POST /api/push/test        → super-admin only, send a test push to self

Helper:
  - send_push(recipients, data, idempotency_key=None) → fire from event handlers.

CRITICAL (per the integration playbook):
  - Backend ONLY calls integrations.emergentagent.com — never the frontend.
  - EMERGENT_PUSH_KEY is provided by the deployer at build/deploy time.
    During local dev we use the literal string "placeholder" which causes
    upstream 401s; THIS IS EXPECTED and the helper swallows the failure
    so it never blocks the primary operation (e.g. posting a chat msg).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.security import get_current_user, require_admin_role

logger = logging.getLogger(__name__)

PUSH_BASE_URL = os.environ.get("EMERGENT_PUSH_BASE_URL", "https://integrations.emergentagent.com")
PUSH_KEY = os.environ.get("EMERGENT_PUSH_KEY", "placeholder")
KEY_CONFIGURED = bool(PUSH_KEY) and PUSH_KEY != "placeholder"

# ── Android notification channels (Sep 2026 root-cause fix) ────────────
# Android FREEZES a channel's importance/sound the moment it is created. The
# original "default" / "chat" channels were created on devices by earlier
# builds, so raising `importance` in app code afterwards has NO effect — the
# OS keeps whatever the channel was born with (and whatever the user later
# toggled). That is exactly how a push can be accepted by FCM, handed to the
# app, written to the in-app bell, and still never appear in the tray.
#
# The only supported migration is a NEW channel id. Every send is therefore
# routed to a v3 channel, created at MAX importance in app/_layout.tsx, and
# the legacy ids are transparently remapped so no call-site has to change.
#
# Oct 2026 — v3 channels. The owner attached a custom doorbell tone and wants
# it on every notification. Channel SOUND is frozen at creation just like
# importance, so orders_v2/chat_v2 (born with "default") can never learn the
# new tone — hence orders_v3/chat_v3, and `sound` is also sent in the payload
# so iOS plays the same bundled file via aps.sound.
CUSTOM_SOUND = "doorbell_tone.wav"  # basename; bundled via expo-notifications `sounds`
CHANNEL_ORDERS = "orders_v3"
CHANNEL_CHAT = "chat_v3"
CHANNEL_BY_CATEGORY = {
    "chats": CHANNEL_CHAT,
    "orders": CHANNEL_ORDERS,
    "offers": CHANNEL_ORDERS,
    "login_alerts": CHANNEL_ORDERS,
    "vendor_new_order": CHANNEL_ORDERS,
}
LEGACY_CHANNEL_MAP = {
    "chat": CHANNEL_CHAT,
    "chat_v2": CHANNEL_CHAT,
    "default": CHANNEL_ORDERS,
    "orders_v2": CHANNEL_ORDERS,
}

# Module-level shared async client. Kept alive across the FastAPI lifespan
# so connection pooling pays off.
_client = httpx.AsyncClient(
    base_url=PUSH_BASE_URL,
    headers={"X-Push-Key": PUSH_KEY},
    timeout=10.0,
)

router = APIRouter()


# ── Notification preferences ──────────────────────────────────────────
# Jun 2026 — users pick which pushes they want in Profile → Notification
# settings. Everything is ON by default (an empty/absent prefs dict means
# "send me everything"), so existing users keep getting their order updates.
PUSH_CATEGORIES = ("orders", "chats", "offers", "login_alerts", "vendor_new_order")
DEFAULT_PREFS: Dict[str, bool] = {k: True for k in PUSH_CATEGORIES}


def normalise_prefs(raw: Any) -> Dict[str, bool]:
    prefs = dict(DEFAULT_PREFS)
    if isinstance(raw, dict):
        for k in PUSH_CATEGORIES:
            if k in raw:
                prefs[k] = bool(raw[k])
    return prefs


async def filter_by_prefs(user_ids: List[str], category: str) -> List[str]:
    """Drop recipients who switched this notification category off."""
    from core.db import db  # local import — keeps this module import-light

    if category not in PUSH_CATEGORIES:
        return user_ids
    ids = list(dict.fromkeys([u for u in user_ids if u]))
    if not ids:
        return []
    opted_out = set()
    async for u in db.users.find(
        {"id": {"$in": ids}, f"notification_prefs.{category}": False},
        {"_id": 0, "id": 1},
    ):
        opted_out.add(u["id"])
    return [u for u in ids if u not in opted_out]


class NotificationPrefsBody(BaseModel):
    orders: Optional[bool] = None
    chats: Optional[bool] = None
    offers: Optional[bool] = None
    login_alerts: Optional[bool] = None
    vendor_new_order: Optional[bool] = None


@router.get("/me/notification-prefs")
async def get_notification_prefs(user: Dict[str, Any] = Depends(get_current_user)):
    return {
        "prefs": normalise_prefs(user.get("notification_prefs")),
        "is_vendor": bool(user.get("is_vendor_approved") or user.get("vendor_status") == "approved"),
    }


@router.put("/me/notification-prefs")
async def update_notification_prefs(
    body: NotificationPrefsBody,
    user: Dict[str, Any] = Depends(get_current_user),
):
    from core.db import db

    current = normalise_prefs(user.get("notification_prefs"))
    for k, v in body.model_dump(exclude_none=True).items():
        current[k] = bool(v)
    await db.users.update_one({"id": user["id"]}, {"$set": {"notification_prefs": current}})
    return {"ok": True, "prefs": current}


class RegisterPushBody(BaseModel):
    user_id: str = Field(..., min_length=1)
    platform: str = Field(..., min_length=2, max_length=16)  # "android" | "ios" | "web"
    device_token: str = Field(..., min_length=1)
    # Sep 2026 — diagnostics only. Stripped before the relay call; they exist
    # so "no tray notification" can be told apart from "this phone never had
    # a usable token" (Expo Go, emulator, permission denied, …).
    app_ownership: Optional[str] = Field(default=None, max_length=32)
    is_device: Optional[bool] = None
    os_version: Optional[str] = Field(default=None, max_length=32)
    device_name: Optional[str] = Field(default=None, max_length=64)
    app_version: Optional[str] = Field(default=None, max_length=32)
    permission_status: Optional[str] = Field(default=None, max_length=24)


def token_fingerprint(token: str) -> str:
    """A stable, non-reversible id for a device token.

    The playbook forbids storing device tokens (SuprSend owns them), but
    without ANY identifier it is impossible to prove the backend is targeting
    the phone that is actually in the owner's hand. A sha256 prefix plus the
    last 6 characters is enough to compare across registrations and is
    useless to an attacker.
    """
    if not token:
        return ""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
    return f"{digest}…{token[-6:]} ({len(token)} chars)"


async def _store_token(body: RegisterPushBody) -> None:
    from core.db import db
    from core.utils import now_utc
    if not body.device_token:
        return
    ts = now_utc().isoformat()
    try:
        # One owner per token: a phone that changes account moves with it.
        await db.push_tokens.update_one(
            {"token": body.device_token},
            {"$set": {"user_id": body.user_id, "platform": body.platform, "status": "active",
                      "fingerprint": token_fingerprint(body.device_token), "updated_at": ts,
                      "invalid_reason": None},
             "$setOnInsert": {"id": str(uuid.uuid4()), "created_at": ts}},
            upsert=True,
        )
    except Exception as e:                      # registration must never fail on this
        logger.warning("push token store skipped: %s", type(e).__name__)


async def _send_fcm(user_ids: List[str], payload_data: Dict[str, Any], channel: str,
                    idempotency_key: Optional[str], entry: Dict[str, Any]) -> List[str]:
    """Direct FCM HTTP v1 send to every active token of `user_ids`.
    Returns the user ids that had at least one token (handled here); the rest
    fall back to the relay. Invalid tokens are soft-disabled, never deleted."""
    from core.db import db
    from core.fcm import FCMError, get_client
    from core.utils import now_utc

    client = get_client()
    if client is None:
        return []
    tokens = await db.push_tokens.find(
        {"user_id": {"$in": user_ids}, "status": "active", "platform": "android"},
        {"_id": 0, "token": 1, "user_id": 1, "fingerprint": 1},
    ).to_list(500)
    if not tokens:
        return []
    data = {k: v for k, v in payload_data.items() if k not in ("title", "message")}
    data.update(title=payload_data.get("title"), message=payload_data.get("message"),
                idempotency_key=idempotency_key or entry["id"], push_id=entry["id"])
    sem = asyncio.Semaphore(10)
    results: Dict[str, int] = {}
    reasons: Dict[str, int] = {}

    async def _one(t: Dict[str, Any]) -> None:
        async with sem:
            try:
                await client.send(t["token"], str(payload_data.get("title") or ""),
                                  str(payload_data.get("message") or ""), data, channel, CUSTOM_SOUND)
                results["accepted"] = results.get("accepted", 0) + 1
            except FCMError as e:
                results["rejected"] = results.get("rejected", 0) + 1
                reasons[e.reason] = reasons.get(e.reason, 0) + 1
                if e.token_invalid:
                    await db.push_tokens.update_one({"token": t["token"]}, {"$set": {
                        "status": "invalid", "invalid_reason": e.reason,
                        "invalid_at": now_utc().isoformat()}})
            except Exception as e:
                results["rejected"] = results.get("rejected", 0) + 1
                reasons[type(e).__name__] = reasons.get(type(e).__name__, 0) + 1

    await asyncio.gather(*(_one(t) for t in tokens))
    entry["fcm"] = {"tokens": len(tokens), "accepted": results.get("accepted", 0),
                    "rejected": results.get("rejected", 0), "reasons": reasons}
    if reasons:
        logger.warning("fcm send %s: %s accepted, rejected %s", entry["id"], results.get("accepted", 0), reasons)
    return list({t["user_id"] for t in tokens})


async def _record_device(body: RegisterPushBody, status: str, upstream: Dict[str, Any]) -> None:
    """Device registration evidence — one row per (user, device token).

    Keeps the whole history so multiple devices per user, token rotation and
    logout/login are all visible, and stamps `users.push_registration` for
    the quick check the rest of the app already reads.
    """
    from core.db import db
    from core.utils import now_utc

    ts = now_utc().isoformat()
    fp = token_fingerprint(body.device_token)
    await db.push_devices.update_one(
        {"user_id": body.user_id, "token_fingerprint": fp},
        {
            "$set": {
                "platform": body.platform,
                "status": status,
                "upstream_status": upstream.get("status"),
                "upstream_body": str(upstream.get("body") or "")[:300],
                "key_configured": KEY_CONFIGURED,
                "app_ownership": body.app_ownership,
                "is_device": body.is_device,
                "os_version": body.os_version,
                "device_name": body.device_name,
                "app_version": body.app_version,
                "permission_status": body.permission_status,
                "last_seen_at": ts,
            },
            "$setOnInsert": {"id": str(uuid.uuid4()), "first_seen_at": ts},
            "$inc": {"registrations": 1},
        },
        upsert=True,
    )
    await db.users.update_one(
        {"id": body.user_id},
        {"$set": {"push_registration": {
            "status": status,
            "platform": body.platform,
            "token_fingerprint": fp,
            "app_ownership": body.app_ownership,
            "is_device": body.is_device,
            "permission_status": body.permission_status,
            "upstream_status": upstream.get("status"),
            "at": ts,
        }}},
    )


@router.post("/register-push", status_code=201)
async def register_push(
    body: RegisterPushBody,
    user: Dict[str, Any] = Depends(get_current_user),
):
    """Frontend posts the native FCM/APNs token here right after login.

    We re-check the body's user_id against the caller's JWT to prevent
    a malicious client from registering tokens under another user.
    """
    if body.user_id != user.get("id"):
        raise HTTPException(status_code=403, detail="user_id mismatch with JWT")

    # Nov 2026 — direct FCM needs the raw token (the relay used to own it).
    # Stored backend-only in push_tokens; never returned by any API or logged.
    await _store_token(body)

    # Only the three fields the relay contract defines go upstream.
    relay_body = {
        "user_id": body.user_id,
        "platform": body.platform,
        "device_token": body.device_token,
    }
    try:
        resp = await _client.post("/api/v1/push/users/register", json=relay_body)
    except httpx.HTTPError as e:
        logger.warning(f"register-push relay failed: {e}")
        # Don't 5xx the caller — push registration is best-effort.
        await _record_device(body, "deferred_upstream_unreachable", {"status": None, "body": str(e)})
        return {"status": "deferred", "reason": "upstream_unreachable"}

    upstream = {"status": resp.status_code, "body": resp.text[:300]}
    if resp.status_code == 401:
        # During local dev the key is the literal "placeholder". Don't 500
        # the client; just report the deferred status so the FE still
        # remembers to retry later.
        logger.info("register-push: EMERGENT_PUSH_KEY missing/invalid (expected in dev)")
        await _record_device(body, "deferred_key_missing", upstream)
        return {"status": "deferred", "reason": "key_missing"}
    if resp.status_code >= 500:
        logger.warning(f"register-push: upstream {resp.status_code} {resp.text[:200]}")
        await _record_device(body, "deferred_upstream_5xx", upstream)
        return {"status": "deferred", "reason": "upstream_5xx"}
    if 400 <= resp.status_code < 500:
        # Surface 4xx as a soft warning — don't break the client.
        logger.warning(f"register-push: upstream {resp.status_code} {resp.text[:200]}")
        await _record_device(body, f"deferred_upstream_{resp.status_code}", upstream)
        return {"status": "deferred", "reason": f"upstream_{resp.status_code}"}
    await _record_device(body, "registered", upstream)
    return {"status": "registered", "token_fingerprint": token_fingerprint(body.device_token)}


async def _log_send(entry: Dict[str, Any]) -> None:
    """Persist one push attempt. Without this the pipeline is a black box:
    a database notification row proves NOTHING about tray delivery."""
    try:
        from core.db import db
        await db.push_log.insert_one(entry)
    except Exception as e:  # pragma: no cover — logging must never break a send
        logger.info(f"push_log write skipped: {e}")


class ClientPushStatus(BaseModel):
    """What the PHONE experienced. Reported even (especially) when it failed."""
    stage: str = Field(..., max_length=40)      # permission_denied | no_token | token_error | not_a_device | ok
    detail: Optional[str] = Field(default=None, max_length=300)
    permission_status: Optional[str] = Field(default=None, max_length=24)
    can_ask_again: Optional[bool] = None
    platform: Optional[str] = Field(default=None, max_length=16)
    app_ownership: Optional[str] = Field(default=None, max_length=32)
    is_device: Optional[bool] = None
    os_version: Optional[str] = Field(default=None, max_length=32)
    device_name: Optional[str] = Field(default=None, max_length=64)
    app_version: Optional[str] = Field(default=None, max_length=32)


@router.post("/push/client-status")
async def push_client_status(
    body: ClientPushStatus,
    user: Dict[str, Any] = Depends(get_current_user),
):
    """The phone tells us why it could NOT register.

    Without this, a device that never obtains an FCM token (notification
    permission refused, a Dual-App / cloned instance with no Play Services
    binding, an emulator, a Firebase init failure) is indistinguishable from
    a server that never sent — both just look like "no device registered".
    Recorded against the account so Admin → Push diagnostics can name the
    real blocker instead of guessing.
    """
    from core.db import db
    from core.utils import now_utc

    ts = now_utc().isoformat()
    key = f"client:{body.platform or 'unknown'}:{body.device_name or 'device'}"
    await db.push_devices.update_one(
        {"user_id": user["id"], "token_fingerprint": key},
        {
            "$set": {
                "platform": body.platform,
                "status": f"client_{body.stage}",
                "client_stage": body.stage,
                "client_detail": body.detail,
                "permission_status": body.permission_status,
                "can_ask_again": body.can_ask_again,
                "app_ownership": body.app_ownership,
                "is_device": body.is_device,
                "os_version": body.os_version,
                "device_name": body.device_name,
                "app_version": body.app_version,
                "upstream_status": None,
                "last_seen_at": ts,
            },
            "$setOnInsert": {"id": str(uuid.uuid4()), "first_seen_at": ts},
            "$inc": {"reports": 1},
        },
        upsert=True,
    )
    # Only overwrite the account-level summary while there is no WORKING
    # registration — a good token must never be masked by a clone's failure.
    current = (user.get("push_registration") or {}).get("status")
    if current != "registered":
        await db.users.update_one(
            {"id": user["id"]},
            {"$set": {"push_registration": {
                "status": f"client_{body.stage}",
                "platform": body.platform,
                "client_detail": body.detail,
                "permission_status": body.permission_status,
                "app_ownership": body.app_ownership,
                "is_device": body.is_device,
                "at": ts,
            }}},
        )
    return {"ok": True, "recorded": body.stage}


async def send_push(
    recipients: List[str],
    data: Dict[str, Any],
    idempotency_key: Optional[str] = None,
    category: Optional[str] = None,
) -> str:
    """Fire a push notification to one or many user_ids.

    `data` must include `title` and `message`. Optional keys: `subtext`,
    `image_url` (HTTPS), `action_url` (used as deep-link on tap),
    `channel_id` (Android channel — filled in automatically from `category`
    when the caller omits it, and legacy ids are remapped to the v3 channels).

    `category` opts the send into the user's notification preferences
    (Profile → Notification settings): "orders" | "chats" | "offers" |
    "login_alerts" | "vendor_new_order". Recipients who switched that
    category off are dropped before the relay call. Omit it for
    must-deliver messages (e.g. the admin's own test push).

    NEVER raises. Failures are logged-and-swallowed so callers (chat post,
    broadcast, etc.) never break on a push relay hiccup — but EVERY attempt
    is now recorded in `push_log` with the exact relay status and body, so
    CREATED / SENT TO RELAY / ACCEPTED / REJECTED are separate, provable
    states instead of an assumption.
    """
    from core.utils import now_utc

    requested = list(dict.fromkeys([r for r in (recipients or []) if r]))
    entry: Dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "created_at": now_utc().isoformat(),
        "stage": "created",
        "title": str(data.get("title") or "")[:120],
        "message": str(data.get("message") or "")[:200],
        "category": category,
        "idempotency_key": idempotency_key,
        "requested_recipients": len(requested),
        "recipients": requested[:20],
        "key_configured": KEY_CONFIGURED,
    }

    if not requested:
        entry.update({"stage": "skipped", "result": "no_recipients"})
        await _log_send(entry)
        return "no_recipients"
    if "title" not in data or "message" not in data:
        logger.warning("send_push: missing title/message in payload")
        entry.update({"stage": "skipped", "result": "bad_payload"})
        await _log_send(entry)
        return "bad_payload"
    if category:
        requested = await filter_by_prefs(requested, category)
        if not requested:
            entry.update({"stage": "skipped", "result": "opted_out"})
            await _log_send(entry)
            return "opted_out"
    # Chunk over 100 — playbook hard limit.
    if len(requested) > 100:
        for i in range(0, len(requested), 100):
            await send_push(requested[i:i + 100], data, idempotency_key=idempotency_key)
        entry.update({"stage": "chunked", "result": "chunked"})
        await _log_send(entry)
        return "chunked"

    # Android channel routing. An explicit legacy id is remapped, an absent
    # one is derived from the category — so every payload names a v3 channel
    # that was born at MAX importance with the doorbell tone. `sound` is
    # included for iOS (aps.sound); Android ignores it (channel-owned).
    payload_data = dict(data)
    channel = payload_data.get("channel_id")
    channel = LEGACY_CHANNEL_MAP.get(channel, channel) if channel else None
    if not channel:
        channel = CHANNEL_BY_CATEGORY.get(category or "", CHANNEL_ORDERS)
    payload_data["channel_id"] = channel
    payload_data["sound"] = CUSTOM_SOUND
    entry["channel_id"] = channel
    entry["sent_recipients"] = len(requested)

    payload: Dict[str, Any] = {"recipients": requested, "data": payload_data}
    if idempotency_key:
        payload["$idempotency_key"] = idempotency_key

    # ── Idempotency (Jun-2027, BUG-002) ──────────────────────────────────
    # A retried API call, a double-tapped button or a duplicated background
    # task used to fire the SAME notification twice. One accepted send per
    # idempotency key, per ten minutes, is enough.
    if idempotency_key:
        from core.db import db as _db
        recent = await _db.push_log.find_one(
            {
                "idempotency_key": idempotency_key,
                "stage": {"$in": ["accepted", "duplicate_suppressed"]},
                "created_at": {"$gte": (now_utc() - timedelta(minutes=10)).isoformat()},
            },
            {"_id": 0, "id": 1},
        )
        if recent:
            entry.update({"stage": "duplicate_suppressed", "result": "duplicate",
                          "duplicate_of": recent.get("id")})
            await _log_send(entry)
            return "duplicate"

    # ── Direct Firebase (Nov 2026) ───────────────────────────────────────
    # Users with a stored token go straight to FCM HTTP v1; anyone else (a
    # phone that hasn't re-opened the app since this shipped) still goes
    # through the relay, so nobody loses notifications during the switch.
    via_fcm = await _send_fcm(requested, payload_data, channel, idempotency_key, entry)
    if via_fcm:
        entry["transport"] = "fcm"
        f = entry["fcm"]
        entry.update({"stage": "accepted" if f["accepted"] else "rejected",
                      "relay_stage": "fcm_accepted" if f["accepted"] else "fcm_rejected",
                      "result": "sent" if f["accepted"] else "fcm_rejected"})
        rest = [u for u in requested if u not in set(via_fcm)]
        if not rest:
            await _log_send(entry)
            return entry["result"]
        await _log_send(dict(entry))
        entry = {**entry, "id": str(uuid.uuid4()), "transport": "relay", "fcm": None}
        entry.pop("_id", None)
        requested = rest
        payload["recipients"] = rest
        entry["sent_recipients"] = len(rest)

    entry["stage"] = "sent_to_relay"
    # ── Retry with exponential backoff (Jun-2027, BUG-002) ───────────────
    # Only transient failures are retried — a network blip or a 5xx. A 401
    # (bad key) or a 4xx (bad payload) is permanent and retrying it just
    # burns the relay quota.
    resp = None
    last_error: Optional[str] = None
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(RETRY_BACKOFF_SECONDS[attempt - 1])
            entry["retries"] = attempt
        try:
            resp = await _client.post("/api/v1/push/trigger", json=payload)
        except httpx.HTTPError as e:
            last_error = str(e)[:300]
            resp = None
            continue
        if resp.status_code < 500:
            break
        last_error = f"upstream_{resp.status_code}"
    if resp is None:
        logger.warning(f"send_push: relay unreachable after retries: {last_error}")
        entry.update({"stage": "permanently_failed", "result": "relay_unreachable",
                      "error": last_error})
        await _log_send(entry)
        await _dead_letter(entry, payload)
        return "relay_unreachable"

    entry["http_status"] = resp.status_code
    entry["upstream_body"] = resp.text[:400]
    if resp.status_code == 401:
        # Expected in dev — placeholder key.
        logger.info("send_push: EMERGENT_PUSH_KEY missing/invalid (dev placeholder)")
        entry.update({"stage": "rejected", "result": "key_missing"})
        await _log_send(entry)
        return "key_missing"
    if resp.status_code >= 500:
        logger.warning(f"send_push: upstream {resp.status_code} after retries")
        entry.update({"stage": "permanently_failed", "result": f"upstream_{resp.status_code}"})
        await _log_send(entry)
        await _dead_letter(entry, payload)
        return f"upstream_{resp.status_code}"
    if resp.status_code >= 400:
        logger.warning(f"send_push: upstream {resp.status_code} {resp.text[:300]}")
        entry.update({"stage": "rejected", "result": f"upstream_{resp.status_code}"})
        await _log_send(entry)
        return f"upstream_{resp.status_code}"
    # `relay_accepted` is the FURTHEST state the server can prove on its own.
    # Anything beyond it (fcm_accepted, device_received, displayed, opened)
    # can only come from the handset — see /push/receipt.
    entry.update({"stage": "accepted", "relay_stage": "relay_accepted", "result": "sent"})
    await _log_send(entry)
    return "sent"


# ── Test helper for super admins ───────────────────────────────────────

class TestPushBody(BaseModel):
    title: str = Field(default="Slangcart Test")
    message: str = Field(default="If you see this, push notifications are wired up.")
    # Sep 2026 — target another account (by email) so the owner can fire a
    # test at the exact phone that is failing, not only at their own.
    target_email: Optional[str] = Field(default=None, max_length=200)
    channel_id: Optional[str] = Field(default=None, max_length=40)


@router.post("/push/test")
async def push_test(
    body: TestPushBody,
    admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """Super admin smoke test — sends a push and returns the FULL evidence:
    the relay HTTP status, the relay's response body, whether the relay key
    is injected, and the target device's registration record. This is the
    proof that separates "server didn't send" from "Firebase rejected" from
    "this phone never registered"."""
    from core.db import db

    target = admin
    if body.target_email:
        found = await db.users.find_one(
            {"email": body.target_email.strip().lower()}, {"_id": 0},
        )
        if not found:
            raise HTTPException(status_code=404, detail="No user with that email")
        target = found

    relay = await send_push(
        recipients=[target["id"]],
        data={
            "title": body.title,
            "message": body.message,
            "channel_id": body.channel_id or CHANNEL_ORDERS,
            "action_url": "/notifications",
        },
        idempotency_key=f"push-test-{target['id']}-{uuid.uuid4().hex[:8]}",
    )
    log = await db.push_log.find({}, {"_id": 0}).sort("created_at", -1).limit(1).to_list(1)
    devices = await db.push_devices.find(
        {"user_id": target["id"]}, {"_id": 0},
    ).sort("last_seen_at", -1).to_list(20)
    reg = target.get("push_registration") or {}
    registered = [d for d in devices if d.get("status") == "registered"]
    blocked = [d for d in devices if str(d.get("status") or "").startswith("client_")]

    if not KEY_CONFIGURED:
        hint = (
            "This environment has no push relay key yet (EMERGENT_PUSH_KEY is still "
            "'placeholder'), so nothing was sent to Firebase. The key is injected "
            "automatically when you Publish/Deploy — test again on the deployed build."
        )
    elif blocked and not registered:
        b = blocked[0]
        hint = (
            f"This phone could not get a Firebase token: {b.get('client_stage')} — "
            f"{b.get('client_detail') or 'no detail'}. "
            "Cloned 'Dual App' instances and emulators cannot receive push at all; "
            "if it says permission_denied, turn notifications on in Android Settings → "
            "Apps → Slangcart → Notifications."
        )
    elif not registered:
        hint = (
            "The relay key is live but this account has no successfully registered "
            "device. Open the INSTALLED app (not Expo Go, not the web preview), allow "
            "notifications, then retry."
        )
    elif reg.get("app_ownership") == "expo":
        hint = (
            "This device registered from Expo Go, which cannot receive push at all. "
            "Install the generated APK/AAB build and retry."
        )
    elif relay != "sent":
        hint = (
            f"The relay REJECTED the send ({relay}). See relay_http_status and "
            f"relay_response below — that is Firebase's / SuprSend's own answer."
        )
    else:
        hint = (
            "Accepted by the relay. If it still does not appear in the tray, the phone "
            "either has the channel muted or the app was force-stopped — check "
            "Android Settings → Apps → Slangcart → Notifications → "
            "'Orders & delivery' / 'Chat messages'."
        )
    last = log[0] if log else {}
    return {
        "ok": relay == "sent",
        "sent_to": target["id"],
        "sent_to_email": target.get("email"),
        "relay": relay,
        "relay_http_status": last.get("http_status"),
        "relay_response": last.get("upstream_body"),
        "channel_id": last.get("channel_id"),
        "stage": last.get("stage"),
        "key_configured": KEY_CONFIGURED,
        "device_registration": reg or None,
        "devices": devices,
        "hint": hint,
    }


# ── Diagnostics (Sep 2026) ─────────────────────────────────────────────

@router.get("/admin/push/diagnostics")
async def push_diagnostics(
    limit: int = 50,
    _admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """The whole pipeline in one response: relay key state, device
    registrations, and the last N send attempts with the exact upstream
    status and body. Nothing here is inferred — every field is what the
    relay actually answered."""
    from core.db import db
    from core.utils import now_utc

    limit = max(1, min(int(limit or 50), 300))
    stages = await db.push_log.aggregate([
        {"$group": {"_id": "$stage", "n": {"$sum": 1}}},
    ]).to_list(20)
    results = await db.push_log.aggregate([
        {"$group": {"_id": "$result", "n": {"$sum": 1}}},
    ]).to_list(40)
    recent = await db.push_log.find({}, {"_id": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    devices = await db.push_devices.find({}, {"_id": 0}).sort("last_seen_at", -1).limit(100).to_list(100)
    dev_status = await db.push_devices.aggregate([
        {"$group": {"_id": "$status", "n": {"$sum": 1}}},
    ]).to_list(20)

    # Live reachability probe — proves whether the relay host answers at all
    # from this pod, without sending a notification to anybody.
    probe: Dict[str, Any] = {}
    try:
        r = await _client.post("/api/v1/push/trigger", json={"recipients": [], "data": {}})
        probe = {"reachable": True, "http_status": r.status_code, "body": r.text[:200]}
    except httpx.HTTPError as e:
        probe = {"reachable": False, "error": str(e)[:200]}

    accepted = sum(s["n"] for s in stages if s["_id"] == "accepted")
    rejected = sum(s["n"] for s in stages if s["_id"] == "rejected")
    registered = [d for d in devices if d.get("status") == "registered"]
    blockers = [
        {
            "user_id": d.get("user_id"),
            "platform": d.get("platform"),
            "device_name": d.get("device_name"),
            "stage": d.get("client_stage"),
            "detail": d.get("client_detail"),
            "permission_status": d.get("permission_status"),
            "app_ownership": d.get("app_ownership"),
            "last_seen_at": d.get("last_seen_at"),
        }
        for d in devices if str(d.get("status") or "").startswith("client_")
    ]
    return {
        "key_configured": KEY_CONFIGURED,
        "relay_base_url": PUSH_BASE_URL,
        "channels": {
            "orders": CHANNEL_ORDERS,
            "chat": CHANNEL_CHAT,
            "legacy_remap": LEGACY_CHANNEL_MAP,
            "note": (
                "Android freezes a channel's importance AND sound at creation. "
                "v3 ids carry the custom doorbell tone at MAX importance; v2 "
                "channels were born with the system default sound and cannot "
                "learn a new one, which is why this migration exists."
            ),
        },
        "totals": {
            "attempts": sum(s["n"] for s in stages),
            "accepted_by_relay": accepted,
            "rejected": rejected,
            "by_stage": {s["_id"]: s["n"] for s in stages},
            "by_result": {r["_id"]: r["n"] for r in results},
        },
        # Jun-2027 (BUG-002) — the only PROOF of real delivery. The relay
        # accepting a job says nothing about Firebase or the handset; these
        # counts come from the app itself reporting what it actually saw.
        "device_evidence": {
            "received": await db.push_receipts.count_documents({"stage": "device_received"}),
            "displayed": await db.push_receipts.count_documents({"stage": "displayed"}),
            "opened": await db.push_receipts.count_documents({"stage": "opened"}),
            "last": await db.push_receipts.find({}, {"_id": 0}).sort("at", -1).limit(10).to_list(10),
            "note": (
                "Zero received with a healthy accepted count means the message "
                "dies between the relay/Firebase and the phone — check the FCM "
                "service account behind the relay, not this app."
            ),
        },
        "dead_letter": {
            "total": await db.push_dead_letter.count_documents({}),
            "recent": await db.push_dead_letter.find({}, {"_id": 0}).sort("created_at", -1).limit(10).to_list(10),
        },
        "devices": {
            "total": len(devices),
            "registered": len(registered),
            "by_status": {d["_id"]: d["n"] for d in dev_status},
            "rows": devices,
        },
        # Failures the PHONE reported — permission refused, a cloned/Dual-App
        # instance that cannot get an FCM token, an emulator, a broken
        # Firebase init. Without these, "no device registered" is ambiguous.
        "device_blockers": blockers,
        "relay_probe": probe,
        "recent_sends": recent,
        "generated_at": now_utc().isoformat(),
        "verdict": (
            "relay_key_missing" if not KEY_CONFIGURED
            else "device_cannot_register" if (not registered and blockers)
            else "no_device_registered" if not registered
            else "relay_rejecting" if rejected and not accepted
            else "pipeline_healthy" if accepted
            else "nothing_sent_yet"
        ),
    }


@router.get("/admin/push/diagnostics/user")
async def push_diagnostics_user(
    email: str,
    _admin: Dict[str, Any] = Depends(require_admin_role("super_admin")),
):
    """One account's push truth: its devices and its last 50 attempts."""
    from core.db import db

    user = await db.users.find_one({"email": email.strip().lower()}, {"_id": 0})
    if not user:
        raise HTTPException(status_code=404, detail="No user with that email")
    devices = await db.push_devices.find(
        {"user_id": user["id"]}, {"_id": 0},
    ).sort("last_seen_at", -1).to_list(50)
    sends = await db.push_log.find(
        {"recipients": user["id"]}, {"_id": 0},
    ).sort("created_at", -1).limit(50).to_list(50)
    return {
        "user": {
            "id": user["id"], "email": user.get("email"), "name": user.get("name"),
            "notification_prefs": normalise_prefs(user.get("notification_prefs")),
            "push_registration": user.get("push_registration"),
        },
        "devices": devices,
        "recent_sends": sends,
        "in_app_notifications": await db.notifications.count_documents({"user_id": user["id"]}),
    }

#: Backoff between relay retries, in seconds (attempt 2 and attempt 3).
RETRY_BACKOFF_SECONDS = (1.0, 4.0)


async def _dead_letter(entry: Dict[str, Any], payload: Dict[str, Any]) -> None:
    """Park a permanently failed send so it is visible, not lost.

    Nothing re-sends automatically: a notification that is minutes stale is
    usually worse than no notification, and the admin diagnostics screen
    surfaces the backlog so a real person decides.
    """
    try:
        from core.db import db
        from core.utils import now_utc as _now
        await db.push_dead_letter.insert_one({
            "id": entry.get("id"),
            "created_at": _now().isoformat(),
            "result": entry.get("result"),
            "error": entry.get("error"),
            "retries": entry.get("retries", 0),
            "category": entry.get("category"),
            "idempotency_key": entry.get("idempotency_key"),
            "recipients": entry.get("recipients", [])[:20],
            "title": entry.get("title"),
        })
    except Exception as e:  # pragma: no cover
        logger.info(f"dead-letter write skipped: {e}")


class PushReceipt(BaseModel):
    """What the HANDSET saw. The only evidence of real delivery we can get."""
    stage: str = Field(..., max_length=24)   # device_received | displayed | opened
    idempotency_key: Optional[str] = Field(default=None, max_length=120)
    action_url: Optional[str] = Field(default=None, max_length=200)
    channel_id: Optional[str] = Field(default=None, max_length=40)
    app_state: Optional[str] = Field(default=None, max_length=16)   # foreground | background | killed
    platform: Optional[str] = Field(default=None, max_length=16)


RECEIPT_STAGES = {"device_received", "displayed", "opened"}


@router.post("/push/receipt")
async def push_receipt(
    body: PushReceipt,
    user: Dict[str, Any] = Depends(get_current_user),
):
    """The phone confirms a notification actually arrived / was opened.

    Jun-2027 (BUG-002). A 2xx from the push relay proves only that the relay
    accepted the job; it says nothing about Firebase, the handset or the
    notification tray. The app now reports back, so `device_received`,
    `displayed` and `opened` are recorded from real evidence — and a send
    that never reaches a device is finally distinguishable from one that did.
    """
    from core.db import db
    from core.utils import now_utc as _now

    if body.stage not in RECEIPT_STAGES:
        raise HTTPException(status_code=400, detail="Unsupported receipt stage")
    ts = _now().isoformat()
    await db.push_receipts.insert_one({
        "id": str(uuid.uuid4()),
        "user_id": user["id"],
        "stage": body.stage,
        "idempotency_key": body.idempotency_key,
        "action_url": body.action_url,
        "channel_id": body.channel_id,
        "app_state": body.app_state,
        "platform": body.platform,
        "at": ts,
    })
    # Stamp the originating send so one row tells the whole story.
    if body.idempotency_key:
        origin = await db.push_log.find_one(
            {"idempotency_key": body.idempotency_key, "stage": "accepted"},
            {"_id": 1},
            sort=[("created_at", -1)],
        )
        if origin:
            await db.push_log.update_one(
                {"_id": origin["_id"]},
                {"$set": {f"device_{body.stage}_at": ts, "device_stage": body.stage}},
            )
    return {"ok": True, "recorded": body.stage}


# ── Direct Firebase health (Nov 2026) ─────────────────────────────────

@router.get("/admin/push/fcm-health")
async def fcm_health(_: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    """Config + token + send evidence. FCM acceptance is NOT device delivery:
    `device_confirmed` counts only receipts reported by the handsets."""
    from core.db import db
    from core.fcm import status as fcm_status
    from core.utils import now_utc

    since = (now_utc() - timedelta(hours=24)).isoformat()
    by_status = {r["_id"] or "unknown": r["n"] async for r in db.push_tokens.aggregate(
        [{"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
    invalid_reasons = {r["_id"] or "unknown": r["n"] async for r in db.push_tokens.aggregate(
        [{"$match": {"status": "invalid"}}, {"$group": {"_id": "$invalid_reason", "n": {"$sum": 1}}}])}
    agg = await db.push_log.aggregate([
        {"$match": {"created_at": {"$gte": since}, "transport": "fcm"}},
        {"$group": {"_id": None, "attempts": {"$sum": 1}, "tokens": {"$sum": "$fcm.tokens"},
                    "accepted": {"$sum": "$fcm.accepted"}, "rejected": {"$sum": "$fcm.rejected"}}},
    ]).to_list(1)
    reasons: Dict[str, int] = {}
    async for r in db.push_log.find({"created_at": {"$gte": since}, "fcm.reasons": {"$ne": {}}, "transport": "fcm"},
                                    {"_id": 0, "fcm.reasons": 1}).limit(500):
        for k, v in ((r.get("fcm") or {}).get("reasons") or {}).items():
            reasons[k] = reasons.get(k, 0) + v
    last = await db.push_log.find_one({}, {"_id": 0, "created_at": 1, "transport": 1, "stage": 1, "result": 1},
                                      sort=[("created_at", -1)])
    receipts = {r["_id"]: r["n"] async for r in db.push_receipts.aggregate([
        {"$match": {"at": {"$gte": since}}}, {"$group": {"_id": "$stage", "n": {"$sum": 1}}}])}
    return {
        "config": fcm_status(),
        "devices": {"registered_users": len(await db.push_tokens.distinct("user_id", {"status": "active"})),
                    "tokens_by_status": by_status, "invalid_reasons": invalid_reasons},
        "last_24h": {**((agg[0] if agg else {}) or {}), "failure_reasons": reasons, "device_confirmed": receipts},
        "last_attempt": last,
        "note": "FCM 'accepted' means Firebase took the message; only device_confirmed proves a phone got it.",
    }


class FCMValidateBody(BaseModel):
    target_email: Optional[str] = Field(default=None, max_length=200)


@router.post("/admin/push/fcm-validate")
async def fcm_validate(body: FCMValidateBody, admin: Dict[str, Any] = Depends(require_admin_role("super_admin"))):
    """Checks credentials + API without delivering anything (validate_only).
    With no stored token a dummy token is used: INVALID_ARGUMENT then proves
    auth, project and API are fine; PERMISSION_DENIED / 403 means they aren't."""
    from core.db import db
    from core.fcm import FCMError, get_client, status as fcm_status

    client = get_client()
    if client is None:
        return {"ok": False, "stage": "config", **fcm_status()}
    uid = admin["id"]
    if body.target_email:
        u = await db.users.find_one({"email": body.target_email.strip().lower()}, {"_id": 0, "id": 1})
        if not u:
            raise HTTPException(status_code=404, detail="No user with that email")
        uid = u["id"]
    t = await db.push_tokens.find_one({"user_id": uid, "status": "active"}, {"_id": 0, "token": 1, "fingerprint": 1})
    token = t["token"] if t else "validation-dummy-token"
    try:
        await client.send(token, "validation", "validation", {}, CHANNEL_ORDERS, CUSTOM_SOUND, validate_only=True)
        return {"ok": True, "stage": "token_valid", "auth": "ok", "api_enabled": True,
                "token": t["fingerprint"] if t else None, "project_id": client.project_id}
    except FCMError as e:
        auth_ok = e.status in (400, 404) and e.status_name not in ("PERMISSION_DENIED", "UNAUTHENTICATED")
        return {"ok": auth_ok and not t, "stage": "dummy_token" if not t else "token_rejected",
                "auth": "ok" if auth_ok else "failed", "api_enabled": auth_ok,
                "fcm_error": e.reason, "detail": e.message, "project_id": client.project_id,
                "token": t["fingerprint"] if t else None}
    except Exception as e:
        return {"ok": False, "stage": "auth", "auth": "failed", "error": type(e).__name__}
