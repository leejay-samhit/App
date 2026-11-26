"""Baseline: the existing phone flow (validate + import, 5 products/request)."""
import os, time, uuid, requests, pymongo
from dotenv import dotenv_values
E = dotenv_values("/app/backend/.env"); API = "http://localhost:8001/api"
N = int(os.environ.get("N", "200")); RUN = uuid.uuid4().hex[:6]
import sys; sys.path.insert(0, "/app/backend")
for k, v in E.items(): os.environ.setdefault(k, v or "")
from core.security import create_access_token
d0 = pymongo.MongoClient(E["MONGO_URL"])[E["DB_NAME"]]
vend = d0.users.find_one({"email": "testvendor@test.com"})
sid = uuid.uuid4().hex
d0.users.update_one({"id": vend["id"]}, {"$push": {"active_session_ids": sid}})
h = {"Authorization": f"Bearer {create_access_token(vend['id'], vend['email'], vend['role'], sid=sid)}"}
prods = [{"catalogue_id": f"bench-{RUN}-{i}", "name": f"Bench {i}", "category": "Grocery",
          "description": "x" * 400, "pricing": {"selling_price": 100 + i % 50, "mrp": 200}, "stock": 10} for i in range(N)]
hdr = {"format": "slangcart.vendor-catalogue", "version": 2}
t0 = time.time()
for i in range(0, N, 5):
    requests.post(f"{API}/vendor/me/catalogue/validate", headers=h, json={**hdr, "products": prods[i:i+5]}).raise_for_status()
t1 = time.time()
for i in range(0, N, 5):
    requests.post(f"{API}/vendor/me/catalogue/import", headers=h, json={**hdr, "products": prods[i:i+5], "mode": "merge",
                  "first_chunk": i == 0, "restore_session": RUN}).raise_for_status()
t2 = time.time()
print(f"N={N} validate {t1-t0:.1f}s import {t2-t1:.1f}s total {t2-t0:.1f}s -> per 1000 products {(t2-t0)/N*1000:.0f}s, requests {2*N//5}")
d = pymongo.MongoClient(E["MONGO_URL"])[E["DB_NAME"]]
print("cleanup", d.products.delete_many({"catalogue_id": {"$regex": f"^bench-{RUN}-"}}).deleted_count)
