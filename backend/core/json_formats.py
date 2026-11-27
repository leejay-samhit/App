"""Central JSON Format Registry (Nov 2026).

Every accepted vendor file must match exactly ONE registered format, detected
from its actual structure — a header claim alone is never trusted. Formats:

* built-in  — Slangcart catalogue v1 (bare array / no header) and v2
              (`format: slangcart.vendor-catalogue`), adapted by core.catalogue.
* supplier  — declarative mappings stored in `json_format_registry`; they only
              become `active` after their sample files pass (valid samples
              detect + convert cleanly, invalid samples are rejected).

All formats convert to the existing canonical product model via
core.catalogue.to_internal(…, 2), so Shop / Billing / Inventory are untouched.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from core import catalogue as cat
from core.db import db

ADAPTER_VERSION = "2026.11.1"
#: A supplier mapping may only write these canonical (v2) fields.
CANONICAL_TARGETS = {
    "catalogue_id", "name", "category", "sub_category", "description", "brand", "unit", "sku", "barcode",
    "hsn_code", "stock", "pricing.selling_price", "pricing.mrp", "pricing.gst_percent", "images", "image",
}


class FormatError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _get(rec: Any, path: str) -> Any:
    cur = rec
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set(out: Dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur = out
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


BUILTIN = [
    {"id": "slangcart.v1", "name": "Slangcart catalogue v1", "supplier": "slangcart", "schema_version": 1,
     "adapter_version": ADAPTER_VERSION, "items_path": None, "builtin": True, "status": "active",
     "required_fields": ["name", "price"]},
    {"id": "slangcart.v2", "name": "Slangcart catalogue v2", "supplier": "slangcart", "schema_version": 2,
     "adapter_version": ADAPTER_VERSION, "items_path": "products", "builtin": True, "status": "active",
     "required_fields": ["name", "pricing.selling_price"]},
]


async def registry(include_inactive: bool = False) -> List[Dict[str, Any]]:
    q = {} if include_inactive else {"status": "active"}
    rows = await db.json_format_registry.find(q, {"_id": 0}).to_list(200)
    return BUILTIN + rows


def _builtin_match(header: Dict[str, Any], is_array: bool, sample: List[Any]) -> Optional[Dict[str, Any]]:
    if is_array:
        fmt = BUILTIN[0]
    else:
        if "products" not in header.get("_keys", []):
            return None
        try:
            v = cat.detect(header.get("format"), header.get("version"))
        except cat.CatalogueError:
            return None
        fmt = BUILTIN[0] if v == 1 else BUILTIN[1]
    # structure must agree with the claim: sample records need the required fields
    for rec in sample[:20]:
        if not isinstance(rec, dict):
            return None
        if fmt["id"] == "slangcart.v2" and _get(rec, "pricing.selling_price") is None and rec.get("price") is not None:
            return None
        if not rec.get("name"):
            return None
    return fmt


def _supplier_match(f: Dict[str, Any], header: Dict[str, Any], is_array: bool, sample: List[Any]) -> bool:
    if is_array != (f.get("items_path") is None):
        return False
    if not is_array and f.get("items_path") not in header.get("_keys", []):
        return False
    for k, v in (f.get("root_signature") or {}).items():
        if header.get(k) != v:
            return False
    if not sample:
        return False
    return all(isinstance(r, dict) and all(_get(r, p) is not None for p in f["required_fields"]) for r in sample[:20])


async def detect(header: Dict[str, Any], is_array: bool, sample: List[Any],
                 formats: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Exactly one registered format, or FormatError(unknown|ambiguous)."""
    formats = formats if formats is not None else await registry()
    hits: List[Dict[str, Any]] = []
    b = _builtin_match(header, is_array, sample)
    if b:
        hits.append(b)
    hits += [f for f in formats if not f.get("builtin") and _supplier_match(f, header, is_array, sample)]
    if not hits:
        raise FormatError("unknown_format", "This file does not match any registered Slangcart or supplier format.")
    if len(hits) > 1:
        raise FormatError("ambiguous_format", "This file matches more than one registered format: "
                          + ", ".join(h["id"] for h in hits))
    return hits[0]


def items_path(fmt: Dict[str, Any]) -> Optional[str]:
    return fmt.get("items_path")


def _adapt(fmt: Dict[str, Any], rec: Any) -> Dict[str, Any]:
    """Raw record → {internal, errors, warnings, migrations} (canonical model)."""
    if fmt.get("kind") == "supplier_v2":                 # Supplier Format Setup (JSON / CSV / Excel)
        from core import supplier_formats as sf
        return sf.adapt(fmt["defn"], rec)
    if fmt["id"] == "slangcart.v1":
        return cat.to_internal(rec, 1)
    if fmt["id"] == "slangcart.v2":
        return cat.to_internal(rec, 2)
    if not isinstance(rec, dict):
        return {"internal": None, "errors": ["record is not an object"], "warnings": [], "migrations": []}
    v2: Dict[str, Any] = {}
    for target, source in fmt["mapping"].items():
        val = _get(rec, source)
        if val is not None:
            _set(v2, target, val)
    res = cat.to_internal(v2, 2)
    res["migrations"] = [f"{fmt['id']}→slangcart.v2"]
    return res


def validate_definition(d: Dict[str, Any]) -> Dict[str, Any]:
    """Shape check of a supplier format definition before its samples are run."""
    need = ("id", "name", "supplier", "schema_version", "required_fields", "mapping")
    miss = [k for k in need if not d.get(k)]
    if miss:
        raise FormatError("bad_definition", f"missing: {', '.join(miss)}")
    if str(d["id"]).startswith("slangcart."):
        raise FormatError("bad_definition", "the slangcart.* ids are reserved")
    bad = [t for t in d["mapping"] if t not in CANONICAL_TARGETS]
    if bad:
        raise FormatError("bad_definition", f"mapping targets not allowed: {', '.join(bad)}")
    if "name" not in d["mapping"] or "pricing.selling_price" not in d["mapping"]:
        raise FormatError("bad_definition", "mapping must provide name and pricing.selling_price")
    for p in list(d["mapping"].values()) + list(d["required_fields"]):
        if not isinstance(p, str) or p.startswith("$") or "__" in p:
            raise FormatError("bad_definition", f"unsafe field path {p!r}")
    return {k: d[k] for k in need} | {
        "items_path": d.get("items_path"), "root_signature": d.get("root_signature") or {},
        "adapter_version": ADAPTER_VERSION, "builtin": False,
        "definition_hash": hashlib.sha256(json.dumps({k: d.get(k) for k in need + ("items_path", "root_signature")},
                                                     sort_keys=True, default=str).encode()).hexdigest()}


def header_of(doc: Any) -> Tuple[Dict[str, Any], bool, List[Any]]:
    """In-memory variant used for (small) registration samples."""
    if isinstance(doc, list):
        return {"_keys": []}, True, doc
    if not isinstance(doc, dict):
        return {"_keys": []}, False, []
    head = {k: v for k, v in doc.items() if not isinstance(v, (dict, list))}
    head["_keys"] = list(doc.keys())
    return head, False, []


def adapt(fmt: Dict[str, Any], rec: Any) -> Dict[str, Any]:
    """Adapter + identity guarantee. Records with no catalogue ID, SKU or
    barcode (e.g. Jio-style v1 files) get a deterministic vendor-scoped
    identity from exact name + brand, so importing the same file again matches
    the products it created instead of making copies. Existing products are
    never merged on this identity alone (see catalogue_jobs: possible duplicate
    → manual review)."""
    res = _adapt(fmt, rec)
    body = res.get("internal")
    if body and not res["errors"] and not (body.get("catalogue_id") or body.get("sku") or body.get("barcode")):
        import hashlib
        import re as _re
        norm = lambda v: _re.sub(r"\s+", " ", str(v or "").strip().lower())
        body["catalogue_id"] = "nm_" + hashlib.sha256(f"{norm(body.get('name'))}|{norm(body.get('brand'))}".encode()).hexdigest()[:24]
        res["derived_identity"] = True
    return res
