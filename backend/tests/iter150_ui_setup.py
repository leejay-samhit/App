# Iteration 150 helper: setup/teardown of TEST categories + TEST provider user for UI tests (service-management colours & reassign)
import os, sys, json, random, requests
from pymongo import MongoClient
from dotenv import dotenv_values

FE = dotenv_values("/app/frontend/.env")
BE = dotenv_values("/app/backend/.env")
BASE = FE["EXPO_PUBLIC_BACKEND_URL"].rstrip("/")
STATE = "/tmp/iter150_state.json"


def admin_token():
    r = requests.post(f"{BASE}/api/auth/login", json={"email": "support@slangcart.com", "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    r.raise_for_status()
    d = r.json()
    return d.get("access_token") or d.get("token"), d.get("refresh_token")


def setup():
    tok, ref = admin_token()
    h = {"Authorization": f"Bearer {tok}"}
    rnd = random.randint(10000, 99999)
    st = {"token": tok, "refresh": ref, "rnd": rnd, "cats": [], "users": []}
    for nm in (f"TEST REA {rnd}", f"TEST REB {rnd}", f"TEST NOPROV {rnd}"):
        r = requests.post(f"{BASE}/api/admin/service-categories", json={"name": nm, "icon": "briefcase", "color": "#2563EB", "sort_order": 0}, headers=h, timeout=30)
        print(nm, r.status_code, r.text[:200])
        r.raise_for_status()
        c = r.json().get("category") or r.json()
        st["cats"].append({"id": c["id"], "name": nm, "slug": c.get("slug")})
    email = f"test_prov_{rnd}@example.com"
    r = requests.post(f"{BASE}/api/auth/register", json={"email": email, "password": "Test@12345", "name": f"TEST Provider {rnd}", "mobile": f"9{rnd}{rnd}"[:10]}, timeout=30)
    print("register", r.status_code, r.text[:200])
    uid = None
    try:
        uid = (r.json().get("user") or {}).get("id")
    except Exception:
        pass
    db = MongoClient(BE["MONGO_URL"])[BE["DB_NAME"]]
    u = db.users.find_one({"email": email}, {"_id": 0, "id": 1})
    if u:
        uid = u["id"]
        db.users.update_one({"id": uid, "email": email}, {"$set": {"is_service_provider": True, "category_id": st["cats"][0]["id"], "service_category": st["cats"][0]["name"]}})
        st["users"].append({"id": uid, "email": email})
    json.dump(st, open(STATE, "w"))
    print(json.dumps({k: v for k, v in st.items() if k not in ("token", "refresh")}))


def teardown():
    st = json.load(open(STATE))
    tok, _ = admin_token()
    h = {"Authorization": f"Bearer {tok}"}
    db = MongoClient(BE["MONGO_URL"])[BE["DB_NAME"]]
    for u in st["users"]:
        print("del user", db.users.delete_one({"id": u["id"], "email": u["email"]}).deleted_count)
    extra = st.get("extra_cats", [])
    for c in st["cats"] + extra:
        r = requests.delete(f"{BASE}/api/admin/service-categories/{c['id']}", headers=h, timeout=30)
        print("del cat", c["name"], r.status_code, r.text[:120])


if __name__ == "__main__":
    {"setup": setup, "teardown": teardown}[sys.argv[1]]()
