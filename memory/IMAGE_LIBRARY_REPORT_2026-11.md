# Image library, look-alike review, compression, backup & reset — Nov 2026 (DEVELOPMENT ONLY)

Baseline: Android APK 1.48. Nothing was deployed. Production data was not touched.

## 1. Audit (before)
- Photos are already stored once per content (`product_image_files`, key = SHA-1 of the optimised bytes, served at `/api/img/<key>`). These links are kept unchanged.
- `image_assets` = URL → photo map. **It had no index on `source_url`**, so every repeated-link check scanned the whole table.
- Same photo under a different link was downloaded again and only merged if it re-encoded to identical bytes. There was no SHA-256 of the original, no similarity check, no review status, no originals kept, and no reference counts.
- Transparent PNGs were flattened onto white.
- Backups: encrypted full-app file existed; photo binaries already went to separate photo parts. There was no restore test.
- Resets: whole-app wipe and one-vendor shop reset existed. There was no all-vendor catalogue reset.

## 2. Collection classification
| Group | Collections | Catalogue reset | Whole reset | App backup |
|---|---|---|---|---|
| Catalogue | products, shop_categories, products_master_cache, product_import_records, catalogue_versions/staging/upload_chunks/import_jobs, product_image_flags | deleted | deleted | included |
| Image library | image_library, image_assets, image_audit | **kept** | deleted | included (metadata) |
| Image binaries | product_image_files, image_originals | **kept** | deleted | excluded (photo parts) |
| Operations | users, orders, cart_items, transactions, wallets, tickets, vendor_sales, reviews, stock history and the rest | kept | deleted (except the seed super admin) | included |
| Config | settings, branding, pincodes | kept | kept | included |
| Never exported | backup chunks/jobs, snapshots, push tokens, ws_tickets, otp_codes, security_events and other caches | — | — | excluded |
| Layout | shop_layout_blocks | product picks emptied, blocks kept | deleted | included |

Unknown or mixed collections are not touched by the catalogue reset.

## 3. Architecture
Every upload or link goes through one pipeline:

**VALIDATE** (magic bytes, full decode, truncation, 16–12000 px, size, pixel bomb) → **URL CHECK** (indexed `image_assets.source_url`, a 30 s in-memory hot cache, and a per-URL lock so 100 concurrent copies download once) → **SHA-256 CHECK** (of the original bytes against `image_library.original_sha256s`/`sha256`) → **COMPRESS** (≤1280 px JPEG q82, or WebP with alpha when real transparency exists; the original is kept in `image_originals` up to 8 MB) → **STORE** (content-addressed key, unchanged link format) → **REGISTER** (`image_library`: id `img_<24hex>`, SHA-256, pHash + 8 indexed bands, size, dimensions, status, candidates) → **SIMILARITY** (pHash Hamming distance against approved photos sharing a band; default ≤6/64 bits ≈ ≥90 %, configurable 0–12) → a look-alike becomes `pending_review`, a unique photo becomes `approved`.

- Code: `core/image_library.py` and `core/image_store.py` (hooks); admin API: `routes/image_library.py`.
- Shared photos: one file is used by any number of vendors. Reference counts are computed live from products (hashed `image_url` index plus `images` multikey index).
- Vendors cannot overwrite a master photo: files are immutable and keyed by content.

## 4. Review / rejection rules
- **Approve:** status changes and the history is kept.
- **Request replacement:** products are flagged in `product_image_flags`; the photo stays visible meanwhile.
- **Reject:** a reason and confirmation are required.
  - With an approved alternative: every product using the photo switches to it.
  - Without one: the photo is removed from the products and they are flagged as needing replacement. Other photos are untouched.
  - The link is marked rejected, so a re-import of the same link or the same content is refused.
  - **The file is deleted only if** no product references it, the link is not used in banners, layout, branding, categories or profiles, and the library created it. Files stored before the library existed have uncertain ownership and are never deleted.
- **Known limitation:** a look-alike stays visible on its product while pending. Hiding it would mean changing what the Shop serves, which this brief excluded.

## 5. Measured results (dev)
| Measure | Before | After |
|---|---|---|
| Repeated-URL lookup (60k links, median / p95) | 4.12 / 8.20 ms | 0.15 / 0.18 ms |
| "Who uses this photo" (60k products) | 27.7 ms | 0.26 ms |
| 10,000-product import (20,000 links, 400 distinct, 50 ms simulated CDN) | 34.4 s, 422 downloads (duplicates from races) | 26.4 s, 400 downloads |
| Repeated-link call in-process | — | 1.2 ms |
| Compression, 3000×2400 photo | — | 276 KB → 37 KB; pHash distance to the original ≤4/64 |
| Backup, isolated copy (113,645 records) | — | 82.5 MB encrypted; restore test 6.0 s |

- CPU for the 10k import: 29 s (was 38.6 s).
- The memory figure measured with tracemalloc (57 MB peak Python) was taken with tracing on, so treat it as indicative only.

## 6. Tests actually run
- `tests/test_iter143_image_library.py`: **12 passed**.
  - Covers validation, the same URL 100× concurrently (1 download), 100 vendors sharing 1 file, 20 URLs with identical content (1 asset), look-alike → review.
  - Also covers approve, reject with an alternative (products switched, file deleted, link 404, re-import refused), shared file kept (banner), pre-library file kept, no alternative → replacement flag, existing links served, compression, no recompression, transparency kept, and permissions.
- `tests/iso_iter143_backup_reset.py` (isolated database copy `referral_ecom_iso`, second server on :8002): **4 passed**.
  - Complete backup, then a restore test into a scratch database: 117 tables, 113,645 records, product photo links identical, image library 190/190, no binaries. A wrong password fails the test.
  - Shop catalogue reset: 6,363 products and 34 categories removed; image library, photo files, links, users, orders, transactions, carts, tickets and top-ups unchanged.
  - JSON re-import of 40 products: 0 downloads, all photos reused and served.
  - Whole app reset (1 user left, 0 photos) → restore from the file: all counts back and every product's photo links byte-identical. Photo files themselves come back from photo parts or a re-import, as specified.
- Regression: locked backups 12 ✓, photo recovery 3 ✓, catalogue fixes 7 ✓, security round 2 26 ✓.
  - `test_jun2026_permanent_images`: 29 ✓ and 4 errors, all "Cannot assign requested address". The container has only 1,024 local ports and this suite opens a new connection per call; these are not functional failures.
- Not run here: a physical Android device (APK 1.48). The new screens use only existing components (no new native modules), so they are OTA-compatible.

## 7. Rollback
- All changes are additive: new collections and indexes, plus hooks in `image_store`.
- To roll back the code, revert the files. Existing links never changed. The new collections can stay or be removed from the image library screen.
- A catalogue reset is undone by restoring the backup file (Reset centre → Restore) or by re-importing the catalogue JSON; photos are reused.

## 8. Remaining limitations
- Look-alike photos stay visible while pending (see §4).
- Similarity is checked for new photos only. The backfill registers old files without comparing them.
- The hot URL cache is per server process; cross-process duplicate safety comes from the unique indexes.
- The perceptual hash can miss heavy crops or rotations. It is a review aid only and never auto-merges.
