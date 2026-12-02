# Two simultaneous cancels / joining-fee refunds pay out once.  ISOLATED db, in-process.
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter154_double_refund.py -q
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx  # noqa: E402
import server  # noqa: E402
from core.db import db  # noqa: E402
from core.security import create_access_token  # noqa: E402

LOOP = asyncio.new_event_loop()
NOW = datetime.now(timezone.utc).isoformat()


def run(c):
    return LOOP.run_until_complete(c)


async def admin_headers():
    assert db.name == "referral_ecom_iso_img"
    uid, sid = f"adm-{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    await db.users.insert_one({"id": uid, "email": f"{uid}@t.com", "name": "Adm", "role": "admin", "admin_role": "super_admin",
                               "active_session_ids": [sid], "is_blocked": False, "created_at": NOW})
    return {"Authorization": f"Bearer {create_access_token(uid, f'{uid}@t.com', 'admin', sid=sid)}"}


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://t/api", timeout=60)


def test_parallel_cancel_refunds_once():
    async def go():
        h = await admin_headers()
        buyer, oid = f"b-{uuid.uuid4().hex[:8]}", str(uuid.uuid4())
        await db.users.insert_one({"id": buyer, "email": f"{buyer}@t.com", "role": "user", "wallet_balance": 0.0, "created_at": NOW})
        await db.orders.insert_one({"id": oid, "user_id": buyer, "status": "pending", "paid_via": "wallet", "total": 500.0,
                                    "wallet_paid": 500.0, "items": [], "created_at": NOW})
        async with client() as c:
            rs = await asyncio.gather(*[c.patch(f"/admin/orders/{oid}/status", headers=h, json={"status": "cancelled"}) for _ in range(4)])
        assert all(r.status_code == 200 for r in rs), [r.text[:200] for r in rs]
        assert await db.transactions.count_documents({"order_id": oid, "type": "refund"}) == 1
        assert (await db.users.find_one({"id": buyer}))["wallet_balance"] == 500.0
        # re-open and cancel again → still only one refund
        async with client() as c:
            await c.patch(f"/admin/orders/{oid}/status", headers=h, json={"status": "pending"})
            await c.patch(f"/admin/orders/{oid}/status", headers=h, json={"status": "cancelled"})
        assert await db.transactions.count_documents({"order_id": oid, "type": "refund"}) == 1
    run(go())


def test_parallel_member_refund_once():
    async def go():
        h = await admin_headers()
        uid = f"m-{uuid.uuid4().hex[:8]}"
        await db.users.insert_one({"id": uid, "email": f"{uid}@t.com", "role": "user", "registration_paid": True,
                                   "registration_amount": 118.0, "wallet_balance": 0.0, "created_at": NOW})
        await db.transactions.insert_one({"id": str(uuid.uuid4()), "user_id": uid, "type": "registration_inflow",
                                          "status": "paid", "amount": 118.0, "created_at": NOW})
        async with client() as c:
            rs = await asyncio.gather(*[c.post("/admin/refunds", headers=h, json={"target_user_id": uid}) for _ in range(4)])
        codes = sorted(r.status_code for r in rs)
        assert codes.count(200) == 1 and all(x == 409 for x in codes if x != 200), [(r.status_code, r.text[:150]) for r in rs]
        assert await db.refunds.count_documents({"target_user_id": uid}) == 1
        # validation error releases the lock (nothing moved): unknown user → 404 then retry still 404, not 409
        async with client() as c:
            assert (await c.post("/admin/refunds", headers=h, json={"target_user_id": "nope"})).status_code == 404
            assert (await c.post("/admin/refunds", headers=h, json={"target_user_id": "nope"})).status_code == 404
    run(go())
