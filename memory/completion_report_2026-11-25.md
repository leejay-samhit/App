# Slangcart — completion report, 25 Nov 2026 round 2

Development environment only. Nothing deployed; no production data touched.
Companion documents: `bug_tracker.md`, `sms_gateway_report.md`.

Statuses: VERIFIED WORKING · IMPLEMENTED BUT NOT PHYSICALLY TESTED ·
PARTIALLY IMPLEMENTED · MISSING · FAILED · POLICY RISK ·
EXTERNAL PROVIDER CONFIGURATION REQUIRED · LEGAL REVIEW REQUIRED.

---

## 1. BUG-001 — Backup download — **IMPLEMENTED BUT NOT PHYSICALLY TESTED**

Fixed and evidenced last round (`bug_tracker.md`). Unchanged this round.
Server-side pack, checksum, cancel, retry and restore round-trip are VERIFIED WORKING
(`tests/test_iter126_backup_pack.py`, 7/7). The physical-device matrix requested here —
large download on a handset, interruption, retry, cancel, insufficient storage, checksum,
restore round-trip from a phone — **cannot be run from this environment**; it needs the Android
build. Code is in place for all of it: 3 attempts with backoff, `Content-Length` comparison,
short files deleted rather than reported as saved, `X-Backup-Sha256` returned.
*Remaining:* run the matrix on a device after the next build.

## 2. BUG-002 — Push notifications — **EXTERNAL PROVIDER CONFIGURATION REQUIRED**

**Important correction to the brief.** The brief names Firebase project `slangcart-8eb8`.
The app's actual `frontend/google-services.json` is:

| Field | Value |
|---|---|
| `project_id` | **`slangcart`** |
| `project_number` (FCM sender) | **`944605701670`** |
| Android package | `com.slangcart.app` |
| App id | `1:944605701670:android:7eacfd08b8dbb46da328e7` |

Any FCM V1 service-account key configured for a *different* project (e.g. one named
`slangcart-8eb8…`) will be accepted by the relay and then silently fail at Firebase — exactly the
symptom reported. **The service account must belong to project `slangcart`, sender
`944605701670`.**

I cannot inspect or set the relay's credential: `EMERGENT_PUSH_KEY` is injected by the platform
at publish time and the relay's Firebase configuration sits outside this codebase. No key was
requested or printed. *Action required:* supply/point the relay at the FCM V1 service account
for project `slangcart`, then re-run the device matrix.

Our side, this round: device receipts (`POST /api/push/receipt` → `device_received`,
`displayed`, `opened`), idempotency suppression, retry with backoff, dead-letter queue, and the
"Reached a real phone" panel in Admin → Push diagnostics — all VERIFIED WORKING in
`tests/test_iter129_push_reliability.py` (6/6) and visible on screen. Diagnostics distinguishes
event generated → relay accepted → device received → displayed → opened. **`fcm_accepted` is
deliberately absent: the relay does not expose a Firebase-side acknowledgement, and inventing one
would be the same false confidence this bug is made of.** Relay acceptance is never shown as
delivery.
*Remaining:* foreground / background / killed, permission granted & denied, token refresh,
multiple devices, invalid token, network interruption, chat, vendor order and tap-destination —
all need the handset.

## 3. BUG-003 — Verify an existing saved number — **VERIFIED WORKING (fixed)**

- **File / function:** `backend/routes/otp_auth.py` → `change_mobile_send`, `change_mobile_verify`;
  `frontend/app/change-mobile.tsx`.
- **Previous behaviour:** `POST /api/me/mobile/change/send-otp` with your own number → HTTP 400
  *"That is already your registered number."* An account whose number was never proven was stuck
  at NOT VERIFIED for good.
- **Root cause:** the endpoint treated "same number" as a user error, because it was written for
  *changing* a number only. No verification path existed for a number you already hold.
- **Correction:** the same number is now accepted and returns `purpose: "verify"`; only an
  *already verified* number is refused ("This number is already verified on your account").
  On success the number is unchanged, `phone_verified: true` and
  `phone_verified_method: "whatsapp_otp"` are set on the **same account id**, and
  `phone_changed_at` is not written (a verification is not a change). The clash check now blocks
  only a **verified** holder, so one stranger's typo can no longer lock your number away; an
  unverified claim is released with a trail (see BUG-004). The screen shows NOT VERIFIED on the
  registered number plus a "Verify this number instead of changing it" action.
- **Tests:** `tests/test_iter130_bug003_bug004.py::test_B3_01..04` — verify own number, polite
  refusal when already verified, another account's verified number refused at both send and
  verify, wrong code / expired code / attempt-limit all rejected without verifying.
- **Result:** 11/11 pass; UI confirmed by screenshot (registered number, NOT VERIFIED badge,
  verify action, "Send code to verify this number").
- **Remaining:** the WhatsApp message itself is OTPly's leg and is unchanged.

## 4. BUG-004 — OTP login verification-state inconsistency — **VERIFIED WORKING (fixed)**

- **File / function:** `backend/routes/otp_auth.py` → `verify_login_otp`, new
  `_release_unverified_claim()`, `change_mobile_verify`.
- **Previous behaviour:** an unverified number typed at signup was cleared from the original
  account the moment anyone proved that number by OTP — no notice, no record of what it had been.
- **Root cause:** the release branch wrote `phone: ""` and a terse reason and moved on; the
  affected account learned about it only by noticing.
- **Correction:** a single helper now performs the release, and it always: keeps the old number in
  `phone_released_number`, stores `phone_released_reason: "claimed_by_verified_owner"` and the
  time, writes an in-app notification to that account explaining what happened and what to do, and
  writes an audit row. It only ever matches `phone_verified != true`, so a **verified** number can
  never be taken. It runs **before** the new holder's write, so the unique index never sees two
  holders — the ordering is the atomicity guarantee, with the index as the backstop. Existing
  accounts resolve to their own record (`created: false`), new numbers create exactly one account,
  and a replayed code cannot create a second.
- **Tests:** `test_B4_01..07` — existing verified account resolves to itself; release is recorded,
  notified and audited while email/wallet/KYC stay put; verified numbers are never released;
  claim-back during self-verification is atomic; blocked holder gets a clear 403 instead of a
  takeover; concurrent requests keep one live code; new signup creates one account and the code
  cannot be replayed.
- **Result:** 11/11 pass, wallet and transaction totals asserted unchanged by the fixture.
- **Remaining:** "approved account recovery" for a *verified* number someone has genuinely lost
  is still a support-desk process, not a self-service flow.

## 5. OTPly — **VERIFIED WORKING (code) / NOT PHYSICALLY TESTED (delivery)**

Inspected `core/otply.py` and confirmed in code: Bearer auth with a backend-only key, Indian
normalisation to a bare 10 digits, six-digit code, HMAC-SHA256 hash with per-row salt (never
plaintext), 5-minute expiry, resend cooldown (429 with seconds remaining), per-mobile and per-IP
rate limits, max verify attempts then forced re-request, single use (row deleted on success),
provider errors mapped to user-safe text, and delivery attempted **before** the cooldown is
claimed so a failed send does not lock the customer out. Existing-account behaviour and duplicate
suppression are covered by the BUG-004 tests. Insufficient-credit and provider-outage paths are
mapped but have not been seen live.
*Remaining:* real WhatsApp delivery, credit exhaustion and provider outage need the live account.

## 6. SMS gateway — **IMPLEMENTED BUT NOT PHYSICALLY TESTED**

Implementation and 21 automated tests preserved and re-run green. Every step of the documented
flow was re-read against the code. The feature remains **off with no SIM number saved**, as
required. The admin checklist already covers: API key present, forwarding secret present,
challenge pepper (both keys are checked as "set", never echoed), gateway SIM number, both webhook
URLs with copy buttons, gateway-on switch, last forwarded SMS, last verified customer, last
outgoing result code, verified/waiting/rejected/bad-webhook counters.
**Not done — and not simulated:** real customer-originated SMS, real outgoing transmission,
gateway reception, delayed or missing webhook, gateway offline, customer offline, network
interruption, SIM removal/replacement and backend restart mid-verification. The automated suite
exercises our webhook with the real secret; that is **not** carrier proof and is not presented as
such.

## 7. SIM binding — **MISSING (removed earlier by your instruction)**

Honest finding: there is **no SIM binding implementation to test**. `SubscriptionManager` /
`TelephonyManager` appear nowhere in the app, no SIM route exists in the backend, and the only
traces are historical data (`sim_audit` 3,118 rows, `sim_challenges` 292, `sim_bindings` 1) plus
three disabled test files from the version that was removed at your request ("remove active
Truecaller/SIM-binding functionality"). When this came up again you replied "Skip, will update it
later", so nothing was rebuilt. The twelve scenarios in your brief cannot be tested against code
that does not exist, and I will not report them as passed. Historical rows were left untouched.
*Decision needed:* rebuild SIM binding (see §8), or leave it out.

## 8. One-tap SIM verification (Priority 4) — **EXTERNAL PROVIDER CONFIGURATION REQUIRED**

Researched, not invented. The compliant mechanism in India is **Silent Network Authentication
(SNA)**, also called header enrichment or Mobile Number Verify: the handset makes a request over
the **cellular data** interface, the operator reads the MSISDN from its own header, and the
provider returns a signed verdict to the backend. No SMS, no restricted permission, no user tap.
Jio, Airtel and Vi are covered through the GSMA Open Gateway / CAMARA federation. Providers with
public Indian coverage: **IPification, Bureau, OTPless, mTalkz**; Firebase also has a phone-number
verification preview.

Practical limits, from the same sources: it needs an active mobile-data session (fails on Wi-Fi
only or weak signal), so a fallback is mandatory; pricing is per verification and quoted
privately; dual-SIM resolves to the data SIM, not a chosen slot; eSIM support varies by operator.

**Nothing was implemented**, because no provider account, SDK or credentials exist for Slangcart —
and SNA needs a native SDK, which cannot be added without a development build. The customer-
confirmed SMS Intent therefore stays as the fallback, honestly presented: the screen tells the
customer they must press Send, and shows no fake background animation. **No `SEND_SMS`,
`READ_SMS`, `RECEIVE_SMS` or Accessibility workaround was added, and none will be.**
*Action required:* choose a provider and obtain credentials; I will then prepare the integration
through the standard playbook route.

## 9. Admin provider controls & dual verification — **VERIFIED WORKING**

New this round (`core/sms_gateway.py`, `routes/sms_gateway.py`, `routes/otp_auth.py`,
`frontend/app/admin/sms-gateway.tsx`), with no duplicate APIs or fields — the existing
`sms_gateway` settings document and admin endpoint were extended:

| Mode | Behaviour (tested) |
|---|---|
| OTPly ON, SMS OFF | WhatsApp codes work; SMS not offered |
| OTPly OFF, SMS ON | every WhatsApp request → 503 "verify by SMS instead"; SMS offered |
| OTPly OFF, SMS OFF | `locked: true`, customer told "you can keep shopping — try again later"; no provider is called |
| Require both | recorded and reported to the app; cannot be switched on until the SMS gateway is actually available |

`GET /api/verification/methods` now reports `configured` vs `enabled` separately for WhatsApp, so
a disabled provider is never shown as usable and an unconfigured one is never shown as enabled.
Secrets are still reported only as "set". Tests: `tests/test_iter131_provider_switches.py` (6/6).
**Dual enforcement is deliberately not wired into chat access yet** — with no SIM-possession
provider (§8), enabling it today would lock communication behind an SMS the customer pays for.
The policy flag, the per-method evidence fields (`phone_verified_method`, the SMS gateway's own
challenge records) and the admin switch are in place for the day a provider exists.

## 10. Google Play permissions — **VERIFIED WORKING, one hardening applied**

Declared in `app.json`: CAMERA, READ_MEDIA_IMAGES, ACCESS_COARSE/FINE/BACKGROUND_LOCATION,
FOREGROUND_SERVICE(+_LOCATION), USE_BIOMETRIC, USE_FINGERPRINT, POST_NOTIFICATIONS.
Dependency-merged: INTERNET, ACCESS_NETWORK_STATE, VIBRATE, RECEIVE_BOOT_COMPLETED,
READ/WRITE_EXTERNAL_STORAGE (legacy image picker), and **RECORD_AUDIO from `expo-camera`**.

- **No `SEND_SMS`, `READ_SMS`, `RECEIVE_SMS`, `READ_PHONE_STATE`, `READ_CALL_LOG` or any other
  telephony permission** anywhere — not in `app.json`, not in any dependency manifest, not in code.
- `src/sms-utr.android.ts.disabled` mentions READ_SMS in a comment; the `.disabled` extension means
  Metro never bundles it. Left as-is, flagged here; delete it if you prefer zero ambiguity.
- **Hardening applied:** `RECORD_AUDIO` is now in `android.blockedPermissions`. Slangcart only
  scans barcodes and never records, and a shopping app requesting the microphone is a review
  question with no good answer.
- SMS is initiated only through the system composer (`sms:` intent) — the customer presses Send;
  no silent transmission, no hidden API, no Accessibility service. SIM *selection* is currently not
  implemented at all (§7), so no telephony API is touched.
- No IMEI / IMSI / ICCID is collected anywhere.
- I have **not** built a release AAB, so this is a source + merged-dependency report, not a
  signed-bundle report. Confirm against the real APK/AAB permission list after the next build, and
  keep the Play Data safety form in step with location, camera, photos and notifications.

## 11. Indian DoT applicability — **LEGAL REVIEW REQUIRED**

From the official source and reporting (`dot.gov.in` circulars of 28 Nov 2025 and Oct 2026):
the direction requires app-based communication services that use Indian mobile numbers for
identification to keep the app bound to the registered, active SIM, with presence checks at least
every 24 hours; compliance date **31 Dec 2026**, enforcement from **1 Jan 2027**. It was issued to
eight named platforms (WhatsApp, Telegram, Signal, Arattai, Snapchat, ShareChat, JioChat, Josh).
The underlying Telecom (Telecom Cyber Security) Rules, 2024 define a **Telecommunication
Identifier User Entity** — any entity using telecom identifiers to identify or serve customers —
which is a framework capable of reaching further than those eight.

Assessment: Slangcart is a marketplace whose chat is a feature *inside* commerce, not a
communication service in its own right, and it is not named in the direction — so the SIM-binding
obligation does not clearly attach today. It is equally not clearly exempt: mobile numbers are
used to identify customers, and in-app chat between customers, vendors, delivery partners and
service providers exists. **I am not asserting either way, and I claim no approval or
certification.** Unresolved points for Indian counsel: whether marketplace in-app chat falls
within "app based communication services"; whether Slangcart is a TIUE for these purposes; and
whether a 24-hour SIM-presence check would be required if it is. If counsel says it applies, the
SNA route in §8 plus a rebuilt binding layer (§7) is the compliant path — and the design rule
stands that an invalid binding must restrict **communication features only**, leaving shopping,
orders, wallet and profile working.

---

## Test summary this round

| Suite | Result |
|---|---|
| `test_iter130_bug003_bug004.py` | 11/11 — BUG-003 and BUG-004 |
| `test_iter131_provider_switches.py` | 6/6 — provider switches, locked state, dual flag |
| `test_iter126` backup · `test_iter127` SMS gateway · `test_iter129` push | 34/34 re-run green |
| `test_iter128` historical regressions | 11/11 (BUG-003 case flipped to assert the fix) |
| Money guard | transactions 2,827 and wallet ₹287,525.91 unchanged throughout |

## Exact remaining actions

1. Point the push relay at the FCM V1 service account for Firebase project **`slangcart`**
   (sender `944605701670`) — not a `slangcart-8eb8…` project.
2. Build, then run the Android matrices for push, backup download and SMS gateway on real devices.
3. Save the gateway SIM number and switch the SMS gateway on **after** those device tests.
4. Decide on SIM binding: rebuild with an SNA provider, or leave it out.
5. Confirm the permission list against the real release AAB and update the Play Data safety form.
6. Take the DoT applicability question to Indian counsel.
7. Run the production snapshot cleanup — see `ops_production_cleanup.md`.
