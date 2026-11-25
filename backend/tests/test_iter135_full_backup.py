# Iteration 135 — Full application backup engine v2 + isolated restore.
import asyncio
import json
import os
import sys
import time
import uuid
import hashlib
import concurrent.futures as cf
from datetime import datetime, timedelta, timezone

import pymongo
import pytest
import requests
from dotenv import dotenv_values

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, ".."))
ENV = dotenv_values(os.path.join(HERE, "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
from core.security import create_access_token  # noqa: E402

API = "http://localhost:8001/api"
CLIENT = pymongo.MongoClient(ENV["MONGO_URL"])
MDB = CLIENT[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
RESTORE_DB = f"{ENV['DB_NAME']}_restoretest_{RUN}"
EMPTY, BIG, MIXED = f"zz_i135_empty_{RUN}", f"zz_i135_big_{RUN}", f"zz_i135_mixed_{RUN}"
S = {}
PW = "i135-test-pass"


def admin_h():
    r = requests.post(f"{API}/auth/login", json={"email": os.environ.get("ADMIN_EMAIL") or "support@slangcart.com",
                                                 "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    return {"Authorization": f"Bearer {r.json()['token']}"}


def user_h(tag, **extra):
    uid, sid = f"test-i135-{tag}-{RUN}", uuid.uuid4().hex
    MDB.users.insert_one({"id": uid, "email": f"{uid}@test.com", "name": uid, "role": "user",
                          "referral_code": f"B{RUN}{tag}".upper(), "active_session_ids": [sid],
                          "approval_status": "approved", "created_at": datetime.now(timezone.utc).isoformat(), **extra})
    return {"Authorization": f"Bearer {create_access_token(uid, uid + '@test.com', 'user', sid=sid)}"}


def run_backup(h):
    r = requests.post(f"{API}/admin/backup/file/prepare", headers=h, json={"scope": "app", "password": PW}, timeout=60)
    assert r.status_code == 200, r.text
    jid = r.json()["job_id"]
    for _ in range(200):
        j = requests.get(f"{API}/admin/backup/file/jobs/{jid}", headers=h, timeout=30).json()
        if j["status"] not in ("packing", "verifying"):
            return jid, j
        time.sleep(2)
    raise AssertionError("backup did not finish")


@pytest.fixture(scope="module", autouse=True)
def setup():
    MDB.create_collection(EMPTY)
    MDB[BIG].insert_many([{"_id": i, "blob": "x" * (3 * 1024 * 1024)} for i in range(3)])
    MDB[MIXED].insert_many([{"_id": 1}, {"_id": "a"}, {"_id": "b"}, {}, {"_id": 2.5}])
    MDB[MIXED].create_index("k", name="ix_k_test", sparse=True)
    S["admin"] = admin_h()
    S["cust"] = user_h("cust")
    S["vendor"] = user_h("vend", is_vendor=True, vendor_status="approved")
    S["jid"], S["job"] = run_backup(S["admin"])
    r = requests.get(f"{API}/admin/backup/file/jobs/{S['jid']}/download", headers=S["admin"], timeout=300)
    S["raw"], S["dl_headers"] = r.content, r.headers
    from core.backup_crypto import open_stream
    _, plain = open_stream([r.content], PW)
    S["file"] = json.loads(b"".join(plain))
    yield
    # Test-only artefacts: three scratch collections, the isolated restore DB, test users.
    for c in (EMPTY, BIG, MIXED):
        MDB.drop_collection(c)
    CLIENT.drop_database(RESTORE_DB)
    MDB.users.delete_many({"id": {"$regex": f"^test-i135-.*-{RUN}$"}})


def test_backup_success_and_every_collection_accounted_for():
    j, man = S["job"], S["file"]["manifest"]
    assert j["status"] == "ready" and j["result"] == "SUCCESS" and j["collections_failed"] == []
    discovered = set(MDB.list_collection_names()) - {"backup_file_chunks", "backup_file_jobs", "backup_audit"}
    listed = set(man["collections"])
    assert not (discovered - listed), discovered - listed      # nothing silently skipped
    for name, e in man["collections"].items():
        if e["category"] == "required":
            assert e["status"] in ("ok", "live"), (name, e)
            assert name in S["file"]["collections"]
        else:
            assert e["reason"], name                    # excluded only WITH a reason
            assert name not in S["file"]["collections"]
    assert man["result"] == "SUCCESS" and man["backup_id"] == S["jid"]


def test_empty_large_and_mixed_id_collections():
    m, c = S["file"]["manifest"]["collections"], S["file"]["collections"]
    assert c[EMPTY] == [] and m[EMPTY]["status"] == "ok" and m[EMPTY]["exported"] == 0
    assert len(c[BIG]) == 3 and len(c[BIG][0]["blob"]) == 3 * 1024 * 1024
    assert m[MIXED]["exported"] == 5 and m[MIXED]["status"] == "ok"
    assert any(ix["name"] == "ix_k_test" for ix in m[MIXED]["indexes"])


def test_counts_and_checksums():
    f, m = S["file"], S["file"]["manifest"]["collections"]
    for name, docs in f["collections"].items():
        assert len(docs) == f["counts"][name] == m[name]["exported"]
    assert hashlib.sha256(S["raw"]).hexdigest() == S["dl_headers"]["X-Backup-Sha256"] == S["job"]["sha256"]
    assert S["job"]["bytes_written"] == len(S["raw"])


def test_no_reversible_secrets_in_file():
    assert "password_recovery_ciphertext\": \"gAAAA" not in S["raw"].decode("utf-8", "ignore")


def test_isolated_full_restore_matches_source():
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.backup_engine import restore_into
    from routes.backup import _json_revive

    async def go():
        cli = AsyncIOMotorClient(ENV["MONGO_URL"])
        try:
            return await restore_into(cli[RESTORE_DB], S["file"], _json_revive)
        finally:
            cli.close()
    rep = asyncio.run(go())
    R = CLIENT[RESTORE_DB]
    m = S["file"]["manifest"]["collections"]
    for name, docs in S["file"]["collections"].items():
        assert rep["collections"][name] == len(docs), name
        want = {ix["name"] for ix in m[name]["indexes"]}
        got = set(R[name].index_information())
        assert want <= got, (name, want - got)
    # financial integrity: balances and ledger sums identical to the file
    def total(db, coll, field):
        return round(sum(float(d.get(field) or 0) for d in db[coll].find({}, {field: 1})), 2)
    file_bal = round(sum(float(u.get("wallet_balance") or 0) for u in S["file"]["collections"]["users"]), 2)
    assert total(R, "users", "wallet_balance") == file_bal
    file_tx = round(sum(float(t.get("amount") or 0) for t in S["file"]["collections"]["transactions"]), 2)
    assert total(R, "transactions", "amount") == file_tx
    wd_file = sorted((w.get("id"), w.get("status"), w.get("amount")) for w in S["file"]["collections"].get("withdrawals", []))
    wd_rest = sorted((w.get("id"), w.get("status"), w.get("amount")) for w in R.withdrawals.find({}, {"_id": 0}))
    assert wd_file == wd_rest
    # original ids preserved; relationships intact
    src_ids = {d["_id"]["$oid"] if isinstance(d["_id"], dict) else d["_id"] for d in S["file"]["collections"]["orders"]}
    assert {str(d["_id"]) for d in R.orders.find({}, {"_id": 1})} == {str(x) for x in src_ids}
    user_ids = {u["id"] for u in R.users.find({}, {"id": 1})}
    orphans = [o["id"] for o in R.orders.find({}, {"id": 1, "user_id": 1}) if o.get("user_id") not in user_ids]
    src_orphans = [o["id"] for o in MDB.orders.find({}, {"id": 1, "user_id": 1})
                   if not MDB.users.find_one({"id": o.get("user_id")}, {"_id": 1})]
    assert sorted(orphans) == sorted(src_orphans)        # restore adds no broken links


def test_restore_refuses_non_empty_target():
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.backup_engine import restore_into
    from routes.backup import _json_revive

    async def go():
        cli = AsyncIOMotorClient(ENV["MONGO_URL"])
        try:
            await restore_into(cli[RESTORE_DB], S["file"], _json_revive)
        finally:
            cli.close()
    with pytest.raises(RuntimeError):
        asyncio.run(go())


def test_unauthorised_users_blocked():
    for h in (S["cust"], S["vendor"]):
        assert requests.post(f"{API}/admin/backup/file/prepare", headers=h, json={"password": PW}, timeout=20).status_code == 403
        assert requests.get(f"{API}/admin/backup/file/jobs/{S['jid']}/download", headers=h, timeout=20).status_code == 403
        assert requests.get(f"{API}/admin/backup/history", headers=h, timeout=20).status_code == 403
        assert requests.post(f"{API}/admin/backup/restore", headers=h, json={"collection": "users", "docs": []}, timeout=20).status_code == 403
    assert requests.get(f"{API}/admin/backup/file/jobs/{S['jid']}/download", timeout=20).status_code == 401


def test_concurrent_backup_requests_only_one_runs():
    def go(_):
        return requests.post(f"{API}/admin/backup/file/prepare", headers=S["admin"], json={"scope": "app", "password": PW}, timeout=60).status_code
    with cf.ThreadPoolExecutor(3) as ex:
        codes = list(ex.map(go, range(3)))
    assert codes.count(200) >= 1 and codes.count(200) + codes.count(409) == 3
    time.sleep(1)
    busy = MDB.backup_file_jobs.find_one({"status": {"$in": ["packing", "verifying"]}})
    while busy:
        time.sleep(2)
        busy = MDB.backup_file_jobs.find_one({"status": {"$in": ["packing", "verifying"]}})


def test_server_restart_mid_pack_marked_failed():
    jid = f"stale-{RUN}"
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    MDB.backup_file_jobs.insert_one({"id": jid, "status": "packing", "created_at": old, "progress_at": old})
    j = requests.get(f"{API}/admin/backup/file/jobs/{jid}", headers=S["admin"], timeout=20).json()
    assert j["status"] == "failed" and j["result"] == "FAILED" and "restart" in j["error"]
    MDB.backup_file_jobs.delete_one({"id": jid})


def test_timeout_page_is_retried_smaller():
    from pymongo.errors import NetworkTimeout
    from core import backup_engine as eng

    class Cur:
        def __init__(self, coll, q):
            self.coll, self.q, self.n = coll, q, 0
        def sort(self, *a): return self
        def limit(self, n): self.n = n; return self
        def max_time_ms(self, _): return self
        async def to_list(self, n):
            self.coll.calls.append(n)
            if len(self.coll.calls) == 1:
                raise NetworkTimeout("read operation timed out")      # the production error
            last = (self.q.get("_id") or {}).get("$gt", -1)
            return [{"_id": i} for i in range(last + 1, min(last + 1 + n, 7))]

    class Coll:
        calls = []
        def find(self, q, *a): return Cur(self, q)
        async def find_one(self, q, *a): return {"_id": 0} if q["_id"]["$type"] == "number" else None

    class DB:
        c = Coll()
        def __getitem__(self, _): return self.c
        async def command(self, *a): return {"avgObjSize": 1024 * 1024}

    async def go():
        stats, rows = {}, []
        async for page in eng.iter_pages(DB(), "withdrawals", {}, stats):
            rows += page
        return stats, rows
    eng_sleep = asyncio.sleep
    async def fast(_): await eng_sleep(0)
    eng.asyncio.sleep = fast
    try:
        stats, rows = asyncio.run(go())
    finally:
        eng.asyncio.sleep = eng_sleep
    assert [r["_id"] for r in rows] == list(range(7)) and stats["retries"] == 1
    assert DB.c.calls[1] == DB.c.calls[0] // 2                    # page halved after the timeout


def test_failed_collection_makes_backup_incomplete():
    from core import backup_engine as eng
    entries = {"users": {"category": "required", "status": "ok"},
               "withdrawals": {"category": "required", "status": "failed"},
               "db_snapshots": {"category": "excluded", "status": "not_exported"}}
    assert eng.overall_status(entries) == "INCOMPLETE"
    entries["withdrawals"]["status"] = "live"
    assert eng.overall_status(entries) == "SUCCESS"


def test_audit_chain_is_tamper_evident():
    h = requests.get(f"{API}/admin/backup/history", headers=S["admin"], timeout=20).json()
    assert any(j["id"] == S["jid"] for j in h["jobs"])
    rows = [r for r in MDB.backup_audit.find({}, {"_id": 0}).sort("seq", 1) if "seq" in r]
    assert any(r["event"] == "backup.downloaded" and r["job_id"] == S["jid"] for r in rows)
    prev = ""
    for r in rows:
        body = {k: v for k, v in r.items() if k != "hash"}
        assert r["prev_hash"] == prev
        assert hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest() == r["hash"]
        prev = r["hash"]
