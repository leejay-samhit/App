# Iteration 131 — admin provider switches and the locked state (Priority 5).
import os
import uuid

import pymongo
import pytest
import requests
from dotenv import dotenv_values

ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
API = "http://localhost:8001/api"
MDB = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
RUN = uuid.uuid4().hex[:6]
S = {}


def hdr(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(scope="module", autouse=True)
def setup():
    r = requests.post(f"{API}/auth/login",
                      json={"email": os.environ.get("ADMIN_EMAIL", ENV.get("ADMIN_EMAIL") or "support@slangcart.com"), "password": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    assert r.status_code == 200, r.text
    S["admin"] = r.json()["token"]
    before = requests.get(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]), timeout=30).json()
    S["restore"] = {k: before[k] for k in ("enabled", "sim_number", "policy", "auto_reply",
                                           "otply_enabled", "require_both")}
    yield
    requests.patch(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]),
                   json=S["restore"], timeout=30)


def patch(**body):
    r = requests.patch(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]), json=body, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()


def test_1_otply_on_sms_off_is_the_default_shape():
    patch(otply_enabled=True, enabled=False)
    m = requests.get(f"{API}/verification/methods", timeout=30).json()
    assert m["whatsapp_otp"]["available"] is True
    assert m["sms_gateway"]["available"] is False
    assert m["locked"] is False
    r = requests.post(f"{API}/auth/otp/send", json={"mobile": "9" + RUN.ljust(9, "7")[:9]}, timeout=30)
    assert r.status_code != 503, r.text          # provider reachable, not blocked by the switch


def test_2_otply_off_stops_whatsapp_requests():
    patch(otply_enabled=False, enabled=False)
    m = requests.get(f"{API}/verification/methods", timeout=30).json()
    assert m["whatsapp_otp"]["available"] is False
    assert m["whatsapp_otp"]["configured"] is True, "the key is still on the server"
    assert m["whatsapp_otp"]["enabled"] is False
    r = requests.post(f"{API}/auth/otp/send", json={"mobile": "9000000011"}, timeout=30)
    assert r.status_code == 503, r.text


def test_3_both_off_locks_verification_with_a_clear_message():
    patch(otply_enabled=False, enabled=False)
    m = requests.get(f"{API}/verification/methods", timeout=30).json()
    assert m["locked"] is True
    assert "keep shopping" in (m["locked_message"] or "").lower()
    r = requests.post(f"{API}/auth/otp/send", json={"mobile": "9000000012"}, timeout=30)
    assert r.status_code == 503
    assert "keep shopping" in r.json()["detail"].lower()


def test_4_otply_off_with_sms_on_points_at_the_sms_route():
    patch(sim_number="9000000001", enabled=True, otply_enabled=False)
    m = requests.get(f"{API}/verification/methods", timeout=30).json()
    assert m["locked"] is False and m["sms_gateway"]["available"] is True
    r = requests.post(f"{API}/auth/otp/send", json={"mobile": "9000000013"}, timeout=30)
    assert r.status_code == 503
    assert "verify by sms" in r.json()["detail"].lower()


def test_5_dual_policy_is_recorded_and_visible():
    patch(require_both=True)
    m = requests.get(f"{API}/verification/methods", timeout=30).json()
    assert m["require_both"] is True
    cfg = requests.get(f"{API}/admin/sms-gateway/config", headers=hdr(S["admin"]), timeout=30).json()
    assert cfg["require_both"] is True and cfg["otply_enabled"] is False
    # and the admin view still never echoes a secret
    assert "api_key_set" in cfg and (os.environ.get("SMS_GATEWAY_API_KEY") or "zz") not in str(cfg)


def test_6_switches_are_admin_only():
    r = requests.patch(f"{API}/admin/sms-gateway/config", json={"otply_enabled": True}, timeout=30)
    assert r.status_code in (401, 403)
