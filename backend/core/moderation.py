"""Product moderation rules (Nov 2026) — admin-managed reference library.

Deterministic and free (no external AI / moderation APIs):
  * keyword rules  — whole-word match in name / description / brand / category
  * image rules    — blocked photo fingerprints (the SHA-1 key every stored
                     Slangcart photo already has: /api/img/<sha1>.jpg)
  * data checks    — selling price above MRP (misleading price)

Each rule has an action: `flag` (product kept hidden, sent to the admin review
queue) or `reject` (not imported / not saved). Used by bulk imports AND the
single-product create/edit routes so the rules are identical everywhere.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Tuple

from core.db import db

_CACHE: Dict[str, Any] = {"at": 0.0, "rules": []}
TTL = 30.0
_SHA = re.compile(r"/api/img/([0-9a-f]{40})")


async def rules(force: bool = False) -> List[Dict[str, Any]]:
    if force or time.monotonic() - _CACHE["at"] > TTL:
        _CACHE["rules"] = await db.moderation_rules.find({"active": True}, {"_id": 0}).to_list(2000)
        for r in _CACHE["rules"]:
            if r["kind"] == "keyword":
                r["_re"] = re.compile(r"(?<![a-z0-9])" + re.escape(r["value"].lower()) + r"(?![a-z0-9])")
        _CACHE["at"] = time.monotonic()
    return _CACHE["rules"]


def invalidate() -> None:
    _CACHE["at"] = 0.0


def check_sync(body: Dict[str, Any], rs: List[Dict[str, Any]]) -> Tuple[str, List[str]]:
    """→ ("passed" | "flagged" | "rejected", reasons)."""
    reasons_flag: List[str] = []
    reasons_rej: List[str] = []
    text = " ".join(str(body.get(k) or "") for k in ("name", "description", "brand", "category", "sub_category")).lower()
    imgs = " ".join(str(i) for i in [body.get("image_url"), body.get("image")] + list(body.get("images") or []) if i)
    shas = set(_SHA.findall(imgs))
    for r in rs:
        hit = (r["kind"] == "keyword" and r["_re"].search(text)) or (r["kind"] == "image_sha1" and r["value"] in shas)
        if hit:
            msg = f"{r.get('reason') or 'restricted'}: '{r['value'][:40]}'" if r["kind"] == "keyword" else f"{r.get('reason') or 'blocked photo'}"
            (reasons_rej if r.get("action") == "reject" else reasons_flag).append(msg)
    try:
        mrp, price = float(body.get("mrp") or 0), float(body.get("price") or 0)
        if mrp and price and price > mrp:
            reasons_flag.append(f"selling price {price:g} is above MRP {mrp:g}")
    except (TypeError, ValueError):
        pass
    if reasons_rej:
        return "rejected", reasons_rej + reasons_flag
    if reasons_flag:
        return "flagged", reasons_flag
    return "passed", []


async def check(body: Dict[str, Any]) -> Tuple[str, List[str]]:
    return check_sync(body, await rules())
