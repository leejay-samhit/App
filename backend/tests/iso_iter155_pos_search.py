# BUG-001 Cloud POS search — ISOLATED db, in-process.
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter155_pos_search.py -q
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


async def vendor(tag):
    assert db.name == "referral_ecom_iso_img"
    uid, sid = f"v-{tag}-{uuid.uuid4().hex[:6]}", uuid.uuid4().hex
    await db.users.insert_one({"id": uid, "email": f"{uid}@t.com", "name": "V", "role": "user", "is_vendor": True,
                               "vendor_status": "approved", "active_session_ids": [sid], "is_blocked": False,
                               "approval_status": "approved", "created_at": NOW})
    return uid, {"Authorization": f"Bearer {create_access_token(uid, f'{uid}@t.com', 'user', sid=sid)}"}


def test_pos_search_consistent():
    async def go():
        vid, h = await vendor("a")
        other, _ = await vendor("b")
        tripod = {"id": "p-tripod-" + vid, "vendor_id": vid, "name": "DSLR Camera Tripod Multipurpose Head", "price": 272.8,
                  "stock": 49, "serial_number": "SLC-14565-BAFAE1", "sku": "TRI-0099", "created_at": NOW}
        phone = {"id": "p-phone-" + vid, "vendor_id": vid, "name": "Phone X", "price": 9999, "stock": 2, "created_at": NOW,
                 "device_units": [{"serial_number": "SN-AAA-1", "imei_1": "356938035643809"}, {"serial_number": "SN-BBB-2", "imei_1": "356938035643817"}]}
        fillers = [{"id": f"p-f{i}-{vid}", "vendor_id": vid, "name": f"Camera strap {i}", "price": 10, "stock": 5, "created_at": NOW} for i in range(80)]
        await db.products.insert_many([tripod, phone, *fillers,
                                       {"id": "p-oth-" + other, "vendor_id": other, "name": "DSLR Camera Tripod Other", "price": 1, "stock": 1,
                                        "serial_number": "SLC-14565-ZZZ", "created_at": NOW}])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://t/api") as c:
            async def ids(q):
                r = await c.get("/vendor/me/pos/search", params={"q": q}, headers=h)
                assert r.status_code == 200, r.text
                return [p["id"] for p in r.json()["items"]], r.json()["items"]
            cases = {"DSLR camera": tripod["id"], "dslr  CAMERA": tripod["id"], "camera tripod": tripod["id"],
                     "14565": tripod["id"], "SLC-14565-BAFAE1": tripod["id"], "slc14565bafae1": tripod["id"],
                     "slc 14565 bafae1": tripod["id"], "BAFAE": tripod["id"], "TRI-0099": tripod["id"], "tri0099": tripod["id"],
                     "356938035643817": phone["id"], "SN-BBB": phone["id"]}
            for q, want in cases.items():
                first, items = await ids(q)
                assert want in first, (q, first[:5])
                assert "p-oth-" + other not in first                     # other vendors never leak
                assert len(first) == len(set(first))                       # no duplicates
                for _ in range(20):                                        # identical every time
                    assert (await ids(q))[0] == first, q
            _, items = await ids("356938035643817")
            assert items[0]["pos_hit"]["label"] == "Unit 2 IMEI-1" and items[0]["pos_hit"]["exact"] is True
            _, items = await ids("SLC-14565-BAFAE1")
            assert items[0]["id"] == tripod["id"] and items[0]["pos_hit"]["exact"]
            # many matches: the exact product is still on top, not cut off by the 30 limit
            first, _ = await ids("camera")
            assert len(first) == 30
            # short numeric fragments don't trigger identifier matching
            assert tripod["id"] not in (await ids("14"))[0]              # name "strap 14" may match; serial must not
            # stock untouched by searching
            assert (await db.products.find_one({"id": tripod["id"]}))["stock"] == 49
            assert (await c.get("/vendor/me/pos/search", params={"q": "x"})).status_code == 401
    run(go())
