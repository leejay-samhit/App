# Supplier Format Management & Import Reporting — report (26 Nov 2026, PREVIEW ONLY, NOT deployed)

## 1. Inspection / gap analysis (what existed → what was added)
| Area | Existed | Gap closed |
|---|---|---|
| Import engine | JSON gateway (round 1): upload pieces → scan → detect → admin approval → vendor confirm → durable worker | CSV/XLSX parsed by content, converted to the same JSON stream (no second engine) |
| Format registry | `core/json_formats.py` builtin v1/v2 + legacy `json_format_registry` (admin JSON mappings) | Versioned **Supplier Formats** (`supplier_formats`, `supplier_format_versions`, `supplier_format_samples`) plugged into the same detector/adapter |
| Product model | `core/catalogue.to_internal` single validation point | Reused unchanged — every supplier mapping produces a canonical v2 record |
| Moderation | Admin review queue only (new vendor products hidden until admin publishes; vendor edits re-queue) | Admin-managed reference library `moderation_rules` (keyword / photo fingerprint, flag or reject) + price>MRP check; used by imports AND single-product create/edit |
| Import history | job list only | `product_import_records` — one outcome per row; searchable admin history; reports CSV/XLSX/JSON |
| Roles | users.role admin + admin_role sub-roles; `vendor_status` approved | super_admin & products_manager manage formats/approvals/rules; approved vendors own formats; unapproved vendors get the required message |
| Web application | **Separate web project is not in this workspace** — only this Expo app (Android + browser) | All rules live in the FastAPI backend, so the separate web project can call the same endpoints |

## 2. Database changes (all new, additive, indexed; nothing existing modified or deleted)
`supplier_formats`, `supplier_format_versions`, `supplier_format_samples` (≤5 MB, 30-day retention unless referenced), `product_import_records`, `moderation_rules`. New indexes on `products (vendor_id, sku)` and `(vendor_id, barcode)` for duplicate matching. Approvals/audit reuse the existing hash-chained audit log + per-version history (no duplicate audit collection).

## 3. Backend
- `core/supplier_formats.py` — content sniffing (xlsx ZIP + workbook check, macro/ZIP-bomb/path-traversal refusal, defusedxml via openpyxl, .xls/binaries refused), CSV (Sniffer, size limits, duplicate headers), XLSX (read-only, values only — formulas are never evaluated), JSON (nested record list detection), field discovery, deterministic 2-pass alias matching (exact → partial, partial always unconfirmed), mapping validation (identifier required: product ID / SKU / barcode), adapter, structural matching, sample test, report formula-injection guard.
- `routes/supplier_formats.py` — vendor & admin APIs: sample upload, create format, new version, edit, test, submit, withdraw; admin approve / reject (reason) / request changes (instructions) / activate (admin-created) / suspend / disable / reactivate; moderation rules CRUD (soft deactivate).
- `routes/catalogue_jobs.py` — file-type sniff at upload, CSV/XLSX conversion, unified detection (exactly one format), per-row outcomes, SKU/barcode/catalogue-id matching (never by name; ambiguous → pending review), empty values never overwrite, changed-field + previous-value capture, moderation flag/reject, duplicate rows, retryable write errors, merge rollback (safety-checked), retry-failed, partial acceptance for supplier files (bad rows rejected individually; admin note required).
- `routes/import_reports.py` — streamed CSV/JSON, XLSX reports; vendor/admin record lists; admin Vendor Product Import History search (vendor, supplier, import ID, product ID, format, status, moderation, reason, dates, paginated, download counts, approvers).
- `server.py` — routers mounted; moderation check in vendor product create/edit.
- `core/security.py` — products_manager may use `/admin/supplier-formats`, `/admin/moderation`.

## 4. App (Android + browser)
Vendor: dashboard → Bulk import · supplier formats · reports; `vendor/supplier-formats` (setup wizard, my formats, versions, test, submit); `vendor/json-import` (CSV/XLSX/JSON, result chips, report downloads).
Admin: More → Supplier formats · moderation rules (`admin/supplier-formats`: approvals, all formats, version history, rules); More → JSON gateway (import history search, report downloads, undo merge, retry failed rows).

## 5. Tests (preview)
- `tests/test_iter139_supplier_formats.py` — 11 passed: unapproved vendor block, admin-only routes, bad files (empty, binary, .xls, broken JSON, EXE, macro xlsx, renamed file), JSON nested + XLSX detection, lifecycle & permissions (no self-approval, other vendor 404, untested submit blocked, duplicate format 409), CSV import classification (new 3 / duplicate 1 / rejected 2 [validation + moderation] / pending review 1), reports (CSV formula-safe, XLSX, JSON, ownership 404/403, admin cross-vendor), re-import (updated with previous price, unchanged, empty stock not wiped), version protection (v1 used while v2 pending, v1 superseded after approval), merge rollback, history search, suspend blocks detection, single-product moderation, benchmarks.
- `tests/test_iter138_json_gateway.py` — 12 passed (round-1 regression).
- UI test iteration 131: all flows pass; fixes retested in iteration 132.

## 6. Performance (preview container)
| File | Rows | Verify | Import |
|---|---|---|---|
| CSV 1.1 MB | 20,000 | 2.1 s | 12.1 s |
| XLSX 0.2 MB | 5,000 | 1.0 s | 3.4 s |
| JSON 10 MB (v2) | 10,000 | 1.3 s | 3.5 s |
Imports run in the background worker in 500-row bulk batches; Shop/Billing/Orders requests are not blocked.

## 7. Known limitations
- Separate web project not available here — needs its own screens against these APIs.
- Moderation is rule-based (keywords, exact photo fingerprints, price > MRP); no AI image analysis (no paid APIs, as instructed). Photos fetched later from external URLs are only checked when already stored.
- Clean NEW products follow the existing rule (hidden until an admin publishes); only flagged ones are marked pending review.
- Retry covers technical write errors only; validation/moderation rejections need a corrected file.
- Merge rollback skips products changed after the import or with orders (listed); Replace rollback restores the archived catalogue.
- Excel: first sheet only; formula cells are read as empty (never evaluated).
- About 8 legacy tests that used the retired direct import endpoint (410) fail by design.

## 8. APK / build testing
Nothing deployed. To test on a phone: Publish (top right) → build APK → Vendor dashboard → Bulk import, and Admin → More → Supplier formats.
