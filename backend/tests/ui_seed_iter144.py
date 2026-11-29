# UI seed/cleanup for iter144 photo-cleanup UI test. Usage: python ui_seed_iter144.py seed|clean|tokens
import base64, io, json, os, sys, time
import requests
from dotenv import dotenv_values
from pymongo import MongoClient
from PIL import Image

E = dotenv_values("/app/backend/.env")
DB = MongoClient(E["MONGO_URL"])[E["DB_NAME"]]
IDS = ["img_TEST_ui1", "img_TEST_ui2"]
KEYS = ["TEST_ui1.jpg", "TEST_ui2.jpg"]
BASE = dotenv_values("/app/frontend/.env")["EXPO_PUBLIC_BACKEND_URL"].rstrip("/") + "/api"

cmd = sys.argv[1]
if cmd == "seed":
    for i, (iid, key) in enumerate(zip(IDS, KEYS)):
        b = io.BytesIO(); Image.new("RGB", (64, 64), (200, 40 * i, 90)).save(b, "JPEG")
        DB.product_image_files.update_one({"_id": key}, {"$set": {"data": b.getvalue(), "content_type": "image/jpeg"}}, upsert=True)
        DB.image_library.update_one({"id": iid}, {"$set": {"key": key, "ref": f"/api/img/{key}", "library_created": True,
                                    "created_at": time.time() - 30 * 86400, "status": "approved", "stored_bytes": 2048}}, upsert=True)
    print("seeded")
elif cmd == "clean":
    DB.image_library.delete_many({"id": {"$in": IDS}})
    DB.product_image_files.delete_many({"_id": {"$in": KEYS}})
    DB.image_audit.delete_many({"image_id": {"$in": IDS}})
    print("cleaned")
elif cmd == "state":
    print([(r["id"], r["status"]) for r in DB.image_library.find({"id": {"$in": IDS}})], DB.product_image_files.count_documents({"_id": {"$in": KEYS}}))
elif cmd == "tokens":
    out = {}
    for name, em, pw in (("admin", "support@slangcart.com", os.environ["ADMIN_PASSWORD"]), ("vendor", "testvendor@test.com", "Test@1234")):
        r = requests.post(f"{BASE}/auth/login", json={"email": em, "password": pw}, timeout=30).json()
        out[name] = {"t": r["token"], "r": r["refresh_token"]}
    json.dump(out, open("/tmp/ui_tokens.json", "w"))
    print("ok")
