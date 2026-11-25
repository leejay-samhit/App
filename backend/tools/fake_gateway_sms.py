#!/usr/bin/env python3
"""Imitate the gateway phone forwarding one received SMS.

Used to exercise the incoming webhook from the command line during
development, exactly as the Android app would:

    python3 tools/fake_gateway_sms.py +919876512345 "SC LOGIN abc123"

The forwarding secret is read from the backend environment; it is never
printed. Development helper only.
"""
import json
import os
import sys
import time
import urllib.request

API = os.environ.get("SMS_TEST_API", "http://localhost:8001/api")


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    sender, message = sys.argv[1], sys.argv[2]
    key = (os.environ.get("SMS_GATEWAY_INCOMING_KEY") or "").strip()
    if not key:
        print("SMS_GATEWAY_INCOMING_KEY is not in this shell's environment")
        return 2
    body = json.dumps({
        "type": "incoming_sms",
        "sender": sender,
        "message": message,
        "timestamp": int(time.time() * 1000),
    }).encode()
    req = urllib.request.Request(
        f"{API}/v1/sms-gateway/incoming",
        data=body,
        headers={"Content-Type": "application/json", "X-API-Key": key},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        print(resp.status, resp.read().decode() or "{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
