# One-tap SIM / mobile verification — report (Dec 2026, preview only)

## Root cause of the extra click
Secure verification → Step 3 "Verify SIM" created a challenge and opened the phone's Messages app (`sms:` link)
with "SC LOGIN <code>" to the gateway number. The app holds no SEND_SMS permission (and Google Play only grants it
to default SMS apps), so the customer had to press Send in Messages. That Send was the second click.

## New flow (Android build with the updated native module)
Verify mobile → app starts Google SMS Retriever → POST /api/sim-binding/auto-start (sim, fresh reading, app hash)
→ backend creates a 6-digit code (hash only stored, 5 min, single use) and the existing central gateway sends
"<#> 123456 is your Slangcart verification code. Never share it.\n<app hash>" → Retriever hands ONLY the code to the app
→ POST /api/sim-binding/auto-confirm (code + fresh SIM reading) → existing binding.confirm checks device, SIM present,
slot unchanged → binding saved with evidence `gateway_code_received_on_device+device_reported_sim`, `slot_proven: false`.
UI: Sending → Waiting → Checking → success / failed + Try again. After 2 min (or if Play services refuse): type code + Send a new code.
Older app builds without the Retriever keep the previous Messages flow (fallback; webhook path unchanged).

## Files
- backend/routes/binding.py — shared `_prepare_sim_start`, new auto-start / auto-confirm, GET /admin/binding/verifications
- backend/core/sms_gateway.py — customer-sent SMS can never claim an auto code (`mode != mt_otp`)
- backend/core/binding.py — honest evidence + `slot_proven`
- frontend/modules/sim-binding (Kotlin + build.gradle + index.ts) — getAppHash, startSmsRetriever, onSmsRetrieved
- frontend/app/secure-verification.tsx, frontend/app/admin/binding.tsx (Recent SIM checks card)

## Permissions
Added: none. play-services-auth-api-phone dependency only. No READ_SMS / RECEIVE_SMS / SEND_SMS. READ_PHONE_STATE (existing) unchanged.

## Limits
- Proves the number's SMS reached THIS phone, not which slot; slot = customer's choice + device reading.
- App hash is computed on the phone from its own signing certificate, so it is correct for debug, upload and Play-signed builds.
- Needs a new Android build (native change); not testable in Expo Go / web. Not yet tested on a real phone.
- Each verification sends one real SMS from the gateway SIM (operator cost).

## Tests
iso_iter152_sim_autoverify (3, isolated DB, gateway send simulated), test_iter130/131/127 (50), test_iter153 (9). Report iteration_146.

## Rollback
Revert the files above. Data: new challenge rows have `mode: "mt_otp"`; bindings carry `slot_proven`. Both are safe to leave in place.
To force the old flow without a code revert, ship a build without the native Retriever functions; the UI then falls back automatically.
