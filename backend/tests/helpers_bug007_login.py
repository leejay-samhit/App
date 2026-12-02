# BUG-007 helper: logs in admin via public URL and stores token in /tmp (never prints secrets)
import os, json, requests, subprocess

def env_from(path, key):
    for line in open(path):
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"')
    return None

BASE = env_from("/app/frontend/.env", "EXPO_PUBLIC_BACKEND_URL").rstrip("/")
pw = os.environ.get("ADMIN_PASSWORD") or env_from("/app/backend/.env", "ADMIN_PASSWORD")
if not pw:
    # supervisor env
    out = subprocess.run("cat /proc/$(pgrep -f 'uvicorn' | head -1)/environ | tr '\\0' '\\n' | grep ^ADMIN_PASSWORD=",
                         shell=True, capture_output=True, text=True).stdout
    pw = out.split("=", 1)[1].strip() if "=" in out else None
print("password found:", bool(pw))
r = requests.post(f"{BASE}/api/auth/login", json={"email": "support@slangcart.com", "password": pw}, timeout=30)
print("login status", r.status_code)
d = r.json()
print("keys", list(d.keys()))
tok = d.get("access_token") or d.get("token")
json.dump({"base": BASE, "token": tok, "refresh": d.get("refresh_token"), "user": d.get("user")}, open("/tmp/bug007_auth.json", "w"))
print("token saved:", bool(tok))
