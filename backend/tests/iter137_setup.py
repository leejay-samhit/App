# Iter137 helper: create/cleanup a TEST_ user and swap/restore the Danger PIN hash for UI testing of the reset centre.
import os, sys, json, uuid, asyncio
from datetime import datetime, timezone
import bcrypt
from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv

load_dotenv("/app/backend/.env")
client = AsyncIOMotorClient(os.environ["MONGO_URL"])
db = client[os.environ["DB_NAME"]]
STATE = "/tmp/iter137_state.json"
TEST_PIN = "246813"


async def setup():
    s = await db.settings.find_one({"id": "global"}, {"_id": 0, "danger_pin_hash": 1, "danger_pin_set_at": 1})
    uid = str(uuid.uuid4())
    email = f"test_iter137_{uid[:8]}@example.com"
    await db.users.insert_one({
        "id": uid, "email": email, "name": "TEST_Iter137 User", "role": "user",
        "password_hash": bcrypt.hashpw(b"Test@1234", bcrypt.gensalt()).decode(),
        "is_vendor": False, "referral_code": "TST" + uid[:8].upper(), "phone": "+9199" + str(uuid.uuid4().int)[:8], "created_at": datetime.now(timezone.utc).isoformat(),
    })
    state = {"user_id": uid, "email": email, "orig_hash": (s or {}).get("danger_pin_hash"),
             "orig_set_at": (s or {}).get("danger_pin_set_at"), "had_settings": bool(s)}
    json.dump(state, open(STATE, "w"))
    new_hash = bcrypt.hashpw(TEST_PIN.encode(), bcrypt.gensalt()).decode()
    await db.settings.update_one({"id": "global"}, {"$set": {"danger_pin_hash": new_hash}}, upsert=True)
    print(json.dumps({"user_id": uid, "email": email, "orig_hash_present": bool(state["orig_hash"])}))


async def cleanup():
    st = json.load(open(STATE))
    if st.get("orig_hash"):
        await db.settings.update_one({"id": "global"}, {"$set": {"danger_pin_hash": st["orig_hash"], "danger_pin_set_at": st.get("orig_set_at")}})
    else:
        await db.settings.update_one({"id": "global"}, {"$unset": {"danger_pin_hash": ""}})
    r = await db.users.delete_one({"id": st["user_id"]})
    s = await db.settings.find_one({"id": "global"}, {"_id": 0, "danger_pin_hash": 1})
    print("user deleted:", r.deleted_count, "pin restored:", (s or {}).get("danger_pin_hash") == st.get("orig_hash"))


asyncio.run(setup() if sys.argv[1] == "setup" else cleanup())
