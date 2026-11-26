# Iteration 136 — password-locked backups + server-side restore of locked files only.
import base64
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import pymongo
import pytest
import requests
from dotenv import dotenv_values

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, ".."))
ENV = dotenv_values(os.path.join(HERE, "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core.security import hash_password  # noqa: E402
from core import backup_crypto as bc  # noqa: E402

API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
PW, PIN = "Locked-i136-pass", "246813"
UID = f"test-i136-{RUN}"
S = {}


def wait(path, done, h, tries=150):
    for _ in range(tries):
        j = requests.get(f"{API}{path}", headers=h, timeout=30).json()
        if j["status"] in done:
            return j
        time.sleep(1)
    raise AssertionError(f"timeout waiting on {path}: {j}")


def upload(raw, h):
    r = requests.post(f"{API}/admin/backup/restore-file/start", headers=h, json={"size": len(raw)}, timeout=30)
    assert r.status_code == 200, r.text
    uid, piece = r.json()["upload_id"], r.json()["piece_bytes"]
    for seq, i in enumerate(range(0, len(raw), piece)):
        rr = requests.post(f"{API}/admin/backup/restore-file/{uid}/chunk", headers=h, timeout=60,
                           json={"seq": seq, "data": base64.b64encode(raw[i:i + piece]).decode()})
        if rr.status_code != 200:
            return uid, rr
    return uid, None


@pytest.fixture(scope="module", autouse=True)
def setup():
    r = requests.post(f"{API}/auth/login", json={"email": "support@slangcart.com", "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    S["h"] = {"Authorization": f"Bearer {r.json()['token']}"}
    old = (MDB.settings.find_one({"id": "global"}, {"danger_pin_hash": 1}) or {}).get("danger_pin_hash")
    MDB.settings.update_one({"id": "global"}, {"$set": {"danger_pin_hash": hash_password(PIN)}}, upsert=True)
    MDB.users.insert_one({"id": UID, "email": f"{UID}@test.com", "name": "Original Name", "role": "user",
                          "referral_code": f"I{RUN}".upper(), "created_at": datetime.now(timezone.utc).isoformat()})
    MDB.transactions.insert_one({"id": f"tx-{UID}", "user_id": UID, "amount": 12.5, "type": "test"})
    r = requests.post(f"{API}/admin/backup/file/prepare", headers=S["h"], timeout=60,
                      json={"scope": "account", "user_id": UID, "password": PW})
    assert r.status_code == 200, r.text
    S["jid"] = r.json()["job_id"]
    S["job"] = wait(f"/admin/backup/file/jobs/{S['jid']}", ("ready", "incomplete", "failed"), S["h"])
    S["raw"] = requests.get(f"{API}/admin/backup/file/jobs/{S['jid']}/download", headers=S["h"], timeout=120).content
    yield
    MDB.settings.update_one({"id": "global"}, {"$set": {"danger_pin_hash": old}})
    MDB.users.delete_many({"id": UID})
    MDB.transactions.delete_many({"user_id": UID})


def test_prepare_requires_password():
    for body in ({"scope": "app"}, {"scope": "app", "password": "short"}):
        assert requests.post(f"{API}/admin/backup/file/prepare", headers=S["h"], json=body, timeout=30).status_code == 400


def test_file_is_locked_and_unreadable():
    assert S["job"]["status"] == "ready", S["job"]
    raw = S["raw"]
    assert raw.startswith(bc.MAGIC)
    assert b"Original Name" not in raw and UID.encode() not in raw[200:]
    with pytest.raises(bc.WrongPassword):
        bc.open_stream([raw], "wrong-password-x")
    _, plain = bc.open_stream([raw], PW)
    assert b"Original Name" in b"".join(plain)


def test_tampered_and_truncated_files_fail():
    raw = bytearray(S["raw"]); raw[-5] ^= 0xFF
    with pytest.raises((bc.BadFile, bc.WrongPassword)):
        list(bc.open_stream([bytes(raw)], PW)[1])
    with pytest.raises(bc.BadFile):
        list(bc.open_stream([S["raw"][:-30]], PW)[1])


def test_unlocked_endpoints_are_gone():
    for p in ("/admin/backup/file", f"/admin/backup/account/{UID}/file", "/admin/backup/dump?collection=users"):
        assert requests.get(f"{API}{p}", headers=S["h"], timeout=30).status_code == 410
    r = requests.post(f"{API}/admin/backup/restore", headers=S["h"], timeout=30,
                      json={"collection": "users", "docs": [], "danger_pin": PIN})
    assert r.status_code == 410


def test_plain_json_file_is_refused():
    _, err = upload(b'{"format": "slangcart.app-backup", "collections": {}}', S["h"])
    assert err is not None and err.status_code == 422


def test_wrong_password_on_check():
    uid, err = upload(S["raw"], S["h"])
    assert err is None
    r = requests.post(f"{API}/admin/backup/restore-file/{uid}/check", headers=S["h"], json={"password": "nope-nope-nope"}, timeout=60)
    assert r.status_code == 401


def test_customer_cannot_restore():
    sid = uuid.uuid4().hex
    MDB.users.update_one({"id": UID}, {"$set": {"active_session_ids": [sid]}})
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(UID, UID + '@test.com', 'user', sid=sid)}"}
    assert requests.post(f"{API}/admin/backup/restore-file/start", headers=h, json={"size": 10}, timeout=30).status_code == 403


def test_check_preview_then_apply_restores_account():
    uid, err = upload(S["raw"], S["h"])
    assert err is None
    r = requests.post(f"{API}/admin/backup/restore-file/{uid}/check", headers=S["h"], json={"password": PW}, timeout=60)
    assert r.status_code == 200, r.text
    j = wait(f"/admin/backup/restore-file/{uid}", ("checked", "check_failed"), S["h"])
    assert j["status"] == "checked", j
    prev = j["preview"]
    assert prev["scope"] == "account" and prev["result"] == "SUCCESS"
    counts = {c["name"]: c["count"] for c in prev["collections"]}
    assert counts["users"] == 1 and counts["transactions"] == 1

    MDB.users.update_one({"id": UID}, {"$set": {"name": "Changed"}})
    MDB.transactions.delete_one({"id": f"tx-{UID}"})
    bad = requests.post(f"{API}/admin/backup/restore-file/{uid}/apply", headers=S["h"], timeout=60,
                        json={"password": PW, "danger_pin": "000000", "mode": "wipe"})
    assert bad.status_code == 401
    r = requests.post(f"{API}/admin/backup/restore-file/{uid}/apply", headers=S["h"], timeout=60,
                      json={"password": PW, "danger_pin": PIN, "mode": "wipe"})
    assert r.status_code == 200 and r.json()["mode"] == "merge", r.text      # account files never wipe
    j = wait(f"/admin/backup/restore-file/{uid}", ("done", "done_with_errors", "failed"), S["h"], tries=300)
    assert j["status"] == "done", j
    assert MDB.users.find_one({"id": UID})["name"] == "Original Name"
    assert MDB.transactions.find_one({"id": f"tx-{UID}"})["amount"] == 12.5
    assert MDB.backup_restore_chunks.count_documents({"upload_id": uid}) == 0
    events = {a["event"] for a in MDB.backup_audit.find({"job_id": uid})}
    assert {"restore.started", "restore.finished"} <= events


def test_wrong_password_limit_and_stale_apply_cleared():
    uid, err = upload(S["raw"], S["h"])
    assert err is None
    codes = [requests.post(f"{API}/admin/backup/restore-file/{uid}/check", headers=S["h"],
                           json={"password": f"bad-pass-{i}"}, timeout=60).status_code for i in range(5)]
    assert codes == [401, 401, 401, 401, 429]
    assert MDB.backup_restore_chunks.count_documents({"upload_id": uid}) == 0
    sid = f"stale-{RUN}"
    MDB.backup_restore_jobs.insert_one({"id": sid, "status": "applying", "created_at": "2020-01-01",
                                        "progress_at": "2020-01-01T00:00:00+00:00"})
    j = requests.get(f"{API}/admin/backup/restore-file/{sid}", headers=S["h"], timeout=30).json()
    assert j["status"] == "failed" and "server restart" in j["error"]
    MDB.backup_restore_jobs.delete_one({"id": sid})


def test_full_backup_keeps_photos_separate_and_photo_parts_work():
    plan = requests.get(f"{API}/admin/backup/photos/plan", headers=S["h"], timeout=30).json()
    assert plan["total"] == MDB.product_image_files.estimated_document_count()
    assert len(plan["parts"]) >= (1 if plan["total"] else 0)
    if not plan["total"]:
        return
    r = requests.post(f"{API}/admin/backup/file/prepare", headers=S["h"], timeout=60,
                      json={"scope": "photos", "part": 1, "password": PW})
    assert r.status_code == 200, r.text
    j = wait(f"/admin/backup/file/jobs/{r.json()['job_id']}", ("ready", "incomplete", "failed"), S["h"], tries=300)
    assert j["status"] == "ready", j
    raw = requests.get(f"{API}/admin/backup/file/jobs/{j['id']}/download", headers=S["h"], timeout=300).content
    import json as _j
    data = _j.loads(b"".join(bc.open_stream([raw], PW)[1]))
    assert data["scope"] == "photos" and list(data["collections"]) == ["product_image_files"]
    assert len(data["collections"]["product_image_files"]) == plan["parts"][0]["approx_count"]
    bad = requests.post(f"{API}/admin/backup/file/prepare", headers=S["h"], timeout=30,
                        json={"scope": "photos", "part": 999, "password": PW})
    assert bad.status_code == 400


def test_reset_without_backup_needs_explicit_skip():
    body = {"danger_pin": PIN, "user_id": UID, "mode": "clear"}
    r = requests.post(f"{API}/admin/system/account-reset", headers=S["h"], json=body, timeout=60)
    assert r.status_code == 400
    r = requests.post(f"{API}/admin/system/account-reset", headers=S["h"], json={**body, "backup_skipped": True}, timeout=60)
    assert r.status_code == 200, r.text
    assert MDB.audit_logs.find_one({"action": "reset.without_backup"}, sort=[("_id", -1)])


def test_free_storage_empties_backup_copies_only():
    users_before = MDB.users.count_documents({})
    MDB.backup_file_chunks.insert_one({"job_id": f"fs-{RUN}", "seq": 0, "data": b"x"})
    MDB.db_snapshot_chunks.insert_one({"snapshot_id": f"fs-{RUN}", "collection": "users", "seq": 0, "rows": []})
    assert requests.post(f"{API}/admin/backups/free-storage", headers=S["h"], json={"danger_pin": "000000"}, timeout=60).status_code == 401
    r = requests.post(f"{API}/admin/backups/free-storage", headers=S["h"], json={"danger_pin": PIN}, timeout=120)
    assert r.status_code == 200, r.text
    assert r.json()["index_errors"] == []
    assert MDB.backup_file_chunks.count_documents({}) == 0 and MDB.db_snapshot_chunks.count_documents({}) == 0
    assert MDB.db_snapshots.count_documents({}) == 0
    assert "ix_filechunk_lookup" in MDB.backup_file_chunks.index_information()
    assert "ix_snapchunk_lookup" in MDB.db_snapshot_chunks.index_information()
    assert MDB.users.count_documents({}) == users_before
    # retention: only the newest 6 automatic snapshots are kept, for real
    MDB.db_snapshots.insert_many([{"id": f"auto-{RUN}-{i}", "kind": "auto", "counts": {"users": 0},
                                   "created_at": f"2020-01-0{i + 1}T00:00:00+00:00"} for i in range(8)])
    MDB.db_snapshot_chunks.insert_many([{"snapshot_id": f"auto-{RUN}-{i}", "collection": "users", "seq": 0, "rows": []}
                                        for i in range(8)])
    r = requests.post(f"{API}/admin/backups", headers=S["h"], json={"note": "retention test"}, timeout=180)
    assert r.status_code == 200, r.text
    # automatic work only soft-retires; the admin clean-up frees the space
    assert MDB.db_snapshots.count_documents({"kind": "auto", "archived": {"$ne": True}}) == 6
    assert MDB.db_snapshots.find_one({"id": f"auto-{RUN}-0"})["archived"] is True
    listed = requests.get(f"{API}/admin/backups", headers=S["h"], timeout=30).json()["backups"]
    assert f"auto-{RUN}-0" not in {b["id"] for b in listed}
    r = requests.post(f"{API}/admin/backups/purge-old?keep=10", headers=S["h"], json={}, timeout=60)
    assert r.status_code == 200, r.text
    for _ in range(30):
        if MDB.db_snapshot_chunks.count_documents({"snapshot_id": {"$in": [f"auto-{RUN}-0", f"auto-{RUN}-1"]}}) == 0:
            break
        time.sleep(1)
    assert MDB.db_snapshot_chunks.count_documents({"snapshot_id": {"$in": [f"auto-{RUN}-0", f"auto-{RUN}-1"]}}) == 0
    MDB.db_snapshot_chunks.delete_many({"snapshot_id": {"$regex": f"^auto-{RUN}"}})
    MDB.db_snapshots.delete_many({"id": {"$regex": f"^auto-{RUN}"}})
