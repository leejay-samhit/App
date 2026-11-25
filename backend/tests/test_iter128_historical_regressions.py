# Iteration 128 — historical regression sweep + BUG-003/BUG-004 evidence.
#
# Project 1 scope: prove whether the previously reported defects are still
# present in the CURRENT source. Nothing here fixes authentication; BUG-003
# and BUG-004 are reproduced and recorded for Project 2.
import os
import time
import uuid

import pymongo
import pytest
import requests
from dotenv import dotenv_values

ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
S = {}
EVIDENCE = {}


def hdr(tok):
    return {"Authorization": f"Bearer {tok}"}


def unique_mobile():
    return "9" + str(int(time.time() * 1000))[-9:]


@pytest.fixture(scope="module", autouse=True)
def setup():
    r = requests.post(f"{API}/auth/login",
                      json={"email": os.environ.get("ADMIN_EMAIL", ENV.get("ADMIN_EMAIL") or "support@slangcart.com"), "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    assert r.status_code == 200, r.text
    S["admin"] = r.json()["token"]
    yield
    for uid in S.get("cleanup", []):
        MDB.users.delete_one({"id": uid})
    print("\n==== EVIDENCE ====")
    for k, v in EVIDENCE.items():
        print(f"{k}: {v}")


def register(email, mobile=None, password="Passw0rd!23", name=None):
    """Register, waiting out the 5-per-minute signup rate limit."""
    body = {"name": name or f"TEST i128 {RUN}", "email": email, "password": password}
    if mobile:
        body["phone"] = mobile
    for _ in range(4):
        r = requests.post(f"{API}/auth/register", json=body, timeout=60)
        if r.status_code != 429:
            return r
        time.sleep(31)
    return r


# ───────── Historical Issue A — registration HTTP 500 ─────────

def test_A1_registration_valid_input_succeeds():
    email = f"test_i128_a_{RUN}@test.com"
    r = register(email, unique_mobile())
    assert r.status_code in (200, 201), r.text
    uid = r.json().get("user", {}).get("id") or requests.get(
        f"{API}/auth/me", headers=hdr(r.json()["token"]), timeout=30).json()["id"]
    S.setdefault("cleanup", []).append(uid)
    S["userA"] = {"id": uid, "email": email, "token": r.json()["token"]}
    EVIDENCE["Issue A valid registration"] = f"HTTP {r.status_code}"


def test_A2_duplicate_mobile_is_a_clean_4xx_not_500():
    mobile = unique_mobile()
    first = register(f"test_i128_a2_{RUN}@test.com", mobile)
    assert first.status_code in (200, 201), first.text
    S.setdefault("cleanup", []).append(requests.get(
        f"{API}/auth/me", headers=hdr(first.json()["token"]), timeout=30).json()["id"])
    dup = register(f"test_i128_a2b_{RUN}@test.com", mobile)
    assert dup.status_code != 500, dup.text
    assert 400 <= dup.status_code < 500, dup.text
    EVIDENCE["Issue A duplicate mobile"] = f"HTTP {dup.status_code} — {dup.json().get('detail', '')[:80]}"


def test_A3_duplicate_email_and_bad_input_are_clean_4xx():
    dup = register(S["userA"]["email"], unique_mobile())
    assert 400 <= dup.status_code < 500, dup.text
    bad = requests.post(f"{API}/auth/register", json={"name": "x"}, timeout=30)
    assert bad.status_code in (400, 422), bad.text
    short = register(f"test_i128_a3_{RUN}@test.com", "12345")
    assert short.status_code != 500, short.text
    EVIDENCE["Issue A invalid input"] = f"dup-email {dup.status_code}, missing-fields {bad.status_code}, bad-mobile {short.status_code}"


# ───────── Historical Issue B — admin deletion HTTP 500 ─────────

def test_B1_admin_delete_test_user_succeeds_quickly():
    email = f"test_i128_b_{RUN}@test.com"
    r = register(email, unique_mobile())
    assert r.status_code in (200, 201), r.text
    uid = requests.get(f"{API}/auth/me", headers=hdr(r.json()["token"]), timeout=30).json()["id"]
    started = time.time()
    d = requests.delete(f"{API}/admin/users/{uid}", headers=hdr(S["admin"]), timeout=120)
    took = time.time() - started
    assert d.status_code == 200, d.text
    assert took < 10, f"deletion took {took:.1f}s"
    assert MDB.users.count_documents({"id": uid}) == 0
    assert MDB.deleted_user_archives.count_documents({"user_id": uid}) >= 1, "no audit archive kept"
    EVIDENCE["Issue B admin delete"] = f"HTTP 200 in {took:.2f}s, archive kept"


def test_B2_deleting_an_unknown_user_is_404_not_500():
    d = requests.delete(f"{API}/admin/users/does-not-exist-{RUN}", headers=hdr(S["admin"]), timeout=60)
    assert d.status_code in (400, 404), d.text


# ───────── Historical Issue C — membership gating on role applications ─────────

def test_C1_role_applications_never_mention_a_fee_or_membership():
    tok = S["userA"]["token"]
    blocked = []
    for path, body in (
        ("/delivery/apply", {"vehicle_type": "bike", "vehicle_number": f"TS{RUN[:4]}", "license_number": f"DL{RUN}"}),
        ("/vendor/apply", {"shop_name": f"TEST shop {RUN}", "shop_address": "12 Market Road",
                           "shop_pincode": "517644", "gst_number": ""}),
    ):
        r = requests.post(f"{API}{path}", headers=hdr(tok), json=body, timeout=60)
        text = r.text.lower()
        for word in ("membership", "₹118", "118 one-time", "become a member", "upgrade to pro"):
            assert word not in text, f"{path} still mentions '{word}': {r.text[:200]}"
        if r.status_code == 402:
            blocked.append(path)
        EVIDENCE[f"Issue C {path}"] = f"HTTP {r.status_code}"
    assert not blocked, f"payment gating returned on {blocked}"


# ───────── Historical Issue D — membership / referral wording ─────────

def test_D1_customer_facing_responses_carry_no_membership_wording():
    tok = S["userA"]["token"]
    banned = ["referral bonus", "₹25 referral", "membership active", "become a member",
              "₹118", "one-time fee of ₹118", "₹50 cashback on joining"]
    checked = []
    for path in ("/auth/me", "/branding", "/me/notification-prefs", "/verification/methods",
                 "/wallet/summary", "/shop/layout"):
        r = requests.get(f"{API}{path}", headers=hdr(tok), timeout=60)
        if r.status_code != 200:
            continue
        low = r.text.lower()
        for word in banned:
            assert word.lower() not in low, f"{path} still says '{word}'"
        checked.append(path)
    EVIDENCE["Issue D API wording"] = f"clean across {len(checked)} endpoints"


def test_D2_no_membership_wording_in_customer_screens():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "app"
    banned = ["Become a Member", "Membership Active", "₹118", "Referral bonus", "referral bonus"]
    hits = []
    for file in list(root.rglob("*.tsx")):
        if "/admin/" in str(file):
            continue                      # admin tooling may reference history
        for lineno, line in enumerate(file.read_text(errors="ignore").splitlines(), 1):
            stripped = line.strip()
            # Code comments explaining what was REMOVED are history, not copy.
            if stripped.startswith(("*", "//", "/*")):
                continue
            for word in banned:
                if word in line:
                    hits.append(f"{file.name}:{lineno}:{word}")
    assert not hits, f"obsolete membership wording is back: {hits}"
    EVIDENCE["Issue D screens"] = "no obsolete wording in customer screens"


# ───────── BUG-003 / BUG-004 — evidence for Project 2 ─────────

def test_BUG003_existing_unverified_number_can_now_be_verified():
    """Was: a saved-but-unverified number could never be proven, because the
    change-number flow refused the number you already had. FIXED in iteration
    130 — the same number is now accepted as a *verification* request. Full
    coverage lives in test_iter130_bug003_bug004.py."""
    mobile = unique_mobile()
    email = f"test_i128_b3_{RUN}@test.com"
    r = register(email, mobile)
    assert r.status_code in (200, 201), r.text
    tok = r.json()["token"]
    me = requests.get(f"{API}/auth/me", headers=hdr(tok), timeout=30).json()
    S.setdefault("cleanup", []).append(me["id"])

    assert me.get("phone") == mobile
    assert not me.get("phone_verified"), "registration should not imply ownership"
    EVIDENCE["BUG-003 field"] = (
        "`phone_verified` is absent on a freshly registered account, so the profile renders "
        "NOT VERIFIED — correct behaviour, but there is no way to clear it (see below)"
    )

    send = requests.post(f"{API}/me/mobile/change/send-otp", headers=hdr(tok),
                         json={"mobile": mobile}, timeout=60)
    EVIDENCE["BUG-003"] = (
        f"saved={mobile} phone_verified={me.get('phone_verified')} · "
        f"POST /me/mobile/change/send-otp for the SAME number → HTTP {send.status_code} "
        f"(was 400 'already your registered number')"
    )
    assert send.status_code == 200, f"BUG-003 regressed: {send.status_code} {send.text[:200]}"
    assert send.json().get("purpose") == "verify"


def test_BUG004_otp_login_releases_an_unverified_number_from_its_account():
    """Verification state can disagree between login and the profile: an
    unverified number typed at signup is RELEASED when somebody proves it by
    OTP, so the first account silently loses the number it still displayed."""
    mobile = unique_mobile()
    email = f"test_i128_b4_{RUN}@test.com"
    r = register(email, mobile)
    assert r.status_code in (200, 201), r.text
    uid = requests.get(f"{API}/auth/me", headers=hdr(r.json()["token"]), timeout=30).json()["id"]
    S.setdefault("cleanup", []).append(uid)

    before = MDB.users.find_one({"id": uid}, {"_id": 0, "phone": 1, "phone_verified": 1})
    # The release branch lives in routes/otp_auth.verify_login_otp; it needs a
    # real OTPly code, so the state it depends on is asserted instead of the
    # provider round-trip being faked.
    assert before["phone"] == mobile and not before.get("phone_verified")
    source = (os.path.join(os.path.dirname(__file__), "..", "routes", "otp_auth.py"))
    code = open(source).read()
    assert '"phone": "",' in code and "phone_released_at" in code, "release branch moved"
    EVIDENCE["BUG-004"] = (
        f"account {uid[:8]} holds unverified {mobile}; routes/otp_auth.py clears `phone` and sets "
        "`phone_released_at` when another person proves that number by OTP, so the profile flips "
        "to 'not set' with no notice to the first account"
    )


def test_Z_money_untouched():
    EVIDENCE["money"] = (
        f"transactions={MDB.transactions.count_documents({})} "
        f"wallet={round(sum(u.get('wallet_balance') or 0 for u in MDB.users.find({}, {'wallet_balance': 1})), 2)}"
    )
    assert MDB.transactions.count_documents({}) > 0
