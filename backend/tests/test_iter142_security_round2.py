# Iteration 142 — Security Round Two (Nov 2026).
# Secure chat sockets, device/SIM sign-out, wallet and backup guards.
# Dynamic, against the local dev backend only; every test row is tagged
# test-i142-* and removed by id afterwards (no drops, no broad deletes).
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pymongo
import pytest
import requests
import websockets
from dotenv import dotenv_values

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core.security import create_access_token, create_refresh_token  # noqa: E402
from routes.chat import _ticket_hash  # noqa: E402

API = "http://localhost:8001/api"
WS = "ws://localhost:8001/api/ws/chat"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
MADE = []


def mk_user(tag, sids=1, **extra):
    uid = f"test-i142-{tag}-{RUN}"
    s = [uuid.uuid4().hex for _ in range(sids)]
    MDB.users.insert_one({
        "id": uid, "name": f"TEST i142 {tag}", "email": f"{uid}@test.com",
        "role": "user", "admin_role": None, "referral_code": f"T{RUN}{tag}".upper()[:20],
        "wallet_balance": 100.0, "is_blocked": False, "kyc_status": "none", "approval_status": "approved",
        "profile_complete": True, "active_session_ids": s, "active_session_id": s[-1],
        "created_at": datetime.now(timezone.utc).isoformat(), **extra,
    })
    MADE.append(uid)
    role = extra.get("role", "user")
    toks = [create_access_token(uid, f"{uid}@test.com", role, sid=x) for x in s]
    return {"id": uid, "sids": s, "tokens": toks, "token": toks[0]}


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    MDB.users.delete_many({"id": {"$in": MADE}})
    for c in ("ws_tickets", "device_bindings", "binding_audit", "withdrawals", "wallet_topups", "transactions"):
        MDB[c].delete_many({"user_id": {"$in": MADE}})


def ticket(tok):
    r = requests.post(f"{API}/chat/ws-ticket", headers=h(tok), timeout=20)
    assert r.status_code == 200, r.text
    return r.json()["ticket"]


async def _open(query):
    """Connect; return (ws, hello) or (None, close_code)."""
    try:
        ws = await websockets.connect(f"{WS}?{query}", open_timeout=10)
    except websockets.exceptions.InvalidStatus as e:  # refused before accept
        return None, e.response.status_code
    try:
        first = await asyncio.wait_for(ws.recv(), timeout=10)
        return ws, json.loads(first)
    except websockets.exceptions.ConnectionClosed as e:
        return None, e.rcvd.code if e.rcvd else None


async def _closed_code(ws, timeout=8):
    try:
        while True:
            await asyncio.wait_for(ws.recv(), timeout=timeout)
    except websockets.exceptions.ConnectionClosed as e:
        return e.rcvd.code if e.rcvd else None
    except asyncio.TimeoutError:
        return "still_open"


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ════════════════════ chat socket ════════════════════

def test_01_ticket_needs_login():
    assert requests.post(f"{API}/chat/ws-ticket", timeout=20).status_code == 401


def test_02_ticket_connects_once_and_is_stored_hashed():
    u = mk_user("tk")
    t = ticket(u["token"])
    row = MDB.ws_tickets.find_one({"hash": _ticket_hash(t)})
    assert row and row["user_id"] == u["id"] and t not in json.dumps(row, default=str)

    async def go():
        ws, hello = await _open(f"ticket={t}")
        assert ws and hello["type"] == "hello" and hello["user_id"] == u["id"]
        await ws.send("ping")
        assert await asyncio.wait_for(ws.recv(), 5) == "pong"
        await ws.close()
        ws2, code = await _open(f"ticket={t}")          # replay
        assert ws2 is None and code in (4401, 403), code
    run(go())


def test_03_expired_garbage_and_missing_ticket_refused():
    u = mk_user("exp")
    t = ticket(u["token"])
    MDB.ws_tickets.update_one({"hash": _ticket_hash(t)},
                              {"$set": {"expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()}})

    async def go():
        for q in (f"ticket={t}", "ticket=not-a-real-ticket", "x=1"):
            ws, code = await _open(q)
            assert ws is None and code in (4401, 403), (q, code)
    run(go())


def test_04_legacy_token_checked_like_rest():
    u = mk_user("leg", sids=2)
    async def go():
        ws, hello = await _open(f"token={u['tokens'][0]}")      # installed apps keep working
        assert ws and hello["type"] == "hello"
        await ws.close()
        ws, code = await _open(f"token={create_refresh_token(u['id'], u['sids'][0])}")
        assert ws is None and code in (4401, 403)
    run(go())
    # Signed-out session → token refused on the socket (was accepted before).
    MDB.users.update_one({"id": u["id"]}, {"$pull": {"active_session_ids": u["sids"][1]}})
    async def go2():
        ws, code = await _open(f"token={u['tokens'][1]}")
        assert ws is None and code in (4401, 403), code
    run(go2())


def test_05_ticket_from_signed_out_session_refused():
    u = mk_user("so", sids=2)
    t = ticket(u["tokens"][1])
    MDB.users.update_one({"id": u["id"]}, {"$pull": {"active_session_ids": u["sids"][1]}})
    async def go():
        ws, code = await _open(f"ticket={t}")
        assert ws is None and code in (4401, 403)
    run(go())


def test_06_logout_closes_only_that_sessions_live_socket():
    u = mk_user("lo", sids=2)
    async def go():
        a, _ = await _open(f"ticket={ticket(u['tokens'][0])}")
        b, _ = await _open(f"ticket={ticket(u['tokens'][1])}")
        assert a and b
        r = await asyncio.to_thread(requests.post, f"{API}/auth/logout", headers=h(u["tokens"][0]), timeout=20)
        assert r.status_code == 200
        assert await _closed_code(a) == 4401
        await b.send("ping")
        assert await asyncio.wait_for(b.recv(), 5) == "pong"     # other device stays connected
        await b.close()
    run(go())


def test_07_blocked_account_socket_closed_and_refused():
    adm = mk_user("adm", role="admin", admin_role="super_admin")
    u = mk_user("blk")
    async def go():
        ws, _ = await _open(f"ticket={ticket(u['token'])}")
        assert ws
        r = await asyncio.to_thread(requests.post, f"{API}/admin/users/{u['id']}/block",
                                    headers=h(adm["token"]), json={"reason": "test"}, timeout=20)
        assert r.status_code == 200, r.text
        assert await _closed_code(ws) == 4401
        ws2, code = await _open(f"token={u['token']}")
        assert ws2 is None
    run(go())


def test_08_oversize_and_flood_frames_close_socket():
    u = mk_user("fl")
    async def go():
        ws, _ = await _open(f"ticket={ticket(u['token'])}")
        await ws.send("x" * 5000)
        assert await _closed_code(ws) == 1009
        ws, _ = await _open(f"ticket={ticket(u['token'])}")
        for _ in range(70):
            try:
                await ws.send(json.dumps({"type": "viewing", "thread_id": None}))
            except websockets.exceptions.ConnectionClosed:
                break
        assert await _closed_code(ws) == 1008
        ws, _ = await _open(f"ticket={ticket(u['token'])}")
        await ws.send(b"\x00\x01binary")
        assert await _closed_code(ws) == 1003
    run(go())


def test_09_at_most_five_sockets_per_account():
    u = mk_user("cap")
    async def go():
        socks = []
        for _ in range(6):
            ws, hello = await _open(f"ticket={ticket(u['token'])}")
            assert ws and hello["type"] == "hello"
            socks.append(ws)
        assert await _closed_code(socks[0], timeout=5) == 4408
        await socks[5].send("ping")
        assert await asyncio.wait_for(socks[5].recv(), 5) == "pong"
        for s in socks[1:]:
            await s.close()
    run(go())


# ════════════════════ device / SIM ════════════════════

def _register(tok, inst):
    return requests.post(f"{API}/devices/register", headers=h(tok),
                         json={"installation_id": inst, "platform": "android", "model": "Test"}, timeout=20)


def test_10_removed_device_is_signed_out():
    u = mk_user("dev", sids=2)
    r = _register(u["tokens"][1], f"inst-{RUN}-phone-b-xxxxxxxx")
    assert r.status_code == 200, r.text
    dev_b = r.json()["device_id"]

    async def go():
        ws, _ = await _open(f"ticket={ticket(u['tokens'][1])}")
        assert ws
        r2 = await asyncio.to_thread(requests.post, f"{API}/devices/{dev_b}/revoke",
                                     headers=h(u["tokens"][0]), timeout=20)
        assert r2.status_code == 200
        assert await _closed_code(ws) == 4401
    run(go())
    assert requests.get(f"{API}/auth/me", headers=h(u["tokens"][1]), timeout=20).status_code == 401
    assert requests.get(f"{API}/auth/me", headers=h(u["tokens"][0]), timeout=20).status_code == 200
    ev = MDB.binding_audit.find_one({"device_id": dev_b, "event": "device.revoked"})
    assert ev and ev["details"]["session_signed_out"] is True


def test_11_removing_this_device_keeps_this_session():
    u = mk_user("dev2")
    dev = _register(u["token"], f"inst-{RUN}-self-xxxxxxxxxxx").json()["device_id"]
    assert requests.post(f"{API}/devices/{dev}/revoke", headers=h(u["token"]), timeout=20).status_code == 200
    assert requests.get(f"{API}/auth/me", headers=h(u["token"]), timeout=20).status_code == 200


def test_12_admin_device_revoke_signs_device_out():
    adm = mk_user("adm2", role="admin", admin_role="super_admin")
    u = mk_user("dev3")
    dev = _register(u["token"], f"inst-{RUN}-adm-xxxxxxxxxxxx").json()["device_id"]
    r = requests.post(f"{API}/admin/binding/devices/{dev}/revoke", headers=h(adm["token"]),
                      json={"reason": "lost phone"}, timeout=20)
    assert r.status_code == 200
    assert requests.get(f"{API}/auth/me", headers=h(u["token"]), timeout=20).status_code == 401


def test_13_device_registration_rate_limited():
    u = mk_user("rl")
    codes = [_register(u["token"], f"inst-{RUN}-same-xxxxxxxxxxx").status_code for _ in range(12)]
    assert codes[:10] == [200] * 10, codes
    assert 429 in codes[10:], codes


# ════════════════════ wallet ════════════════════

def test_14_customer_cannot_withdraw_wallet():
    u = mk_user("cw", upi_id="t@upi")
    r = requests.post(f"{API}/withdrawals", headers=h(u["token"]), json={"amount": 5000, "method": "upi"}, timeout=20)
    assert r.status_code == 403


def test_15_seller_cannot_overdraw_or_use_frozen_wallet():
    v = mk_user("sv", is_vendor=True, is_vendor_approved=True, vendor_earnings=100.0, upi_id="t@upi")
    r = requests.post(f"{API}/withdrawals", headers=h(v["token"]), json={"amount": 5000, "method": "upi"}, timeout=20)
    assert r.status_code == 400 and "insufficient" in r.text
    assert MDB.users.find_one({"id": v["id"]})["vendor_earnings"] == 100.0
    MDB.users.update_one({"id": v["id"]}, {"$set": {"wallet_frozen": True}})
    r = requests.post(f"{API}/withdrawals", headers=h(v["token"]), json={"amount": 5000, "method": "upi"}, timeout=20)
    assert r.status_code == 403


def test_16_topup_bounds_and_frozen():
    u = mk_user("tp")
    for amt in ("abc", 10_000_000, 0.001):
        r = requests.post(f"{API}/wallet/topup/start", headers=h(u["token"]), json={"amount": amt}, timeout=20)
        assert r.status_code in (400, 422), (amt, r.status_code)
    MDB.users.update_one({"id": u["id"]}, {"$set": {"wallet_frozen": True}})
    assert requests.post(f"{API}/wallet/topup/start", headers=h(u["token"]), json={"amount": 500}, timeout=20).status_code == 403


def test_17_other_users_transaction_and_invoice_hidden():
    a, b = mk_user("ta"), mk_user("tb")
    tid = f"test-i142-txn-{RUN}"
    MDB.transactions.insert_one({"id": tid, "user_id": a["id"], "type": "credit", "amount": 10.0,
                                 "created_at": datetime.now(timezone.utc).isoformat()})
    try:
        for path in (f"/transactions/{tid}", f"/transactions/{tid}/invoice", f"/transactions/{tid}/invoice.pdf"):
            assert requests.get(f"{API}{path}", headers=h(b["token"]), timeout=20).status_code in (403, 404), path
        assert requests.get(f"{API}/transactions/{tid}", headers=h(a["token"]), timeout=20).status_code == 200
    finally:
        MDB.transactions.delete_one({"id": tid})


def test_18_forged_verify_cannot_credit():
    u = mk_user("fv")
    r = requests.post(f"{API}/wallet/topup/verify", headers=h(u["token"]), json={
        "razorpay_order_id": "order_fake", "razorpay_payment_id": "pay_fake", "razorpay_signature": "0" * 64,
    }, timeout=20)
    assert r.status_code in (400, 401, 403, 404, 422)
    assert MDB.users.find_one({"id": u["id"]})["wallet_balance"] == 100.0


# ════════════════════ backup ════════════════════

BACKUP_ROUTES = [
    ("GET", "/admin/backup/manifest"), ("GET", "/admin/backup/history"),
    ("GET", "/admin/backup/photos/plan"), ("POST", "/admin/backup/file/prepare"),
    ("POST", "/admin/backup/restore-file/start"), ("GET", "/admin/backup/file"),
]


@pytest.mark.parametrize("method,path", BACKUP_ROUTES)
def test_19_backup_only_for_super_admin(method, path):
    cust = mk_user(f"bc{abs(hash(path)) % 9999}")
    mgr = mk_user(f"bm{abs(hash(path)) % 9999}", role="admin", admin_role="products_manager")
    fin = mk_user(f"bf{abs(hash(path)) % 9999}", role="admin", admin_role="finance")
    for who in (cust, mgr, fin):
        r = requests.request(method, f"{API}{path}", headers=h(who["token"]), json={}, timeout=20)
        assert r.status_code in (401, 403), (path, who["id"], r.status_code)


def test_20_unlocked_backups_retired_and_password_rules():
    adm = mk_user("sa", role="admin", admin_role="super_admin")
    for path in ("/admin/backup/dump?collection=users", "/admin/backup/file"):
        assert requests.get(f"{API}{path}", headers=h(adm["token"]), timeout=20).status_code == 410
    assert requests.post(f"{API}/admin/backup/restore", headers=h(adm["token"]), json={}, timeout=20).status_code == 410
    for pw in ("", "short"):
        r = requests.post(f"{API}/admin/backup/file/prepare", headers=h(adm["token"]), json={"password": pw}, timeout=20)
        assert r.status_code == 400


def test_21_restore_rejects_unlocked_file_and_unchecked_apply():
    import base64
    adm = mk_user("sr", role="admin", admin_role="super_admin")
    data = b'{"format":"plain"}'
    up = requests.post(f"{API}/admin/backup/restore-file/start", headers=h(adm["token"]),
                       json={"size": len(data)}, timeout=20).json()["upload_id"]
    try:
        r = requests.post(f"{API}/admin/backup/restore-file/{up}/chunk", headers=h(adm["token"]),
                          json={"seq": 0, "data": base64.b64encode(data).decode()}, timeout=20)
        assert r.status_code == 422
        r = requests.post(f"{API}/admin/backup/restore-file/{up}/apply", headers=h(adm["token"]),
                          json={"mode": "wipe", "password": "x" * 10, "danger_pin": "0000"}, timeout=20)
        assert r.status_code == 409
    finally:
        MDB.backup_restore_jobs.delete_one({"id": up})
        MDB.backup_restore_chunks.delete_many({"upload_id": up})
