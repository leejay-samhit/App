# Iter149: unit test of core.errors handlers (unhandled 500/503 envelope, no stack trace) — no DB writes.
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from core import errors  # noqa: E402


async def _noop(*a, **k):
    return None


errors.record = _noop
app = FastAPI()
errors.install(app)


class Body(BaseModel):
    email: str
    password: str


@app.get("/boom")
async def boom():
    raise KeyError("password=hunter2 at /app/backend/server.py line 42")


@app.get("/dbdown")
async def dbdown():
    from pymongo.errors import ServerSelectionTimeoutError
    raise ServerSelectionTimeoutError("mongodb://user:pw@host:27017 timed out")


@app.post("/v")
async def v(b: Body):
    return {}


client = TestClient(app, raise_server_exceptions=False)


def test_unhandled_500_plain():
    r = client.get("/boom")
    assert r.status_code == 500
    b = r.json()
    assert b["success"] is False and b["error"]["code"] == "INTERNAL_ERROR"
    assert b["error"]["message"] == "Something went wrong. Please try again shortly."
    assert "hunter2" not in r.text and "KeyError" not in r.text and "/app/" not in r.text
    assert r.headers.get("X-Request-ID") == b["error"]["request_id"]


def test_transient_503():
    r = client.get("/dbdown")
    assert r.status_code == 503, r.text
    assert "mongodb" not in r.text and r.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_422_fields_only():
    r = client.post("/v", json={"email": "SECRET_EMAIL"})
    assert r.status_code == 422
    b = r.json()
    assert "password" in b["error"]["message"] and "SECRET_EMAIL" not in r.text
