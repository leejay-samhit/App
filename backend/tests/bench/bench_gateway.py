"""Benchmark the new gateway end-to-end at a given size (MB): upload, verify, execute."""
import os, sys, time, json, uuid, base64, requests, pymongo
sys.path.insert(0, "/app/backend")
from dotenv import dotenv_values
E = dotenv_values("/app/backend/.env")
for k, v in E.items(): os.environ.setdefault(k, v or "")
from core.security import create_access_token, hash_password
API = "http://localhost:8001/api"; d = pymongo.MongoClient(E["MONGO_URL"])[E["DB_NAME"]]
MB = int(sys.argv[1]); RUN = uuid.uuid4().hex[:6]; PW = "Bench-pass-1!"
def user(extra):
    uid = f"bench-{RUN}-{uuid.uuid4().hex[:4]}"; sid = uuid.uuid4().hex
    d.users.insert_one({"id": uid, "email": uid + "@t.com", "password_hash": hash_password(PW), "active_session_ids": [sid],
                        "referral_code": uid[-12:].upper(), **extra})
    return uid, {"Authorization": "Bearer " + create_access_token(uid, uid + "@t.com", extra["role"], sid=sid)}
vid, vh = user({"role": "user", "is_vendor": True, "vendor_status": "approved", "shop_name": "Bench"})
aid, ah = user({"role": "admin", "admin_role": "super_admin"})
n = int(MB * 1024 * 1024 / 1030)
prods = [{"catalogue_id": f"b{RUN}-{i}", "name": f"Item {i}", "category": "Grocery", "description": "Fresh produce. " * 60,
          "pricing": {"selling_price": 10 + i % 90, "mrp": 200}, "stock": 3} for i in range(n)]
raw = json.dumps({"format": "slangcart.vendor-catalogue", "version": 2, "products": prods}).encode()
t = time.time()
jid = requests.post(f"{API}/vendor/me/catalogue/jobs", headers=vh, json={"size": len(raw), "mode": "merge"}).json()["job_id"]
P = 2 * 1024 * 1024
for s, i in enumerate(range(0, len(raw), P)):
    requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/piece", headers=vh, json={"seq": s, "data": base64.b64encode(raw[i:i+P]).decode()}).raise_for_status()
requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/complete", headers=vh).raise_for_status()
up = time.time() - t
def wait(states):
    while True:
        j = d.catalogue_import_jobs.find_one({"id": jid})
        if j["status"] in states: return j
        time.sleep(0.5)
j = wait({"pending_admin_review", "rejected", "quarantined", "validation_failed"})
requests.post(f"{API}/admin/catalogue/jobs/{jid}/decision", headers=ah, json={"action": "approve", "password": PW}).raise_for_status()
requests.post(f"{API}/vendor/me/catalogue/jobs/{jid}/confirm", headers=vh, json={"sha256": j["sha256"], "mode": "merge"}).raise_for_status()
j = wait({"completed", "failed"})
print(f"{MB}MB {n} products: upload {up:.1f}s | verify {j['verify_timings']['total_s']}s | execute {j['execute_timings']['execute_s']}s | status {j['status']} created {j['progress'].get('created')}")
d.products.delete_many({"vendor_id": vid}); d.catalogue_upload_chunks.delete_many({"job_id": jid})
d.catalogue_import_jobs.delete_many({"id": jid}); d.users.delete_many({"id": {"$in": [vid, aid]}})
