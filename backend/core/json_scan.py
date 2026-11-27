"""Layered security checks for vendor JSON (Nov 2026).

Pass 1 (`structure_scan`) walks the raw token stream once (ijson, constant
memory): nesting depth, string sizes, record count, unsafe keys (Mongo
operators, prototype pollution). Pass 2 (`record_findings`) looks at each
record's values in context: product descriptions may legitimately contain
simple HTML, so only executable content (script tags, javascript: URLs, inline
event handlers) is flagged — never ordinary text.

Severity: critical/high block execution; medium needs a written review note;
low/info are recorded only. Nothing in the file is ever executed or passed to
a query operator — adapters copy allowlisted fields only.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Optional

MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_DEPTH = 12
MAX_STRING = 200_000            # ordinary text values
MAX_DATA_URI = 7_200_000        # data:image/...;base64 of a 5 MB photo (≈ 4/3 × 5 MB + header)
MAX_RECORDS = 100_000
SEVERITIES = ("critical", "high", "medium", "low", "info")

_SCRIPT = re.compile(r"<\s*script\b|javascript\s*:|vbscript\s*:|<[^>]+\son[a-z]{3,20}\s*=", re.I)
_TRAVERSAL = re.compile(r"(\.\./|\.\.\\|^/etc/|^file:)", re.I)
_POLLUTION = {"__proto__", "constructor", "prototype"}
OWNERSHIP_KEYS = {"vendor_id", "vendor_email", "is_published", "id", "_id", "created_by", "owner_id",
                  "store_pincode", "approved", "admin_approved", "restored_from_backup"}


def finding(sev: str, code: str, msg: str, where: Optional[str] = None) -> Dict[str, Any]:
    return {"severity": sev, "code": code, "message": msg[:200], **({"where": where[:120]} if where else {})}


def structure_scan(events: Iterator) -> Dict[str, Any]:
    """Consume ijson.parse() events once. Returns header + counts + findings."""
    depth = max_depth = 0
    header: Dict[str, Any] = {"_keys": []}
    is_array: Optional[bool] = None
    top_items = 0
    findings: List[Dict[str, Any]] = []
    unsafe_keys: Dict[str, int] = {}
    long_strings = 0
    for prefix, event, value in events:
        if event in ("start_map", "start_array"):
            if depth == 0:
                is_array = event == "start_array"
            depth += 1
            if depth == 2 and is_array:
                top_items += 1
            max_depth = max(max_depth, depth)
            if depth > MAX_DEPTH:
                findings.append(finding("critical", "excessive_nesting", f"nesting deeper than {MAX_DEPTH}", prefix))
                break
        elif event in ("end_map", "end_array"):
            depth -= 1
        elif event == "map_key":
            if depth == 1 and not is_array:
                header["_keys"].append(value)
            k = str(value)
            if k.startswith("$"):
                unsafe_keys[k[:30]] = unsafe_keys.get(k[:30], 0) + 1
            elif k in _POLLUTION:
                unsafe_keys[k] = unsafe_keys.get(k, 0) + 1
        elif event in ("string", "number", "boolean", "null"):
            if depth == 1 and not is_array:              # root-level scalar → header
                header[prefix] = value if event != "number" else (int(value) if float(value).is_integer() else float(value))
            if event == "string" and len(value) > MAX_STRING:
                # embedded photos (data:image/...;base64) may be up to the photo
                # limit; core.catalogue_images decodes and validates them later
                if not (value[:11].lower() == "data:image/" and len(value) <= MAX_DATA_URI):
                    long_strings += 1
    for k, n in unsafe_keys.items():
        sev = "critical" if k.startswith("$") else "high"
        code = "mongo_operator_key" if k.startswith("$") else "prototype_pollution_key"
        findings.append(finding(sev, code, f"key {k!r} appears {n} time(s) — operator/prototype keys are never accepted"))
    if long_strings:
        findings.append(finding("high", "oversized_field", f"{long_strings} value(s) longer than {MAX_STRING} characters"))
    return {"header": header, "is_array": bool(is_array), "top_items": top_items, "max_depth": max_depth,
            "findings": findings}


def _walk(v: Any, path: str = "") -> Iterator[tuple]:
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _walk(x, f"{path}.{k}" if path else str(k))
    elif isinstance(v, list):
        for i, x in enumerate(v[:200]):
            yield from _walk(x, f"{path}[{i}]")
    elif isinstance(v, str):
        yield path, v


def record_findings(rec: Any, index: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(rec, dict):
        return out
    owned = sorted(k for k in rec if k in OWNERSHIP_KEYS)
    if owned:
        out.append(finding("medium", "ownership_fields_ignored",
                           f"record {index + 1}: {', '.join(owned)} ignored — ownership always comes from the uploader"))
    for path, s in _walk(rec):
        if s.startswith("data:image/"):
            continue                                  # embedded photos are handled by the image pipeline
        if _SCRIPT.search(s):
            out.append(finding("high", "script_content", f"record {index + 1}: executable script content", path))
        elif _TRAVERSAL.search(s):
            out.append(finding("medium", "path_reference", f"record {index + 1}: file path / traversal reference", path))
        elif s.lower().startswith(("http://", "https://")) and ("@" in s.split("/")[2] if s.count("/") >= 2 else False):
            out.append(finding("medium", "suspicious_url", f"record {index + 1}: URL with embedded credentials", path))
    return out


def summarise(findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts = {s: 0 for s in SEVERITIES}
    for f in findings:
        counts[f["severity"]] += 1
    level = next((s for s in SEVERITIES if counts[s]), "info")
    return {"level": level, "counts": counts}


def structure_score(fmt_ok: bool, risk: Dict[str, Any], record_errors: int, parse_ok: bool) -> int:
    """Workflow category (not a probability): 100 / 70 / 50 / 25 / 0."""
    if not parse_ok or not fmt_ok:
        return 0
    if risk["counts"]["critical"]:
        return 25
    if risk["counts"]["high"]:
        return 50
    if record_errors:
        return 70
    return 100
