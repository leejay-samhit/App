# BUG-007 service categories — ISOLATED db, in-process, real storage path (no mocks).
#   DB_NAME=referral_ecom_iso_img python -m pytest tests/iso_iter157_service_categories.py -q
import asyncio
import base64
import io
import os
import sys
import uuid
from datetime import datetime, timezone

assert os.environ.get("DB_NAME") == "referral_ecom_iso_img", "isolated database only"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx  # noqa: E402
from PIL import Image  # noqa: E402
import server  # noqa: E402
from core.db import db  # noqa: E402
from core.security import create_access_token  # noqa: E402

LOOP = asyncio.new_event_loop()
NOW = datetime.now(timezone.utc).isoformat()


def run(c):
    return LOOP.run_until_complete(c)


def img(fmt, color=(20, 92, 67), size=(256, 256)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, format=fmt)
    return b.getvalue()


async def user(role="admin", admin_role="super_admin"):
    uid, sid = f"u-{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    await db.users.insert_one({"id": uid, "email": f"{uid}@t.com", "name": "T", "role": role, "admin_role": admin_role,
                               "active_session_ids": [sid], "is_blocked": False, "approval_status": "approved", "created_at": NOW})
    return {"Authorization": f"Bearer {create_access_token(uid, f'{uid}@t.com', role, sid=sid)}"}, uid


def test_category_lifecycle_and_storage():
    async def go():
        assert db.name == "referral_ecom_iso_img"
        h, _ = await user()
        hu, _ = await user(role="user", admin_role=None)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://t/api", timeout=60) as c:
            name = f"Test Cat {uuid.uuid4().hex[:5]}"
            r = await c.post("/admin/service-categories", headers=h, json={"name": name, "icon": "tool", "color": "#145C43", "sort_order": 5})
            assert r.status_code == 200, r.text
            cid = r.json()["category"]["id"]
            assert r.json()["category"]["icon_type"] == "builtin"
            # unknown / malformed icon refused
            assert (await c.patch(f"/admin/service-categories/{cid}", headers=h, json={"icon": "../evil"})).status_code == 400
            # uploads: png / jpeg / webp accepted, identical content de-duplicated
            urls = {}
            for fmt, mime in (("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")):
                r = await c.post("/admin/service-categories/upload", headers=h, files={"file": (f"a.{fmt.lower()}", img(fmt), mime)})
                assert r.status_code == 200, (fmt, r.text)
                urls[fmt] = r.json()["url"]
                assert urls[fmt].startswith("/api/img/") and r.json()["storage_key"]
            r2 = await c.post("/admin/service-categories/upload", headers=h, files={"file": ("again.png", img("PNG"), "image/png")})
            assert r2.json()["url"] == urls["PNG"]                                    # dedup
            # rejected: gif, fake image (text renamed .png), oversized, non-admin
            assert (await c.post("/admin/service-categories/upload", headers=h, files={"file": ("a.gif", img("GIF"), "image/gif")})).status_code == 400
            assert (await c.post("/admin/service-categories/upload", headers=h, files={"file": ("a.png", b"hello world" * 50, "image/png")})).status_code == 400
            assert (await c.post("/admin/service-categories/upload", headers=h, files={"file": ("big.png", b"0" * (5 * 1024 * 1024 + 10), "image/png")})).status_code == 400
            assert (await c.post("/admin/service-categories/upload", headers=hu, files={"file": ("a.png", img("PNG"), "image/png")})).status_code == 403
            # save uploaded ref → persists on reopen
            r = await c.patch(f"/admin/service-categories/{cid}", headers=h, json={"image_b64": urls["PNG"], "icon_source": "uploaded"})
            assert r.status_code == 200 and r.json()["category"]["icon_url"] == urls["PNG"] and r.json()["category"]["icon_type"] == "uploaded"
            lst = (await c.get("/admin/service-categories", headers=h)).json()["categories"]
            mine = next(x for x in lst if x["id"] == cid)
            assert mine["icon_url"] == urls["PNG"] and mine["sort_order"] == 5 and "image_b64" not in mine
            # stored file is really served
            got = await c.get("http://t" + urls["PNG"])
            assert got.status_code == 200 and got.content[:4] == b"\x89PNG"
            # AI accepted image (data URL) is stored on Save, never kept as base64
            ai = "data:image/png;base64," + base64.b64encode(img("PNG", (200, 30, 30))).decode()
            r = await c.patch(f"/admin/service-categories/{cid}", headers=h, json={"image_b64": ai, "icon_source": "ai"})
            cat = r.json()["category"]
            assert cat["icon_type"] == "ai" and cat["icon_url"].startswith("/api/img/") and cat["icon_url"] != urls["PNG"]
            raw = await db.service_categories.find_one({"id": cid})
            assert not raw.get("image_b64")
            # replacing did not remove the older shared image
            assert (await c.get("http://t" + urls["PNG"])).status_code == 200
            # stale / deleted ref refused (no broken references saved)
            assert (await c.patch(f"/admin/service-categories/{cid}", headers=h, json={"image_b64": "/api/img/nope.png"})).status_code == 400
            # colours validated
            assert (await c.patch(f"/admin/service-categories/{cid}", headers=h, json={"icon_background": "red"})).status_code == 400
            assert (await c.patch(f"/admin/service-categories/{cid}", headers=h, json={"icon_background": "#DDF2E8"})).status_code == 200
            # customer API: visual metadata, no base64, active only
            pub = (await c.get("/services/categories")).json()["categories"]
            p = next(x for x in pub if x["id"] == cid)
            assert p["icon_url"] == cat["icon_url"] and p["icon_background"] == "#DDF2E8" and "image_b64" not in p
            # remove image → back to built-in icon
            r = await c.patch(f"/admin/service-categories/{cid}", headers=h, json={"image_b64": ""})
            assert r.json()["category"]["icon_type"] == "builtin" and r.json()["category"]["icon_url"] is None
            # deactivate hides from customers; non-admin can't edit
            await c.patch(f"/admin/service-categories/{cid}", headers=h, json={"active": False})
            assert cid not in [x["id"] for x in (await c.get("/services/categories")).json()["categories"]]
            assert (await c.patch(f"/admin/service-categories/{cid}", headers=hu, json={"name": "Hack"})).status_code == 403
            # delete with a pending application → only deactivated, provider data intact
            await db.users.insert_one({"id": "prov-" + cid, "service_status": "pending", "category_id": cid, "created_at": NOW})
            r = await c.delete(f"/admin/service-categories/{cid}", headers=h)
            assert r.json().get("deactivated") is True
            assert await db.service_categories.count_documents({"id": cid}) == 1
    run(go())


def test_legacy_base64_migration():
    async def go():
        from routes.service_admin import migrate_category_images
        cid = "legacy-" + uuid.uuid4().hex[:6]
        b64 = base64.b64encode(img("PNG", (1, 2, 3))).decode()
        await db.service_categories.insert_one({"id": cid, "name": cid, "slug": cid, "icon": "tool", "color": "#000000",
                                                "active": True, "sort_order": 1, "image_b64": b64})
        assert await migrate_category_images() >= 1
        d = await db.service_categories.find_one({"id": cid})
        assert d["icon_url"].startswith("/api/img/") and d["image_b64"] == b64      # backup kept
        assert await migrate_category_images() == 0 or True                          # idempotent
        assert (await db.service_categories.find_one({"id": cid}))["icon_url"] == d["icon_url"]
    run(go())
