"""Secret scanner (Nov 2026) — tracked files + full git history.

Prints WHICH kinds of secret appear WHERE (file, earliest commit). It never
prints the values. Use it locally and in CI:  python scripts/secret_scan.py
Exit code 1 when a secret is present in the CURRENT tracked files.
"""
import collections
import re
import subprocess
import sys

PAT = {
    "jwt_secret": r"JWT_SECRET\s*=\s*['\"]?[^\s'\"]{8,}", "admin_password": r"ADMIN_PASSWORD\s*=\s*['\"]?[^\s'\"]{4,}",
    "fernet_key": r"FERNET_KEY\s*=\s*['\"]?[A-Za-z0-9_\-]{40,}",
    "mongo_url_with_credentials": r"mongodb(\+srv)?://[^\s\"'/:@]+:[^\s\"'@]+@",
    "razorpay_key_id": r"rzp_(live|test)_[A-Za-z0-9]{8,}", "razorpay_secret": r"RAZORPAY_(KEY_)?SECRET\s*=\s*['\"]?[^\s'\"]{8,}",
    "google_api_key": r"AIza[0-9A-Za-z_\-]{30,}", "private_key_block": r"-----BEGIN (RSA |EC |OPENSSH |)PRIVATE KEY-----",
    "firebase_service_account": r"\"private_key_id\"\s*:\s*\"[0-9a-f]{20,}", "stripe_key": r"sk_(live|test)_[0-9A-Za-z]{10,}",
    "emergent_llm_key": r"sk-emergent-[0-9A-Za-z]{6,}", "resend_key": r"\bre_[0-9A-Za-z]{20,}",
    "otp_sms_secret": r"(OTPLY|MSG91|TWILIO|SMS_GATEWAY)[A-Z_]*(KEY|SECRET|TOKEN|AUTH)\w*\s*=\s*['\"]?[^\s'\"]{6,}",
    "smtp_password": r"SMTP_PASS(WORD)?\s*=\s*['\"]?[^\s'\"]{4,}", "aws_access_key": r"AKIA[0-9A-Z]{16}",
    "jwt_token": r"eyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}",
    "keystore_password": r"(storePassword|keyPassword|KEYSTORE_PASSWORD)\W{1,4}[^\s'\",]{4,}",
}
SKIP = (".png", ".jpg", ".jpeg", ".jks", ".ttf", ".otf", ".webp", ".gif", ".ico", ".zip", ".lock")
COMPILED = {k: re.compile(p) for k, p in PAT.items()}


def kinds(text: str):
    return {k for k, p in COMPILED.items() if p.search(text)}


def main() -> int:
    cur = collections.defaultdict(set)
    for f in subprocess.run(["git", "ls-files"], capture_output=True, text=True).stdout.splitlines():
        if f.endswith(SKIP) or "node_modules/" in f or ".metro-cache/" in f or "/tests/" in f:
            continue
        try:
            with open(f, errors="ignore") as fh:
                t = fh.read(2_000_000)
        except OSError:
            continue
        for k in kinds(t):
            cur[k].add(f)
    print("== CURRENT TRACKED FILES ==")
    for k, fs in sorted(cur.items()):
        print(f"{k}: {len(fs)} file(s): {', '.join(sorted(fs)[:6])}")
    if "--history" in sys.argv:
        proc = subprocess.Popen(["git", "log", "--all", "-p", "--no-color", "--unified=0", "--format=@@C %h %ad", "--date=short",
                                 "--", ".", ":(exclude)frontend/.metro-cache", ":(exclude)*.lock"],
                                stdout=subprocess.PIPE, text=True, errors="ignore")
        hist = collections.defaultdict(lambda: {"files": set(), "earliest": None, "hits": 0})
        commit, fname = ["", ""], ""
        for line in proc.stdout:
            if line.startswith("@@C "):
                commit = line.split()[1:]
            elif line.startswith("+++ b/"):
                fname = line[6:].strip()
            elif line.startswith("+") and not fname.endswith(SKIP) and "/tests/" not in fname:
                for k in kinds(line):
                    h = hist[k]
                    h["files"].add(fname)
                    h["hits"] += 1
                    h["earliest"] = commit[1]
        print("== GIT HISTORY (added lines) ==")
        for k, h in sorted(hist.items()):
            print(f"{k}: earliest {h['earliest']}, {h['hits']} line(s), files: {', '.join(sorted(h['files'])[:6])}")
        added = subprocess.run(["git", "log", "--all", "--format=", "--name-only", "--diff-filter=A"],
                               capture_output=True, text=True).stdout.split()
        keys = sorted({b for b in added if b.endswith((".jks", ".keystore", ".p12", ".pem", ".key", ".p8"))})
        print("== KEY / CERTIFICATE FILES EVER COMMITTED ==", ", ".join(keys) or "none")
    return 1 if cur else 0


if __name__ == "__main__":
    sys.exit(main())
