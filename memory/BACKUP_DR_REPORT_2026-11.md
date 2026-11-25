# Full Application Backup & Disaster Recovery — Android project (dev/preview, Nov 2026)

## Root cause of "HTTP 500 · MongoDB read operation timed out while packing withdrawals"
- The packer held ONE long-lived cursor per collection (`find().sort(_id).batch_size(25)`) while the same coroutine wrote
  4 MB chunks back to Mongo between getMores. Any getMore waiting longer than the driver socket timeout (180 s, `core/db.py`)
  raised `NetworkTimeout`. Heavy collections before it (`shop_layout_blocks` ≈ 0.9 MB/doc was NOT in the "big docs" list, so it
  fetched 25 × 0.9 MB per round-trip; `product_image_files` multi-MB) plus chunk writes put the cluster/pool under pressure; the
  collection open at that moment (`withdrawals`, last alphabetically, only 66 small docs in dev) got the blame.
- Second defect: a dead cursor became an empty array + "warning" and the job was still marked `ready` → partial backups looked successful.
- Production data could not be inspected (no access); the timeout was reproduced with an injected `NetworkTimeout` in a unit test.

## Implemented (files)
- **New** `backend/core/backup_engine.py`: dynamic discovery + policy (`required` / `excluded`+reason / `reference_skipped` / `system`);
  keyset pages (`_id > last`, per BSON `_id` type), page = 2 MB / avgObjSize, `maxTimeMS` 60 s, 5 retries with back-off and page
  halving; before/after counts; per-collection sha256, indexes, options; secret-field redaction; `overall_status`; `restore_into`
  (isolated restore into an EMPTY database, original `_id`s, indexes incl. text indexes, no business logic).
- **Changed** `backend/routes/backup.py`: stream uses the engine and appends a `manifest`; packer phases RUNNING → VERIFYING →
  SUCCESS / INCOMPLETE / FAILED (re-reads all stored chunks and re-checks SHA-256 + length); stale job (server restart) → FAILED;
  INCOMPLETE files downloadable but labelled; `GET /admin/backup/file/jobs/{id}/manifest`, `GET /admin/backup/history`;
  hash-chained `backup_audit` (unique `seq`) for backup.started / backup.downloaded.
- **Frontend** `src/download.ts`, `src/app-backup-panel.tsx`: phase labels, INCOMPLETE shown as NOT complete with failed tables.

## Evidence (executed here)
- Dev full backup: 110 collections discovered → 99 required exported, 11 excluded with reasons; 32,584 records; 29.9 MB;
  **SUCCESS in 6 s**; no failed collections.
- `tests/test_iter135_full_backup.py` **12/12 pass**: every collection accounted for; empty collection; 3 × 3 MB documents; mixed `_id`
  types; per-collection counts = file counts = manifest; file SHA-256 = header = job; no reversible secrets; **isolated full
  restore** into a scratch DB with equal counts per collection, all indexes, equal wallet balance and transaction totals, identical
  withdrawals (id/status/amount), identical order `_id`s, no new broken user links; restore refuses a non-empty target; customer +
  vendor blocked from prepare/download/history/restore, anonymous 401; concurrent prepares → one runs; server-restart → FAILED;
  injected timeout → page retried at half size, no rows lost; failed collection → INCOMPLETE; audit chain verifies.
- Regression: iter126 backup pack, iter134 catalogue, iter132 security — 68/68 pass.

## Not done / limits (honest)
- **Web project**: separate repository, backend and cluster — not accessible from this workspace → NOT STARTED here.
- Not a true point-in-time snapshot (no replica-set snapshot session used); per-collection before/after counts instead (`live` status).
- Resume of an interrupted pack: not implemented (a stale job fails cleanly; start again — it takes seconds on dev data).
- Two-person approval, re-auth/MFA for restore, at-rest encryption of the backup file: NOT IMPLEMENTED (restore stays behind
  super-admin + Danger PIN as before). Restore audit rows not yet added to the existing restore endpoint.
- In-app restore preview/approve UI unchanged; isolated restore exists as an engine function used by tests only.
- Production backup not run; Android physical-device download of a large file not re-tested.
