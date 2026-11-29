# Stage A — gap audit against the master brief, sections 9–26 (Nov 2026, dev)

Audit only. Nothing in this file has been implemented. Each item is marked:
**✅ exists (tested)** / **🟡 partial** / **❌ missing** / **❓ not yet inspected**.

## §9 Restoration
| Requirement | State | Evidence / gap |
|---|---|---|
| Manifest, integrity, schema check | ✅ | `restore-file/{id}/check` decrypts (AES-GCM, so tampering fails) and previews the format and counts |
| 500-record batches, low memory | ✅ (just done) | `iter_collection_batches`: peak 143.6 MB → 1.5 MB |
| Preserve IDs, URLs, image IDs, hashes | ✅ | isolated test: product photo links byte-identical; image library 248/248 |
| Dependency-aware order | ❌ | collections are restored in file order (alphabetical); no order for users → vendors → products → orders → transactions |
| Checkpoint + resume after interruption | ❌ | a server restart during "applying" leaves the job stuck; there is no resume from the last collection or batch |
| Idempotent retries | 🟡 | merge mode upserts by id; a wipe-mode retry re-wipes |
| Failed records reported individually | 🟡 | only one error per collection is recorded, not every failed record |
| Final count / relationship / image-reference verification + report | 🟡 | the restore TEST does counts and links; the real restore has no post-restore verification report |
| Media recovery check (links resolve to files) | ❌ | not checked after a restore |

## §10 Resets
| Requirement | State | Evidence / gap |
|---|---|---|
| Two independent resets, permissions, PIN, phrase, history | ✅ | super admin only, Danger PIN, typed phrase, `reset_history` |
| Shop catalogue reset: allowlist, images kept, operations kept | ✅ | isolated test: 6,375 products removed; every image and operational table unchanged |
| Whole reset shows photo count, size and recoverability, with explicit photo confirmation | ✅ (just done) | 400 until `confirm_delete_photos`; history records `photos_deleted` / `photos_recoverable` |
| Whole reset keeps legally required financial and audit records | ⚠️ **conflict** | you chose "keep only the super admin login", so transactions, invoices and audit logs ARE deleted. The brief says never to delete them. **Your decision is needed.** |
| Deletion allowlist instead of name-based "everything except" | ❌ | the whole reset deletes every collection except a keep-list |

## §11 Authentication / SIM
- ✅ SIM binding and device binding are separate modules (`core/binding.py`).
  - Removing a device signs it out; register and SIM start are rate-limited.
  - Chat writes are gated by `comm_gate`. 26 security tests pass.
- ❓ The reported bugs have not been inspected in this session: an existing number shows NOT VERIFIED, it cannot start verification, and OTP login creates an account for an unverified number. These need a root-cause check next.
- ❓ The OTPly / SMS-gateway customer-originated flow and the SIM 1 / SIM 2 choice can only be judged on a real Android device.
- ❌ Legal review (DoT, IT Act, DPDP 2023/Rules) needs a separate document. Technical controls do not equal compliance.

## §12 Notifications / chat
- ✅ Direct FCM with the existing `slangcart` project (earlier tests 33 passed).
- ✅ Chat socket hardening (one-time pass, sign-out disconnects, limits).
- ❓ Duplicate and retry behaviour per event, cleanup of invalid tokens, and real phone delivery are not verified (real-device builds only).

## §13–14 Workflows and money
- 🟡 Orders and settlement have idempotency keys and settlement locks. Wallet and withdrawal guards are tested (iter132/142).
- ⚠️ **Production `ALLOW_MOCK_PAYMENTS=true`** was reported by the deployer earlier. Fake payments can be accepted live. This is the highest real-money risk and needs your approval to switch off.
- ❌ No end-to-end state-transition test suite for delivery partners or the service booking workflow.

## §15–16 Android / Web, frontend
- 🟡 Web is verified by testing agents on many screens; Android only through OTA-compatible changes. There is no device matrix.
- ❌ No systematic audit of every screen for duplicate calls or rendering.

## §17 CI/CD
- ❌ The repository has no CI pipeline; releases go through the Emergent Publish button.
- Available today: `scripts/secret_scan.py`, `scripts/android_release_check.py` (1 FAIL: keystore tracked in git), and about 140 pytest suites.
- A gate script can be added, but nothing blocks a manual Publish automatically.

## §18–20 Monitoring, targets, load
- ❌ No app-level metrics or alerts (the platform shows CPU, memory, latency and error rate).
- ❌ No p50/p95/p99 baseline and no load or failure test has been run. Production diagnosis: one worker per pod, 250–500m CPU, 1Gi request / 2Gi limit.

## Recommended next stages (each needs your approval)
1. **Stage B (performance):** move photo work off the main thread and add a bounded job runner with customer priority (audit #1/#2). Measure p50/p95/p99 before and after under background load.
2. **Stage E (finish restore):** dependency order, checkpoint/resume, per-record failure list, post-restore verification report including whether photo links resolve.
3. **Decision needed:** financial records in the whole reset (keep, or delete as previously chosen).
4. **Decision needed:** switch off mock payments in production at the next publish.
5. **Stage G:** root-cause the three mobile-verification bugs.
