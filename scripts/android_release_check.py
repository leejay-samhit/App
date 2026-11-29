#!/usr/bin/env python3
"""Android release security checks (read-only).

Run before every Android build:  python3 scripts/android_release_check.py
Exit code 1 when any FAIL is found. Never prints secret values.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FE = ROOT / "frontend"
results = []


def add(level, check, detail):
    results.append({"level": level, "check": check, "detail": detail})


def tracked_files():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout
    return out.splitlines()


# Permissions that need a Play Console declaration or a strong reason.
SENSITIVE = {
    "android.permission.ACCESS_BACKGROUND_LOCATION": "Play 'background location' declaration + video required",
    "android.permission.READ_PHONE_STATE": "used for SIM binding; must be explained in the privacy policy",
    "android.permission.READ_SMS": "restricted SMS permission — Play rejects unless default SMS app",
    "android.permission.SEND_SMS": "restricted SMS permission",
    "android.permission.RECEIVE_SMS": "restricted SMS permission",
    "android.permission.READ_CALL_LOG": "restricted call-log permission",
    "android.permission.QUERY_ALL_PACKAGES": "restricted package-visibility permission",
    "android.permission.MANAGE_EXTERNAL_STORAGE": "restricted all-files permission",
    "android.permission.REQUEST_INSTALL_PACKAGES": "restricted install permission",
    "android.permission.SYSTEM_ALERT_WINDOW": "overlay permission",
}
FORBIDDEN = {"android.permission.READ_SMS", "android.permission.SEND_SMS", "android.permission.RECEIVE_SMS",
             "android.permission.READ_CALL_LOG", "android.permission.QUERY_ALL_PACKAGES",
             "android.permission.MANAGE_EXTERNAL_STORAGE", "android.permission.REQUEST_INSTALL_PACKAGES"}


def check_app_json():
    cfg = json.loads((FE / "app.json").read_text())["expo"]
    and_ = cfg.get("android", {})
    add("PASS" if and_.get("allowBackup") is False else "FAIL", "allowBackup",
        "android.allowBackup must be false so app data (tokens, device secret) is not copied by adb/cloud backup")
    add("PASS" if and_.get("package") else "FAIL", "package", and_.get("package") or "missing")
    if and_.get("usesCleartextTraffic") is True:
        add("FAIL", "cleartext", "usesCleartextTraffic is true")
    else:
        add("PASS", "cleartext", "cleartext HTTP not enabled")
    perms = and_.get("permissions", [])
    for p in perms:
        if p in SENSITIVE:
            add("FAIL" if p in FORBIDDEN else "WARN", f"permission {p.split('.')[-1]}", SENSITIVE[p])
    blocked = set(and_.get("blockedPermissions", []))
    add("PASS" if "android.permission.RECORD_AUDIO" in blocked else "WARN", "RECORD_AUDIO blocked",
        "microphone permission is blocked" if "android.permission.RECORD_AUDIO" in blocked else "not blocked")
    props = next((p[1] for p in cfg.get("plugins", []) if isinstance(p, list) and p[0] == "expo-build-properties"), {})
    a = props.get("android", {})
    add("PASS" if a.get("enableProguardInReleaseBuilds") else "WARN", "R8 minify",
        "code shrinking/obfuscation in release builds")
    if a.get("usesCleartextTraffic") is True:
        add("FAIL", "cleartext (build-properties)", "usesCleartextTraffic true")
    tsdk = a.get("targetSdkVersion")
    if tsdk is not None and int(tsdk) < 35:
        add("FAIL", "targetSdkVersion", f"{tsdk} < 35 (Play requirement)")
    else:
        add("PASS", "targetSdkVersion", f"{tsdk or 'Expo default (35+)'}")
    if and_.get("versionCode") is None:
        add("INFO", "versionCode", "not set in app.json — the build service auto-increments it")


SECRET_NAME = re.compile(r"(SECRET|PASSWORD|PRIVATE|SERVICE_ACCOUNT|API_KEY|TOKEN)", re.I)


def check_env_and_files():
    files = tracked_files()
    for f in files:
        if re.search(r"\.(jks|keystore|p12|pem|p8)$", f, re.I):
            add("FAIL", "signing material in git", f"{f} is tracked — move it to protected storage and treat as exposed")
    if "frontend/google-services.json" in files:
        add("INFO", "google-services.json", "tracked; normal for Firebase, keep its API key restricted to com.slangcart.app")
    env = FE / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            name = line.split("=", 1)[0].strip()
            if name.startswith("EXPO_PUBLIC_") and SECRET_NAME.search(name):
                add("FAIL", "public env var", f"{name} is bundled into the app — must not be a secret")
        add("PASS", "public env vars", "EXPO_PUBLIC_* names checked (values are shipped in the APK)")


def check_source():
    http_re = re.compile(r"""["'`]http://(?!localhost|127\.0\.0\.1|10\.0\.2\.2)[^"'`\s]+""")
    token_url = re.compile(r"ws/chat\?token=")
    log_secret = re.compile(r"console\.(log|info|debug)\([^)]*(token|password|secret|otp)\b", re.I)
    issues = {"http": [], "wstoken": [], "log": []}
    for p in list((FE / "src").rglob("*.ts*")) + list((FE / "app").rglob("*.ts*")):
        t = p.read_text(errors="ignore")
        rel = str(p.relative_to(ROOT))
        if http_re.search(t):
            issues["http"].append(rel)
        if token_url.search(t):
            issues["wstoken"].append(rel)
        if log_secret.search(t):
            issues["log"].append(rel)
    add("WARN" if issues["http"] else "PASS", "plain http URLs", ", ".join(issues["http"][:10]) or "none")
    add("FAIL" if issues["wstoken"] else "PASS", "chat socket auth",
        ", ".join(issues["wstoken"]) or "socket uses one-time ticket, not the login token")
    add("WARN" if issues["log"] else "PASS", "secrets in console logs", ", ".join(issues["log"][:10]) or "none")
    store = (FE / "src" / "api.ts").read_text(errors="ignore")
    add("PASS" if "SecureStore" in store else "FAIL", "token storage",
        "tokens kept in SecureStore (Android Keystore)" if "SecureStore" in store else "SecureStore not used")


if __name__ == "__main__":
    check_app_json()
    check_env_and_files()
    check_source()
    for r in results:
        print(f"[{r['level']:4}] {r['check']}: {r['detail']}")
    fails = sum(r["level"] == "FAIL" for r in results)
    print(f"\n{fails} FAIL, {sum(r['level'] == 'WARN' for r in results)} WARN, "
          f"{sum(r['level'] == 'PASS' for r in results)} PASS")
    sys.exit(1 if fails else 0)
