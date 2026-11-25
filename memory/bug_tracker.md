# Slangcart — central bug tracker

Scope: **Project 1 — historical bug audit, reliability and push notifications.**
Environment: **development/preview only.** Nothing was deployed; no production
database was touched. Reference build: APK v1.0.38.

Statuses used: OPEN · INVESTIGATING · ROOT_CAUSE_IDENTIFIED · FIX_IN_PROGRESS ·
FIXED · VERIFIED · REOPENED · NEEDS_INVESTIGATION · HANDED_OVER_TO_PROJECT_2 ·
NOT_REPRODUCIBLE.

> **FIXED** = code changed. **VERIFIED** = functionally tested with evidence recorded below.
> Device-delivery of a push can only be VERIFIED on a physical phone after a new build.

---

## BUG-001 — Android backup download timeout
*Aliases: BUG-008 (older tracker). Module: Admin → Reset Centre / Data backups. Severity: HIGH.*

**Reported symptom.** Backup download starts, reaches "6/87 collections · 2,929.8 MB",
then fails: "Backup failed" / "Save failed". CPU and memory previously at 100%.

**Root cause (confirmed).** The backup exported `backup_file_chunks` — the raw bytes of
*previously prepared backup files*, 4 MB per document. It sorts 6th alphabetically, so a new
backup tried to fold ~7 GB of old backups into itself (base64-inflated), pinning the pod.
Each failed attempt left its own chunks behind, so every retry was larger — self-amplifying.
A secondary defect: a download cut short on Android was reported as "Saved".

**Fix implemented.**
- `backup_file_chunks`, `backup_file_jobs`, `backup_restore_jobs` added to `NEVER_EXPORT`.
- Failed/cancelled pack deletes its own chunks immediately; a stale "packing" row self-clears.
- Finished file verified (chunk count + byte length + SHA-256) before it is called `ready`.
- One pack at a time; cancel button; progress reports table name, record count and megabytes.
- `Content-Length` and `X-Backup-Sha256` returned on download.
- Android download retried 3× with backoff; the saved file is measured against the promised
  size; a short file is deleted and reported as a failure, never as "Saved".
- Admin action to clear prepared backup files from the server.

**Files.** `backend/routes/backup.py`, `backend/server.py` (housekeeping + indexes),
`frontend/src/download.ts`, `frontend/src/app-backup-panel.tsx`.
**APIs.** `POST /api/admin/backup/file/jobs/{id}/cancel` (new),
`DELETE /api/admin/backup/file/cache` (new), manifest now returns per-table `bytes`,
job status returns `sha256`, `docs_written`, `chunks`, `verified`.
**Database.** New index `ix_filechunk_lookup`; no schema or data migration.

**Evidence.** `backend/tests/test_iter126_backup_pack.py` — 7/7 pass. Full pack verified at
29.2 MB / 31,050 records / 7 chunks; downloaded bytes' SHA-256 matched the server's; parsed as
valid JSON; `backup_file_chunks` absent from the file. Restore round-trip proven in an isolated
scratch database with real image bytes and ObjectId keys intact, and a replayed file did not
duplicate rows. Money unchanged (2,827 transactions, ₹287,525.91).

**Status: VERIFIED (server + web).** Remaining: the physical Android download of a multi-GB
production file, which needs the phone and a new build.

---

## BUG-002 — Android push notifications not appearing
*Aliases: BUG-009 (older tracker). Module: notifications. Severity: CRITICAL.*

**Reported symptom.** Nothing arrives after the user taps Allow; chat and vendor-order
notifications missing.

**Investigation.** Full path inspected: `frontend/src/push.ts` (permission → token →
`POST /api/register-push`), `backend/routes/push.py` (`send_push` → relay
`POST /api/v1/push/trigger`), Android channels (v3 ids at MAX importance), chat trigger
(`routes/chat.py`), order triggers (`server.py`), preferences filter, `push_devices`,
`push_log`, deep-link handling in `app/_layout.tsx`.

**What the evidence says.** Production logs show all 213 attempts accepted by the relay
(HTTP 202 / `result: sent`), 59 Android devices registered with permission granted, chat mapped
to `chat_v3` and vendor orders to `orders_v3`, preferences not blocking. The message therefore
dies *between the relay/Firebase and the handset* — the signature of an FCM credential
mismatch: the relay needs the **FCM V1 service-account key for Firebase project `slangcart-8eb8f`,
package `com.slangcart.app`**. That part is outside this codebase and is **not fixed here**.

**Defects found and fixed in our code.**
1. No device-side evidence existed at all, so "never left the relay" and "arrived and ignored"
   looked identical. The app now reports `device_received`, `displayed` and `opened` back to
   `POST /api/push/receipt`, and the originating send row is stamped with it.
2. No idempotency guard: a retried call or duplicated task could send the same notification
   twice. One accepted send per idempotency key per 10 minutes; duplicates logged as
   `duplicate_suppressed`.
3. A transient relay failure was a single-shot `rejected` and then lost. Now retried with
   exponential backoff (1 s, 4 s) for network errors and 5xx only — 4xx is permanent and is not
   retried — and a final failure is parked in `push_dead_letter` instead of vanishing.
4. Admin → Push diagnostics now separates `accepted_by_relay` from `device_evidence`, with an
   explicit note that relay acceptance is not delivery, plus the dead-letter backlog.

**Verified as correct (no change needed).** Sender is never notified (the chat push targets
`other_id` only); conversation id, sender name and deep link ride in the payload; unread counts
come from the in-app notification row; every chat type (customer↔customer, customer↔vendor,
delivery partner, service provider) uses the same `post_message` path, so all four are covered
by one trigger; order events (new order, accept, reject, status change, cancellation, delivery
assignment/completion, payment) fire from real backend events with idempotency keys.

**Files.** `backend/routes/push.py`, `frontend/src/push.ts`, `frontend/app/_layout.tsx`.
**APIs.** `POST /api/push/receipt` (new); diagnostics extended.
**Database.** New collections `push_receipts`, `push_dead_letter`. No migration.

**Evidence.** `backend/tests/test_iter129_push_reliability.py` — 6/6 pass (receipt recording and
stamping, invented stages refused, unauthenticated receipt refused, duplicate suppression,
retry-then-dead-letter with `retries: 2`, diagnostics separation, static guards on the chat and
order triggers).

**Status: FIX_IN_PROGRESS → device delivery still UNVERIFIED.** It cannot be marked FIXED until
the relay's FCM service account matches project `slangcart-8eb8f` and a real Android build shows
a chat and a vendor-order notification in the tray (foreground, background and killed).

---

## BUG-003 — Existing mobile number cannot be verified
*Module: Profile → Personal Information. Severity: HIGH. Owner: **Project 2**.*

**Reproduced.** A freshly registered account holds the number it typed, with no
`phone_verified` field, so Personal Information correctly renders **NOT VERIFIED** — and there
is then no way to clear that state: `POST /api/me/mobile/change/send-otp` for *your own* saved
number is refused with HTTP 400 *"That is already your registered number."* (see
`routes/otp_auth.py: change_mobile_send`). The only OTP route available to an existing number is
the one that rejects it.

**Affected files/APIs.** `backend/routes/otp_auth.py` (`change_mobile_send`, `change_mobile_verify`),
`frontend/app/change-mobile.tsx`, `frontend/app/personal-info.tsx`.
**Suggested regression test for Project 2:** registering with a number must allow a
"verify this number" OTP on the same number, ending with `phone_verified: true` on the same
account id.

**Status: VERIFIED (fixed 25 Nov 2026, round 2).** `change_mobile_send` now accepts your own
saved number as a *verification* request (`purpose: "verify"`) and only refuses one that is
already verified; the clash check blocks verified holders only. Evidence:
`tests/test_iter130_bug003_bug004.py::test_B3_01..04` (11/11) and a UI screenshot of the
"Verify this number instead of changing it" flow. See `completion_report_2026-11-25.md` §3.

---

## BUG-004 — OTP login / verification-state inconsistency
*Module: authentication. Severity: HIGH. Owner: **Project 2**.*

**Reproduced (state + code path).** An unverified number typed at signup is **released** from
that account when somebody else proves the same number by OTP: `routes/otp_auth.py` sets
`phone: ""` and `phone_released_at`, so the first account's profile silently flips from the
number it was displaying to "not set", with no notice. That is the mechanism behind "verified at
login but NOT VERIFIED in the profile". The deliberate design intent is documented in that file;
Project 2 must decide the final ownership rule and user messaging.

**Affected files/APIs.** `backend/routes/otp_auth.py` (`verify_login_otp`,
`_release_unverified_claim`, `change_mobile_verify`).
**Status: VERIFIED (fixed 25 Nov 2026, round 2).** The release now keeps the old number, stores
the reason and time, notifies the affected account in-app, writes an audit row, matches
unverified claims only, and runs before the new holder's write so the unique index never sees two
holders. Evidence: `tests/test_iter130_bug003_bug004.py::test_B4_01..07`. See
`completion_report_2026-11-25.md` §4.

---

## Historical regression checks

| ID | Issue | Result | Evidence |
|---|---|---|---|
| A | Registration HTTP 500 | **NOT_REPRODUCIBLE / VERIFIED fixed** | valid → HTTP 200; duplicate mobile → 400 "This mobile number already has an account"; duplicate email → 400; missing fields → 422; malformed mobile → 400. No 500 on any path |
| B | Admin user deletion HTTP 500 | **VERIFIED fixed** | delete of a test account → HTTP 200 in **0.02 s**, audit archive kept, unknown id → 404 |
| C | Vendor / delivery / service application membership gating | **VERIFIED absent** | `/delivery/apply` and `/vendor/apply` return no 402 and no "membership", "₹118", "become a member" wording |
| D | Referral and membership wording | **1 regression FOUND and FIXED** | admin "Create user" copy still said *"activate the ₹118 subscription"* and *"Non-subscriber"* — rewritten to "joining Slangcart is free". All customer screens and six customer APIs clean; historical ₹118 receipts deliberately preserved in the wallet and in the admin user detail |
| E | Admin mobile number update | **CLOSED — not reopened** | no new reproducible evidence; left as working, per instruction |

---

## INFRA-001 — Automatic backup failure warning (14 Nov 2026)

**Finding: recurring, and *related to but distinct from* BUG-001.** The scheduled snapshot
retention only *flagged* expired snapshots `purged` — it never freed a byte, by design, because
a background task must not hard-delete on a live pod. This development database had therefore
accumulated **309 snapshots / 34,858 chunks / 5,056.8 MB**, and every new auto-snapshot wrote on
top of that pile; against Atlas the read side of that pile is exactly what produced
*"Auto-backup failed: … mongodb.net:27017: The read operation timed out"*.

Different cause from BUG-001 (which was the *file* backup exporting its own cache), same family:
backup copies accumulating until they break backups.

**Remediation.** The explicit, super-admin-only action already exists —
`POST /api/admin/backups/purge-old?keep=N`. Run on this development environment with `keep=10`:
**299 snapshots and 32,876 chunks removed in 1.6 s, database 5,056.8 MB → 304.2 MB**, business
data untouched (2,827 transactions, ₹287,525.91). The scheduler still never deletes; a comment
at `server.py` records why and points to the admin action.

**Status: ROOT_CAUSE_IDENTIFIED · remediated in development.** Production needs the same admin
action run once after the next release; until then the warning will recur there.

---

## Previously completed functionality — protected and re-checked

Mobile number update · KYC verification · My Address · consolidated **Personal Information**
section · profile navigation. Re-tested after this round's changes: profile menu renders the
single Personal Information entry with the other options separate, address saves to the same
account with no duplicate user row, KYC status reads correctly. Nothing was redesigned.

## Feature / UI tracker (not bugs)

| Item | Status |
|---|---|
| Fingerprint "login is on" popup | DONE — replaced with an in-app confirmation dialog |
| Support & Help → Account deletion request category | DONE — ticket category + immediate account lock |
| Profile screen UI/UX | DONE — grouped sections, Personal Information hub |
| Delivery Partner chats section | DONE — replaced "Downline" in Friends |
| Service provider application + service radius | PRESENT — radius configurable in service management; not re-verified this round |
| Login screen alignment | DONE — three identical centred sign-in options |

## New defects discovered this round

1. **NEW-001** Admin "Create user" copy still advertised the removed ₹118 subscription — **FIXED**
   (`frontend/app/admin/users.tsx`).
2. **NEW-002** A short/interrupted Android download was reported as "Saved" — **FIXED** (BUG-001).
3. **NEW-003** No idempotency on push sends; a duplicated trigger could notify twice — **FIXED**.
4. **NEW-004** Transient relay failures were dropped with no record — **FIXED** (dead-letter).
5. **NEW-005** Snapshot retention never reclaimed space (INFRA-001) — remediated by admin action.

## Security findings (recorded for the separate hardening project, not implemented here)

- **SEC-001 (medium):** `GET /api/v1/sms-gateway/status` is unauthenticated by the provider's
  design (the gateway sends a plain GET). An outsider who guesses an `smsId` can write a bogus
  delivery status. Impact is cosmetic (status display only); no money or auth path depends on it.
- **SEC-002 (low):** `push_log` keeps notification titles and a 200-character message preview for
  diagnostics. Chat previews therefore sit in an admin-readable collection.
- **SEC-003 (low):** the delivery-status callback cannot be origin-verified, so its contents are
  treated as informational.

Nothing here needs immediate containment.

## Rollback instructions

- **BUG-001:** revert `backend/routes/backup.py`, `frontend/src/download.ts`,
  `frontend/src/app-backup-panel.tsx`. The new indexes and the `NEVER_EXPORT` additions are safe
  to keep; no data migration to undo.
- **BUG-002:** revert `backend/routes/push.py`, `frontend/src/push.ts`,
  `frontend/app/_layout.tsx`. `push_receipts` and `push_dead_letter` can be dropped
  independently; no existing collection changed.
- **NEW-001:** revert the two copy strings in `frontend/app/admin/users.tsx`.
- **INFRA-001:** nothing to roll back — a one-off admin action, no code behaviour changed.

## Remaining limitations

1. Push device delivery is unproven until the relay's FCM service account matches
   `slangcart-8eb8f` and a new Android build is tested on a real phone.
2. Physical Android testing (fresh install, permission denied, killed app, token refresh,
   multi-device, offline/reconnect, interrupted multi-GB download) is **not done** — it needs the
   handset and a build.
3. Production still carries its own prepared-backup and snapshot backlog; the two admin actions
   must be run there once after release.
4. BUG-003 and BUG-004 are reproduced but intentionally unfixed here (Project 2).


---

## Round 2 (25 Nov 2026) — see `completion_report_2026-11-25.md`

- BUG-003, BUG-004: **fixed and verified** (details above).
- Admin provider switches (OTPly ON/OFF, dual-verification flag, locked state): **VERIFIED**
  (`tests/test_iter131_provider_switches.py`).
- Push: Firebase project in `google-services.json` is **`slangcart` / sender `944605701670`**,
  not `slangcart-8eb8…` as assumed — a key from the wrong project would fail exactly as observed.
- SIM binding: **MISSING** — removed earlier at the owner's request; only historical rows and
  three disabled test files remain. Nothing was rebuilt and nothing was reported as tested.
- One-tap SIM verification: Silent Network Authentication exists in India (IPification, Bureau,
  OTPless, mTalkz, GSMA Open Gateway); needs a provider account and a native SDK, so not
  implemented. SMS Intent remains the honest fallback.
- Google Play: no SMS or telephony permission anywhere; `RECORD_AUDIO` (merged in by
  `expo-camera`) is now blocked in `app.json`.
- DoT SIM-binding direction: compliance 31 Dec 2026 / enforcement 1 Jan 2027, issued to eight
  named messaging apps; applicability to a marketplace with in-app chat is unresolved —
  **LEGAL REVIEW REQUIRED**.
- INFRA-001 production cleanup instruction: `ops_production_cleanup.md`.
