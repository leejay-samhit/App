# Direct Firebase (FCM HTTP v1) — implementation report (preview only, NOT deployed)

## Firebase validation (preview, live call to Google)
- Secret FIREBASE_SERVICE_ACCOUNT_JSON: project_id `slangcart` = google-services.json `slangcart` (number 944605701670) ✅
- Service-account auth (OAuth token for firebase.messaging) ✅
- FCM API enabled + send permission: validate_only send reached FCM and returned INVALID_ARGUMENT for a dummy token
  (expected; wrong permission would be PERMISSION_DENIED) ✅
- Guard: a key from any other project (e.g. slangcart-8eb8f) disables direct sending and keeps the relay.

## Changed files
- NEW backend/core/fcm.py — FCM HTTP v1 client (google-auth + httpx, already installed), retry 429/5xx with Retry-After, token-error classification, project guard.
- backend/routes/push.py — register-push also stores the raw token in `push_tokens` (backend-only; relay registration unchanged);
  send_push: same prefs / idempotency / channels, then direct FCM for users with a stored token, relay for the rest;
  invalid tokens (UNREGISTERED, SENDER_ID_MISMATCH, token INVALID_ARGUMENT) soft-disabled (status=invalid), never deleted;
  push_log records transport, tokens, accepted, rejected, reasons (fingerprints only); new GET /api/admin/push/fcm-health, POST /api/admin/push/fcm-validate.
- backend/server.py — indexes on push_tokens.  backend/routes/backup.py — push_tokens excluded from backup files.
- Tests: NEW tests/test_iter137_fcm_direct.py; stale v2-channel expectations updated in test_iter83 / test_iteration13.
- No frontend, google-services.json, channel, auth, payment, wallet, order or chat logic changes.

## Important behaviour
- Existing phones' tokens were never stored by the server (the relay owned them). Each phone is captured the next time the
  app opens (the app re-registers on every launch). Until then those users keep getting notifications via the relay.
- "Accepted" = Firebase took the message. Device delivery is only counted from phone receipts (device_confirmed).

## Not verifiable here
- Real delivery to customer / vendor / delivery partner / chat phones, foreground/background display: preview has no
  registered phone token (push_tokens = 0). Must be checked on the live app after approval using Admin → Push test and fcm-health.

## Rollback
- Remove/blank FIREBASE_SERVICE_ACCOUNT_JSON (or set FIREBASE_EXPECTED_PROJECT_ID to anything else) and redeploy:
  send_push falls back to the relay for everyone. Code rollback: revert the files above; push_tokens can stay (unused).
