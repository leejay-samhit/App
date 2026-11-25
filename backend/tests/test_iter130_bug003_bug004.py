# Iteration 130 — BUG-003 and BUG-004 fixes.
#
# OTP codes are seeded straight into `otp_codes` with the production hashing
# helper: calling send_otp would push a real WhatsApp message through OTPly
# (cost + a stranger's phone), and the delivery path is OTPly's, not ours.
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pymongo
import pytest
import requests
from dotenv import dotenv_values

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from core.otply import _hash_otp  # noqa: E402

ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
S = {"cleanup": []}


def hdr(tok):
    return {"Authorization": f"Bearer {tok}"}


def unique_mobile():
    return "9" + str(int(time.time() * 1000))[-9:]


def seed_otp(mobile, code="123456", purpose="verify", age_seconds=0, attempts=0):
    """Put a known, correctly hashed code in place of a real WhatsApp send."""
    salt = uuid.uuid4().hex
    now = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    MDB.otp_codes.delete_many({"mobile": mobile})
    MDB.otp_codes.insert_one({
        "mobile": mobile,
        "otp_hash": _hash_otp(mobile, code, salt),
        "salt": salt,
        "purpose": purpose,
        "attempts": attempts,
        "consumed": False,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=300)).isoformat(),
    })
    return code


def register(email, phone=None):
    body = {"name": f"TEST i130 {RUN}", "email": email, "password": "Passw0rd!23"}
    if phone:
        body["phone"] = phone
    for _ in range(4):
        r = requests.post(f"{API}/auth/register", json=body, timeout=60)
        if r.status_code != 429:
            break
        time.sleep(31)
    assert r.status_code in (200, 201), r.text
    tok = r.json()["token"]
    uid = requests.get(f"{API}/auth/me", headers=hdr(tok), timeout=30).json()["id"]
    S["cleanup"].append(uid)
    return {"id": uid, "token": tok, "email": email, "phone": phone}


@pytest.fixture(scope="module", autouse=True)
def setup():
    before_tx = MDB.transactions.count_documents({})
    before_wallet = round(sum(u.get("wallet_balance") or 0 for u in MDB.users.find({}, {"wallet_balance": 1})), 2)
    yield
    for uid in S["cleanup"]:
        MDB.users.delete_one({"id": uid})
        MDB.notifications.delete_many({"user_id": uid})
    MDB.otp_codes.delete_many({"mobile": {"$regex": "^9"}})
    assert MDB.transactions.count_documents({}) == before_tx, "transactions changed"
    assert round(sum(u.get("wallet_balance") or 0 for u in MDB.users.find({}, {"wallet_balance": 1})), 2) == before_wallet


# ═══════════════════════ BUG-003 ═══════════════════════

def test_B3_01_own_unverified_number_can_now_be_verified():
    mobile = unique_mobile()
    u = register(f"test_i130_a_{RUN}@test.com", mobile)
    me = requests.get(f"{API}/auth/me", headers=hdr(u["token"]), timeout=30).json()
    assert me["phone"] == mobile and not me.get("phone_verified")

    # The request that used to be refused with "already your registered number"
    r = requests.post(f"{API}/me/mobile/change/send-otp", headers=hdr(u["token"]),
                      json={"mobile": mobile}, timeout=60)
    assert r.status_code == 200, r.text
    assert r.json().get("purpose") == "verify", r.json()

    code = seed_otp(mobile)
    v = requests.post(f"{API}/me/mobile/change/verify", headers=hdr(u["token"]),
                      json={"mobile": mobile, "otp": code}, timeout=60)
    assert v.status_code == 200, v.text
    fresh = MDB.users.find_one({"id": u["id"]})
    assert fresh["phone"] == mobile
    assert fresh["phone_verified"] is True
    assert fresh.get("phone_verified_method") == "whatsapp_otp"
    # Same account, no duplicate, and a verification is not a "change".
    assert MDB.users.count_documents({"phone": mobile}) == 1
    assert "phone_changed_at" not in fresh
    S["verified_user"] = u


def test_B3_02_already_verified_number_is_refused_politely():
    u = S["verified_user"]
    r = requests.post(f"{API}/me/mobile/change/send-otp", headers=hdr(u["token"]),
                      json={"mobile": u["phone"]}, timeout=60)
    assert r.status_code == 400
    assert "already verified" in r.json()["detail"].lower()


def test_B3_03_another_accounts_verified_number_cannot_be_taken():
    owner = S["verified_user"]
    other = register(f"test_i130_b_{RUN}@test.com")
    r = requests.post(f"{API}/me/mobile/change/send-otp", headers=hdr(other["token"]),
                      json={"mobile": owner["phone"]}, timeout=60)
    assert r.status_code == 409, r.text
    assert "another slangcart account" in r.json()["detail"].lower()
    # even with a code in hand, the verify step must not move the number
    code = seed_otp(owner["phone"])
    v = requests.post(f"{API}/me/mobile/change/verify", headers=hdr(other["token"]),
                      json={"mobile": owner["phone"], "otp": code}, timeout=60)
    assert v.status_code in (409, 400), v.text
    assert MDB.users.find_one({"id": owner["id"]})["phone"] == owner["phone"]
    assert MDB.users.count_documents({"phone": owner["phone"]}) == 1


def test_B3_04_wrong_and_expired_codes_do_not_verify():
    mobile = unique_mobile()
    u = register(f"test_i130_c_{RUN}@test.com", mobile)
    seed_otp(mobile, code="111111")
    bad = requests.post(f"{API}/me/mobile/change/verify", headers=hdr(u["token"]),
                        json={"mobile": mobile, "otp": "999999"}, timeout=60)
    assert bad.status_code == 400 and not MDB.users.find_one({"id": u["id"]}).get("phone_verified")

    seed_otp(mobile, code="222222", age_seconds=600)
    old = requests.post(f"{API}/me/mobile/change/verify", headers=hdr(u["token"]),
                        json={"mobile": mobile, "otp": "222222"}, timeout=60)
    assert old.status_code == 400 and "expired" in old.text.lower()
    assert not MDB.users.find_one({"id": u["id"]}).get("phone_verified")

    seed_otp(mobile, code="333333", attempts=99)
    blocked = requests.post(f"{API}/me/mobile/change/verify", headers=hdr(u["token"]),
                            json={"mobile": mobile, "otp": "333333"}, timeout=60)
    assert blocked.status_code == 429, blocked.text
    S["unverified_user"] = u


# ═══════════════════════ BUG-004 ═══════════════════════

def test_B4_01_otp_login_resolves_to_the_existing_verified_account():
    """A verified owner signing in by OTP lands on their OWN account — the
    account is never duplicated and never re-created."""
    u = S["verified_user"]
    code = seed_otp(u["phone"], purpose="login")
    r = requests.post(f"{API}/auth/otp/verify", json={"mobile": u["phone"], "otp": code}, timeout=60)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is False
    assert body["user"]["id"] == u["id"]
    assert MDB.users.count_documents({"phone": u["phone"]}) == 1


def test_B4_02_release_of_an_unverified_claim_is_recorded_and_announced():
    """The number still moves to whoever proves it — two accounts may never
    hold one number — but the old account is told, not silently emptied."""
    mobile = unique_mobile()
    claimer = register(f"test_i130_d_{RUN}@test.com", mobile)   # typed, never proven
    before = MDB.users.find_one({"id": claimer["id"]})
    assert before["phone"] == mobile and not before.get("phone_verified")

    code = seed_otp(mobile, purpose="login")
    r = requests.post(f"{API}/auth/otp/verify", json={"mobile": mobile, "otp": code}, timeout=60)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["id"] != claimer["id"], "the claimant's account must not be handed over"
    S["cleanup"].append(r.json()["user"]["id"])

    after = MDB.users.find_one({"id": claimer["id"]})
    assert after["phone"] == ""
    # ── the actual BUG-004 fix: a trail instead of silence ──
    assert after["phone_released_number"] == mobile
    assert after["phone_released_reason"] == "claimed_by_verified_owner"
    assert after["phone_released_at"]
    note = MDB.notifications.find_one({"user_id": claimer["id"], "title": "Your mobile number was removed"})
    assert note, "the account was not told its number was released"
    assert mobile[-4:] in note["message"]
    assert MDB.audit_logs.count_documents(
        {"entity_id": claimer["id"], "action": "mobile.unverified_claim_released"}) >= 1
    # everything else about the account is intact
    assert after["email"] == claimer["email"]
    assert after.get("wallet_balance") == before.get("wallet_balance")
    assert after.get("kyc_status") == before.get("kyc_status")
    assert MDB.users.count_documents({"id": claimer["id"]}) == 1


def test_B4_03_a_verified_number_is_never_taken_from_its_owner():
    """The release path must only ever touch UNVERIFIED claims."""
    owner = S["verified_user"]
    code = seed_otp(owner["phone"], purpose="login")
    r = requests.post(f"{API}/auth/otp/verify", json={"mobile": owner["phone"], "otp": code}, timeout=60)
    assert r.status_code == 200
    assert r.json()["user"]["id"] == owner["id"]
    still = MDB.users.find_one({"id": owner["id"]})
    assert still["phone"] == owner["phone"] and still["phone_verified"] is True
    assert "phone_released_at" not in still


def test_B4_04_verifying_your_own_number_claims_it_back_atomically():
    """Account A typed B's number; B verifies it from inside their own
    account. A's claim is released first, so the unique index never sees two
    holders and nobody gets a 500."""
    mobile = unique_mobile()
    claimer = register(f"test_i130_e_{RUN}@test.com", mobile)
    real_owner = register(f"test_i130_f_{RUN}@test.com")

    r = requests.post(f"{API}/me/mobile/change/send-otp", headers=hdr(real_owner["token"]),
                      json={"mobile": mobile}, timeout=60)
    # The claim is unverified, so the owner is allowed to prove it.
    assert r.status_code == 200, r.text
    code = seed_otp(mobile)
    v = requests.post(f"{API}/me/mobile/change/verify", headers=hdr(real_owner["token"]),
                      json={"mobile": mobile, "otp": code}, timeout=60)
    assert v.status_code == 200, v.text
    assert MDB.users.find_one({"id": real_owner["id"]})["phone"] == mobile
    assert MDB.users.find_one({"id": claimer["id"]})["phone"] == ""
    assert MDB.users.count_documents({"phone": mobile}) == 1
    assert MDB.notifications.count_documents(
        {"user_id": claimer["id"], "title": "Your mobile number was removed"}) == 1


def test_B4_05_blocked_account_gets_a_clear_message_not_a_takeover():
    """Account recovery path: a blocked holder is explained, never released."""
    mobile = unique_mobile()
    u = register(f"test_i130_g_{RUN}@test.com", mobile)
    MDB.users.update_one({"id": u["id"]}, {"$set": {"is_blocked": True, "phone_verified": True}})
    code = seed_otp(mobile, purpose="login")
    r = requests.post(f"{API}/auth/otp/verify", json={"mobile": mobile, "otp": code}, timeout=60)
    assert r.status_code == 403, r.text
    assert "blocked" in r.json()["detail"].lower()
    assert MDB.users.find_one({"id": u["id"]})["phone"] == mobile
    MDB.users.update_one({"id": u["id"]}, {"$set": {"is_blocked": False}})


def test_B4_06_concurrent_otp_requests_keep_one_code_and_one_owner():
    """Two devices asking at once: the cooldown keeps a single live code, and
    an interrupted login leaves no half-made account."""
    mobile = unique_mobile()
    u = register(f"test_i130_h_{RUN}@test.com", mobile)
    first = requests.post(f"{API}/me/mobile/change/send-otp", headers=hdr(u["token"]),
                          json={"mobile": mobile}, timeout=60)
    assert first.status_code == 200, first.text
    second = requests.post(f"{API}/me/mobile/change/send-otp", headers=hdr(u["token"]),
                           json={"mobile": mobile}, timeout=60)
    assert second.status_code == 429, second.text
    assert MDB.otp_codes.count_documents({"mobile": mobile, "consumed": False}) == 1

    # An abandoned verification (no code entered) changes nothing at all.
    assert not MDB.users.find_one({"id": u["id"]}).get("phone_verified")
    assert MDB.users.count_documents({"phone": mobile}) == 1


def test_B4_07_new_number_signup_still_creates_exactly_one_account():
    mobile = unique_mobile()
    code = seed_otp(mobile, purpose="login")
    r = requests.post(f"{API}/auth/otp/verify", json={"mobile": mobile, "otp": code, "name": f"TEST i130 new {RUN}"}, timeout=60)
    assert r.status_code == 200, r.text
    assert r.json()["created"] is True
    uid = r.json()["user"]["id"]
    S["cleanup"].append(uid)
    assert MDB.users.count_documents({"phone": mobile}) == 1
    row = MDB.users.find_one({"id": uid})
    assert row["phone_verified"] is True and row["auth_method"] == "mobile_otp"
    # a replayed code cannot create a second account
    again = requests.post(f"{API}/auth/otp/verify", json={"mobile": mobile, "otp": code}, timeout=60)
    assert again.status_code in (400, 401), again.text
    assert MDB.users.count_documents({"phone": mobile}) == 1
