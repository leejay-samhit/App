# Slangcart — Phase 1 whole-application audit (Nov 2026, development)

Status: **audit only, nothing implemented from this list yet — awaiting approval.**
Production memory diagnosis: requested read-only from the deployment agent (results reported separately).

## Environment facts (dev, verified)
- One FastAPI process: `uvicorn server:app --workers 1` (dev uses `--reload`), Motor/MongoDB, Expo frontend.
  - Customer requests and ALL background jobs share this one process and event loop.
- Dev memory (64 GB host): expo/metro 516 MB, mongod 462 MB, backend about 110 MB.
  - The OS page cache (36 GB "buff/cache") is reclaimable and is not application memory.
- Largest dev collections by storage: db_snapshot_chunks 737 MB (old in-app snapshots), product_image_files 66 MB, image_originals 24 MB, stock_movements 17 MB.

## Findings

| # | Module | Issue | Sev. | Evidence | Root cause | Recommendation | Risk | Test |
|---|---|---|---|---|---|---|---|---|
| 1 | Background jobs | 23 `asyncio.create_task` / `ensure_future` sites, with no shared worker limit, queue or priority. Backup packing, restore test, image backfill, photo recovery, catalogue import and image downloads can all run at once inside the customer-serving process. | High | grep of server.py/routes/core | No job scheduler | One bounded job runner: max N heavy jobs, one per kind, priority below customer traffic, checkpoints, resume after restart, admin pause/resume. | Low (jobs already persist status) | Run backup + import + browsing together; measure p95 latency and CPU |
| 2 | Image pipeline | Pillow decode / resize / pHash / validate run **synchronously inside async functions**, blocking the event loop (about 40 ms per 1600 px photo; 400 photos ≈ 17 s blocked). | High | profile in tests/perf_iter143.py (`_normalise_bytes` 16.9 s of 59 s) | CPU work on the loop | Move to `asyncio.to_thread` through a small process/thread pool (2 workers). | Low | Same perf script plus a browsing latency probe during the import |
| 3 | Backup restore / restore test | `ijson.kvitems` materialises each collection's whole row list in memory (products, chat_messages, notifications). | High | routes/backup.py `_run`, routes/data_safety.py | Per-collection, not per-batch, parsing | Stream items in 500-row batches (`ijson.items` per collection prefix); free each batch. | Medium (restore code) | Restore of the 113k-record isolated copy; peak RSS before and after |
| 4 | Restore test | Live products are read with `to_list(None)` for the link comparison. | Medium | data_safety.py | Unbounded read | Compare streaming hashes per batch, sorted by id. | Low | Restore test on 10k+ products |
| 5 | DB reads | 10 unbounded `to_list(None)` and 9 `find({})` full scans in server/routes/core. | Medium | grep | Historic code | Review each: paginate or project, and add `.limit` where the result feeds the UI. | Low–Med | Per-endpoint before/after timing |
| 6 | Storage | db_snapshot_chunks: 737 MB in dev; production size unknown. | Medium | collstats | Legacy in-app snapshots kept forever | Report production size; offer an admin-confirmed cleanup after a verified file backup (no automatic deletion). | High if wrong, so admin-confirmed only | Count/size before and after in dev |
| 7 | Image originals | Originals are stored in Mongo next to the optimised copy (doubles photo storage, up to 8 MB each). | Medium | image_originals 24 MB dev | Requirement to keep originals | Keep, but add a setting: originals on/off, max size; include them in the media backup. | Low | Storage growth on a 10k import |
| 8 | Whole Application Reset | Deletes the central image library and photo files without checking that a media (photo) backup exists or showing recoverability. | **High** (data safety) | server.py wipe-all | Not designed yet | Pre-check screen: asset count and size, last photo-backup status, "photos recoverable: yes/no", extra explicit confirmation, audit entry. | Low | Isolated-DB wipe test |
| 9 | Danger PIN | No attempt limit on wipe-all / account reset (added only to the catalogue reset). | Medium | server.py | — | Same 5-in-15-min lockout on all Danger-PIN actions. | Low | Wrong-PIN loop gets 429 |
| 10 | Image caches | Hot URL cache and image byte cache are per process; with several workers a rejected photo can be served for up to 1 h by other workers. | Low | images.py | In-memory caches | Short TTL check against `image_library.status` for rejected keys, or a shared version stamp in Mongo. | Low | Multi-worker test |
| 11 | Look-alike review | A pending look-alike stays visible in the Shop until decided. | Low | design choice | Shop serving unchanged by request | Optionally hide pending look-alikes on product pages only (Shop loading untouched). | Medium (shop behaviour) | Shop regression |
| 12 | Media backup | Photos live in Mongo (`product_image_files`). Photo backup parts exist but are manual; no inventory/integrity job. | Medium | backup.py photo parts | — | Media inventory + integrity check job. AWS S3 cost comparison: needs your expected photo count and monthly traffic; no migration without approval. | Low | Inventory on dev |
| 13 | Monitoring | No per-job CPU/RAM/latency metrics, so "which job caused 100% CPU" cannot be proven. | Medium | — | — | Lightweight job metrics (start/end, docs/s, process RSS) on the admin Jobs screen. | Low | — |
| 14 | Colab | The notebook link is private (Google sign-in page). | Blocker for the Colab item | crawl result | — | You upload the `.ipynb`. | — | — |
| 15 | Test infra | The container has 1,024 local ports; one older suite exhausts them (not an app bug). | Low | Errno 99 | Env | Reuse HTTP sessions in tests. | None | — |

Already done and verified in earlier rounds (not repeated here): central image library, URL + SHA-256 dedupe, look-alike review UI, compression, backup restore test, catalogue reset, chat socket hardening, SIM/device sign-out, and the Shop Back-navigation fix.

## Proposed order (after approval)
1. #2 and #1 — non-blocking image work + bounded job runner with priorities. These are the biggest CPU/latency wins.
2. #3 and #4 — streaming restore / restore test (memory).
3. #8 and #9 — Whole-reset media safeguard + PIN lockout.
4. #5 and #13 — query clean-up + job metrics, with before/after numbers.
5. #6, #7 and #12 — storage clean-up (admin-confirmed) and the media inventory; S3 comparison once traffic figures are given.

## Production memory diagnosis (read-only, deployer agent)
- Each pod runs 1 uvicorn worker plus nginx; 2 replicas, which is intended (no duplicate workers).
- Pod resources: 1Gi request / 2Gi limit, CPU 250m–500m. MongoDB is Atlas (external), so its memory is not in the pod.
- All background jobs are idle: no running backup, image, recovery, import or restore jobs.
- No OOM kills, crashes or restart loops. Log "errors" are only external geocoding warnings.
- Verdict: 41% is a normal baseline. Monitoring % is measured against the 1Gi request.
  - The 100% peak was a burst during backup packing + image registration that stayed under the 2Gi limit.
  - Python keeps freed heap after such a burst, so part of the 41% is retained idle memory that clears on the next restart or deploy.
- Exact per-process RSS was not measurable (no shell access to the production pod).
- This supports audit findings #1–#2: heavy jobs on a 250–500m CPU budget in the customer-serving worker cause the CPU and latency spikes.

## Implemented (approved): #3, #4, #8 — dev only
- **#3 Streaming restore:** `routes/backup.py::iter_collection_batches` yields 500-row batches per collection (ijson event stream + ObjectBuilder). It is used by the real restore (`restore-file/{id}/apply`).
  - Measured on a 39.5 MB, 150k-row collection: peak parser memory 143.6 MB → 1.5 MB.
  - Parse time 1.9 s → 4.4 s. This runs in a worker thread, so the event loop is not blocked.
- **#4 Streaming restore test:** the restore test uses the same batches.
  - Product photo links are compared with a streamed SHA-256 (500 rows at a time, id order, disk sort allowed).
  - The previous version loaded all live and restored products with `to_list(None)`.
- **#8 Whole-reset photo safeguard:** `GET /admin/system/wipe-all/preview` reports:
  - photo files and MB, originals and MB, library records and photo links;
  - the last photo backup and how many photos are newer than it;
  - recoverable yes/no.
  - `wipe-all` now returns 400 unless `confirm_delete_photos=true` whenever photo files exist. The message states whether a photo backup exists.
  - `reset_history` records `photos_deleted`, `photos_recoverable` and `last_photo_backup`.
  - Reset centre (app tab) shows the photo box and a required tick box.
- **Tests:** `iso_iter143_backup_reset.py` (isolated DB, server :8002): 4 passed.
  - Backup 113,904 records / 82.6 MB. Restore test passed in 8.1 s: 117 tables, links identical, image library 248/248, no binaries.
  - Catalogue reset kept every image and operational table.
  - Wipe preview: 246 photo files, 65.9 MB, recoverable = no. The wipe was refused without the confirmation, then allowed with it, and recorded in history.
  - Restore from the file brought every count back.
  - One earlier run hit a transient where the restore-test status row could not be found mid-run. It was not reproduced in the 2 runs after a fresh copy; it was most likely state left over from the previous isolated run.
