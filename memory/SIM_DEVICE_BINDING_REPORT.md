# SIM Binding + Device Binding — Implementation Report (Jun 2027, dev only)

## 1. Existing functionality discovered
- OTPly WhatsApp OTP login / mobile change (`routes/otp_auth.py`, `core/otply.py`).
- SMS Gateway customer-originated verification (`core/sms_gateway.py`, `routes/sms_gateway.py`), admin toggles otply_enabled / enabled / require_both.
- Native Kotlin module `frontend/modules/sim-binding` (SIM presence only) still in repo but UNUSED; the old backend
  `core/sim_binding.py` + Truecaller were removed in the Nov-2026 auth overhaul; READ_PHONE_STATE had been removed.
- `require_both` flag existed but nothing enforced it. Chat had no verification gate.

## 2. Preserved
OTPly, SMS Gateway number verification (purpose-filtered, iter127 21/21 pass), auth, sessions, chat reads, shopping/wallet/orders/KYC.

## 3. New functionality
| Control | Status |
|---|---|
| Device Binding (server-issued per-installation secret, hashed; header `X-Slangcart-Device`) | IMPLEMENTED — PHYSICAL TEST PENDING |
| SIM Binding (SMS from registered number + same installation re-reads SIM after SMS; salted fingerprint + slot must match) | IMPLEMENTED — PHYSICAL TEST PENDING |
| SIM 1 / SIM 2 / eSIM listing (`listSubscriptions(salt)` in Kotlin) | IMPLEMENTED — PHYSICAL TEST PENDING |
| SIM removal / change / slot change → invalidation (heartbeat on resume + `onSubscriptionsChanged`) | IMPLEMENTED — PHYSICAL TEST PENDING |
| Binding a SIM on Handset B ends binding on A | IMPLEMENTED AND VERIFIED (backend, simulated readings) |
| Chat write gate (threads, request, accept, support, messages) when `enforce_comm` on | IMPLEMENTED AND VERIFIED (backend) |
| require_both now enforced (OTPly + SMS proof) | IMPLEMENTED AND VERIFIED (backend) |
| Play Integrity attestation on device registration | NOT IMPLEMENTED (no client integrity library; `core/play_integrity.py` dormant, needs Google service account) |
| Carrier-grade SIM authentication | BLOCKED BY EXTERNAL PROVIDER (none integrated) |

Customer screen: `/secure-verification` (Profile → Secure Chat Verification). Admin: `/admin/binding`.

## 4. Backend API / DB
New: `core/binding.py`, `routes/binding.py`. Endpoints `/api/devices/register`, `/api/devices`, `/api/devices/{id}/revoke`,
`/api/verification/binding-status`, `/api/sim-binding/{start,state,confirm,heartbeat}`, `/api/admin/binding/{config,users,devices/{id}/revoke,sim/{user_id}/invalidate,audit}`.
Collections (lazy, indexed at startup): `device_bindings`, `sim_device_bindings`, `binding_audit`; settings doc `binding_policy`.
`sms_gateway_challenges` gained `purpose` ("number" | "sim_bind"), `device_id`, `sim_fp`, `sim_slot`, `session_id`, `confirm_attempts`.
OTP verify now records `phone_verified_method=whatsapp_otp` + `otply_verified_at`. No migration; no existing row rewritten.

## 5. Android manifest
Added `android.permission.READ_PHONE_STATE` only (runtime, contextual, with Open-settings fallback). No SMS permission. SMS sent only via the
customer-confirmed composer (`sms:` intent). No IMEI/IMSI/ICCID/MSISDN read; subscription id is hashed on-device with the device secret.

## 6. Admin controls
SIM Binding, Device Binding, Enforce on chat, OTPly, SMS Gateway, Require both (last three saved in the existing sms_gateway settings — single source),
max devices, SIM re-check days, confirm window, max confirm attempts, device list (masked numbers), revoke, security events. All changes audited.
Defaults: everything OFF (no customer impact until switched on).

## 7. Automated tests
`tests/test_iter130_sim_device_binding.py` 14/14, `tests/test_iter131_binding_edge_cases.py` 15/15, iter127/128/129 38/38.
Frontend flows verified by testing agent in web preview (iteration_125.json). SMS arrival + SIM readings are SIMULATED.

## 8. Physical device tests
NONE performed. Native module changes require a new Android build.

## 9. SIMBIND-CRITICAL-001
- Backend logic (simulated): PASSED — SMS from Handset B matched sender+challenge but Handset A's confirm with SIM absent was rejected
  (`sim_not_in_this_device`), B could not use A's challenge (`wrong_device`), replay ignored, chat closed on both, orders open, audit rows written.
- Physical: NOT PROVEN. Same-handset evidence is the bound installation's own SIM reading — client-reported. A genuine build rejects the
  scenario; a tampered build could lie. The gateway cannot identify the sending handset. Do NOT mark the feature complete/release-ready.

## 10. Google Play risk
READ_PHONE_STATE needs a clear in-app disclosure and Data Safety entry ("device or other IDs" — not collected; "phone state" used for SIM
check). No restricted SMS permissions. Approval is not guaranteed.

## 11. Known limitations
- Gateway gives sender/message/timestamp only → no handset-origin proof.
- Dual-SIM composer cannot force the SIM used for sending; customer must pick it.
- SIM moved to B, SMS sent, SIM moved back to A before confirm → A binds (SIM is in A at confirm time).
- Web/Expo Go: SIM step unavailable by design.
- DoT/telecom (incl. 2025 SIM-binding directions for messaging apps): applicability to Slangcart UNRESOLVED — legal review required.

## 12. Configuration still required
Gateway phone + SIM number in admin, gateway app forwarding to `/api/v1/sms-gateway/incoming`, Android build with the module,
Play Integrity service account (optional), Privacy Policy + Data Safety update.

## 13. Before production
1. Build Android; run SIMBIND-CRITICAL-001 + single/dual-SIM/eSIM/permission-denied/SIM-removal cases on real handsets and record evidence.
2. Configure + physically test the gateway. 3. Legal review (DoT, privacy). 4. Turn on Device → SIM → Enforce in that order, watching
rejected counts. 5. Redeploy.
