# Slangcart Vendor Catalogue — Audit, Implementation & Test Report (dev/preview, Nov 2026)

Status legend: DONE (implemented + tested) · PARTIAL · NOT DONE · BLOCKED

## Fixture
`backend/tests/fixtures/slangcart-catalogue-2026-11-03.json` — permanent v1 regression fixture (Dal, ₹90/₹100, 18%/18%, stock 100,
cashback 0, empty description/variants/specs, embedded JPEG). **The uploaded file was not present in this workspace** (not in job
assets or on disk), so it was **reconstructed from the values in the brief** in the exact shape the existing v1 exporter writes. The
photo is a generated 64×64 JPEG, not the original image. Replace it with the original file when available; tests read it from that path.

## A. Audit findings (root causes)
| # | Finding | Root cause | Status |
|---|---|---|---|
| A1 | Import matched existing products by NAME only | export stripped ids; no stable key | DONE — stable `catalogue_id` (sha256 of vendor+product, non-reversible) persisted on export, matched on import; name only for id-less legacy files |
| A2 | No server-side format/version check; client-only format check | no schema layer | DONE — schema registry + detection, 422 with exact reason |
| A3 | `float(price)` on bad input → HTTP 500; GST/stock not validated; negative stock accepted | no record validation | DONE — one validation pass, per-record errors, partial import |
| A4 | Any non-ownership field from a file was written onto the product (e.g. `approval_status`, `review_*`, `active`, `perftest`) | denylist too small | DONE — allowlist + protected list; unknown fields → `catalogue_extensions` |
| A5 | Embedded base64 photos stayed inside product documents; no strict base64/MIME/size/dimension checks | compress-only path | DONE — validated, re-encoded, stored content-addressed in permanent image storage (dedup by SHA-1) |
| A6 | Customer order cancel did **not restore stock** | missing code | DONE |
| A7 | Customer order cancel **not atomic → concurrent taps refunded the wallet twice** | read-then-write | DONE — atomic claim; 5 concurrent cancels → 1 refund |
| A8 | No stock movement history | missing | PARTIAL — recorded for catalogue import, order cancel, return restock; **not yet** for checkout decrement, POS sale/void, manual edits |
| A9 | Exported photo links relative (`/api/img/…`) → broken on another server | relative refs | DONE — absolute links on export; same-server re-import maps back to local ref |
| A10 | Export header leaked internal vendor id | — | DONE — removed |
| A11 | Web: catalogue screen errors/confirm invisible (Alert no-op on web) | `Alert.alert` | DONE — `notify()` |
| A12 | GST engine uses float rounding (core/gst.py) | historical | NOT CHANGED — switching to Decimal would alter existing invoices at half-paisa ties; documented |
| A13 | POS bill defaults to GST-exclusive (`gst_inclusive: False`) while the app rule is GST-inclusive; POS profit = taxable − cost, product profit = gross − cost | existing accounting setting | NOT CHANGED (owner decision required) |
| A14 | `routes/backup.py` is 1,300+ lines (catalogue + full backup) | growth | NOT DONE (refactor deferred) |

Security/isolation checks found SOUND: vendor-scoped export/import/edit/delete; customers get 403.

## B. Implementation
- **New** `core/catalogue.py` — FORMAT `slangcart.vendor-catalogue`; registry v1 (legacy) and v2 (current: `pricing{…, tax_basis, cashback{mode,value}}`,
  `inventory{stock}`, `media{cover,images}`, `variants{items,…}`, `specifications`, `attributes`, `extensions`, `catalogue_id`);
  `detect()`, sequential `to_internal()` (v1→v2→internal), single validator `v2_to_internal()`, exporters `export_v1/export_v2`, `registry_info()`.
  Adding v3 = new schema entry + `migrate_v2_to_v3` + exporter + tests; Shop/billing/orders untouched.
- **New** `core/catalogue_images.py` (validation + storage), `core/inventory.py` (stock_movements).
- **Changed** `routes/backup.py`: `GET /api/catalogue/schemas`, `POST /api/vendor/me/catalogue/validate` (dry run),
  `/vendor/me/catalogue/import` (header, ≤100/chunk → 413, report: total/created/updated/skipped_duplicates/failed/warnings/status),
  `/vendor/me/catalogue/export?version=1|2` (no version → v1 for installed APKs), `GET /api/vendor/me/stock-movements`.
- **Changed** `routes/cart.py` (atomic cancel + restock), `core/returns.py` (movement), `server.py` (indexes `products(vendor_id,catalogue_id)`, `stock_movements`).
- **Frontend** `app/vendor/catalogue-backup.tsx`: exports v2, checks the whole file before restore (version, upgrades, ready/will-update/skipped with reasons),
  sends header on import, shows duplicates/failed, web-visible messages, 44 px back button.
- DB: additive fields only (`catalogue_id`, `catalogue_extensions`, `stock_movements` collection). No destructive migration. Nothing run on production.

## C. Tests actually executed
- `tests/test_iter134_catalogue.py` **32/32 pass**: registry; unknown format / unsupported version / bad version; customer 403; chunk 413; dry-run writes nothing;
  Dal import values preserved + image moved to storage + retrievable + movement; re-import no duplicate; legacy header-less client; GST Dal
  (selling base 84.75 / GST 15.25, purchase base 76.27 / GST 13.73, profit 10, POS inclusive total 100 = subtotal 84.75 + GST 15.25);
  v2 and v1 round trips, stable id; default export v1; in-file duplicates; 9 invalid-record cases; defaults/unknown/protected fields;
  v2 type errors; 5 bad-image cases (bad base64, SVG, corrupted, >5 MB, 4×4 px); same photo stored once + replacement; vendor isolation
  (export/import/patch/delete/movements); cancel restock + single refund under 5 concurrent cancels; concurrent decrement never negative;
  backup chunks untouched; absolute export links; validate predicts name matches.
- **Performance (measured here):** migrate+validate 5,000 records 0.06 s; import 1,000 products via API (40×25, no photos) 2.2 s; export 1,001 in 0.9 s.
  Not measured: large photo collections, slow/interrupted networks.
- Frontend (testing agent, iteration_127): download v2 file, v1 fixture check + merge, repeat merge = update, mixed file partial — pass; web error visibility fixed afterwards (not re-run by agent).
- Regression: `test_iter126_backup_pack` pass; `test_jun2026_permanent_images` 32/33 — `test_e1` fails with
  `OSError: Cannot assign requested address` (pages 6,000 seeded products one request at a time → ephemeral-port exhaustion in this container; not a code assertion).
  `test_iter66_edge_cases::test_import_merge_multichunk` now gets **413 by design**: it posts ~3,100 products in ONE request (the seeded test vendor has 6,265); the new limit is 100 per request (the app sends 5). Other iter66 edge cases executed passed. `test_iter66_catalogue_backup.py` collects no tests (script).

## D. Pending
- Stock movements for checkout, POS and manual edits; low-stock alerts; product-form UX/validation previews (Phase 7) — NOT DONE.
- Android/web sync: the shared backend and single `products` collection are the only source (no platform copies). Native Android build and the separate Web project were **not tested**.
- Original uploaded fixture file + original photo needed.
- Owner decisions: GST rounding mode, POS default tax basis.

## E. Deployment
Not deployed by this work. No production data touched. Migrations: none required (additive fields, indexes created on startup).
