# BUG-007 helper: inspect / upload / delete the TEST category via public API (no secrets printed)
import sys, json, io, requests
a = json.load(open("/tmp/bug007_auth.json"))
B = a["base"] + "/api"
H = {"Authorization": f"Bearer {a['token']}"}
name = open("/tmp/bug007_name.txt").read().strip()

def find():
    r = requests.get(f"{B}/admin/service-categories", headers=H, timeout=30)
    d = r.json()
    items = d if isinstance(d, list) else (d.get("items") or d.get("categories") or [])
    return r.status_code, items, [c for c in items if c.get("name") == name]

cmd = sys.argv[1]
if cmd == "show":
    sc, items, mine = find()
    print("admin list status", sc, "count", len(items))
    for c in mine:
        print({k: (v[:80] if isinstance(v, str) else v) for k, v in c.items() if k in ("id", "name", "icon", "icon_type", "icon_url", "image_b64", "banner_url", "is_active", "color")})
        json.dump({"id": c["id"]}, open("/tmp/bug007_id.json", "w"))
    pub = requests.get(f"{B}/services/categories", timeout=30)
    pd = pub.json(); pitems = pd if isinstance(pd, list) else (pd.get("items") or pd.get("categories") or [])
    print("public status", pub.status_code, "count", len(pitems), "any image_b64:", any("image_b64" in c for c in pitems))
    for c in pitems:
        if c.get("name") == name:
            print("public row:", {k: c.get(k) for k in ("id", "icon", "icon_url", "icon_type")})
    if mine and mine[0].get("icon_url"):
        u = mine[0]["icon_url"]
        full = u if u.startswith("http") else a["base"] + u
        ir = requests.get(full, timeout=30)
        print("image fetch", ir.status_code, ir.headers.get("content-type"), len(ir.content))
elif cmd == "upload":
    from PIL import Image
    buf = io.BytesIO(); Image.new("RGB", (128, 128), (200, 30, 90)).save(buf, "PNG")
    r = requests.post(f"{B}/admin/service-categories/upload", headers=H, files={"file": ("t.png", buf.getvalue(), "image/png")}, timeout=30)
    print("upload", r.status_code, r.text[:200])
    if r.ok:
        url = r.json()["url"]
        cid = json.load(open("/tmp/bug007_id.json"))["id"]
        p = requests.patch(f"{B}/admin/service-categories/{cid}", headers=H, json={"image_b64": url, "icon_source": "uploaded"}, timeout=30)
        print("patch with uploaded ref", p.status_code, p.text[:200])
elif cmd == "delete":
    cid = json.load(open("/tmp/bug007_id.json"))["id"]
    r = requests.delete(f"{B}/admin/service-categories/{cid}", headers=H, timeout=30)
    print("delete", r.status_code, r.text[:200])
    sc, items, mine = find()
    print("still present after delete:", len(mine), "total", len(items))
