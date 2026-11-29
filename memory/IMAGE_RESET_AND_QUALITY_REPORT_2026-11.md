# Slangcart — Image registration, Reset engine, Popups, Errors, Notifications (Nov 2026, preview only)

No production deployment, no production data/config change, no reset run on the preview DB.

## 1. Root causes
| Issue | Root cause (from code) | Fix | Evidence |
|---|---|---|---|
| Registration MongoDB error 50 (MaxTimeMSExpired on getMore), 0 registered / 0 failed | One cursor held open over all of `product_image_files` for the whole run, projecting `content_type` (forces reading every multi-MB photo doc), CPU decode+pHash on the event loop between getMores; exception escaped → job "failed" with untouched counters; every retry restarted at photo 1; "already running" check read a heartbeat that was never updated → parallel jobs with different progress | `core/image_registration.py`: keyset pages of `_id` only (index-only), per-photo reads with bounded concurrency (4), decode in worker thread, retries+backoff for transient errors, checkpoint after each page's writes, lease (one job across workers), pause/resume/retry-failed, per-photo failure records (validation vs database), status never "completed" when interrupted | iso tests 13/13; 46,636 photos registered in 83 s; injected error-50 / getMore failures retried; persistent timeout → `interrupted` then Resume continues at exact checkpoint (no double counts) |
| Whole App Reset deletes only some photo records per run | `delete_many({})` on every collection inside the HTTP request; ~5 GB of photo docs takes minutes → request/socket time-out mid-delete (non-atomic, partial), exception swallowed as "skipped", API still said "App reset to zero" | `core/reset_engine.py`: persisted background job, `_id` keyset pages (100 for photo collections, 1000 otherwise), retries, progress per collection, lease against double resets, final COUNT verification → `completed` only if every table is empty and super-admin kept, else `partially_completed` with reasons; Resume (Danger PIN). Backups (`backup_file_jobs/chunks`, snapshots), reset history and reset jobs are preserved | 27,812-photo reset in one run (1.2 s isolated); transient + permanent failure → partial → resume → completed; cancelled mid-photos → resume → completed; second start refused |
| Dashboard zeros | Library counters were real: nothing had ever been registered, so they showed 0 while 27k+ files existed | Overview now shows Unregistered photos, Not used by products, "updated at", banner when counts are incomplete; errors shown as errors, not zeros | testing agent iter 142 |

## 2. APIs
New/changed: `POST /admin/image-library/jobs/backfill {mode}`, `POST /admin/image-library/jobs/{id}/pause`, `GET /admin/image-library/registration(/failures)`, `GET /admin/image-library/storage`, `GET /admin/system/reset-jobs/latest|{id}`, `POST /admin/system/reset-jobs/{id}/resume`, `POST /admin/system/wipe-all` (now starts the job; waits ≤20 s for small resets), `GET /admin/diagnostics/errors`, notifications: list (`category`, `unread_only`, `before`), `unread-count`, `{id}/read`, `DELETE {id}` (soft), `read-all`, `clear` (soft, read only).
Indexes: `image_jobs(kind,started_at)`, `image_jobs.id` unique, `image_registration_failures(job_id,_id)`, `reset_jobs.id` unique + `started_at`, `error_logs(at)`, `error_logs(category,at)`.

## 3. Popups (Part 1)
- Found: 424 `Alert.alert` calls in 86 files + 154 `notify()` calls + many screen-local ConfirmDialogs. Android showed grey OS boxes, web showed nothing/`window.alert`.
- One engine: `src/popup.ts` (queue, one at a time, de-duplication of identical messages within 1.5 s, category inference) + `src/popup-host.tsx` (mounted once). `notify()` routes into it; all 424 `Alert.alert` calls now use `notify` (same signature, cancelable supported). OS biometric / permission sheets stay native.
- Fingerprint: the two competing popups (enrol prompt → OS alert with OK; Profile → custom dialog with Close + Got it) replaced by one: "Fingerprint Login Enabled / Next time, simply use your fingerprint to sign in to Slangcart. / Got it", shown only after the device confirmed and the key was saved; nothing on disable.
- Contextual titles from each screen were kept (more informative than a generic "Successful").

## 4. Errors (Part 2)
- `core/errors.py`: `X-Request-ID` on every response; error envelope `{success:false, detail, error:{code,message,request_id}}` (detail kept for APK 1.48); unhandled exceptions → 500 / 503 (database briefly unreachable) with a plain sentence, no stack trace; 422 names fields without echoing values; sanitised `error_logs` (secrets masked) + super-admin diagnostics endpoint.
- `formatApiError`: status-based friendly messages, technical text never shown, offline/time-out messages.
- Not done: an endpoint-by-endpoint HTTP 400/500 root-cause sweep across every module — only the image, reset and notification paths were fixed in this round.

## 5. Notifications (Part 3)
- Root cause of the blank logo: the FCM payload had no `icon`, and the expo-notifications plugin had no `icon`, so Android masked the launcher image into a blank shape. Added `assets/images/notification-icon.png` (96×96 white Slangcart outline, transparent background), plugin `icon`, and payload `icon: notification_icon`, `color: #143D2E`. **Needs a new Android build to show.** FCM cannot set a large icon. The repo `icon.png` is still a placeholder; the store build uses its own icon.
- Redesigned notification centre (server-side filters, paging, unread count, read/unread, soft remove, skeleton/empty/error/offline states, in-app-only deep links).
- Delivery: preview push tokens are fake test tokens (FCM INVALID_ARGUMENT); actual chat / vendor-order delivery needs production + a device build.

## 6. Tests
- iso_iter145_image_engine.py 13/13 (+ full scale 6/6); test_iter146 28/28; test_iter147 retest 12/13 (1 = legacy date-type `created_at` on 21 old notifications, not migrated — needs approval); regressions: SIM/binding 29, chat+locked backups 31, session/orders/push passed. `test_registration_flow.py` fails to import `core.pkce` (pre-existing).

## 7. Open
| ID | Area | Severity | Status / action |
|---|---|---|---|
| O1 | Android icon + real push delivery | High | Requires new build + production device test |
| O2 | 21 notifications with date `created_at` | Low | Optional migration to text (needs approval) |
| O3 | App-wide 400/500 root-cause sweep | Medium | Not implemented this round |
| O4 | "Unregistered" uses estimated counts | Low | Accurate to ± a few rows |
| O5 | Production: run registration (Resume-safe) | — | After publish, Admin → Image library → Start registration |
