# One-tap SIM verification (gateway code + SMS Retriever) — in-process, ISOLATED db, no real SMS.
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter152_sim_autoverify.py -q
# SIMULATED: the gateway send (patched) and the handset's SIM reading. Backend decisions are real.
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx  # noqa: E402
import server  # noqa: E402
from core import binding, sms_gateway  # noqa: E402
from core.db import db  # noqa: E402
from core.security import create_access_token  # noqa: E402

LOOP = asyncio.new_event_loop()
SENT = []
FP1, FP2 = "a1" * 32, "a2" * 32


async def fake_send(mobile, message, status_webhook=None):
    if os.environ.get("FAKE_GATEWAY_DOWN") == "1":
        raise sms_gateway.SmsGatewayError("provider_unreachable", "Could not reach the SMS gateway.", status=502)
    SENT.append((mobile, message))
    return {"sms_id": uuid.uuid4().hex, "status": "queued"}


async def avail():
    return True

sms_gateway.send_sms = fake_send
sms_gateway.is_available = avail
_orig_policy = binding.get_policy


async def policy():
    return {**(await _orig_policy()), "sim_binding_enabled": True}
binding.get_policy = policy


def run(c):
    return LOOP.run_until_complete(c)


def reading(*subs):
    return {"state": "SIM_PRESENT", "subs": [{"slot_index": s, "sim_fp": f, "carrier": "Jio", "mcc": "405", "mnc": "857", "is_esim": False} for f, s in subs]}


async def mk():
    assert db.name == "referral_ecom_iso_img"
    uid, sid = f"iso-{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    await db.users.insert_one({"id": uid, "name": "ISO", "email": f"{uid}@t.com", "phone": "9" + uuid.uuid4().int.__str__()[:9],
                               "phone_verified": True, "role": "user", "active_session_ids": [sid], "is_blocked": False,
                               "approval_status": "approved", "created_at": datetime.now(timezone.utc).isoformat()})
    tok = create_access_token(uid, f"{uid}@t.com", "user", sid=sid)
    return {"Authorization": f"Bearer {tok}", "X-Client-Platform": "android"}


async def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://t/api")


async def setup_device(c, h, inst):
    r = await c.post("/devices/register", headers=h, json={"installation_id": inst, "platform": "android", "model": "T"})
    assert r.status_code == 200, r.text
    d = r.json()
    return {**h, "X-Slangcart-Device": f"{d['device_id']}:{d['device_secret']}"}


def code_of(msg):
    import re
    return re.search(r"(\d{6})", msg).group(1)


def test_one_tap_flow_and_safety():
    async def go():
        c = await client()
        h = await setup_device(c, await mk(), "inst-A-" + uuid.uuid4().hex)
        sim = reading((FP1, 0))["subs"][0]
        # bad app hash
        r = await c.post("/sim-binding/auto-start", headers=h, json={"sim": sim, "reading": reading((FP1, 0)), "app_hash": "x"})
        assert r.status_code == 400
        r = await c.post("/sim-binding/auto-start", headers=h, json={"sim": sim, "reading": reading((FP1, 0)), "app_hash": "AbCdEfGh1+/"})
        assert r.status_code == 200, r.text
        cid = r.json()["challenge_id"]
        assert "code" not in r.json() and "send_to" not in r.json()                     # nothing secret returned
        mobile, msg = SENT[-1]
        assert msg.startswith("<#>") and msg.endswith("AbCdEfGh1+/") and len(msg.encode()) <= 140
        otp = code_of(msg)
        row = await db.sms_gateway_challenges.find_one({"id": cid})
        assert otp not in str(row)                                                         # only the hash is stored
        # a customer-sent SMS with the code is NOT accepted as proof for an auto code
        assert await sms_gateway.claim_challenge(mobile, otp, "e1") is None
        # wrong code → 400, still pending
        r = await c.post("/sim-binding/auto-confirm", headers=h, json={"challenge_id": cid, "code": "000000" if otp != "000000" else "111111", "reading": reading((FP1, 0))})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_code"
        # right code → SIM bound, evidence honest about the slot
        r = await c.post("/sim-binding/auto-confirm", headers=h, json={"challenge_id": cid, "code": otp, "reading": reading((FP1, 0))})
        assert r.status_code == 200, r.text
        b = await db.sim_device_bindings.find_one({"challenge_id": cid})
        assert b["status"] == "active" and b["slot_proven"] is False and b["evidence"].startswith("gateway_code_received_on_device")
        # replay → closed
        r = await c.post("/sim-binding/auto-confirm", headers=h, json={"challenge_id": cid, "code": otp, "reading": reading((FP1, 0))})
        assert r.status_code == 409
        await c.aclose()
    run(go())


def test_sim_swapped_during_verification_and_other_device():
    async def go():
        c = await client()
        u = await mk()
        hA = await setup_device(c, u, "inst-A-" + uuid.uuid4().hex)
        hB = await setup_device(c, u, "inst-B-" + uuid.uuid4().hex)
        sim = reading((FP1, 0))["subs"][0]
        r = await c.post("/sim-binding/auto-start", headers=hA, json={"sim": sim, "reading": reading((FP1, 0)), "app_hash": "AbCdEfGh1+/"})
        cid, otp = r.json()["challenge_id"], code_of(SENT[-1][1])
        r = await c.post("/sim-binding/auto-confirm", headers=hB, json={"challenge_id": cid, "code": otp, "reading": reading((FP1, 0))})
        assert r.status_code == 403                                                        # another phone can't use it
        r = await c.post("/sim-binding/auto-confirm", headers=hA, json={"challenge_id": cid, "code": otp, "reading": reading((FP2, 0))})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "sim_not_in_this_device"
        assert await db.sim_device_bindings.count_documents({"challenge_id": cid}) == 0
        # duplicate start supersedes the previous one
        r1 = await c.post("/sim-binding/auto-start", headers=hA, json={"sim": sim, "reading": reading((FP1, 0)), "app_hash": "AbCdEfGh1+/"})
        r2 = await c.post("/sim-binding/auto-start", headers=hA, json={"sim": sim, "reading": reading((FP1, 0)), "app_hash": "AbCdEfGh1+/"})
        assert (await db.sms_gateway_challenges.find_one({"id": r1.json()["challenge_id"]}))["status"] == "superseded"
        assert r2.status_code == 200
        await c.aclose()
    run(go())


def test_gateway_down_is_reported_not_success():
    async def go():
        c = await client()
        h = await setup_device(c, await mk(), "inst-A-" + uuid.uuid4().hex)
        sim = reading((FP1, 0))["subs"][0]
        os.environ["FAKE_GATEWAY_DOWN"] = "1"
        try:
            r = await c.post("/sim-binding/auto-start", headers=h, json={"sim": sim, "reading": reading((FP1, 0)), "app_hash": "AbCdEfGh1+/"})
        finally:
            os.environ.pop("FAKE_GATEWAY_DOWN")
        assert r.status_code == 502
        assert await db.sms_gateway_challenges.count_documents({"status": "send_failed"}) >= 1
        await c.aclose()
    run(go())
