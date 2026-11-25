# Iteration 135 — create a TEST_ approved vendor for catalogue-backup UI test; prints id + token.
import json, os, sys, uuid
from datetime import datetime, timezone
sys.path.insert(0, "/app/backend")
from dotenv import dotenv_values
ENV = dotenv_values("/app/backend/.env")
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
import pymongo
from core.security import create_access_token

MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
mode = sys.argv[1] if len(sys.argv) > 1 else "create"
STATE = "/tmp/iter135_vendor.json"

if mode == "create":
    run = uuid.uuid4().hex[:6]
    uid = f"TEST_i135-vendor-{run}"
    sid = uuid.uuid4().hex
    email = f"{uid.lower()}@test.com"
    MDB.users.insert_one({
        "id": uid, "name": "TEST_ i135 Vendor", "email": email, "role": "user",
        "is_vendor": True, "vendor_status": "approved", "shop_name": "TEST_ i135 Shop",
        "referral_code": f"T135{run}".upper(), "wallet_balance": 0.0, "is_blocked": False,
        "approval_status": "approved", "profile_complete": True, "terms_accepted": True,
        "active_session_ids": [sid], "created_at": datetime.now(timezone.utc).isoformat(),
    })
    json.dump({"id": uid, "email": email, "sid": sid}, open(STATE, "w"))
elif mode == "token":
    pass
st = json.load(open(STATE))
tok = create_access_token(st["id"], st["email"], "user", sid=st["sid"])
st["token"] = tok
json.dump(st, open(STATE, "w"))
print(json.dumps({"id": st["id"], "token": tok}))
