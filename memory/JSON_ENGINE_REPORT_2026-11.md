# Vendor JSON Engine 2.0 — round 1 report (preview only, NOT deployed)

## Root cause of the 5+ minute imports (evidence)
- Phone read the WHOLE file into memory and JSON.parse'd it (catalogue-backup.tsx), then sent it 5 products per request:
  10,000 products = 2,000 validate + 2,000 import requests, strictly one after another.
- Each import request fetched product photos inline (up to a 22 s budget per request) and did per-product find_one/update_one.
- Measured on preview (server on localhost, no photos): old flow 9 s per 1,000 products. On a phone over mobile data every
  one of the ~4,000 requests also pays a network round trip (≈0.3–0.7 s), i.e. ~20–45 min for 10k products before photos.
- Replace wiped the vendor's catalogue on the FIRST chunk — a failure mid-file left a half catalogue.

## New engine (measured on preview, merge, no photos)
| File | Products | Upload | Verify (scan+detect+validate+preview) | Execute |
|---|---|---|---|---|
| 10 MB | 10,000 | 0.3–0.9 s | 1.3 s | 2.4 s |
| 25 MB | 25,450 | 1.7 s | 3.2 s | 6.4 s |
| 50 MB | 50,901 | 1.3 s | 7.7 s | 12.9 s |
Old flow at 10k ≈ 90 s even on localhost → ~95% faster server-side. 75/100 MB not run (preview resources); expected linear.
Upload over mobile data depends on the connection (2 MB resumable pieces).

## What was built
- core/json_formats.py — Format Registry: built-in Slangcart v1/v2 + supplier formats (declarative allowlisted mapping →
  canonical v2 → existing core.catalogue.to_internal). Structural detection; unknown/ambiguous rejected. Supplier formats go
  active only after valid samples pass and invalid samples fail (POST /api/admin/catalogue/formats).
- core/json_scan.py — streaming structure scan (depth ≤12, strings ≤200k, ≤100k records, ≤100 MB, $-operator keys = critical,
  __proto__/constructor = high), per-record context checks (script/javascript:/on*= handlers = high; ownership fields = medium,
  ignored; path traversal/credential URLs = medium). Two separate results: structure score (100/70/50/25/0) and risk level.
- routes/catalogue_jobs.py — resumable upload (immutable pieces, SHA-256, duplicate detection, quotas: 3 active / 20 per day),
  durable Mongo jobs with worker leases, checkpoints every 500 records, retries with backoff (3), restart recovery;
  admin approval with password re-auth, medium findings need a note, critical/high never approvable; Replace needs a second,
  different admin; approvals bound to sha256 + vendor + mode + format + adapter + change-set hash, 48 h expiry;
  vendor confirmation re-checks all of it; Merge = bulk writes, unchanged rows skipped (import_hash), absent rows kept;
  Replace = staged, published only when the staged count equals the approved count, previous catalogue archived
  (catalogue_versions) → admin rollback; photos deferred to the existing background image repair.
- Audit: every step on the existing hash-chained backup_audit chain (json.*) + per-job history. Notifications informational only.
- UI: Vendor → Catalogue backup → "Import a catalogue file" (app/vendor/json-import.tsx);
  Admin → More → "Security centre · JSON gateway" (app/admin/json-gateway.tsx).
- Old direct import endpoint (/vendor/me/catalogue/import) now returns 410 so nothing bypasses the gateway.

## Tests
tests/test_iter138_json_gateway.py — 11/11 pass: 10 MB merge end-to-end, re-import skips 9,999 unchanged, approval/IDOR/
re-auth checks, Replace two-admin + other vendor untouched + rollback, unknown/malformed/operator/script/missing-field/
deep-nesting files never approvable, ownership fields ignored, supplier format registration + detection, crash recovery
from checkpoint. Regression: backup suites 19/19.
Old tests that call the retired endpoint (iter66/106-109/134, jun2026 images) now get 410 by design.

## Not done in this round (next round, as agreed)
Backup dual-control, new staff roles (Finance/Security Auditor separation beyond today's), MFA (password re-auth used),
malware engine (none installed — JSON is never executed; fail-closed engine not added), separate DB identities and
sandboxed worker processes (single app process + Mongo user), 100-point scorecard, penetration test, separate Web project.
