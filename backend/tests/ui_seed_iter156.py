# UI seed/cleanup for iter156 UI test. Usage: python ui_seed_iter156.py seed|clean|policy_on|policy_restore
import json, os, sys, uuid
from datetime import datetime, timezone
import requests
from dotenv import dotenv_values
from pymongo import MongoClient

sys.path.insert(0, "/app/backend")
E = dotenv_values("/app/backend/.env")
for k, v in E.items():
    os.environ.setdefault(k, v or "")
from core.security import hash_password  # noqa: E402

DB = MongoClient(E["MONGO_URL"])[E["DB_NAME"]]
API = dotenv_values("/app/frontend/.env")["EXPO_PUBLIC_BACKEND_URL"].rstrip("/") + "/api"
USERS = ["test-i156ui-user", "test-i156ui-vendor"]
PRODS = ["test-i156ui-p1", "test-i156ui-p2"]
POL_FILE = "/tmp/i156_policy.json"
POL_KEYS = ("sim_binding_enabled", "device_binding_enabled", "enforce_comm", "max_devices",
            "sim_reverify_days", "confirm_window_seconds", "max_confirm_attempts")
NOW = datetime.now(timezone.utc).isoformat()


def admin():
    r = requests.post(f"{API}/auth/login", json={"email": "support@slangcart.com", "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    return {"Authorization": f"Bearer {r.json()['token']}"}


cmd = sys.argv[1]
if cmd == "seed":
    pw = hash_password("TEST_Pass@156")
    base = {"wallet_balance": 0.0, "is_blocked": False, "approval_status": "approved", "profile_complete": True,
            "active_session_ids": [], "created_at": NOW, "role": "user", "password_hash": pw, "phone_verified": True,
            "phone_verified_method": "whatsapp_otp", "otply_verified_at": NOW, "kyc_status": "none"}
    DB.users.insert_one({**base, "id": USERS[0], "name": "TEST_i156 Buyer", "email": "test_i156ui_user@test.com",
                         "phone": "6391560101", "referral_code": "TI156UIU"})
    DB.users.insert_one({**base, "id": USERS[1], "name": "TEST_i156 Vendor", "email": "test_i156ui_vendor@test.com",
                         "phone": "6391560102", "referral_code": "TI156UIV", "is_vendor": True,
                         "vendor_status": "approved", "is_vendor_approved": True, "vendor_shop_name": "TEST_i156 Shop"})
    DB.products.insert_one({"id": PRODS[0], "vendor_id": USERS[1], "name": "TEST_i156 Tripod Camera Head", "price": 272.8,
                            "stock": 4, "sku": "I156UI-TRI-01", "serial_number": "SLC-I156UI-01", "created_at": NOW, "is_active": False})
    DB.products.insert_one({"id": PRODS[1], "vendor_id": USERS[1], "name": "TEST_i156 Phone Z", "price": 999,
                            "stock": 1, "device_units": [{"serial_number": "SNI156UI", "imei_1": "356938035611122"}],
                            "created_at": NOW, "is_active": False})
    print("seeded")
elif cmd == "clean":
    DB.products.delete_many({"id": {"$in": PRODS}})
    DB.users.delete_many({"id": {"$in": USERS}})
    for c in ("device_bindings", "sim_device_bindings", "binding_audit", "ws_tickets", "login_history", "login_events"):
        DB[c].delete_many({"user_id": {"$in": USERS}})
    print("cleaned")
elif cmd == "policy_on":
    h = admin()
    pol = requests.get(f"{API}/admin/binding/config", headers=h, timeout=30).json()
    if not os.path.exists(POL_FILE):
        json.dump({k: pol[k] for k in POL_KEYS}, open(POL_FILE, "w"))
    r = requests.patch(f"{API}/admin/binding/config", headers=h, json={"device_binding_enabled": True, "sim_binding_enabled": True, "enforce_comm": True}, timeout=30)
    print("policy_on", r.status_code)
elif cmd == "policy_restore":
    h = admin()
    orig = json.load(open(POL_FILE))
    r = requests.patch(f"{API}/admin/binding/config", headers=h, json=orig, timeout=30)
    now = requests.get(f"{API}/admin/binding/config", headers=h, timeout=30).json()
    print("restored", r.status_code, all(now[k] == orig[k] for k in POL_KEYS), {k: now[k] for k in ("enforce_comm", "device_binding_enabled", "sim_binding_enabled")})
    os.remove(POL_FILE)
