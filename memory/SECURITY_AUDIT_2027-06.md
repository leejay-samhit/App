# Slangcart Android App — Security Audit & Hardening Report (Jun 2027, development only)

Nothing deployed, published, committed by request, or changed in production. No security score is claimed.

## 1. Initial findings (vulnerability register)

| ID | Area / file | Sev | Reproduction | Impact | Status | Evidence |
|---|---|---|---|---|---|---|
| SEC-001 | `backend/.env`, `frontend/.env` tracked in git (JWT_SECRET, ADMIN_PASSWORD, PASSWORD_RECOVERY_FERNET_KEY, MONGO_URL, LLM key) | Critical | `git ls-files \| grep .env` | Anyone with repo access can forge admin JWTs | **PARTLY FIXED (Jun 2027)**: JWT_SECRET, ADMIN_PASSWORD, PASSWORD_RECOVERY_FERNET_KEY rotated via secure secrets (test + live slots; live applies on next publish). Verified: token signed with old secret → 401, old admin password → 401, new admin + buyer login/refresh → 200. Still open: MONGO_URL is platform-managed; old values remain in git history (rotate secrets in production + remove from git history; agent may not touch production credentials or rewrite history) | `git ls-files` output |
| SEC-002 | `memory/keystores/networkrupay-release.jks` tracked; `frontend/credentials.json` holds keystore passwords (untracked) | Critical | `git ls-files \| grep jks` | Forged "Slangcart" APK updates outside Play | **CONTAINED going forward** (`.gitignore` now blocks `*.jks`, `*.keystore`, `credentials.json`); existing file still in history → owner must `git rm --cached` + purge history + rotate upload key via Play App Signing | `.gitignore` |
| SEC-003 | Mock Razorpay settlement credited wallets with no money (`core/razorpay.py`, `wallet_topup.py`, `order_payments.py`, `delivery_partner.py`) | High | Top-up verify with any payment id when no live keys | Free wallet money | **FIXED in code**: mock settlement now refused unless `ALLOW_MOCK_PAYMENTS=true` explicitly (default changed to OFF). Dev `.env` keeps it ON for preview. **Production must not set it** or must have live keys | `test_mock_settlement_refused_when_flag_off` |
| SEC-004 | Reversible password copies (`core/password_recovery.py`, `routes/admin_passwords.py` "reveal password") | High | super_admin GET `/admin/users/{id}/password` | Mass password disclosure if DB+key leak | **NOT FIXED — owner decision**: it is an existing feature; rule "do not remove features". Recommendation: remove reveal, keep reset-only | code review |
| SEC-005 | Razorpay amount check accepted `amount==0`; recovery accepted payment without matching order id | Medium | Live mode fetch returning amount 0 / foreign order | Under-paid credit | **FIXED** (exact paise + exact order id) | code + suites |
| SEC-006 | Auth tokens in AsyncStorage (plain) | Medium | Rooted device / backup extraction | Session theft | **FIXED**: SecureStore (Keystore-backed) on native, legacy tokens deleted (owner: sign everyone out once); web keeps AsyncStorage | web regression pass; **native PHYSICAL TEST PENDING** |
| SEC-007 | Android `allowBackup` default true | Medium | `adb backup` | Data extraction | **FIXED** `android.allowBackup=false` in app.json | app.json |
| SEC-008 | Unescaped `$regex` from user input (ReDoS / regex injection): products_extended, returns, tickets, subscription, server.py admin searches | Medium | `q=(a+)+$...` | CPU exhaustion | **FIXED** `re.escape` + 80-char cap | `test_regex_metacharacters...`, iter133 |
| SEC-009 | Payment WebViews `originWhitelist=["*"]` | Low | navigation to http/file/javascript | Phishing inside payment sheet | **FIXED** → `https://*`, `about:*` (non-https schemes such as `upi://` hand off to the OS) | web pass; **UPI hand-off PHYSICAL TEST PENDING** |
| SEC-010 | No screenshot protection on sensitive screens | Low | screenshot wallet/KYC | Data leakage | **FIXED** `expo-screen-capture` focus-scoped on wallet, top-up, KYC, extra docs, checkout, payment, delivery wallet, vendor apply/bank edit, admin payouts/KYC | **PHYSICAL TEST PENDING** |
| SEC-011 | CORS regex allows `*.vercel.app/*.netlify.app/*.pages.dev` with credentials | Low | site on those hosts | Limited (bearer auth, no cookies) | **NOT CHANGED** — may break the separate Web project previews; recommend restricting to owned domains | — |
| SEC-012 | Refresh-token grace window allows reuse of the rotated refresh token for a short time | Low | reuse old refresh within grace | Stolen refresh usable briefly | Accepted by design (prevents false sign-outs) | iter133 |
| SEC-013 | Vulnerable dependencies | Mixed | `yarn audit`, `pip-audit` | — | Partially fixed (see §8) | scans |
| SEC-014 | `frontend/.metro-cache` (20k cache files) tracked in git | Low | — | Repo bloat / possible leakage of bundled env | `.gitignore` added; owner must `git rm -r --cached` | — |
| SEC-015 | Invoice WebViews in admin still `originWhitelist=*` (local HTML only) | Low | — | Minimal | Not changed | — |

Rechecked and found SOUND (no change needed): JWT signature/alg-none/expiry/refresh-as-access rejection, session revocation, blocked-account cut-off, role taken from DB not token, OTP attempt limits, push registration bound to JWT user, chat/thread/order/ticket ownership checks, admin route role guards, Mongo operator injection on login, atomic withdrawal claim (no overdraw under 6 concurrent requests), top-up single credit, KYC images not served by any public URL (base64 on user doc, admin-only endpoints), no tokens/OTPs in logs or console output.

## 2. Critical / High
SEC-001 and SEC-002 (secrets and signing key in the repo) **remain open and need owner action**. SEC-003 is fixed in code but depends on production env (`ALLOW_MOCK_PAYMENTS` unset/false or live Razorpay keys). SEC-004 is open (feature decision).

## 3. Files changed
Backend: `core/razorpay.py`, `routes/wallet_topup.py`, `routes/order_payments.py`, `routes/delivery_partner.py`, `server.py`, `routes/products_extended.py`, `routes/returns.py`, `routes/tickets.py`, `routes/subscription.py`, `requirements.txt`, tests `test_iter132_security.py`, `test_iter133_token_refresh_public.py` (testing agent).
Frontend: `src/api.ts`, `src/auth.tsx`, `src/bg-location.ts`, `src/use-secure-screen.ts` (new), 11 sensitive screens, 5 payment WebViews, `app.json`, `package.json` (expo-screen-capture). Repo: `.gitignore`.

## 4. Tests executed
- `test_iter132_security.py` 29/29 (auth bypass, forged/expired/refresh tokens, revocation, role escalation, admin route guards, IDOR chat/order/ticket/device/push, regex + operator injection, top-up double credit, mock guard, concurrent withdrawals, negative amounts, leakage, logs).
- `test_iter133_token_refresh_public.py` 13/13 (rotation, old token revoked, search fuzz).
- Regression: iter127/128/129/130 52/52. Frontend web regression by testing agent (iteration_126.json): login/reload/logout, wallet, top-up, KYC, checkout, admin search/payouts/KYC — all pass.
- Failed: none outstanding.

## 5. Not verified (needs native Android build / physical device)
SecureStore token storage and one-time sign-out, FLAG_SECURE, allowBackup effect, UPI hand-off from payment WebView, R8 output, APK inspection (merged manifest, exported components). **No APK was built or inspected here** — the build runs in the Emergent publish pipeline.

## 6. Dependencies
Upgraded (backend, non-breaking): PyJWT 2.15.0, python-multipart 0.0.31, pillow 12.3.0, urllib3 2.7.0, idna 3.15, certifi 2026.10.18, aiohttp 3.14.0, pyasn1 0.6.4, dnspython 2.9.0.
Still flagged: starlette 0.37.2 (pinned by FastAPI — needs FastAPI upgrade + regression), pymongo 4.5.0 (pinned by Motor), cryptography 46 (major bump), python-jose/ecdsa (no fixed version — replace with PyJWT if unused), litellm, soupsieve, oauthlib, fsspec, filelock.
Frontend `yarn audit`: 2 critical (shell-quote, tar), 265 high — almost all transitive **build-time** tooling (metro/babel/xmldom/node-forge/brace-expansion); none upgraded blindly to protect Expo SDK 54 compatibility. Axios (runtime) flagged → upgrade within the Expo-compatible range after a regression pass.

## 7. Android configuration
Done: allowBackup=false, READ_PHONE_STATE only (SIM binding), no SMS permissions, R8/shrink already on, payment WebViews restricted, screenshot blocking. Remaining: review merged manifest of a real build for exported activities, set Android `network_security_config` only if cleartext is detected in the built APK (Expo release defaults to cleartext off).

## 8. Remaining backend / owner requirements
1. Rotate JWT_SECRET, admin password, Fernet key, Mongo credentials in production; remove `.env` files and the keystore from git history.
2. Ensure production `ALLOW_MOCK_PAYMENTS` is absent/false or live Razorpay keys are set.
3. Decide on removing admin password reveal (SEC-004).
4. Restrict CORS to owned domains when the Web project is ready.

## 9. Residual risk
**High until SEC-001/SEC-002 are handled by the owner** (exposed signing secret and signing key outweigh the code fixes). After those, residual risk is moderate: dependency backlog, reversible passwords, and native-only controls that are still unverified on a device.
