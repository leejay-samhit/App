# P0 containment + Catalogue stabilisation — report (26 Nov 2026, PREVIEW ONLY, nothing deployed)

## A. P0 security containment
### Secret exposure register (values never printed; `scripts/secret_scan.py --history`)
| # | Kind | Where | Since | Prod impact (read-only check) | Status / action |
|---|---|---|---|---|---|
| S1 | JWT_SECRET (2 historical values) | git history: backend/.env, server.py, server.py.bak | 2026-04-26 | Prod JWT_SECRET is set from the secret store and the current backend/.env doesn't carry one. Whether prod still equals an OLD historical value can't be checked by tooling (it can't read prod plaintext). | **Treat as compromised → rotate JWT_SECRET (needs approval: signs everyone out)** |
| S2 | ADMIN_PASSWORD / ADMIN_EMAIL (2 values each) | git history: backend/.env; plain test scripts in repo root | 2026-04-26 | Same as S1 | **Rotate admin password (needs approval)**; delete/neutralise root test scripts |
| S3 | MONGO_URL | backend/.env | — | Repo = localhost (dev only). Prod = Atlas, DIFFERENT (verified) | No action |
| S4 | Razorpay key id + secret | root test scripts, memory/archives test log | 2026-04-28 | Only `rzp_test_` keys found in the repo; prod key prefix unknown | Revoke those test keys in the Razorpay dashboard |
| S5 | Release keystore `memory/keystores/networkrupay-release.jks` | tracked since 2026-11-18 | — | Passwords are in untracked `frontend/credentials.json` (gitignored), not in git (scan: no keystore_password hits) | See keystore plan |
| S6 | google-services.json API key | frontend/google-services.json | 2026-06-25 | Public by design. Restrict it in Google Cloud to the Android package + SHA-1 | Owner: add restrictions |
| S7 | **ALLOW_MOCK_PAYMENTS=true in PRODUCTION** | prod env (verified) | — | Mock payments only run when no live Razorpay keys are configured. If keys are ever removed, payments would "succeed" with no money | **Set to false in prod (needs approval)** |
| — | JWT/admin hits in `backend/core/config.py` | — | — | Read from the environment (false positive) | none |

### Keystore plan (no key generated, nothing changed)
1. In Play Console → Setup → App integrity, check "App signing key certificate" vs "Upload key certificate". If Play App Signing is ON, the repo file is the **upload key**.
2. Compare its SHA-1 (`keytool -list -v -keystore networkrupay-release.jks`) with both certificates.
3. Upload key → Play Console "Request upload key reset" with a new key you generate offline. Real app-signing key → contact Play support (key compromise).
4. Keep 2 verified offline backups (key + passwords), THEN `git rm --cached memory/keystores/networkrupay-release.jks`, and purge history with `git filter-repo --path memory/keystores --invert-paths` + force-push (after making the repo private and telling collaborators).
### Repo containment done in dev
- `scripts/secret_scan.py` (CI-ready; exit 1 if secrets are in tracked files).
- `backend/.env.example`, `frontend/.env.example` (placeholders only).
- `.env` files stay tracked **on purpose**: the platform's deploy pipeline reads them (see the .gitignore note). They now hold no JWT/admin/DB secrets (all in the secret store).
### Needs owner approval / action
Make the GitHub repo private · rotate JWT_SECRET + admin password · ALLOW_MOCK_PAYMENTS=false · revoke the rzp_test keys found · upload-key reset · history purge.

## B. Catalogue — root causes found and fixed (dev)
| Issue | Root cause (evidence) | Fix |
|---|---|---|
| Jio v1 file 0 % / Critical | (1) every base64 photo (≈330k chars) > the 200k scanner string limit → "oversized" high; (2) a supplier format registered from a Slangcart file (sf_d3a1f8eda0a8) matched as well → `ambiguous_format` critical; (3) **v1 object files (format/version/products) never had their records read by the gateway** (v1 adapter assumed a bare array → 0 records) | data:image strings up to the 5 MB photo limit allowed (decoded + validated later); a file that declares the Slangcart format wins and supplier formats never compete; Slangcart files can't be uploaded as supplier samples; the record location is kept per job |
| Blank photos (prod product sc_1feaca8a…) | Read-only prod check: product_image_files holds **4 files for 5,593 products**; the 9 photo links are absolute `https://network-pay-1.emergent.host/api/img/<sha>.jpg`, all **404**. The import re-downloaded from the app's own empty endpoint (circular) | Absolute self links → relative `/api/img/<key>` (no loop); verification warns `photo_files_missing`; the report lists each missing photo. **Prod repair needs the original photo pack or the source (Shopify) links — approval required** |
| Re-import creates copies | Files without ID/SKU/barcode (Jio) had no identity | Deterministic identity from exact name + brand (vendor-scoped); an existing product with the same name → manual review, never auto-merged |
| Preview never showed "unchanged" for photo files | Hash compared after photo storage | source_hash compared before photo storage |
| Duplicate file | Only an internal note | `duplicate_file` finding with the earlier import's status; matched products = unchanged |
| "'name' is mapped to two product fields" / odd suggestions (specifications → SKU, variants.price_mode → attributes) | Name-only matching; no type checks | Type-compatible mapping only (object ≠ text, number ≠ text); nested variant/spec/pricing parts never suggested for text fields; a clear "mapped to both X and Y" error; the editor moves a column instead of double-mapping it |
| Empty Excel report (headers only) | Report generated for imports with no rows | Summary / Products / Images / Mapping sheets; imports without rows explain why |

## C. Tests (preview)
- iter140 (7): Jio 22 products → 22 new, every photo stored and served (HTTP 200 image/*); same file again = 22 unchanged + duplicate_file, no copies; Excel has 4 sheets with correct counts and per-image results; no-row import report explains why; mapping semantics; absolute self links don't loop and are reported missing.
- iter139 (11) + iter138 (12) still pass.

## D. Open items
- Google Colab notebook: the link needs a Google login — **attach the .ipynb** to update it.
- The full security brief (SIM/device stages, WebSocket tickets, wallet, backup, Android, CI) is round 2. The earlier audit `memory/SECURITY_AUDIT_2027-06.md` already covers JWT/session/OTP/SecureStore/allowBackup/WebView/screenshot findings.
- Prod photo repair plan (approval needed): restore product_image_files from the backup photo pack OR re-import from the original source URLs; dry run first.
