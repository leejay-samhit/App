# Helper for iteration_148 retest: create/clean a chat thread between the iter156 TEST users. Usage: create|clean
import json, sys
import requests
from dotenv import dotenv_values
from pymongo import MongoClient

E = dotenv_values("/app/backend/.env")
DB = MongoClient(E["MONGO_URL"])[E["DB_NAME"]]
API = dotenv_values("/app/frontend/.env")["EXPO_PUBLIC_BACKEND_URL"].rstrip("/") + "/api"
F = "/tmp/i148_thread.json"
U, V = "test-i156ui-user", "test-i156ui-vendor"


def tok(email):
    r = requests.post(f"{API}/auth/login", json={"email": email, "password": "TEST_Pass@156"}, timeout=30)
    return {"Authorization": f"Bearer {r.json()['token']}"}


if sys.argv[1] == "create":
    hu, hv = tok("test_i156ui_user@test.com"), tok("test_i156ui_vendor@test.com")
    r = requests.post(f"{API}/chat/request", headers=hu, json={"to_user_id": V, "message": "TEST_i148 hi"}, timeout=30)
    print("request", r.status_code)
    rid = r.json().get("id") or r.json().get("request", {}).get("id")
    a = requests.post(f"{API}/chat/request/{rid}/accept", headers=hv, timeout=30)
    print("accept", a.status_code)
    th = DB.chat_threads.find_one({"participants": {"$all": [U, V]}}, {"_id": 0, "id": 1})
    json.dump({"request_id": rid, "thread_id": th and th["id"]}, open(F, "w"))
    print("thread", th and th["id"])
elif sys.argv[1] == "clean":
    d = json.load(open(F))
    print("req", DB.chat_requests.delete_many({"id": d["request_id"]}).deleted_count)
    if d.get("thread_id"):
        print("msgs", DB.chat_messages.delete_many({"thread_id": d["thread_id"]}).deleted_count)
        print("thread", DB.chat_threads.delete_many({"id": d["thread_id"]}).deleted_count)
