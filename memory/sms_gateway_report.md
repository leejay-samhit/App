# SMS Gateway integration — delivery report

**Provider:** Android SMS Gateway API (`sms-gateway-api-simpapp`)
**Documentation read:** <https://sms-gateway-api-simpapp.web.app/documentation> (full page, Nov 2026 revision)
**Scope:** development / testing only. Not enabled for customers; no production deployment performed.
**Date:** Jun 2027 cycle

---

## 1. Documentation review

Everything below is taken from the provider's own documentation. Nothing was invented.

| Item | Documented value |
|---|---|
| Base URL | `https://europe-west1-sms-gateway-api-simpapp.cloudfunctions.net` |
| Outgoing (V2, used) | `POST /api_v2_sms_send`, `Authorization: Bearer <key>` |
| Outgoing (V1, legacy) | `POST /api_sms_send`, `X-API-Key: <key>` — not used |
| Send body | `phoneNumber` (E.164, required), `message` (1–1600 chars, required), `serverWebhookUrl` (optional, HTTPS) |
| Send response | `{smsId, status:"queued", message, timestamp}` |
| Delivery webhook | **GET** to our URL: `?id=&status=&timestamp=` plus `error` on failure. Sent **once**, never retried |
| Delivery statuses | `sending`, `sent`, `delivered`, `failed`, `expired` (expired = phone offline 15 min) |
| Incoming webhook | **POST** JSON `{type:"incoming_sms", sender, message, timestamp}`; forwarding key sent as `X-API-Key` |
| Auto-reply | Responding `200 {"sms_text": "..."}` makes the gateway phone send that text back; empty 200 = no reply |
| Error codes | 400 bad request · 401 bad key/trial expired · 402 no subscription · 404 no active device · 405 wrong method · 500 FCM/internal · 503 device token expired |
| Rate limits | Free trial (all features) / PRO monthly-yearly "unlimited API calls"; **actual SMS delivery is limited by the SIM's carrier plan**, not the API |
| Device requirements | App installed, signed in, active SIM, internet, app running |

**Capabilities the provider does NOT offer** (so they are not implemented and not promised):
no device-health or "is the phone online" query, no message-history API, no delivery-report
retry, no subscription-status API, no per-number sender ID, no inbound delivery receipts.
Gateway availability can therefore only be *inferred* from observed traffic (see §7).

## 2. API integration mapping

| Provider contract | Slangcart implementation |
|---|---|
| `POST /api_v2_sms_send` | `core/sms_gateway.send_sms()` — Bearer auth, E.164 conversion, 1–1600 char guard, optional `serverWebhookUrl` |
| Send response | stored in `sms_gateway_messages` as `queued`; never treated as delivery |
| Delivery GET callback | `GET /api/v1/sms-gateway/status` — validates `status` against the documented set, upserts by `smsId` (idempotent because the callback is one-shot) |
| Incoming POST forward | `POST /api/v1/sms-gateway/incoming` — `X-API-Key` compared in constant time, 9-step validation, replay-proof |
| Auto-reply | deliberately **empty** for `SC LOGIN` messages; optional confirmation reply behind an admin switch |
| Error codes | mapped 1:1 in `PROVIDER_ERRORS` to admin-readable text; surfaced in Admin → SMS Gateway |

## 3. Endpoints implemented

Customer (authenticated):

- `POST /api/me/mobile/sms-verify/start` → `{challenge_id, send_to, message, expires_at}`
- `GET  /api/me/mobile/sms-verify/state` → `pending | verified | expired | cancelled | conflict | superseded`
- `POST /api/me/mobile/sms-verify/cancel`
- `GET  /api/verification/methods` → availability + policy for WhatsApp and SMS, independently

Gateway phone:

- `POST /api/v1/sms-gateway/incoming` (X-API-Key)
- `GET  /api/v1/sms-gateway/status`

Admin (super_admin only):

- `GET /api/admin/sms-gateway/config`, `PATCH /api/admin/sms-gateway/config`
- `POST /api/admin/sms-gateway/test-send`, `GET /api/admin/sms-gateway/log`

## 4. Verification workflow (as built)

1. Customer types their number in the app.
2. Backend mints `secrets.token_urlsafe(9)`, stores **only** an HMAC-SHA256 hash of it (server pepper), with user id, number, created/expiry time, status and attempt count.
3. The reply tells the app the gateway SIM number and the exact text; the plaintext challenge is returned once, to that authenticated owner.
4. The app opens the handset's SMS composer prefilled with `SC LOGIN <challenge>`.
5. The customer presses Send themselves.
6. The gateway phone receives it and forwards it to our webhook.
7. The backend checks: webhook key → event type → sender normalisation → message shape → challenge hash → expiry → unused → duplicate fingerprint → timestamp window.
8. On success it atomically claims the challenge and writes `phone`, `phone_verified`, `phone_verified_method="sms_gateway"` on the **same account id** (wallet, orders, KYC, chat untouched), plus an audit-log row.
9. The app's poll reads the verified state from the backend.

Opening the composer, tapping Send, or any client-side claim can never mark a number verified.

## 5. Database schema and indexes

| Collection | Purpose | Indexes |
|---|---|---|
| `sms_gateway_challenges` | one row per verification attempt; `challenge_hash` only | `(mobile, challenge_hash)`, `(user_id, created_at desc)` |
| `sms_gateway_events` | fingerprint of every forwarded SMS — the replay guard | **unique** `event_id`, `received_at` |
| `sms_gateway_messages` | outgoing SMS and their delivery states | **unique** `sms_id` |
| `sms_gateway_log` | redacted provider events (kind, HTTP status, code, time) | `at` |
| `settings` (`id: "sms_gateway"`) | enable flag, SIM number, policy, auto-reply, counters, last-seen timestamps | existing |

No existing collection was altered, nothing was migrated, nothing was deleted. Rollback = turn
the feature off in the admin panel; the collections can be dropped independently of business data.

## 6. Environment configuration

Backend only (never in the Expo app, bundle or APK):

- `SMS_GATEWAY_API_KEY` — outgoing Bearer key from the Android app
- `SMS_GATEWAY_INCOMING_KEY` — forwarding secret, typed identically into *Incoming SMS Forwarding*
- `SMS_CHALLENGE_PEPPER` — hashes challenges at rest

Webhook URLs are derived from the environment (`EXPO_BACKEND_URL` / `APP_URL`), never hardcoded,
so preview and production each show their own address in the admin panel.

## 7. Admin settings (Admin → More → SMS gateway)

Enable/disable · gateway SIM number · when to offer SMS (fallback vs always) · optional
confirmation reply · API-key present (boolean only, the key is never echoed) · forwarding-secret
present · both webhook URLs with copy buttons · verified / waiting / rejected-SMS / bad-webhook
counters · last forwarded SMS · last customer verified · last outgoing result code · WhatsApp
(OTPly) availability · a setup checklist · and a configuration test that states plainly that a
`queued` SMS is neither delivery nor customer verification.

## 8. OTPly and SMS gateway coexistence

| Mode | Behaviour |
|---|---|
| OTPly on, SMS off | WhatsApp code only |
| OTPly off, SMS on | customer-originated SMS verification only |
| Both on | WhatsApp primary; SMS offered per policy (`fallback` = only when WhatsApp cannot be used or has failed; `always` = side by side) |
| Both off | no verification offered; verification-dependent actions stay locked — nothing is bypassed |

Separate secrets, collections, rate-limit buckets and evidence. `phone_verified_method` records
which mechanism proved the number; a WhatsApp success never satisfies the SMS requirement or
vice versa.

## 9. Error handling

Documented provider codes are classified (`unauthorized`, `subscription_required`,
`no_active_device`, `device_token_expired`, `provider_error`, `provider_timeout`,
`provider_unreachable`) and shown to the admin with the action to take. Timeouts are bounded at
20 s. Nothing is retried automatically for outgoing sends, because a blind retry on a `queued`
SMS can double-send. Webhook failures increment visible counters instead of being swallowed.

## 10. Test results (automated, `backend/tests/test_iter127_sms_gateway.py` — 21/21 passing)

Correct SMS verifies · wrong sender rejected · wrong challenge rejected · expired rejected ·
reused challenge rejected · byte-identical duplicate webhook is a no-op · wrong/missing/near-miss
`X-API-Key` → 401 · missing `sender`/`message`/`timestamp` → 400 · wrong event type → 400 ·
seconds-instead-of-milliseconds timestamp → 400 · out-of-window timestamp → 400 · unrelated SMS
ignored with no auto-reply · customer cancel closes the challenge and a late SMS does nothing ·
number already on another account refused up front (409) · repeated starts rate-limited (429) ·
gateway disabled → 503 and nothing offered to customers · enabling without a SIM number refused ·
delivery-status callback idempotent and validated · admin endpoints closed to customers ·
challenge plaintext never stored · admin responses carry no secret · hashes never leave the server.

End-to-end through the real UI (screenshotted): challenge issued → composer text shown →
forwarded SMS accepted → card flipped to "Verified" → header showed the number as VERIFIED →
account id, wallet (₹287,525.91) and transaction count (2,827) unchanged.

## 11. Physical gateway device test evidence — **NOT DONE**

Everything above was exercised against our own webhook with the real forwarding secret. The
following need the physical Android phone with a live SIM and cannot be reported as tested:

- a real `POST /api_v2_sms_send` (API key, subscription, `404 no active device`, `503 token expired`)
- a real customer handset sending the SMS over the mobile network
- real `sending/sent/delivered/failed/expired` callbacks
- gateway offline, internet lost, SIM removed, app killed, subscription expired
- missing delivery callback behaviour in the wild

## 12. Google Play permission assessment

No new Android permissions are required. The app opens the system SMS composer through an
`sms:` link, which needs no permission and does not read, send or intercept SMS. Slangcart never
requests `SEND_SMS`, `READ_SMS` or `RECEIVE_SMS`, so Play's restricted SMS-permission
declaration does not apply. The gateway phone runs the provider's own app, which is outside
Slangcart's manifest.

## 13. Government / regulatory applicability (India)

The customer sends a person-to-person SMS from their own handset to our SIM, and the SIM's
operator charges them at their normal rate — this is not bulk/commercial A2P messaging, so DLT
template registration and sender-ID rules are not triggered for the incoming direction. The
**outgoing** direction (`api_v2_sms_send`) sends from an ordinary retail SIM: it must stay
limited to operational test messages, and it must not be used for marketing or for bulk OTP
traffic, which TRAI's commercial-communication rules would place on a registered DLT route.
This is an assessment, not legal advice; confirm with the SIM's operator before any production use.

## 14. Known limitations

1. Not validated against the physical gateway device (§11) — treat the outgoing path as untested.
2. The provider exposes no health API, so "is the gateway online" can only be inferred from the
   last forwarded SMS; a sleeping phone looks identical to a quiet day.
3. The delivery callback is one-shot and unauthenticated by the provider's design; we store it
   idempotently but cannot prove its origin, so it is treated as informational only.
4. `queued` never means delivered, and the carrier may still drop the message.
5. Incoming SMS costs the customer whatever their operator charges; a one-rupee SMS is a real
   barrier for some customers, which is why WhatsApp stays primary.
6. React Native Web cannot open a composer; the web UI shows the number and text to send by hand.
7. Carrier-level delivery of our confirmation reply (if switched on) is not guaranteed.
8. The feature is shipped **disabled** with no SIM number saved; nothing changes for customers
   until an admin completes the checklist.
