"""Direct Firebase Cloud Messaging (HTTP v1) transport for routes/push.send_push.

Credentials: FIREBASE_SERVICE_ACCOUNT_JSON (backend-only secret). Nothing from
it — private key, OAuth token — is ever logged or returned; device tokens are
only ever shown as fingerprints.

Project guard: the phones registered their tokens with the Firebase project in
the Android app's google-services.json ("slangcart"). A service account from
any other project would be refused for every one of them (SENDER_ID_MISMATCH),
so the client refuses to initialise unless project_id matches
FIREBASE_EXPECTED_PROJECT_ID (default "slangcart") and push keeps using the
existing relay.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
from typing import Any, Dict, Optional

import httpx

log = logging.getLogger("fcm")
SCOPES = ["https://www.googleapis.com/auth/firebase.messaging"]
RETRY_STATUS = {429, 500, 502, 503, 504}
#: FCM error codes that mean THIS TOKEN can never receive again.
INVALID_TOKEN_ERRORS = {"UNREGISTERED", "SENDER_ID_MISMATCH"}
EXPECTED_PROJECT = os.environ.get("FIREBASE_EXPECTED_PROJECT_ID", "slangcart")


class FCMError(Exception):
    def __init__(self, status: int, body: Dict[str, Any]):
        err = (body or {}).get("error") or {}
        self.status = status
        self.status_name = err.get("status")
        self.message = str(err.get("message") or "")[:200]
        self.fcm_error = next((d.get("errorCode") for d in err.get("details") or []
                               if str(d.get("@type", "")).endswith("FcmError")), None)
        bad_field = any(str(d.get("@type", "")).endswith("BadRequest") for d in err.get("details") or [])
        # INVALID_ARGUMENT is a dead token only when FCM blames the token itself.
        self.token_invalid = self.fcm_error in INVALID_TOKEN_ERRORS or (
            self.fcm_error == "INVALID_ARGUMENT" and not bad_field)
        super().__init__(f"FCM {status} {self.fcm_error or self.status_name}")

    @property
    def reason(self) -> str:
        return self.fcm_error or self.status_name or f"http_{self.status}"


class FCMClient:
    def __init__(self, info: Dict[str, Any]):
        from google.oauth2 import service_account
        self.project_id = info["project_id"]
        self.credentials = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
        self._lock = asyncio.Lock()
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0))

    async def _access_token(self) -> str:
        from google.auth.transport.requests import Request
        async with self._lock:
            if not self.credentials.valid:
                await asyncio.to_thread(self.credentials.refresh, Request())   # blocking call
            return self.credentials.token

    async def send(self, token: str, title: str, body: str, data: Dict[str, Any],
                   channel_id: str, sound: str, validate_only: bool = False) -> Dict[str, Any]:
        payload = {
            "validate_only": validate_only,
            "message": {
                "token": token,
                "notification": {"title": title[:200], "body": body[:1000]},
                "data": {k: str(v) for k, v in data.items() if v is not None},
                "android": {"priority": "HIGH",
                            # Small status-bar icon = the white Slangcart mark the expo-notifications
                            # plugin bakes into the APK as @drawable/notification_icon; without it
                            # Android masks the full-colour launcher icon into a blank square.
                            "notification": {"channel_id": channel_id, "sound": sound,
                                             "icon": "notification_icon", "color": "#143D2E"}},
            },
        }
        url = f"https://fcm.googleapis.com/v1/projects/{self.project_id}/messages:send"
        for attempt in range(4):
            try:
                r = await self.http.post(url, json=payload, headers={
                    "Authorization": f"Bearer {await self._access_token()}"})
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise FCMError(0, {"error": {"status": "NETWORK", "message": type(e).__name__}})
                await asyncio.sleep(2 ** attempt + random.random())
                continue
            if r.is_success:
                return r.json()
            try:
                err_body = r.json()
            except ValueError:
                err_body = {"error": {"message": r.text[:200]}}
            err = FCMError(r.status_code, err_body)
            if err.token_invalid or r.status_code not in RETRY_STATUS or attempt == 3:
                raise err
            try:
                delay = float(r.headers.get("retry-after") or 0) or 2 ** attempt
            except ValueError:
                delay = 2 ** attempt
            await asyncio.sleep(min(delay, 30) + random.random())
        raise RuntimeError("unreachable")


_client: Optional[FCMClient] = None
_state: Dict[str, Any] = {"configured": False, "project_ok": False, "project_id": None, "error": None}


def get_client() -> Optional[FCMClient]:
    """The FCM client, or None when not configured / wrong project (cached)."""
    global _client
    if _client is not None or _state.get("checked"):
        return _client
    _state["checked"] = True
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON") or ""
    if not raw.strip():
        _state["error"] = "FIREBASE_SERVICE_ACCOUNT_JSON is not set"
        return None
    try:
        info = json.loads(raw)
    except ValueError:
        _state["error"] = "FIREBASE_SERVICE_ACCOUNT_JSON is not valid JSON"
        return None
    _state.update(configured=True, project_id=info.get("project_id"))
    if info.get("type") != "service_account" or not info.get("private_key") or not info.get("client_email"):
        _state["error"] = "not a complete service-account file"
        return None
    if info.get("project_id") != EXPECTED_PROJECT:
        _state["error"] = (f"service account is for project '{info.get('project_id')}' but the app's "
                           f"phones are registered with '{EXPECTED_PROJECT}' — direct sending disabled")
        log.warning("FCM disabled: %s", _state["error"])
        return None
    try:
        _client = FCMClient(info)
    except Exception as e:
        _state["error"] = f"credential load failed: {type(e).__name__}"
        return None
    _state.update(project_ok=True, error=None)
    return _client


def status() -> Dict[str, Any]:
    get_client()
    return {k: v for k, v in _state.items() if k != "checked"} | {"expected_project_id": EXPECTED_PROJECT}
