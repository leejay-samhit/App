# Iteration 142 — photo recovery API checks via the PUBLIC URL (role gate, link file, scan).
import base64
import json
import sys
import time

import requests

BASE = [l.split("=", 1)[1].strip() for l in open("/app/frontend/.env") if l.startswith("EXPO_PUBLIC_BACKEND_URL=")][0].rstrip("/") + "/api"
st = json.load(open("/tmp/t142_state.json"))
A = {"Authorization": f"Bearer {st['ah']}"}
M = {"Authorization": f"Bearer {st['mh']}"}


def wait(rid, until):
    for _ in range(120):
        r = requests.get(f"{BASE}/admin/photos/recovery/runs/{rid}", headers=A, timeout=20).json()
        if r.get("status") in until:
            return r
        time.sleep(1)
    return r


mode = sys.argv[1]
if mode == "gate":
    for method, path, body in [("post", "/admin/photos/recovery/scan", {}), ("post", "/admin/photos/recovery/run", {"password": "Formats-i139!"}),
                               ("get", "/admin/photos/recovery/runs/x", None), ("post", "/admin/photos/recovery/runs/x/rollback", {"password": "x"}),
                               ("post", "/admin/photos/recovery/link-file/start", {"size": 10}), ("post", "/admin/photos/recovery/link-file/x/piece", {"seq": 0, "data": ""}),
                               ("post", "/admin/photos/recovery/link-file/x/complete", None)]:
        r_m = getattr(requests, method)(BASE + path, headers=M, json=body, timeout=20)
        r_n = getattr(requests, method)(BASE + path, json=body, timeout=20)
        print(f"{method.upper()} {path}: products_manager={r_m.status_code} noauth={r_n.status_code}")
    print("wrong pw run:", requests.post(f"{BASE}/admin/photos/recovery/run", headers=A, json={"password": "wrong"}, timeout=20).status_code)
    print("bad domain scan:", requests.post(f"{BASE}/admin/photos/recovery/scan", headers=A, json={"shopify_domain": "http://localhost"}, timeout=20).status_code)
    print("bad size start:", requests.post(f"{BASE}/admin/photos/recovery/link-file/start", headers=A, json={"size": 0}, timeout=20).status_code)
elif mode == "scan":
    rid = requests.post(f"{BASE}/admin/photos/recovery/scan", headers=A, json={}, timeout=20).json()["run_id"]
    r = wait(rid, {"scanned", "failed"})
    print(json.dumps({k: r.get(k) for k in ("status", "counts", "error")}, indent=1))
    print("sample has test product:", any(x["product_id"] == st["pid"] for x in r.get("sample", [])))
elif mode == "badcsv":
    raw = b"Name,Price\nfoo,1\n"
    uid = requests.post(f"{BASE}/admin/photos/recovery/link-file/start", headers=A, json={"size": len(raw), "filename": "bad.csv"}, timeout=20).json()["upload_id"]
    requests.post(f"{BASE}/admin/photos/recovery/link-file/{uid}/piece", headers=A, json={"seq": 0, "data": base64.b64encode(raw).decode()}, timeout=20)
    r = requests.post(f"{BASE}/admin/photos/recovery/link-file/{uid}/complete", headers=A, timeout=20)
    print("no-handle csv:", r.status_code, r.text[:200])
    raw = b"Handle,Image Src,Image Position\nTEST_h142,https://cdn.shopify.com/x.png,abc\n"
    uid = requests.post(f"{BASE}/admin/photos/recovery/link-file/start", headers=A, json={"size": len(raw), "filename": "bad2.csv"}, timeout=20).json()["upload_id"]
    requests.post(f"{BASE}/admin/photos/recovery/link-file/{uid}/piece", headers=A, json={"seq": 0, "data": base64.b64encode(raw).decode()}, timeout=20)
    r = requests.post(f"{BASE}/admin/photos/recovery/link-file/{uid}/complete", headers=A, timeout=20)
    print("non-numeric position csv:", r.status_code, r.text[:200])
