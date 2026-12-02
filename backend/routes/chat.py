"""
Chat — referral-code-gated 1:1 messaging with WebSocket real-time delivery.

Flow:
  1. User searches another user by referral code        → /chat/search
  2. Send chat request                                   → /chat/request
  3. Recipient accepts                                   → /chat/request/{id}/accept
  4. A `chat_threads` doc is created, both can text      → /chat/{thread_id}/messages
  5. Edit own message within 15 min if not yet replied   → PATCH /chat/messages/{id}
  6. Soft-delete own message any time                    → DELETE /chat/messages/{id}

Real-time:
  /api/ws/chat?token=<jwt> — WebSocket; server pushes messages, edits, deletes
  to participants currently connected.

Collections:
  chat_requests : {id, from_user_id, to_user_id, status, message, created_at}
  chat_threads  : {id, participants: [a, b], created_at, last_message_at}
  chat_messages : {id, thread_id, sender_id, text, image_data_url, deleted,
                    edited, created_at, updated_at}
"""
from __future__ import annotations
import asyncio
import hashlib
import json
import secrets
import logging
import re
import time
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, Query
from pydantic import BaseModel, Field

from core.config import JWT_SECRET, JWT_ALGORITHM
from core.db import db
from core.security import get_current_user, session_active
from routes.push import send_push

logger = logging.getLogger(__name__)
router = APIRouter()


async def _assert_comm_allowed(user: Dict[str, Any], request: Request) -> None:
    """SIM/Device Binding gate for chat WRITES (Jun 2027).

    Off unless an admin switches on "communication access enforcement".
    Reading threads/history is never gated, and nothing outside chat is
    touched (shopping, wallet, orders, KYC, profile stay open).
    """
    from core.binding import comm_gate
    detail = await comm_gate(user, request.headers.get("x-slangcart-device"))
    if detail:
        raise HTTPException(status_code=403, detail=detail)


async def require_comm_read(request: Request, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    """Dec 2026 (BUG-003) — the same gate for chat READS: an unverified user
    can't open the chat list, history, media or the live socket by calling
    the API directly. Still only when the admin switch is on; staff exempt.
    Support, blocking and reporting stay open."""
    await _assert_comm_allowed(user, request)
    return user


EDIT_WINDOW_MIN = 15


# ============== Models ==============

class ChatRequestIn(BaseModel):
    to_user_id: str = Field(..., min_length=1)
    message: Optional[str] = Field(default="", max_length=300)


class MessageIn(BaseModel):
    text: Optional[str] = Field(default="", max_length=4000)
    image_data_url: Optional[str] = Field(default="", max_length=4_000_000)


class MessagePatch(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)


# ── Sprint 1 — WhatsApp-style chat upgrade (June 2026) ─────────────────────

class MessageInExt(BaseModel):
    """Extended message body with reply + client-side dedupe key."""
    text: Optional[str] = Field(default="", max_length=4000)
    image_data_url: Optional[str] = Field(default="", max_length=4_000_000)
    reply_to_id: Optional[str] = None
    client_dedupe_key: Optional[str] = Field(default=None, max_length=64)


class ReactionIn(BaseModel):
    emoji: str = Field(..., min_length=1, max_length=8)


class ReportIn(BaseModel):
    target_user_id: str = Field(..., min_length=1)
    reason: Optional[str] = Field(default="", max_length=400)
    message_id: Optional[str] = None


# Offensive-word filter — server-side gate so blocked words can never enter
# chat_messages. The list lives in core/chat_flags.py so the same vocabulary
# powers the admin "flagged for review" queue.
from core.chat_flags import (  # noqa: E402
    ABUSE_WORDS as OFFENSIVE_WORDS,
    contains_abuse as _contains_offensive,
    flag_blocked_attempt,
    flag_message,
)



# ============== Helpers ==============

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Any) -> datetime:
    """Coerce a value (ISO string or datetime) into a tz-aware UTC datetime.

    Mongo returns naive UTC datetimes for fields written via Motor; mixing
    those with `_now()` (aware UTC) raises TypeError on subtraction. Normalise
    here so every elapsed-time check works regardless of source.
    """
    if isinstance(dt, str):
        try:
            d = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except Exception:
            return _now()
    elif isinstance(dt, datetime):
        d = dt
    else:
        return _now()
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def _serialize(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not doc:
        return None
    doc.pop("_id", None)
    # Convert any datetime to iso
    for k, v in list(doc.items()):
        if isinstance(v, datetime):
            doc[k] = v.isoformat()
    return doc


def _user_brief(u: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not u:
        return {"id": "", "name": "Unknown", "referral_code": "", "avatar": "", "sponsor_code": "", "is_vendor": False, "is_service_provider": False, "is_delivery_partner": False, "profile_image": None}
    return {
        "id": u.get("id", ""),
        "name": u.get("name") or u.get("email") or "User",
        "referral_code": u.get("referral_code", ""),
        "avatar": u.get("avatar_url") or u.get("avatar", "") or "",
        "sponsor_code": u.get("sponsor_code", ""),
        # Role flags exposed so the chat list can categorize threads
        # (Downline / Vendors / Services / All / Unread). Cheap booleans.
        "is_vendor":            bool(u.get("is_vendor")),
        "is_service_provider":  bool(u.get("is_service_provider")),
        # Nov-2026 — the Friends screen lists Delivery chats where the
        # retired "Downline" tab used to be.
        "is_delivery_partner":  bool(u.get("is_delivery_partner_approved")),
        # June 2026 — include the raw profile_image so the chat header /
        # profile-card modal can render the photo. Privacy mask is applied
        # by the calling endpoint via `_apply_user_brief_privacy()` below.
        "profile_image":        u.get("profile_image") or None,
        "profile_visibility":   u.get("profile_visibility") or "everyone",
    }


async def _apply_user_brief_privacy(brief: Dict[str, Any], viewer_id: str) -> Dict[str, Any]:
    """Strip `profile_image` from a `_user_brief()` output when the viewer
    isn't allowed to see it, per `routes/privacy.can_view_profile_image`.
    """
    from routes.privacy import can_view_profile_image  # local import to avoid cycles
    if not brief or not brief.get("id"):
        return brief
    target = {
        "id": brief["id"],
        "is_service_provider": brief.get("is_service_provider"),
        "is_vendor": brief.get("is_vendor"),
        "profile_visibility": brief.get("profile_visibility") or "everyone",
        "profile_image": brief.get("profile_image"),
    }
    if not await can_view_profile_image(viewer_id, target):
        brief.pop("profile_image", None)
        brief["profile_image_hidden"] = True
    return brief


async def _is_downline(target_user_id: str, my_referral_code: str) -> bool:
    """A user is in my downline if their sponsor_code chain eventually
    points to me. For MVP we check direct + 1-hop indirect (cheap).
    Walk up at most 10 levels matching the MLM tree depth."""
    if not my_referral_code:
        return False
    cur = await db.users.find_one({"id": target_user_id}, {"sponsor_code": 1, "id": 1})
    if not cur:
        return False
    code = cur.get("sponsor_code") or ""
    for _ in range(10):
        if not code:
            return False
        if code == my_referral_code:
            return True
        parent = await db.users.find_one({"referral_code": code}, {"sponsor_code": 1})
        if not parent:
            return False
        code = parent.get("sponsor_code") or ""
    return False


async def _participants_canonical(a: str, b: str) -> List[str]:
    return sorted([a, b])


async def _find_or_create_thread(a: str, b: str) -> Dict[str, Any]:
    parts = await _participants_canonical(a, b)
    # Oct-2026 — NEVER return the one-way announcement thread here. The admin
    # broadcast channel shares the same participant pair, and reusing it made
    # every user/vendor unable to write to the admin (post_message rejects
    # sends on announcement threads). Real conversations always live in the
    # non-announcement thread.
    existing = await db.chat_threads.find_one(
        {"participants": parts, "is_announcement": {"$ne": True}},
    )
    if existing:
        return existing
    doc = {
        "id": str(uuid.uuid4()),
        "participants": parts,
        "is_announcement": False,
        "created_at": _now(),
        "last_message_at": _now(),
    }
    await db.chat_threads.insert_one(doc.copy())
    return doc


# ============== Connection manager (WebSocket) ==============

_VIEWING_TTL_SECONDS = 60  # heartbeat is 20s, so a live reader always refreshes in time

# Nov 2026 — WebSocket hardening limits.
WS_TICKET_TTL_SECONDS = 60          # a connect ticket must be used within a minute
WS_MAX_FRAME_BYTES = 4096           # client frames are pings / "viewing" notes only
WS_MAX_FRAMES_PER_MINUTE = 60       # heartbeat is 3/min; anything far above is abuse
WS_REVALIDATE_SECONDS = 60          # re-check session / block state this often
WS_MAX_SOCKETS_PER_USER = 5


async def _safe_close(ws: WebSocket, code: int) -> None:
    try:
        await ws.close(code=code)
    except Exception:
        pass


def _ticket_hash(ticket: str) -> str:
    return hashlib.sha256(ticket.encode()).hexdigest()


async def _ws_identity(ticket: Optional[str], token: Optional[str]) -> Optional[Dict[str, str]]:
    """Who is this socket? A one-time ticket (current app) or, for apps
    already installed, an access token — both get the full session checks."""
    user_id, sid = None, ""
    if ticket:
        row = await db.ws_tickets.find_one_and_update(
            {"hash": _ticket_hash(ticket), "used": False,
             "expires_at": {"$gt": datetime.now(timezone.utc).isoformat()}},
            {"$set": {"used": True, "used_at": datetime.now(timezone.utc).isoformat()}},
        )
        if not row:
            return None
        user_id, sid = row["user_id"], row.get("sid") or ""
    elif token:
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        except Exception:
            return None
        if payload.get("type") != "access" or not payload.get("sub"):
            return None
        user_id, sid = payload["sub"], payload.get("sid") or ""
    else:
        return None
    if not await _ws_still_allowed(user_id, sid):
        return None
    return {"user_id": user_id, "sid": sid}


async def _ws_still_allowed(user_id: str, sid: str) -> bool:
    u = await db.users.find_one(
        {"id": user_id}, {"_id": 0, "is_blocked": 1, "active_session_ids": 1, "active_session_id": 1},
    )
    return bool(u) and not u.get("is_blocked") and session_active(u, sid or None)


class _ConnectionManager:
    """In-process registry of active WebSocket connections keyed by user_id."""

    def __init__(self) -> None:
        # user_id → {socket: session id}, in connect order (dicts keep it),
        # so the oldest socket is the one dropped at the cap and signing one
        # device out closes only that device's socket.
        self._conns: Dict[str, Dict[WebSocket, str]] = {}
        # user_id → thread_id the user currently has OPEN on screen. Used to
        # decide whether a phone push would be redundant. A socket being
        # merely connected is NOT enough: on Android the app keeps a live
        # socket while backgrounded (location service), which used to
        # swallow every chat push (owner report, Sep 2026).
        self._viewing: Dict[str, str] = {}
        # When that claim was last refreshed (see is_viewing).
        self._viewing_at: Dict[str, float] = {}

    async def connect(self, user_id: str, ws: WebSocket, sid: str = "") -> None:
        await ws.accept()
        conns = self._conns.setdefault(user_id, {})
        # Cap sockets per user: the oldest extra ones are closed, so a leaked
        # token cannot open hundreds of listeners.
        while len(conns) >= WS_MAX_SOCKETS_PER_USER:
            old = next(iter(conns))
            self.disconnect(user_id, old)
            asyncio.ensure_future(_safe_close(old, 4408))
        conns[ws] = sid

    def disconnect(self, user_id: str, ws: WebSocket) -> None:
        s = self._conns.get(user_id)
        if not s:
            return
        s.pop(ws, None)
        if not s:
            self._conns.pop(user_id, None)

    def kick(self, user_id: str, sid: Optional[str] = None, code: int = 4401) -> int:
        """Close a user's sockets now (all, or only those of one session)."""
        closed = 0
        for ws, ws_sid in list(self._conns.get(user_id, {}).items()):
            if sid is None or ws_sid == sid:
                self.disconnect(user_id, ws)
                asyncio.ensure_future(_safe_close(ws, code))
                closed += 1
        return closed

    async def send_to(self, user_ids: List[str], payload: Dict[str, Any]) -> None:
        for uid in user_ids:
            for ws in list(self._conns.get(uid, [])):
                try:
                    await ws.send_json(payload)
                except Exception:
                    self.disconnect(uid, ws)

    def is_online(self, user_id: str) -> bool:
        """Truthy if at least one live WS connection exists for this user."""
        return bool(self._conns.get(user_id))

    def set_viewing(self, user_id: str, thread_id: Optional[str]) -> None:
        if thread_id:
            self._viewing[user_id] = thread_id
            self._viewing_at[user_id] = time.time()
        else:
            self._viewing.pop(user_id, None)
            self._viewing_at.pop(user_id, None)

    def touch_viewing(self, user_id: str) -> None:
        """Refresh the freshness stamp on an existing claim (heartbeat)."""
        if user_id in self._viewing:
            self._viewing_at[user_id] = time.time()

    def is_viewing(self, user_id: str, thread_id: str) -> bool:
        """True only when the thread is open AND the claim is fresh.

        Nov-2026 — a socket that dies without running its cleanup (process
        restart, a pod rotating, a half-open mobile connection) used to leave
        "user is reading thread X" set forever, and every later message to that
        user silently skipped the push. The claim is refreshed by the app's
        20-second heartbeat, so anything older than a minute is stale and the
        push goes out.
        """
        if self._viewing.get(user_id) != thread_id:
            return False
        if time.time() - self._viewing_at.get(user_id, 0) > _VIEWING_TTL_SECONDS:
            self._viewing.pop(user_id, None)
            self._viewing_at.pop(user_id, None)
            return False
        return True


manager = _ConnectionManager()


# ============== Search / Requests ==============

def _public_match_brief(u: Dict[str, Any], include_codes: bool) -> Dict[str, Any]:
    """What a searcher may see about someone they have not met yet.

    Nov-2026 — the name-search match list used to hand out referral and sponsor
    codes to anybody. Only admins see codes now; everyone else gets the name,
    the photo and the role badges, plus the town so two people with the same
    name can be told apart.
    """
    brief = {
        "id": u.get("id", ""),
        "name": u.get("name") or u.get("email") or "User",
        "avatar": u.get("avatar_url") or u.get("avatar", "") or "",
        "profile_image": u.get("profile_image") or None,
        "is_vendor": bool(u.get("is_vendor")),
        "is_service_provider": bool(u.get("is_service_provider")),
        "is_delivery_partner": bool(u.get("is_delivery_partner_approved")),
        "city": (u.get("address") or {}).get("city") if isinstance(u.get("address"), dict) else (u.get("city") or ""),
    }
    if include_codes:
        brief["referral_code"] = u.get("referral_code", "")
    return brief


@router.get("/chat/search")
async def search_by_refcode(
    code: str = Query("", max_length=60),
    user_id: str = Query("", max_length=64),
    user: Dict[str, Any] = Depends(require_comm_read),
):
    """Find a person by referral code OR by name.

    Nov-2026 — the Friends search box now accepts a name, because referral
    codes are no longer something customers share. An exact code still wins;
    otherwise we look for one clear name match and say so when the name is
    ambiguous instead of guessing.
    """
    raw = code.strip()
    if not raw and not user_id:
        raise HTTPException(status_code=400, detail="Type a name or a code to search.")
    # People this user has blocked in chat never appear in their search.
    blocked_rows = await db.chat_blocks.find(
        {"blocker_id": user["id"]}, {"_id": 0, "blocked_id": 1},
    ).to_list(500)
    hidden_ids = [b["blocked_id"] for b in blocked_rows] + [user["id"]]
    reachable = {
        "id": {"$nin": hidden_ids},
        "is_blocked": {"$ne": True},
        "status": {"$nin": ["pending", "rejected", "suspended"]},
    }
    # Picking someone from an ambiguous match list resolves by id, so the app
    # can show the REAL relationship (open the existing chat vs send a request).
    target = None
    if user_id:
        # $and keeps the "id": {"$nin": hidden_ids} filter — merging the dicts
        # would overwrite it and let chat-blocked users through by id.
        target = await db.users.find_one({"$and": [reachable, {"id": user_id}]}, {"_id": 0})
    if not target and raw:
        target = await db.users.find_one({**reachable, "referral_code": raw.upper()}, {"_id": 0})
    if not target and not user_id and len(raw) >= 3:
        safe = re.escape(raw)
        matches = await db.users.find(
            {**reachable, "name": {"$regex": f"^{safe}", "$options": "i"}},
            {"_id": 0},
        ).limit(5).to_list(5)
        if len(matches) == 1:
            target = matches[0]
        elif len(matches) > 1:
            is_admin = (user.get("role") == "admin") or bool(user.get("admin_role"))
            return {
                "user": None,
                "relationship": "ambiguous",
                "matches": [
                    _public_match_brief(m, include_codes=is_admin) for m in matches
                ],
            }
    if not target:
        raise HTTPException(
            status_code=404,
            detail="Nobody matches that name or code.",
        )
    if target.get("id") == user.get("id"):
        raise HTTPException(status_code=400, detail="That's your own referral code.")
    if (target.get("status") or "approved") not in ("approved", "active"):
        raise HTTPException(status_code=403, detail="That user has not been approved yet.")

    # relationship
    parts = await _participants_canonical(user["id"], target["id"])
    existing_thread = await db.chat_threads.find_one(
        {"participants": parts, "is_announcement": {"$ne": True}},
    )
    pending = await db.chat_requests.find_one({
        "$or": [
            {"from_user_id": user["id"], "to_user_id": target["id"], "status": "pending"},
            {"from_user_id": target["id"], "to_user_id": user["id"], "status": "pending"},
        ]
    })
    is_downline = await _is_downline(target["id"], user.get("referral_code") or "")
    relationship = "already_chatting" if existing_thread else ("request_pending" if pending else "can_request")
    return {
        "user": _user_brief(target),
        "relationship": relationship,
        "thread_id": (existing_thread or {}).get("id"),
        "request_id": (pending or {}).get("id"),
        "is_downline": is_downline,
    }


async def _share_an_order(a_id: str, b_id: str) -> bool:
    """True when two people are on the same order — in any pairing of
    customer, seller and delivery partner."""
    q = {
        "$or": [
            {"user_id": a_id, "vendor_id": b_id},
            {"user_id": b_id, "vendor_id": a_id},
            {"user_id": a_id, "dp_id": b_id},
            {"user_id": b_id, "dp_id": a_id},
            {"vendor_id": a_id, "dp_id": b_id},
            {"vendor_id": b_id, "dp_id": a_id},
        ],
    }
    return bool(await db.orders.find_one(q, {"_id": 0, "id": 1}))


@router.post("/chat/threads")
async def start_thread(body: Dict[str, Any], request: Request, user: Dict[str, Any] = Depends(get_current_user)):
    """Open a chat thread directly, skipping the request/accept handshake.

    Allowed for service providers (their chat is free since Nov-2026) and for
    anyone sharing an order with the caller — the customer, the seller and
    the delivery partner on a live order can always reach each other.
    """
    await _assert_comm_allowed(user, request)
    other_user_id = (body or {}).get("other_user_id") or ""
    if not other_user_id:
        raise HTTPException(status_code=400, detail="other_user_id is required")
    if other_user_id == user["id"]:
        raise HTTPException(status_code=400, detail="Can't chat with yourself.")
    other = await db.users.find_one({"id": other_user_id}, {"_id": 0})
    if not other:
        raise HTTPException(status_code=404, detail="User not found.")

    # Who may open a thread without the request/accept handshake.
    if other.get("is_service_provider") or other.get("service_status") == "approved":
        # Nov-2026 — provider phone numbers and provider chat are FREE, so
        # there is nothing left to unlock. (The old gate required a paid row
        # in phone_reveal_invoices.)
        pass
    elif await _share_an_order(user["id"], other_user_id):
        # Nov-2026 — the people working on the same order can talk to each
        # other: customer ↔ seller, customer ↔ delivery partner, seller ↔
        # delivery partner. These are the "Delivery" conversations the
        # Friends screen lists.
        pass
    else:
        # For non-provider chats keep the existing safety net — must already
        # have an accepted thread or an approved request.
        parts = await _participants_canonical(user["id"], other_user_id)
        existing = await db.chat_threads.find_one(
            {"participants": parts, "is_announcement": {"$ne": True}},
        )
        if not existing:
            raise HTTPException(
                status_code=403,
                detail="Send a chat request to this user first.",
            )

    thread = await _find_or_create_thread(user["id"], other_user_id)
    return _serialize(dict(thread))


@router.post("/chat/request")
async def send_chat_request(body: ChatRequestIn, request: Request, user: Dict[str, Any] = Depends(get_current_user)):
    await _assert_comm_allowed(user, request)
    if body.to_user_id == user["id"]:
        raise HTTPException(status_code=400, detail="Can't send a request to yourself.")
    target = await db.users.find_one({"id": body.to_user_id}, {"_id": 0})
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    # Nov-2026 — the same reachability rules the search applies, so knowing an
    # id is not a way around a block or an unapproved account.
    if target.get("is_blocked") or (target.get("status") or "approved") in ("pending", "rejected", "suspended"):
        raise HTTPException(status_code=404, detail="User not found.")
    if await db.chat_blocks.find_one({
        "$or": [
            {"blocker_id": user["id"], "blocked_id": target["id"]},
            {"blocker_id": target["id"], "blocked_id": user["id"]},
        ],
    }):
        raise HTTPException(status_code=403, detail="You cannot message this person.")
    # Already chatting?
    parts = await _participants_canonical(user["id"], target["id"])
    if await db.chat_threads.find_one({"participants": parts}):
        raise HTTPException(status_code=400, detail="You're already chatting with this user.")
    # Pending?
    pending = await db.chat_requests.find_one({
        "$or": [
            {"from_user_id": user["id"], "to_user_id": target["id"], "status": "pending"},
            {"from_user_id": target["id"], "to_user_id": user["id"], "status": "pending"},
        ]
    })
    if pending:
        return _serialize(pending)
    doc = {
        "id": str(uuid.uuid4()),
        "from_user_id": user["id"],
        "to_user_id": target["id"],
        "status": "pending",
        "message": (body.message or "").strip(),
        "created_at": _now(),
    }
    await db.chat_requests.insert_one(doc.copy())
    # WS notify recipient
    await manager.send_to([target["id"]], {
        "type": "request.new",
        "request": _serialize(dict(doc)),
        "from": _user_brief(user),
    })
    return _serialize(dict(doc))


@router.get("/chat/requests")
async def list_my_requests(user: Dict[str, Any] = Depends(require_comm_read)):
    """Pending requests — incoming (to me) and outgoing (from me)."""
    cur_in = db.chat_requests.find({"to_user_id": user["id"], "status": "pending"}).sort("created_at", -1)
    cur_out = db.chat_requests.find({"from_user_id": user["id"], "status": "pending"}).sort("created_at", -1)
    in_list = await cur_in.to_list(50)
    out_list = await cur_out.to_list(50)
    # Hydrate counter-party briefs
    user_ids = list({*(r["from_user_id"] for r in in_list), *(r["to_user_id"] for r in out_list)})
    users = {u["id"]: u for u in await db.users.find({"id": {"$in": user_ids}}, {"_id": 0}).to_list(200)}
    return {
        "incoming": [{**_serialize(dict(r)), "from": _user_brief(users.get(r["from_user_id"]))} for r in in_list],
        "outgoing": [{**_serialize(dict(r)), "to": _user_brief(users.get(r["to_user_id"]))} for r in out_list],
    }


@router.post("/chat/request/{req_id}/accept")
async def accept_request(req_id: str, request: Request, user: Dict[str, Any] = Depends(get_current_user)):
    await _assert_comm_allowed(user, request)
    r = await db.chat_requests.find_one({"id": req_id, "to_user_id": user["id"], "status": "pending"})
    if not r:
        raise HTTPException(status_code=404, detail="Request not found.")
    thread = await _find_or_create_thread(r["from_user_id"], r["to_user_id"])
    await db.chat_requests.update_one({"id": req_id}, {"$set": {"status": "accepted", "thread_id": thread["id"]}})
    # WS notify both
    await manager.send_to([r["from_user_id"], r["to_user_id"]], {
        "type": "request.accepted",
        "request_id": req_id,
        "thread_id": thread["id"],
    })
    return {"ok": True, "thread_id": thread["id"]}


@router.post("/chat/request/{req_id}/reject")
async def reject_request(req_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    r = await db.chat_requests.find_one({"id": req_id, "to_user_id": user["id"], "status": "pending"})
    if not r:
        raise HTTPException(status_code=404, detail="Request not found.")
    await db.chat_requests.update_one({"id": req_id}, {"$set": {"status": "rejected"}})
    await manager.send_to([r["from_user_id"]], {"type": "request.rejected", "request_id": req_id})
    return {"ok": True}


# ============== Threads / Messages ==============

@router.post("/chat/contact-support")
async def contact_support(request: Request, body: Dict[str, Any] = {}, user: Dict[str, Any] = Depends(get_current_user)):
    """Open chat with the Support Team. Creates / opens approved threads with
    EVERY super_admin AND every admin with admin_role='support' so the user's
    message reaches them all at once (no message broadcasting yet — we just
    auto-create the thread skeletons so the user can pick whichever to chat
    with from the Support tab of their chat list).

    Returns the list of thread IDs created/found so the caller can navigate to
    one of them (typically the first super_admin).
    """
    await _assert_comm_allowed(user, request)
    msg = (body.get("message") if isinstance(body, dict) else "") or ""
    msg = str(msg).strip()[:1000]
    admin_filter = {"role": "admin", "admin_role": {"$in": ["super_admin", "support"]}}
    admins = await db.users.find(admin_filter, {"_id": 0, "id": 1, "name": 1}).to_list(50)
    if not admins:
        # Fallback: any admin
        admins = await db.users.find({"role": "admin"}, {"_id": 0, "id": 1, "name": 1}).to_list(50)
    threads = []
    for a in admins:
        if a["id"] == user["id"]:
            continue
        thread = await _find_or_create_thread(user["id"], a["id"])
        threads.append({"thread_id": thread["id"], "admin_id": a["id"], "admin_name": a.get("name") or "Support"})
        # Auto-send initial message to BOTH super_admin and support so they
        # see the same content immediately (per user request).
        if msg:
            doc = {
                "id":          str(uuid.uuid4()),
                "thread_id":   thread["id"],
                "sender_id":   user["id"],
                "type":        "text",
                "text":        msg,
                "created_at":  _now(),
                "read_by":     [user["id"]],
            }
            await db.chat_messages.insert_one(doc.copy())
            await db.chat_threads.update_one(
                {"id": thread["id"]},
                {"$set": {"last_message_at": _now()}},
            )
            await manager.send_to([a["id"]], {
                "type":   "message.new",
                "thread_id": thread["id"],
                "message": _serialize(dict(doc)),
                "from":   _user_brief(user),
            })
    return {"threads": threads, "count": len(threads)}


@router.get("/chat/threads")
async def list_threads(user: Dict[str, Any] = Depends(require_comm_read)):
    """Approved chats. Downline threads come first with a `is_downline=true` flag."""
    cursor = db.chat_threads.find({"participants": user["id"]}).sort("last_message_at", -1)
    threads = await cursor.to_list(500)
    other_ids = [next((p for p in t["participants"] if p != user["id"]), None) for t in threads]
    other_ids = [x for x in other_ids if x]
    users = {u["id"]: u for u in await db.users.find({"id": {"$in": other_ids}}, {"_id": 0}).to_list(500)}
    my_code = user.get("referral_code") or ""

    out: List[Dict[str, Any]] = []
    for t in threads:
        other_id = next((p for p in t["participants"] if p != user["id"]), None)
        other = users.get(other_id)
        # Last message preview
        last_msg = await db.chat_messages.find_one({"thread_id": t["id"]}, {"_id": 0}, sort=[("created_at", -1)])
        is_downline = False
        if other:
            is_downline = await _is_downline(other["id"], my_code)
        # Unread count = messages from other that the current user hasn't "read"
        unread = await db.chat_messages.count_documents({
            "thread_id": t["id"], "sender_id": other_id, "deleted": {"$ne": True},
            "read_by": {"$ne": user["id"]},
        })
        brief = _user_brief(other)
        brief = await _apply_user_brief_privacy(brief, user["id"])
        out.append({
            "id": t["id"],
            "other": brief,
            "is_downline": is_downline,
            "is_delivery_partner": bool(brief.get("is_delivery_partner")),
            "is_announcement": bool(t.get("is_announcement")),
            "last_message": _serialize(dict(last_msg)) if last_msg else None,
            "unread_count": unread,
            "last_message_at": (t.get("last_message_at") or t.get("created_at")).isoformat() if isinstance(t.get("last_message_at") or t.get("created_at"), datetime) else (t.get("last_message_at") or t.get("created_at")),
        })
    # Newest conversation first. (Until Nov-2026 downline threads were pinned
    # above everything else — that tree is retired, so recency wins.)
    out.sort(key=lambda x: -(_parse_iso(x.get("last_message_at"))))
    return {"threads": out}


def _parse_iso(s: Any) -> float:
    try:
        if isinstance(s, str):
            return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        if isinstance(s, datetime):
            return s.timestamp()
    except Exception:
        pass
    return 0.0


async def _assert_thread_member(thread_id: str, user_id: str) -> Dict[str, Any]:
    t = await db.chat_threads.find_one({"id": thread_id, "participants": user_id})
    if not t:
        raise HTTPException(status_code=404, detail="Chat not found")
    return t


@router.get("/chat/search/messages")
async def search_messages(
    q: str = Query(..., min_length=2, max_length=80),
    thread_id: Optional[str] = None,
    user: Dict[str, Any] = Depends(require_comm_read),
):
    """Full-text search across the caller's threads.

    IMPORTANT: this static-prefix route MUST be declared before any
    `/chat/{thread_id}/...` dynamic route — otherwise FastAPI matches
    `search` as the `thread_id` path param and returns 404 (route
    shadowing).
    """
    safe = re.escape(q.strip())
    base: Dict[str, Any] = {
        "text": {"$regex": safe, "$options": "i"},
        "deleted_for_everyone": {"$ne": True},
    }
    if thread_id:
        await _assert_thread_member(thread_id, user["id"])
        base["thread_id"] = thread_id
    else:
        # All threads this user participates in.
        my_threads = await db.chat_threads.find({"participants": user["id"]}, {"_id": 0, "id": 1}).to_list(2000)
        base["thread_id"] = {"$in": [t["id"] for t in my_threads]}
    rows = await db.chat_messages.find(base, {"_id": 0}).sort("created_at", -1).limit(100).to_list(100)
    return {"messages": [_serialize(dict(r)) for r in rows]}


@router.get("/chat/{thread_id}/messages")
async def list_messages(thread_id: str, before: Optional[str] = None, limit: int = 50, user: Dict[str, Any] = Depends(require_comm_read)):
    await _assert_thread_member(thread_id, user["id"])
    limit = max(1, min(200, int(limit or 50)))
    q: Dict[str, Any] = {"thread_id": thread_id, "hidden_for_users": {"$ne": user["id"]}}
    if before:
        try:
            q["created_at"] = {"$lt": datetime.fromisoformat(before.replace("Z", "+00:00"))}
        except Exception:
            pass
    cursor = db.chat_messages.find(q, {"_id": 0}).sort("created_at", -1).limit(limit)
    msgs = await cursor.to_list(limit)
    msgs.reverse()
    # Mark all as read for current user
    await db.chat_messages.update_many(
        {"thread_id": thread_id, "sender_id": {"$ne": user["id"]}, "read_by": {"$ne": user["id"]}},
        {"$addToSet": {"read_by": user["id"]}},
    )
    return {"messages": [_serialize(dict(m)) for m in msgs]}


@router.post("/chat/{thread_id}/messages")
async def post_message(thread_id: str, body: MessageInExt, request: Request, user: Dict[str, Any] = Depends(get_current_user)):
    await _assert_comm_allowed(user, request)
    t = await _assert_thread_member(thread_id, user["id"])
    text = (body.text or "").strip()
    img = body.image_data_url or ""
    if not text and not img:
        raise HTTPException(status_code=400, detail="Message can't be empty.")

    # ── Announcement thread guard — only super admins may post into a
    # thread that was created as a one-way broadcast channel. Regular
    # users see the thread as read-only on the client; this enforces it
    # server-side as well.
    if t.get("is_announcement"):
        is_super = (user.get("role") == "admin" and
                    (user.get("admin_role") or "super_admin") == "super_admin")
        if not is_super:
            raise HTTPException(
                status_code=403,
                detail="This is a one-way announcements channel — you can't reply here.",
            )

    # ── Offensive-word filter — block on send so the message never lands
    # in chat_messages. Returns 422 (custom) so the client can show a
    # friendly tooltip instead of a generic error.
    if _contains_offensive(text):
        # Keep the evidence for the admin review queue even though the
        # message is never delivered.
        await flag_blocked_attempt(thread_id, user["id"], text)
        raise HTTPException(status_code=422, detail="Your message contains language that's not allowed.")

    # ── Block list check — both directions. If either party has blocked
    # the other we silently 403 (do not leak which side did the block).
    other_id = next((p for p in t["participants"] if p != user["id"]), None)
    if other_id:
        blocked = await db.chat_blocks.find_one({
            "$or": [
                {"blocker_id": user["id"], "blocked_id": other_id},
                {"blocker_id": other_id,    "blocked_id": user["id"]},
            ]
        })
        if blocked:
            raise HTTPException(status_code=403, detail="You can't message this user right now.")

    # ── Client-side dedupe — same key from the same sender in the last
    # 30 seconds returns the prior doc instead of creating a new one.
    if body.client_dedupe_key:
        recent = await db.chat_messages.find_one({
            "thread_id": thread_id, "sender_id": user["id"],
            "client_dedupe_key": body.client_dedupe_key,
            "created_at": {"$gte": _now() - timedelta(seconds=30)},
        })
        if recent:
            return _serialize(dict(recent))

    # ── Soft rate-limit — max 30 messages / 60s per sender per thread.
    sixty_ago = _now() - timedelta(seconds=60)
    recent_count = await db.chat_messages.count_documents({
        "thread_id": thread_id, "sender_id": user["id"],
        "created_at": {"$gte": sixty_ago},
    })
    if recent_count >= 30:
        raise HTTPException(status_code=429, detail="You're sending messages too fast — slow down.")

    # ── Optional reply quote — embed a snapshot so the bubble survives
    # even if the original message gets deleted later.
    reply_quote: Optional[Dict[str, Any]] = None
    if body.reply_to_id:
        orig = await db.chat_messages.find_one({"id": body.reply_to_id, "thread_id": thread_id})
        if orig and not orig.get("deleted"):
            reply_quote = {
                "id":      orig["id"],
                "sender_id": orig.get("sender_id"),
                "text":    (orig.get("text") or "")[:160],
                "has_image": bool(orig.get("image_data_url")),
            }

    doc = {
        "id": str(uuid.uuid4()),
        "thread_id": thread_id,
        "sender_id": user["id"],
        "text": text,
        "image_data_url": img,
        "deleted": False,
        "deleted_for_everyone": False,
        "edited": False,
        "read_by": [user["id"]],
        # Delivered tracking — populated when recipient's WS receives the
        # `message.new` event or when they next call /messages.
        "delivered_to": [user["id"]],
        "reply_to": reply_quote,
        "reactions": {},      # emoji → [user_ids]
        "starred_by": [],     # user_ids who starred this message
        "client_dedupe_key": body.client_dedupe_key,
        "created_at": _now(),
        "updated_at": _now(),
    }
    await db.chat_messages.insert_one(doc.copy())
    await db.chat_threads.update_one({"id": thread_id}, {"$set": {"last_message_at": _now()}})

    # If the other party is currently connected via WS, mark delivered now.
    other = other_id or ""
    if other and manager.is_online(other):
        await db.chat_messages.update_one(
            {"id": doc["id"]},
            {"$addToSet": {"delivered_to": other}},
        )
        doc["delivered_to"] = list(set(doc["delivered_to"] + [other]))

    # WS broadcast to both participants
    await manager.send_to(list(t["participants"]), {
        "type": "message.new",
        "thread_id": thread_id,
        "message": _serialize(dict(doc)),
    })

    # ── Oct-2026 SEND LATENCY FIX ───────────────────────────────────────
    # Abuse flagging, the in-app bell row and the phone push used to be
    # awaited inline, so a send waited on the Emergent push relay (often
    # 1-3 s) before the API responded and the bubble appeared. They are all
    # fire-and-forget side effects, so they now run in the background and
    # the endpoint returns as soon as the message is durable.
    sender_name = user.get("name") or user.get("email") or "Someone"
    preview = (text if text else "📷 Photo")[:240]
    msg_snapshot = dict(doc)

    async def _side_effects() -> None:
        # Scam / abuse wording → admin review queue (never blocks the send;
        # scam phrasing is deliberately delivered so the evidence survives).
        try:
            await flag_message(msg_snapshot)
        except Exception as e:
            logger.warning(f"chat flag failed (non-blocking): {e}")
        if not other_id:
            return
        # In-app bell row for EVERY message — a user who isn't looking at
        # the chat screen still gets an entry in their notification tray.
        try:
            from core.notifications import create_notification
            await create_notification(
                other_id, "chat", f"New message from {sender_name}",
                preview[:180],
                extra={"thread_id": thread_id, "action_url": f"/chat/{thread_id}"},
                # The tray push is fired below with the "is the user reading
                # this thread right now?" check — don't double-send here.
                push=False,
            )
        except Exception as e:
            logger.warning(f"chat notification failed (non-blocking): {e}")
        # Push to the recipient. Only skipped when they literally have THIS
        # thread open on screen — a merely-connected socket (backgrounded
        # app) still gets the push.
        if manager.is_viewing(other_id, thread_id):
            return
        try:
            await send_push(
                recipients=[other_id],
                data={
                    "title":      f"💬 {sender_name}",
                    "message":    preview,
                    "action_url": f"/chat/{thread_id}",
                    # Jun 2026 — chats ride their own Android channel so the
                    # owner can give messages a different sound/vibration
                    # than order updates, right from phone settings.
                    "channel_id": "chat",
                },
                idempotency_key=f"chat-{msg_snapshot['id']}",
                category="chats",
            )
        except Exception as e:
            logger.warning(f"chat push failed (non-blocking): {e}")

    asyncio.create_task(_side_effects())

    return _serialize(dict(doc))


@router.patch("/chat/messages/{msg_id}")
async def edit_message(msg_id: str, body: MessagePatch, request: Request, user: Dict[str, Any] = Depends(get_current_user)):
    m = await db.chat_messages.find_one({"id": msg_id})
    if not m:
        raise HTTPException(status_code=404, detail="Message not found.")
    if m["sender_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="You can only edit your own messages.")
    if m.get("deleted"):
        raise HTTPException(status_code=400, detail="This message was deleted.")
    age = _now() - _as_utc(m["created_at"])
    if age > timedelta(minutes=EDIT_WINDOW_MIN):
        raise HTTPException(status_code=400, detail=f"Edit window expired ({EDIT_WINDOW_MIN} min).")
    # Block edit if the other person has already replied AFTER this message
    next_reply = await db.chat_messages.find_one({
        "thread_id": m["thread_id"],
        "sender_id": {"$ne": user["id"]},
        "created_at": {"$gt": m["created_at"]},
        "deleted": {"$ne": True},
    })
    if next_reply:
        raise HTTPException(status_code=400, detail="Can't edit — the other person already replied.")
    new_text = body.text.strip()
    if not new_text:
        raise HTTPException(status_code=400, detail="Edit can't be empty.")
    await db.chat_messages.update_one({"id": msg_id}, {"$set": {"text": new_text, "edited": True, "updated_at": _now()}})
    updated = await db.chat_messages.find_one({"id": msg_id}, {"_id": 0})
    t = await db.chat_threads.find_one({"id": m["thread_id"]})
    if t:
        await manager.send_to(list(t["participants"]), {"type": "message.edited", "thread_id": m["thread_id"], "message": _serialize(dict(updated))})
    return _serialize(dict(updated))


@router.delete("/chat/messages/{msg_id}")
async def delete_message(msg_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    m = await db.chat_messages.find_one({"id": msg_id})
    if not m:
        raise HTTPException(status_code=404, detail="Message not found.")
    if m["sender_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="You can only delete your own messages.")
    # Sep 2026 — COMPLIANCE ARCHIVE. The live `text` / `image_data_url` are
    # still wiped so both chat participants see "deleted", but the original
    # content is copied into `audit_*` fields which ONLY the super-admin
    # Chat Records screen can read (routes/chat_audit.py). Required so the
    # platform can produce a conversation on a lawful request.
    await db.chat_messages.update_one({"id": msg_id}, {"$set": {
        "deleted": True,
        "text": "", "image_data_url": "",
        "audit_text": m.get("audit_text") or m.get("text") or "",
        "audit_image_data_url": m.get("audit_image_data_url") or m.get("image_data_url") or "",
        "deleted_at": _now(),
        "deleted_by": user["id"],
        "updated_at": _now(),
    }})
    t = await db.chat_threads.find_one({"id": m["thread_id"]})
    if t:
        await manager.send_to(list(t["participants"]), {"type": "message.deleted", "thread_id": m["thread_id"], "message_id": msg_id})
    return {"ok": True}


@router.delete("/chat/{thread_id}/messages")
async def clear_thread_messages(
    thread_id: str,
    scope: str = "me",
    user: Dict[str, Any] = Depends(get_current_user),
):
    """Clear ALL messages in a thread.

    scope=me        → hide the messages (and any starred / media) from the
                       current viewer only; the other party still sees them.
                       Implemented by appending the user's id to a
                       `hidden_for_users` array on every message.
    scope=everyone → soft-delete every message for BOTH sides. Also wipes
                       images, text, reactions, and starred-by lists so
                       shared-media + starred summaries reset on both
                       sides. Cannot be undone.
    """
    t = await _assert_thread_member(thread_id, user["id"])
    scope = (scope or "me").lower().strip()
    if scope not in ("me", "everyone"):
        raise HTTPException(status_code=400, detail="scope must be 'me' or 'everyone'.")

    if scope == "me":
        # Append this user to hidden_for_users on every message in the
        # thread (idempotent — $addToSet). Also remove them from starred_by
        # so their starred summary resets.
        await db.chat_messages.update_many(
            {"thread_id": thread_id},
            {
                "$addToSet": {"hidden_for_users": user["id"]},
                "$pull": {"starred_by": user["id"]},
                "$set": {"updated_at": _now()},
            },
        )
        return {"ok": True, "scope": "me"}

    # scope == "everyone" — wipe for both sides. Content is archived into
    # `audit_*` first (compliance — see delete_message above).
    async for m in db.chat_messages.find(
        {"thread_id": thread_id, "audit_text": {"$exists": False}},
        {"_id": 0, "id": 1, "text": 1, "image_data_url": 1},
    ):
        await db.chat_messages.update_one({"id": m["id"]}, {"$set": {
            "audit_text": m.get("text") or "",
            "audit_image_data_url": m.get("image_data_url") or "",
        }})
    await db.chat_messages.update_many(
        {"thread_id": thread_id},
        {
            "$set": {
                "deleted": True,
                "deleted_for_everyone": True,
                "text": "",
                "image_data_url": "",
                "reactions": {},
                "starred_by": [],
                "deleted_at": _now(),
                "deleted_by": user["id"],
                "updated_at": _now(),
            },
        },
    )
    await manager.send_to(
        list(t["participants"]),
        {"type": "thread.cleared", "thread_id": thread_id, "by": user["id"]},
    )
    return {"ok": True, "scope": "everyone"}


@router.get("/chat/{thread_id}/details")
async def thread_details(thread_id: str, user: Dict[str, Any] = Depends(require_comm_read)):
    """June 2026 — header tap shows the 'other party' profile-card.

    Returns the masked user brief PLUS aggregate counts the chat
    UI surfaces (media shared, starred by me) so the modal can render
    all of it in one round-trip.
    """
    t = await _assert_thread_member(thread_id, user["id"])
    other_id = next((p for p in t["participants"] if p != user["id"]), None)
    other_doc = await db.users.find_one({"id": other_id}) if other_id else None
    brief = _user_brief(other_doc)
    brief = await _apply_user_brief_privacy(brief, user["id"])

    media_count = await db.chat_messages.count_documents({
        "thread_id": thread_id,
        "image_data_url": {"$exists": True, "$ne": ""},
        "deleted_for_everyone": {"$ne": True},
        "hidden_for_users": {"$ne": user["id"]},
    })
    starred_count = await db.chat_messages.count_documents({
        "thread_id": thread_id,
        "starred_by": user["id"],
        "deleted_for_everyone": {"$ne": True},
        "hidden_for_users": {"$ne": user["id"]},
    })
    return {
        "thread_id": thread_id,
        "other": brief,
        "is_announcement": bool(t.get("is_announcement")),
        "media_count": media_count,
        "starred_count": starred_count,
        "shop": await _vendor_shop_card(other_doc),
    }


async def _vendor_shop_card(other_doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Oct-2026 — when the other party is an approved SELLER, the chat gets a
    shop card at the top: shop name, shop photo and a tap-to-navigate map
    link. A buyer who taps "Ask the Seller" landed in a bare chat with no
    idea which shop they were talking to.

    `map_url` is a plain geo/Maps URL so it opens whatever the user has
    installed — no API key and no SDK needed.
    """
    if not other_doc or not other_doc.get("is_vendor_approved"):
        return None
    lat, lng = other_doc.get("lat"), other_doc.get("lng")
    city = other_doc.get("city") or ""
    state = other_doc.get("state") or ""
    pincode = other_doc.get("store_pincode") or other_doc.get("pincode") or ""
    where = ", ".join([p for p in (city, state, pincode) if p])
    map_url = None
    if lat is not None and lng is not None:
        map_url = f"https://www.google.com/maps/dir/?api=1&destination={lat},{lng}"
    elif where:
        from urllib.parse import quote_plus
        map_url = f"https://www.google.com/maps/search/?api=1&query={quote_plus(where)}"

    # The shop's own storefront image, falling back to its newest product
    # photo so the card is never a blank grey box.
    image = other_doc.get("shop_image_url") or other_doc.get("profile_image")
    if not image:
        newest = await db.products.find_one(
            {"vendor_id": other_doc["id"], "image_url": {"$nin": [None, ""]}},
            {"_id": 0, "image_url": 1},
            sort=[("created_at", -1)],
        )
        image = (newest or {}).get("image_url")

    product_count = await db.products.count_documents(
        {"vendor_id": other_doc["id"], "active": {"$ne": False}},
    )
    return {
        "vendor_id": other_doc["id"],
        "shop_name": other_doc.get("shop_name") or other_doc.get("name") or "Shop",
        "owner_name": other_doc.get("name") or "",
        "image_url": image or "",
        "city": city,
        "state": state,
        "pincode": pincode,
        "location_label": where or "Location not shared",
        "lat": lat,
        "lng": lng,
        "map_url": map_url,
        "product_count": product_count,
        "delivery_radius_km": other_doc.get("delivery_radius_km"),
    }


@router.get("/chat/{thread_id}/media")
async def thread_media(thread_id: str, limit: int = 200, user: Dict[str, Any] = Depends(require_comm_read)):
    """All image attachments in this thread (chronological)."""
    await _assert_thread_member(thread_id, user["id"])
    rows = await db.chat_messages.find(
        {
            "thread_id": thread_id,
            "image_data_url": {"$exists": True, "$ne": ""},
            "deleted_for_everyone": {"$ne": True},
            "hidden_for_users": {"$ne": user["id"]},
        },
        {"_id": 0},
    ).sort("created_at", -1).limit(max(1, min(int(limit or 200), 500))).to_list(500)
    return {"messages": [_serialize(dict(r)) for r in rows]}


# ============== Sprint 1 — Reactions / Star / Pin / Block / Report / Search ==============

@router.post("/chat/messages/{msg_id}/react")
async def toggle_reaction(msg_id: str, body: ReactionIn, user: Dict[str, Any] = Depends(get_current_user)):
    """Toggle this user's emoji reaction on a message. Sending the same
    emoji a second time removes it; a new emoji replaces the previous one
    (one reaction per user per message — WhatsApp/Insta style)."""
    m = await db.chat_messages.find_one({"id": msg_id})
    if not m or m.get("deleted_for_everyone"):
        raise HTTPException(status_code=404, detail="Message not found.")
    await _assert_thread_member(m["thread_id"], user["id"])
    reactions: Dict[str, List[str]] = dict(m.get("reactions") or {})
    # Remove this user from every emoji bucket first.
    for emo in list(reactions.keys()):
        if user["id"] in reactions[emo]:
            reactions[emo] = [u for u in reactions[emo] if u != user["id"]]
            if not reactions[emo]:
                reactions.pop(emo)
    # Toggle on if the user hadn't already had this exact emoji.
    if body.emoji not in (m.get("reactions") or {}) or user["id"] not in ((m.get("reactions") or {}).get(body.emoji) or []):
        reactions.setdefault(body.emoji, []).append(user["id"])
    await db.chat_messages.update_one({"id": msg_id}, {"$set": {"reactions": reactions, "updated_at": _now()}})
    t = await db.chat_threads.find_one({"id": m["thread_id"]})
    if t:
        await manager.send_to(list(t["participants"]), {"type": "message.reacted", "thread_id": m["thread_id"], "message_id": msg_id, "reactions": reactions})
    return {"ok": True, "reactions": reactions}


@router.post("/chat/messages/{msg_id}/star")
async def toggle_star(msg_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    """Toggle star (per-user, like Gmail/WhatsApp). Starred list endpoint below."""
    m = await db.chat_messages.find_one({"id": msg_id})
    if not m:
        raise HTTPException(status_code=404, detail="Message not found.")
    await _assert_thread_member(m["thread_id"], user["id"])
    starred = list(m.get("starred_by") or [])
    if user["id"] in starred:
        starred.remove(user["id"])
        starred_now = False
    else:
        starred.append(user["id"])
        starred_now = True
    await db.chat_messages.update_one({"id": msg_id}, {"$set": {"starred_by": starred}})
    return {"ok": True, "starred": starred_now}


@router.get("/chat/starred")
async def list_starred(limit: int = 100, user: Dict[str, Any] = Depends(require_comm_read)):
    rows = await db.chat_messages.find(
        {"starred_by": user["id"], "deleted_for_everyone": {"$ne": True}, "hidden_for_users": {"$ne": user["id"]}},
        {"_id": 0},
    ).sort("created_at", -1).limit(max(1, min(int(limit or 100), 500))).to_list(500)
    return {"messages": [_serialize(dict(r)) for r in rows]}


@router.post("/chat/threads/{thread_id}/pin")
async def toggle_pin(thread_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    t = await _assert_thread_member(thread_id, user["id"])
    pinned = list(t.get("pinned_by") or [])
    if user["id"] in pinned:
        pinned.remove(user["id"])
        now_pinned = False
    else:
        pinned.append(user["id"])
        now_pinned = True
    await db.chat_threads.update_one({"id": thread_id}, {"$set": {"pinned_by": pinned}})
    return {"ok": True, "pinned": now_pinned}


# ── Mark delivered (called on WS receive or on first /messages fetch) ──
@router.post("/chat/{thread_id}/delivered")
async def mark_delivered(thread_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    await _assert_thread_member(thread_id, user["id"])
    res = await db.chat_messages.update_many(
        {"thread_id": thread_id, "sender_id": {"$ne": user["id"]}, "delivered_to": {"$ne": user["id"]}},
        {"$addToSet": {"delivered_to": user["id"]}},
    )
    t = await db.chat_threads.find_one({"id": thread_id})
    if t and res.modified_count:
        await manager.send_to(list(t["participants"]), {
            "type": "message.delivered", "thread_id": thread_id, "by_user_id": user["id"],
        })
    return {"ok": True, "count": res.modified_count}


# ── Typing indicator (WS-only fanout, no DB row) ──
@router.post("/chat/{thread_id}/typing")
async def typing_ping(thread_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    t = await _assert_thread_member(thread_id, user["id"])
    others = [p for p in t["participants"] if p != user["id"]]
    await manager.send_to(others, {
        "type": "typing", "thread_id": thread_id, "user_id": user["id"], "at": _now().isoformat(),
    })
    return {"ok": True}


# ── Online / last-seen for the OTHER party of a thread ──
@router.get("/chat/{thread_id}/presence")
async def thread_presence(thread_id: str, user: Dict[str, Any] = Depends(require_comm_read)):
    t = await _assert_thread_member(thread_id, user["id"])
    other_id = next((p for p in t["participants"] if p != user["id"]), None)
    if not other_id:
        return {"online": False, "last_seen": None}
    online = manager.is_online(other_id)
    last_seen = None
    if not online:
        u = await db.users.find_one({"id": other_id}, {"_id": 0, "last_seen_at": 1})
        last_seen = (u or {}).get("last_seen_at")
        if isinstance(last_seen, datetime):
            last_seen = last_seen.isoformat()
    return {"online": online, "last_seen": last_seen}


# ── Block / Unblock ──
@router.post("/chat/block/{target_user_id}")
async def block_user(target_user_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    if target_user_id == user["id"]:
        raise HTTPException(status_code=400, detail="Can't block yourself.")
    await db.chat_blocks.update_one(
        {"blocker_id": user["id"], "blocked_id": target_user_id},
        {"$set": {"blocker_id": user["id"], "blocked_id": target_user_id, "created_at": _now()}},
        upsert=True,
    )
    return {"ok": True}


@router.delete("/chat/block/{target_user_id}")
async def unblock_user(target_user_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    await db.chat_blocks.delete_one({"blocker_id": user["id"], "blocked_id": target_user_id})
    return {"ok": True}


@router.get("/chat/blocks")
async def list_blocks(user: Dict[str, Any] = Depends(get_current_user)):
    rows = await db.chat_blocks.find({"blocker_id": user["id"]}, {"_id": 0}).to_list(500)
    return {"blocks": [_serialize(dict(r)) for r in rows]}


# ── Report ──
@router.post("/chat/report")
async def report_user(body: ReportIn, user: Dict[str, Any] = Depends(get_current_user)):
    if body.target_user_id == user["id"]:
        raise HTTPException(status_code=400, detail="Can't report yourself.")
    doc = {
        "id": str(uuid.uuid4()),
        "reporter_id": user["id"],
        "target_user_id": body.target_user_id,
        "reason": (body.reason or "").strip(),
        "message_id": body.message_id,
        "status": "open",
        "created_at": _now(),
    }
    await db.chat_reports.insert_one(doc.copy())
    return _serialize(dict(doc))


# ── Search messages — the canonical implementation lives earlier in this
# file (above the `/chat/{thread_id}/...` dynamic routes). The duplicate
# declaration that previously sat here triggered FastAPI's "Duplicate
# Operation ID" warning at startup, so it has been removed.


# ── "Delete for everyone" — only the sender, within 1 hour ──
DELETE_FOR_EVERYONE_WINDOW = timedelta(hours=1)


@router.delete("/chat/messages/{msg_id}/for-everyone")
async def delete_for_everyone(msg_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    m = await db.chat_messages.find_one({"id": msg_id})
    if not m:
        raise HTTPException(status_code=404, detail="Message not found.")
    if m["sender_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="You can only delete your own messages.")
    created = _as_utc(m["created_at"])
    if _now() - created > DELETE_FOR_EVERYONE_WINDOW:
        raise HTTPException(status_code=400, detail="The 1-hour window for delete-for-everyone has passed.")
    await db.chat_messages.update_one(
        {"id": msg_id},
        {"$set": {
            "deleted": True, "deleted_for_everyone": True,
            "text": "", "image_data_url": "",
            "audit_text": m.get("audit_text") or m.get("text") or "",
            "audit_image_data_url": m.get("audit_image_data_url") or m.get("image_data_url") or "",
            "deleted_at": _now(),
            "deleted_by": user["id"],
            "updated_at": _now(),
        }},
    )
    t = await db.chat_threads.find_one({"id": m["thread_id"]})
    if t:
        await manager.send_to(list(t["participants"]), {
            "type": "message.deleted", "thread_id": m["thread_id"], "message_id": msg_id, "for_everyone": True,
        })
    return {"ok": True}


# ============== WebSocket ==============

@router.post("/chat/ws-ticket")
async def chat_ws_ticket(user: Dict[str, Any] = Depends(require_comm_read)):
    """One-time, 60-second ticket for opening the chat socket.

    Nov 2026 — the socket used to take the access token in its URL, where
    proxies and access logs keep it. The ticket is useless once used or
    after a minute, and only its hash is stored."""
    ticket = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    await db.ws_tickets.insert_one({
        "hash": _ticket_hash(ticket),
        "user_id": user["id"],
        "sid": str(user.get("_sid") or ""),
        "used": False,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=WS_TICKET_TTL_SECONDS)).isoformat(),
        # TTL index removes old tickets automatically.
        "expire_on": now + timedelta(seconds=WS_TICKET_TTL_SECONDS),
    })
    return {"ticket": ticket, "expires_in": WS_TICKET_TTL_SECONDS}


@router.websocket("/ws/chat")
async def websocket_chat(ws: WebSocket, ticket: Optional[str] = Query(None),
                         token: Optional[str] = Query(None)):
    """Real-time delivery channel. Auth: ?ticket= from POST /chat/ws-ticket
    (older installed apps may still pass ?token=). The server only needs to
    know which user the socket belongs to; all sending happens server-side
    from REST handlers.

    Nov 2026 hardening: signed-out sessions, blocked accounts and revoked
    devices are refused at connect AND closed while connected (instantly on
    this server, within a minute everywhere); frames are size and rate
    limited; at most 5 sockets per account."""
    ident = await _ws_identity(ticket, token)
    if not ident:
        # Accept first so the client actually receives the 4401 code
        # (closing before accept is only a refused handshake, code 1006).
        await ws.accept()
        await ws.close(code=4401)
        return
    user_id, sid = ident["user_id"], ident["sid"]
    await manager.connect(user_id, ws, sid)
    # Track presence — bump last_seen_at on connect AND disconnect so the
    # "Last seen N min ago" string is always fresh.
    try:
        await db.users.update_one({"id": user_id}, {"$set": {"last_seen_at": _now()}})
    except Exception:
        pass
    last_check = time.monotonic()
    window_start, frames = time.monotonic(), 0
    try:
        # Send a hello so the client can confirm connection
        await ws.send_json({"type": "hello", "user_id": user_id})
        while True:
            # Inbound frames are only pings and "viewing" notes (REST handles
            # sending). Wake up at least every revalidation period so a
            # signed-out session is closed even if the client is silent.
            try:
                msg = await asyncio.wait_for(ws.receive_text(), timeout=WS_REVALIDATE_SECONDS)
            except asyncio.TimeoutError:
                msg = None
            except WebSocketDisconnect:
                break
            except Exception:
                # Binary or malformed frame — not something this channel takes.
                await _safe_close(ws, 1003)
                break
            now_m = time.monotonic()
            if now_m - last_check >= WS_REVALIDATE_SECONDS:
                last_check = now_m
                if not await _ws_still_allowed(user_id, sid):
                    await _safe_close(ws, 4401)
                    break
            if msg is None:
                continue
            if len(msg) > WS_MAX_FRAME_BYTES:
                await _safe_close(ws, 1009)
                break
            if now_m - window_start >= 60:
                window_start, frames = now_m, 0
            frames += 1
            if frames > WS_MAX_FRAMES_PER_MINUTE:
                await _safe_close(ws, 1008)
                break
            # Any inbound frame proves the app is alive; refresh the
            # "reading thread X" claim so is_viewing() stays accurate.
            manager.touch_viewing(user_id)
            if msg == "ping":
                await ws.send_text("pong")
                continue
            # {"type":"viewing","thread_id":"…"|null} — the app tells us
            # which thread is on screen so we don't push a message the
            # user is already reading.
            try:
                data = json.loads(msg)
            except Exception:
                data = None
            if isinstance(data, dict) and data.get("type") == "viewing":
                tid = data.get("thread_id")
                manager.set_viewing(user_id, tid[:64] if isinstance(tid, str) and tid else None)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        manager.disconnect(user_id, ws)
        manager.set_viewing(user_id, None)
        try:
            await db.users.update_one({"id": user_id}, {"$set": {"last_seen_at": _now()}})
        except Exception:
            pass
