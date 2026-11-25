"""Vendor catalogue — schema registry, migration engine and adapters.

Architecture (owner-approved, Nov 2026)
---------------------------------------
    external JSON file ──► detect format+version ──► registered schema
        ──► sequential migrations (v1 → v2 → … → CURRENT)
        ──► ONE validation pass on the CURRENT external shape
        ──► internal product model (the `products` collection, unchanged)

Shop, billing, POS, inventory, orders, Android and web all read the internal
`products` documents and never see the external file shape. A future file
format = register a new version here (schema + migration + export mapping +
tests); nothing downstream changes.

Rules
-----
* Unregistered format/version → rejected with an exact reason. We never
  guess mappings and never trust an uploaded file as a schema.
* Unknown fields are preserved under `catalogue_extensions` (namespaced, size
  capped) — they can never overwrite an internal/protected field.
* Protected fields (ownership, publishing, review, ids, counters) are ignored
  on import and reported as warnings.
* Pricing is GST-INCLUSIVE (core/gst.py, owner's rule): `selling_price` is
  what the customer pays. Files are imported as-is; nothing is recalculated.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

FORMAT = "slangcart.vendor-catalogue"
CURRENT_VERSION = 2
LEGACY_DEFAULT_VERSION = 1   # files/clients that send no version are v1
MAX_PRODUCTS_PER_CHUNK = 100   # app sends 5; older API callers send larger chunks
MAX_EXTENSION_BYTES = 8 * 1024
LEGAL_GST_SLABS = {0.0, 0.1, 0.25, 1.5, 3.0, 5.0, 6.0, 7.5, 12.0, 18.0, 28.0, 40.0}

# Internal product fields a catalogue may carry (beyond the core ones that
# the adapters map explicitly).
ATTRIBUTE_FIELDS = {
    "brand", "mrp", "unit", "sku", "barcode", "hsn_code", "low_stock_threshold",
    "extra_attrs", "clothing_size", "whats_in_box", "sub_features", "serial_number",
    "imei_1", "imei_2", "price_summary", "delivery_summary", "protection_summary",
    "warranty_summary", "free_delivery", "cod_available", "is_digital", "device_units",
    "base_price",
}
ATTRIBUTE_PREFIXES = ("attrs_", "recharge_")
# Never taken from a file (ownership, publishing, moderation, analytics, ids).
PROTECTED_FIELDS = {
    "_id", "id", "vendor_id", "vendor_email", "vendor_name", "shop_name",
    "store_pincode", "store_location", "store_city", "store_state", "store_district",
    "delivery_radius_km", "delivery_radius_mode", "delivery_available", "delivery_pincodes",
    "created_at", "updated_at", "is_published", "active", "approval_status",
    "review_status", "review_reason", "review_approved_at", "review_approved_by",
    "restore_session", "restored_at", "restored_from_backup",
    "interested_count", "views", "orders_count", "rating", "rating_count", "sales_count",
    "image_import_status", "image_import_failures", "image_import_at",
    "pricing", "perftest", "commission", "commission_pct", "featured",
}
# Keys of a v1 record that the v1→v2 migration maps explicitly.
V1_CORE = {
    "catalogue_id", "name", "category", "sub_category", "subcategory", "description",
    "price", "mrp", "purchase_price", "selling_gst_pct", "purchase_gst_pct",
    "cashback_pct", "cashback_flat", "stock", "image_url", "images",
    "variants", "has_variants", "variant_chart", "variant_price_mode",
    "spec_tabs", "catalogue_extensions",
}


class CatalogueError(Exception):
    """File-level problem (format / version). `details` is shown to the user."""

    def __init__(self, code: str, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}


def _is_attr(key: str) -> bool:
    return key in ATTRIBUTE_FIELDS or key.startswith(ATTRIBUTE_PREFIXES)


def _safe_extensions(ext: Dict[str, Any], warnings: List[str]) -> Dict[str, Any]:
    clean = {}
    for k, v in (ext or {}).items():
        k = str(k)
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", k):
            warnings.append(f"unknown field '{k[:40]}' has an unsafe name and was not kept")
            continue
        clean[k] = v
    if len(json.dumps(clean, default=str)) > MAX_EXTENSION_BYTES:
        warnings.append("unknown fields exceed 8 KB and were not kept")
        return {}
    return clean


# ─────────────────────────── version 1 ───────────────────────────
# v1 = the raw product document written by the Jun-2026 exporter: internal
# field names at the top level, ownership fields stripped.

def migrate_v1_to_v2(rec: Dict[str, Any], warnings: List[str]) -> Dict[str, Any]:
    pct = rec.get("cashback_pct")
    flat = rec.get("cashback_flat")
    if _num(pct) and _num(pct) > 0:
        cashback = {"mode": "percent", "value": pct}
    elif _num(flat) and _num(flat) > 0:
        cashback = {"mode": "flat", "value": flat}
    else:
        cashback = {"mode": "none", "value": 0}
    attributes, extensions = {}, dict(rec.get("catalogue_extensions") or {})
    for k, v in rec.items():
        if k in V1_CORE:
            continue
        if k in PROTECTED_FIELDS:
            warnings.append(f"protected field '{k}' ignored")
        elif _is_attr(k):
            attributes[k] = v
        else:
            extensions[k] = v                          # unknown → preserved
    if "mrp" in rec:
        attributes["mrp"] = rec["mrp"]
    return {
        "catalogue_id": rec.get("catalogue_id"),
        "name": rec.get("name"),
        "category": rec.get("category"),
        "sub_category": rec.get("sub_category") or rec.get("subcategory"),
        "description": rec.get("description"),
        "pricing": {
            "selling_price": rec.get("price"),
            "purchase_price": rec.get("purchase_price"),
            "selling_gst_pct": rec.get("selling_gst_pct"),
            "purchase_gst_pct": rec.get("purchase_gst_pct"),
            "tax_basis": "gst_inclusive",
            "cashback": cashback,
        },
        "inventory": {"stock": rec.get("stock")},
        "media": {"cover": rec.get("image_url"), "images": rec.get("images")},
        "variants": {
            "items": rec.get("variants"), "has_variants": rec.get("has_variants"),
            "chart": rec.get("variant_chart"), "price_mode": rec.get("variant_price_mode"),
        },
        "specifications": rec.get("spec_tabs"),
        "attributes": attributes,
        "extensions": extensions,
    }


def export_v1(prod: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Internal → v1 (lossless: v1 is the raw internal shape)."""
    rec = {k: v for k, v in prod.items() if k not in PROTECTED_FIELDS}
    return rec, []


# ─────────────────────────── version 2 ───────────────────────────

V2_TOP = {"catalogue_id", "name", "category", "sub_category", "description", "pricing",
          "inventory", "media", "variants", "specifications", "attributes", "extensions"}


def export_v2(prod: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    warnings: List[str] = []
    v2 = migrate_v1_to_v2({k: v for k, v in prod.items() if k not in PROTECTED_FIELDS}, warnings)
    return {k: v for k, v in v2.items() if v is not None}, []


# ─────────────────────────── registry ───────────────────────────

SCHEMAS: Dict[int, Dict[str, Any]] = {
    1: {
        "status": "supported (legacy)",
        "description": "Raw product documents (Jun 2026 exporter).",
        "required": ["name", "price"],
        "migrate_to_next": migrate_v1_to_v2,
        "export": export_v1,
        "known_fields": sorted(V1_CORE | ATTRIBUTE_FIELDS) + [p + "*" for p in ATTRIBUTE_PREFIXES],
    },
    2: {
        "status": "current",
        "description": "Structured pricing / inventory / media blocks, stable catalogue_id, "
                       "unknown fields preserved in `extensions`.",
        "required": ["name", "pricing.selling_price"],
        "migrate_to_next": None,
        "export": export_v2,
        "known_fields": sorted(V2_TOP),
        "renamed_from_v1": {
            "price": "pricing.selling_price", "purchase_price": "pricing.purchase_price",
            "selling_gst_pct": "pricing.selling_gst_pct", "purchase_gst_pct": "pricing.purchase_gst_pct",
            "cashback_pct|cashback_flat": "pricing.cashback{mode,value}", "stock": "inventory.stock",
            "image_url": "media.cover", "images": "media.images", "spec_tabs": "specifications",
            "variants": "variants.items",
        },
    },
}


def registry_info() -> Dict[str, Any]:
    return {
        "format": FORMAT, "current_version": CURRENT_VERSION,
        "versions": {v: {k: s[k] for k in ("status", "description", "required", "known_fields")}
                     | ({"renamed_from_v1": s["renamed_from_v1"]} if "renamed_from_v1" in s else {})
                     for v, s in SCHEMAS.items()},
        "tax_basis": "gst_inclusive",
    }


def detect(fmt: Any, version: Any) -> int:
    """File header → registered version, or a CatalogueError explaining why not."""
    if fmt is None and version is None:
        return LEGACY_DEFAULT_VERSION          # old APKs / bare product arrays
    if fmt != FORMAT:
        raise CatalogueError("unknown_format", f"This is not a Slangcart catalogue file (format: {str(fmt)[:60]!r}).",
                             {"expected_format": FORMAT})
    try:
        v = int(str(version).strip())
    except (TypeError, ValueError):
        raise CatalogueError("bad_version", f"Catalogue version {str(version)[:20]!r} is not a number.")
    if v not in SCHEMAS:
        raise CatalogueError(
            "unsupported_version",
            f"Catalogue version {v} is not supported by this Slangcart server. "
            f"Supported versions: {', '.join(map(str, sorted(SCHEMAS)))}.",
            {"supported_versions": sorted(SCHEMAS), "file_version": v,
             "hint": "Update Slangcart, or export the file again in a supported version."},
        )
    return v


# ─────────────────────────── validation → internal ───────────────────────────

def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v) if v == v and abs(v) != float("inf") else None
    if isinstance(v, str):
        try:
            f = float(v.strip())
        except ValueError:
            return None
        return f if f == f and abs(f) != float("inf") else None
    return None


def _number(field: str, v: Any, errors: List[str], warnings: List[str], *, required=False,
            lo: Optional[float] = None, hi: Optional[float] = None, lo_open=False) -> Optional[float]:
    if v is None or v == "":
        if required:
            errors.append(f"{field} is required")
        return None
    n = _num(v)
    if n is None:
        errors.append(f"{field} must be a number (got {type(v).__name__})")
        return None
    if isinstance(v, str):
        warnings.append(f"{field} was text '{v[:20]}', read as {n:g}")
    if lo is not None and (n <= lo if lo_open else n < lo):
        errors.append(f"{field} must be {'greater than' if lo_open else 'at least'} {lo:g} (got {n:g})")
    if hi is not None and n > hi:
        errors.append(f"{field} must be at most {hi:g} (got {n:g})")
    return n


def v2_to_internal(rec: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """The ONE validation point. Returns (internal_fields, errors, warnings)."""
    errors: List[str] = []
    warnings: List[str] = []
    out: Dict[str, Any] = {}
    unknown_top = [k for k in rec if k not in V2_TOP]
    extensions = dict(rec.get("extensions") or {}) if isinstance(rec.get("extensions"), dict) else {}
    for k in unknown_top:
        if k in PROTECTED_FIELDS:
            warnings.append(f"protected field '{k}' ignored")
        else:
            extensions[k] = rec[k]

    name = rec.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("name is required")
    elif len(name.strip()) > 200:
        errors.append("name is longer than 200 characters")
    else:
        out["name"] = name.strip()
    for key in ("category", "sub_category", "description"):
        v = rec.get(key)
        if v is None:
            continue
        if not isinstance(v, str):
            errors.append(f"{key} must be text")
        else:
            out[key] = v.strip() if key != "description" else v
    if out.get("category") == "":
        out.pop("category")

    pricing = rec.get("pricing") if isinstance(rec.get("pricing"), dict) else {}
    if rec.get("pricing") is not None and not isinstance(rec.get("pricing"), dict):
        errors.append("pricing must be an object")
    tax_basis = pricing.get("tax_basis") or "gst_inclusive"
    if tax_basis != "gst_inclusive":
        errors.append(f"pricing.tax_basis '{str(tax_basis)[:20]}' is not supported — Slangcart prices include GST")
    price = _number("selling price", pricing.get("selling_price"), errors, warnings,
                    required=True, lo=0, lo_open=True, hi=10_000_000)
    if price is not None:
        out["price"] = round(price, 2)
    pp = _number("purchase price", pricing.get("purchase_price"), errors, warnings, lo=0, hi=10_000_000)
    if pp is not None:
        out["purchase_price"] = round(pp, 2)
    for f_ext, f_int in (("selling_gst_pct", "selling_gst_pct"), ("purchase_gst_pct", "purchase_gst_pct")):
        g = _number(f_ext.replace("_pct", " %").replace("_", " "), pricing.get(f_ext), errors, warnings, lo=0, hi=100)
        if g is not None:
            out[f_int] = round(g, 2)
            if round(g, 2) not in LEGAL_GST_SLABS:
                warnings.append(f"{f_ext} {g:g}% is not a standard GST slab")
    cb = pricing.get("cashback") or {"mode": "none"}
    mode = (cb.get("mode") if isinstance(cb, dict) else None) or "none"
    if mode not in ("none", "percent", "flat"):
        errors.append(f"cashback mode '{str(mode)[:20]}' must be none, percent or flat")
    elif mode == "percent":
        v = _number("cashback %", cb.get("value"), errors, warnings, required=True, lo=0, hi=100)
        if v is not None:
            out["cashback_pct"], out["cashback_flat"] = round(v, 2), 0.0
    elif mode == "flat":
        v = _number("cashback amount", cb.get("value"), errors, warnings, required=True, lo=0)
        if v is not None:
            if price is not None and v > price:
                errors.append("cashback amount cannot exceed the selling price")
            out["cashback_flat"], out["cashback_pct"] = round(v, 2), 0.0
    else:
        out["cashback_pct"], out["cashback_flat"] = 0.0, 0.0

    inv = rec.get("inventory") if isinstance(rec.get("inventory"), dict) else {}
    stock_raw = inv.get("stock")
    if stock_raw is None or stock_raw == "":
        out["stock"] = 0
        warnings.append("stock missing — set to 0")
    else:
        s = _number("stock", stock_raw, errors, warnings, lo=0, hi=10_000_000)
        if s is not None:
            if s != int(s):
                errors.append(f"stock must be a whole number (got {s:g})")
            else:
                out["stock"] = int(s)

    media = rec.get("media") if isinstance(rec.get("media"), dict) else {}
    cover, images = media.get("cover"), media.get("images")
    if cover is not None and not isinstance(cover, str):
        errors.append("cover image must be text (URL or data URI)")
    elif cover:
        out["image_url"] = cover
    if images is not None:
        if not isinstance(images, list):
            errors.append("images must be a list")
        elif len(images) > 15:
            errors.append(f"too many images ({len(images)}); at most 15")
        else:
            out["images"] = images

    var = rec.get("variants") if isinstance(rec.get("variants"), dict) else {}
    if var.get("items") is not None:
        if not isinstance(var["items"], list):
            errors.append("variants must be a list")
        else:
            out["variants"] = var["items"]
    for src, dst in (("has_variants", "has_variants"), ("chart", "variant_chart"), ("price_mode", "variant_price_mode")):
        if var.get(src) is not None:
            out[dst] = var[src]
    specs = rec.get("specifications")
    if specs is not None:
        if not isinstance(specs, list):
            errors.append("specifications must be a list")
        else:
            out["spec_tabs"] = specs

    attrs = rec.get("attributes") if isinstance(rec.get("attributes"), dict) else {}
    for k, v in attrs.items():
        if k in PROTECTED_FIELDS:
            warnings.append(f"protected field '{k}' ignored")
        elif _is_attr(k):
            out[k] = v
        else:
            extensions[k] = v
    ext = _safe_extensions(extensions, warnings)
    if ext:
        out["catalogue_extensions"] = ext
        warnings.append(f"{len(ext)} unrecognised field(s) kept for later: {', '.join(list(ext)[:5])}")

    cid = rec.get("catalogue_id")
    if cid is not None:
        if not isinstance(cid, str) or not re.fullmatch(r"[A-Za-z0-9_\-:.]{6,80}", cid):
            errors.append("catalogue_id is malformed")
        else:
            out["catalogue_id"] = cid
    return out, errors, warnings


def to_internal(rec: Any, version: int) -> Dict[str, Any]:
    """Run the migration chain from `version` to CURRENT, then validate."""
    if not isinstance(rec, dict):
        return {"internal": None, "errors": ["record is not an object"], "warnings": [], "migrations": []}
    warnings: List[str] = []
    migrations: List[str] = []
    cur, v = rec, version
    while SCHEMAS[v]["migrate_to_next"] is not None:
        cur = SCHEMAS[v]["migrate_to_next"](cur, warnings)
        migrations.append(f"v{v}→v{v + 1}")
        v += 1
    internal, errors, more = v2_to_internal(cur)
    return {"internal": internal, "errors": errors, "warnings": warnings + more, "migrations": migrations}


def export_record(prod: Dict[str, Any], version: int) -> Tuple[Dict[str, Any], List[str]]:
    if version not in SCHEMAS:
        raise CatalogueError("unsupported_version", f"Cannot export version {version}.",
                             {"supported_versions": sorted(SCHEMAS)})
    return SCHEMAS[version]["export"](prod)


def catalogue_id_for(vendor_id: str, product_id: str) -> str:
    """Stable, non-reversible public id (no internal ids leak into files)."""
    return "sc_" + hashlib.sha256(f"{vendor_id}:{product_id}".encode()).hexdigest()[:24]
