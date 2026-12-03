# SIM verification bypass fix (Dec 2026) — scenarios A–J. In-process, ISOLATED db, no real SMS.
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter160_sim_sender_proof.py -q
# SIMULATED: the gateway's incoming-SMS webhook (sender = what the gateway reports) and the
# handset's SIM reading. Every backend decision is the real code path.
import asyncio
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx  # noqa: E402
import server  # noqa: E402
from core import binding, sms_gateway  # noqa: E402
from core.db import db  # noqa: E402
from core.security import create_access_token  # noqa: E402

LOOP = asyncio.new_event_loop()
FP1, FP2, FP_OTHER = "b1" * 32, "b2" * 32, "c9" * 32
KEY = "iso-incoming-key"


async def avail():
    return True


def check_key(presented):
    if presented != KEY:
        raise sms_gateway.SmsGatewayError("bad_key", "Forbidden", status=401)


sms_gateway.is_available = avail
sms_gateway.check_incoming_key = check_key
_orig_policy = binding.get_policy


async def policy():
    return {**(await _orig_policy()), "sim_binding_enabled": True, "max_confirm_attempts": 5}
binding.get_policy = policy


def run(c):
    return LOOP.run_until_complete(c)


def reading(*subs):
    return {"state": "SIM_PRESENT", "subs": [{"slot_index": s, "sim_fp": f, "carrier": "Jio", "mcc": "405",
                                              "mnc": "857", "is_esim": False} for f, s in subs]}


async def mk():
    assert db.name == "referral_ecom_iso_img"
    uid, sid = f"iso-{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    phone = "9" + str(uuid.uuid4().int)[:9]
    await db.users.insert_one({"id": uid, "name": "ISO", "email": f"{uid}@t.com", "phone": phone,
                               "phone_verified": True, "role": "user", "active_session_ids": [sid], "is_blocked": False,
                               "approval_status": "approved", "created_at": datetime.now(timezone.utc).isoformat()})
    tok = create_access_token(uid, f"{uid}@t.com", "user", sid=sid)
    return {"Authorization": f"Bearer {tok}", "X-Client-Platform": "android"}, phone, uid


async def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://t/api")


async def device(c, h):
    r = await c.post("/devices/register", headers=h, json={"installation_id": "inst-" + uuid.uuid4().hex,
                                                            "platform": "android", "model": "T"})
    assert r.status_code == 200, r.text
    d = r.json()
    return {**h, "X-Slangcart-Device": f"{d['device_id']}:{d['device_secret']}"}


async def start(c, h, fp=FP1, slot=0, present=None):
    sim = reading((fp, slot))["subs"][0]
    r = await c.post("/sim-binding/start", headers=h, json={"sim": sim, "reading": present or reading((fp, slot))})
    assert r.status_code == 200, r.text
    return r.json()


async def gateway_sms(c, sender, message, ts=None):
    """What the central gateway phone reports: the carrier-delivered originating number."""
    return await c.post("/v1/sms-gateway/incoming", headers={"X-API-Key": KEY}, json={
        "type": "incoming_sms", "sender": sender, "message": message,
        "timestamp": ts if ts is not None else int(time.time() * 1000) + uuid.uuid4().int % 1000})


async def confirm(c, h, cid, present):
    return await c.post("/sim-binding/confirm", headers=h, json={"challenge_id": cid, "reading": present})


async def bound(uid):
    return await db.sim_device_bindings.count_documents({"user_id": uid, "status": "active"})


def test_A_G_registered_sim_sends_from_slangcart_phone_succeeds():
    async def go():
        c = await client()
        h0, phone, uid = await mk()
        h = await device(c, h0)
        s = await start(c, h)
        assert (await gateway_sms(c, "+91" + phone, s["message"])).status_code == 200
        r = await confirm(c, h, s["challenge_id"], reading((FP1, 0)))
        assert r.status_code == 200, r.text
        row = await db.sim_device_bindings.find_one({"user_id": uid, "status": "active"})
        assert row["evidence"] == "gateway_sender_match+device_reported_sim" and row["verified_sender"] == phone
        st = (await c.get("/verification/binding-status", headers=h)).json()
        assert st["stages"]["sim"]["bound"] and st["evidence_level"] == "gateway_sender_verified"
        await c.aclose()
    run(go())


def test_B_forwarded_or_received_code_never_binds():
    async def go():
        c = await client()
        h0, phone, uid = await mk()
        hB = await device(c, h0)
        # the old "code received on phone" endpoints are closed
        for ep in ("/sim-binding/auto-start", "/sim-binding/auto-confirm"):
            r = await c.post(ep, headers=hB, json={"challenge_id": "x", "code": "123456", "reading": reading((FP1, 0)),
                                                   "app_hash": "AbCdEfGh1+/", "sim": reading((FP1, 0))["subs"][0]})
            assert r.status_code == 410 and r.json()["detail"]["code"] == "auto_read_retired"
        # a legacy mt_otp challenge cannot be confirmed even if it was marked received
        await db.sms_gateway_challenges.insert_one({"id": "legacy-" + uid, "user_id": uid, "purpose": "sim_bind",
            "mode": "mt_otp", "status": "sms_received", "mobile": phone, "sim_fp": FP1, "sim_slot": 0,
            "device_id": hB["X-Slangcart-Device"].split(":")[0], "sms_received_at": datetime.now(timezone.utc).isoformat()})
        r = await confirm(c, hB, "legacy-" + uid, reading((FP1, 0)))
        assert r.status_code == 409 and r.json()["detail"]["code"] == "received_code_not_sim_proof"
        # phone B starts; nothing arrives from the registered number → B can never confirm
        s = await start(c, hB)
        r = await confirm(c, hB, s["challenge_id"], reading((FP1, 0)))
        assert r.status_code == 409 and r.json()["detail"]["code"] == "sms_not_received"
        assert await bound(uid) == 0
        await c.aclose()
    run(go())


def test_C_D_different_sim_or_unrelated_number_fails():
    async def go():
        c = await client()
        h0, phone, uid = await mk()
        h = await device(c, h0)
        s = await start(c, h)
        other = "8" + phone[1:]
        await gateway_sms(c, "+91" + other, s["message"])                     # different SIM / unrelated sender
        ch = await db.sms_gateway_challenges.find_one({"id": s["challenge_id"]})
        assert ch["status"] == "pending" and not ch.get("verified_sender")
        r = await confirm(c, h, s["challenge_id"], reading((FP1, 0)))
        assert r.status_code == 409 and await bound(uid) == 0
        # sender number only in the SMS TEXT is never used
        await gateway_sms(c, "+91" + other, f"{s['message']} from {phone}")
        assert (await db.sms_gateway_challenges.find_one({"id": s["challenge_id"]}))["status"] == "pending"
        await c.aclose()
    run(go())


def test_E_F_replay_and_expiry_fail():
    async def go():
        c = await client()
        h0, phone, uid = await mk()
        h = await device(c, h0)
        s = await start(c, h)
        await gateway_sms(c, phone, s["message"])
        assert (await confirm(c, h, s["challenge_id"], reading((FP1, 0)))).status_code == 200
        # replay: same SMS again (new gateway event) and same confirm again
        await gateway_sms(c, phone, s["message"])
        r = await confirm(c, h, s["challenge_id"], reading((FP1, 0)))
        assert r.status_code == 409
        assert await db.sim_device_bindings.count_documents({"challenge_id": s["challenge_id"]}) == 1
        # expiry
        s2 = await start(c, h)
        await db.sms_gateway_challenges.update_one({"id": s2["challenge_id"]}, {"$set": {
            "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()}})
        await gateway_sms(c, phone, s2["message"])
        assert (await db.sms_gateway_challenges.find_one({"id": s2["challenge_id"]}))["status"] == "pending"
        assert (await confirm(c, h, s2["challenge_id"], reading((FP1, 0)))).status_code == 409
        # duplicate callback (identical event) is a no-op
        s3 = await start(c, h)
        ts = int(time.time() * 1000)
        await gateway_sms(c, phone, s3["message"], ts)
        before = await db.binding_audit.count_documents({"user_id": uid})
        await gateway_sms(c, phone, s3["message"], ts)
        assert await db.binding_audit.count_documents({"user_id": uid}) == before
        await c.aclose()
    run(go())


def test_H_sim_slots_checked_against_sender_and_presence():
    async def go():
        c = await client()
        h0, phone, uid = await mk()
        h = await device(c, h0)
        both = reading((FP1, 0), (FP2, 1))
        s = await start(c, h, FP2, 1, both)                                   # customer picks SIM 2
        await gateway_sms(c, "8" + phone[1:], s["message"])                    # SIM 2 is another number
        assert (await confirm(c, h, s["challenge_id"], both)).status_code == 409
        s = await start(c, h, FP1, 0, both)                                   # SIM 1 holds the registered number
        await gateway_sms(c, phone, s["message"])
        assert (await confirm(c, h, s["challenge_id"], reading((FP2, 1)))).json()["detail"]["code"] == "sim_not_in_this_device"
        s = await start(c, h, FP1, 0, both)
        await gateway_sms(c, phone, s["message"])
        r = await confirm(c, h, s["challenge_id"], both)
        assert r.status_code == 200 and r.json()["binding"]["slot_index"] == 0
        await c.aclose()
    run(go())


def test_I_J_device_and_sim_states_independent_and_session_bound():
    async def go():
        c = await client()
        h0, phone, uid = await mk()
        h = await device(c, h0)
        st = (await c.get("/verification/binding-status", headers=h)).json()
        assert st["stages"]["device"]["bound"] and not st["stages"]["sim"]["bound"]   # I: device ok, SIM not
        s = await start(c, h)
        await gateway_sms(c, phone, s["message"])
        # another login session of the same account on the same device cannot finish it
        sid2 = uuid.uuid4().hex
        await db.users.update_one({"id": uid}, {"$push": {"active_session_ids": sid2}})
        h2 = {**h, "Authorization": "Bearer " + create_access_token(uid, f"{uid}@t.com", "user", sid=sid2)}
        assert (await confirm(c, h2, s["challenge_id"], reading((FP1, 0)))).json()["detail"]["code"] == "wrong_session"
        assert (await confirm(c, h, s["challenge_id"], reading((FP1, 0)))).status_code == 200
        # J: SIM bound, then device authorisation removed → device AND sim unverified, never "verified"
        dev_id = h["X-Slangcart-Device"].split(":")[0]
        await binding.revoke_device(dev_id, {"id": "admin"}, "test", keep_sid="")
        assert await bound(uid) == 0
        # a device header from an unknown installation is not authorised
        h3 = {**h0, "X-Slangcart-Device": "nope:nope"}
        r = await c.get("/verification/binding-status", headers=h3)
        assert r.status_code != 200 or not (r.json()["stages"]["device"]["bound"] or r.json()["stages"]["sim"]["bound"])
        r = await c.get("/verification/binding-status", headers=h)                     # revoked device
        assert r.status_code != 200 or not r.json()["stages"]["sim"]["bound"]
        await c.aclose()
    run(go())


def test_migration_revokes_received_code_bindings_only():
    async def go():
        uid = "mig-" + uuid.uuid4().hex[:6]
        now = datetime.now(timezone.utc).isoformat()
        await db.sim_device_bindings.insert_many([
            {"id": uid + "a", "user_id": uid, "device_id": "d", "status": "active", "verified_at": now,
             "evidence": "gateway_code_received_on_device+device_reported_sim"},
            {"id": uid + "b", "user_id": uid, "device_id": "e", "status": "active", "verified_at": now,
             "evidence": "sms_sender_match+device_reported_sim"}])
        assert await binding.revoke_received_code_bindings() >= 1
        assert await binding.revoke_received_code_bindings() == 0                     # idempotent
        a = await db.sim_device_bindings.find_one({"id": uid + "a"})
        b = await db.sim_device_bindings.find_one({"id": uid + "b"})
        assert a["status"] == "invalid" and a["invalid_reason"] == "reverify_sender_required"
        assert b["status"] == "active"                                                  # sender-proven kept
    run(go())
