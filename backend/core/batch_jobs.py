"""Shared plumbing for long-running admin jobs (Nov 2026).

  • `with_retry` — bounded retries with exponential backoff, ONLY for errors
    that are worth retrying (time-outs, dropped connections, fail-overs).
  • leases — one owner per job kind across every worker / replica. A lease
    lives in `app_state` and expires unless the owner renews it, so a crashed
    worker never blocks the next run forever.
"""
from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Awaitable, Callable, Optional

from pymongo.errors import (AutoReconnect, ConnectionFailure, DuplicateKeyError, ExecutionTimeout,
                            NetworkTimeout, OperationFailure, ServerSelectionTimeoutError, WTimeoutError)

from core.db import db

# 50 MaxTimeMSExpired, 6/7/89/91/189/9001 network/host/shutdown, 262 ExceededTimeLimit,
# 10107/13435/13436/11600/11602 not-primary / interrupted during fail-over.
TRANSIENT_CODES = {6, 7, 50, 89, 91, 189, 262, 9001, 10107, 11600, 11602, 13435, 13436}


def is_transient(e: BaseException) -> bool:
    if isinstance(e, (AutoReconnect, NetworkTimeout, ConnectionFailure, ServerSelectionTimeoutError,
                      ExecutionTimeout, WTimeoutError)):
        return True
    return isinstance(e, OperationFailure) and (e.code in TRANSIENT_CODES)


def describe(e: BaseException) -> str:
    code = getattr(e, "code", None)
    name = (getattr(e, "details", None) or {}).get("codeName") if isinstance(getattr(e, "details", None), dict) else None
    head = f"MongoDB error {code}{f' ({name})' if name else ''}: " if code else f"{type(e).__name__}: "
    return (head + str(e).split(", full error")[0])[:300]


async def with_retry(fn: Callable[[], Awaitable[Any]], *, attempts: int = 4, base: float = 0.5,
                     on_retry: Optional[Callable[[BaseException, int], Awaitable[None]]] = None) -> Any:
    for i in range(attempts):
        try:
            return await fn()
        except Exception as e:  # noqa: BLE001
            if not is_transient(e) or i == attempts - 1:
                raise
            if on_retry:
                await on_retry(e, i + 1)
            await asyncio.sleep(base * (2 ** i) + random.random() * base)


async def acquire_lease(name: str, owner: str, ttl: float = 120.0) -> bool:
    now = time.time()
    try:
        await db.app_state.find_one_and_update(
            {"_id": f"lease:{name}", "$or": [{"owner": owner}, {"expires": {"$lt": now}}]},
            {"$set": {"owner": owner, "expires": now + ttl, "at": now}}, upsert=True)
        return True
    except DuplicateKeyError:
        return False


async def renew_lease(name: str, owner: str, ttl: float = 120.0) -> bool:
    res = await db.app_state.update_one({"_id": f"lease:{name}", "owner": owner},
                                        {"$set": {"expires": time.time() + ttl}})
    return res.matched_count == 1


async def release_lease(name: str, owner: str) -> None:
    await db.app_state.update_one({"_id": f"lease:{name}", "owner": owner}, {"$set": {"expires": 0}})


async def lease_holder(name: str) -> Optional[str]:
    row = await db.app_state.find_one({"_id": f"lease:{name}"})
    return row["owner"] if row and row.get("expires", 0) > time.time() else None
