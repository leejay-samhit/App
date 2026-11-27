"""Supplier Format Setup (Nov 2026) — file parsing, field detection, mapping
adapters for JSON / CSV / Excel supplier files.

Every supplier format VERSION is a declarative mapping onto the canonical
Slangcart v2 record, which then goes through the single validation point
`core.catalogue.to_internal(…, 2)`. Nothing is evaluated or executed from a
file: values are read by key/column name only.

File type is decided from the bytes (never the extension):
  * xlsx — ZIP container holding xl/workbook.xml (macro workbooks refused)
  * json — first non-blank character `{` or `[`
  * csv  — UTF-8 text without NUL bytes
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core import catalogue as cat

FILE_TYPES = ("json", "csv", "xlsx")
MAX_SAMPLE_BYTES = 5 * 1024 * 1024
MAX_COLUMNS = 200
MAX_CELL = 20_000
XLSX_MAX_UNCOMPRESSED = 300 * 1024 * 1024
XLSX_MAX_ENTRIES = 5_000
XLSX_MAX_RATIO = 200
SAMPLE_ROWS = 200


class SupplierFileError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# ───────────────────────────── canonical targets ─────────────────────────────
# key → (canonical v2 path, kind, aliases). Paths starting with "@" are handled
# specially by the adapter.
TARGETS: Dict[str, Tuple[str, str, Tuple[str, ...]]] = {
    "supplier_product_id": ("@catalogue_id", "id", ("productid", "supplierproductid", "itemid", "itemcode", "productcode", "pid", "id", "code", "articleid", "articleno")),
    "supplier_sku": ("attributes.sku", "text", ("sku", "suppliersku", "skucode", "skuid", "partno", "partnumber", "modelno", "modelnumber", "itemsku")),
    "name": ("name", "text", ("name", "productname", "title", "producttitle", "itemname", "itemtitle", "product", "description1")),
    "description": ("description", "text", ("description", "productdescription", "desc", "details", "longdescription", "about", "itemdescription")),
    "brand": ("attributes.brand", "text", ("brand", "brandname", "make", "manufacturer", "company")),
    "category": ("category", "text", ("category", "categoryname", "maincategory", "department", "productcategory")),
    "sub_category": ("sub_category", "text", ("subcategory", "subcat", "subcategoryname", "childcategory")),
    "mrp": ("attributes.mrp", "number", ("mrp", "maximumretailprice", "listprice", "retailprice", "rrp")),
    "selling_price": ("pricing.selling_price", "number", ("sellingprice", "price", "saleprice", "offerprice", "sp", "rate", "salesprice", "unitprice")),
    "purchase_price": ("pricing.purchase_price", "number", ("purchaseprice", "costprice", "cost", "buyprice", "dealerprice", "wholesaleprice", "pp")),
    "gst_percent": ("pricing.selling_gst_pct", "number", ("gst", "gstpercent", "gstpercentage", "gstrate", "tax", "taxrate", "taxpercent", "igst")),
    "hsn_code": ("attributes.hsn_code", "text", ("hsn", "hsncode", "hsnsac", "hsnno")),
    "stock": ("inventory.stock", "number", ("stock", "qty", "quantity", "stockqty", "stockquantity", "inventory", "available", "availableqty", "onhand")),
    "unit": ("attributes.unit", "text", ("unit", "uom", "unitofmeasure", "units", "packunit")),
    "images": ("@images", "images", ("images", "image", "imageurl", "imageurls", "photo", "photos", "picture", "pictures", "img", "mainimage", "gallery")),
    "barcode": ("attributes.barcode", "text", ("barcode", "ean", "upc", "gtin", "ean13", "eancode")),
    "variants": ("variants.items", "list", ("variants", "variantlist", "options")),
    "size": ("attributes.attrs_size", "text", ("size", "sizes", "productsize")),
    "colour": ("attributes.attrs_colour", "text", ("colour", "color", "colours", "colors", "shade")),
    "weight": ("attributes.attrs_weight", "text", ("weight", "netweight", "grossweight", "wt", "weightkg", "weightg")),
    "dimensions": ("attributes.attrs_dimensions", "text", ("dimensions", "dimension", "size_lxwxh", "lxwxh", "measurements")),
    "attributes": ("@attributes", "object", ("attributes", "attrs", "specs", "specifications", "properties")),
    "warranty": ("attributes.warranty_summary", "text", ("warranty", "warrantyperiod", "guarantee")),
    "manufacturing_details": ("attributes.attrs_manufacturing", "text", ("manufacturingdetails", "manufacturedby", "madein", "countryoforigin", "origin", "mfgdetails")),
    "expiry_date": ("attributes.attrs_expiry_date", "text", ("expirydate", "expiry", "bestbefore", "expdate", "useby")),
}
#: Always mandatory (the canonical model cannot exist without them).
CORE_MANDATORY = ("name", "selling_price")
NUMERIC_KINDS = {"number"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


# ───────────────────────────── file type + parsing ─────────────────────────────

def sniff(head: bytes, total_size: int) -> str:
    """Decide the file type from its first bytes. Raises SupplierFileError."""
    if not head or total_size == 0:
        raise SupplierFileError("empty_file", "The file is empty.")
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        raise SupplierFileError("unsupported_type", "Old Excel (.xls) files aren't supported — save it as .xlsx or CSV.")
    if head.startswith(b"PK\x03\x04"):
        return "xlsx"                                # confirmed in open_xlsx (must hold xl/workbook.xml)
    if head[:4] in (b"%PDF", b"MZ\x90\x00", b"\x7fELF") or head[:2] == b"MZ" or head[:3] == b"\x1f\x8b\x08":
        raise SupplierFileError("unsupported_type", "This file type isn't supported. Use JSON, CSV or Excel (.xlsx).")
    text = head.lstrip(b"\xef\xbb\xbf").lstrip()
    if b"\x00" in head:
        raise SupplierFileError("unsupported_type", "This looks like a binary file. Use JSON, CSV or Excel (.xlsx).")
    if text[:1] in (b"{", b"["):
        return "json"
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as e:
        if e.start < len(head) - 4:                  # a cut multibyte char at the end is fine
            raise SupplierFileError("unsupported_type", "Text files must be UTF-8 encoded CSV.")
    return "csv"


def _check_zip(path: str) -> None:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise SupplierFileError("malformed_file", "This Excel file is damaged or not a real .xlsx file.")
    with z:
        infos = z.infolist()
        names = {i.filename for i in infos}
        if "xl/workbook.xml" not in names:
            raise SupplierFileError("unsupported_type", "This ZIP isn't an Excel workbook.")
        if any(n.lower().endswith("vbaproject.bin") for n in names):
            raise SupplierFileError("macro_workbook", "Workbooks with macros are refused. Save as a plain .xlsx.")
        if len(infos) > XLSX_MAX_ENTRIES:
            raise SupplierFileError("zip_bomb", "This workbook has too many parts.")
        total = 0
        for i in infos:
            if ".." in i.filename or i.filename.startswith("/"):
                raise SupplierFileError("path_traversal", "This workbook contains unsafe file paths.")
            total += i.file_size
            if i.compress_size and i.file_size / max(i.compress_size, 1) > XLSX_MAX_RATIO and i.file_size > 1024 * 1024:
                raise SupplierFileError("zip_bomb", "This workbook expands to an unsafe size.")
        if total > XLSX_MAX_UNCOMPRESSED:
            raise SupplierFileError("zip_bomb", "This workbook is too large once opened.")


def _clean_cell(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        if len(v) > MAX_CELL:
            raise SupplierFileError("cell_too_large", f"A cell is longer than {MAX_CELL} characters.")
        return v if v != "" else None
    if isinstance(v, (int, float, bool)):
        return v
    return str(v)                                     # dates etc. → text


def _headers(row: List[Any]) -> List[str]:
    hs = [str(h).strip() if h is not None else "" for h in row]
    while hs and not hs[-1]:
        hs.pop()
    if not any(hs):
        raise SupplierFileError("no_header", "The first row must hold column names.")
    if len(hs) > MAX_COLUMNS:
        raise SupplierFileError("too_many_columns", f"More than {MAX_COLUMNS} columns.")
    seen, out = set(), []
    for i, h in enumerate(hs):
        h = h or f"column_{i + 1}"
        if h in seen:
            raise SupplierFileError("duplicate_columns", f"Column '{h[:40]}' appears twice.")
        seen.add(h)
        out.append(h)
    return out


def iter_csv(path: str) -> Iterator[Dict[str, Any]]:
    csv.field_size_limit(MAX_CELL + 1)
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        head = f.read(64 * 1024)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(head, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(f, dialect)
        try:
            hs = _headers(next(reader))
        except StopIteration:
            raise SupplierFileError("empty_file", "The CSV file has no rows.")
        except csv.Error as e:
            raise SupplierFileError("malformed_file", f"The CSV can't be read: {str(e)[:80]}")
        try:
            for row in reader:
                if not any(c.strip() for c in row):
                    continue
                if len(row) > len(hs) and any(c.strip() for c in row[len(hs):]):
                    raise SupplierFileError("malformed_file", "A row has more values than there are columns.")
                yield {h: _clean_cell(row[i]) if i < len(row) else None for i, h in enumerate(hs)}
        except csv.Error as e:
            raise SupplierFileError("malformed_file", f"The CSV can't be read: {str(e)[:80]}")
        except UnicodeDecodeError:
            raise SupplierFileError("unsupported_type", "Text files must be UTF-8 encoded CSV.")


def iter_xlsx(path: str) -> Iterator[Dict[str, Any]]:
    _check_zip(path)
    import openpyxl                                  # uses defusedxml when installed (it is) → no XXE
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as e:
        raise SupplierFileError("malformed_file", f"This Excel file can't be opened ({type(e).__name__}).")
    try:
        ws = wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        hs = None
        for row in rows:
            if row and any(c not in (None, "") for c in row):
                hs = _headers(list(row))
                break
        if hs is None:
            raise SupplierFileError("empty_file", "The first sheet is empty.")
        for row in rows:
            if not row or all(c in (None, "") for c in row):
                continue
            yield {h: _clean_cell(row[i]) if i < len(row) else None for i, h in enumerate(hs)}
    finally:
        wb.close()


def json_items_path(doc_keys: List[str], first_values: Dict[str, Any]) -> Optional[str]:
    """For an object-rooted JSON file: the top-level key holding the record list."""
    lists = [k for k in doc_keys if isinstance(first_values.get(k), list)]
    if "products" in lists:
        return "products"
    for k in lists:
        v = first_values[k]
        if v and isinstance(v[0], dict):
            return k
    return None


def load_sample(path: str, file_type: str) -> Tuple[List[Dict[str, Any]], Optional[str], int]:
    """Small sample files only (≤5 MB): records (first SAMPLE_ROWS), items_path, total rows."""
    if file_type == "csv":
        recs, n = [], 0
        for r in iter_csv(path):
            n += 1
            if len(recs) < SAMPLE_ROWS:
                recs.append(r)
        return recs, None, n
    if file_type == "xlsx":
        recs, n = [], 0
        for r in iter_xlsx(path):
            n += 1
            if len(recs) < SAMPLE_ROWS:
                recs.append(r)
        return recs, None, n
    from core import json_scan as js
    import ijson
    with open(path, "rb") as f:
        try:
            scan = js.structure_scan(ijson.parse(f))
        except Exception as e:
            raise SupplierFileError("malformed_json", f"Not valid JSON ({type(e).__name__}).")
    crit = [x for x in scan["findings"] if x["severity"] in ("critical", "high")]
    if crit:
        raise SupplierFileError(crit[0]["code"], crit[0]["message"])
    with open(path, "rb") as f:
        doc = json.load(f)
    if isinstance(doc, list):
        recs, ip = doc, None
    elif isinstance(doc, dict):
        ip = json_items_path(list(doc.keys()), doc)
        if not ip:
            raise SupplierFileError("no_records", "No list of products was found in this JSON file.")
        recs = doc[ip]
    else:
        raise SupplierFileError("no_records", "The JSON file must hold a list of products.")
    recs = [r for r in recs if isinstance(r, dict)]
    if not recs:
        raise SupplierFileError("no_records", "No product records were found.")
    return recs[:SAMPLE_ROWS], ip, len(recs)


# ───────────────────────────── field discovery + mapping ─────────────────────────────

def _flatten(rec: Dict[str, Any], prefix: str = "", depth: int = 0) -> Iterator[Tuple[str, Any]]:
    for k, v in rec.items():
        p = f"{prefix}{k}"
        if isinstance(v, dict) and depth < 3 and v and not _norm(k) in TARGETS["attributes"][2]:
            yield from _flatten(v, p + ".", depth + 1)
        else:
            yield p, v


def _kind(v: Any) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)) or (isinstance(v, str) and cat._num(v) is not None):
        return "number"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "object"
    return "text"


def discover_fields(recs: List[Dict[str, Any]], file_type: str) -> List[Dict[str, Any]]:
    stats: Dict[str, Dict[str, Any]] = {}
    for r in recs:
        pairs = _flatten(r) if file_type == "json" else r.items()
        for p, v in pairs:
            s = stats.setdefault(p, {"path": p, "present": 0, "kinds": {}, "example": None})
            if v is None or v == "":
                continue
            s["present"] += 1
            k = _kind(v)
            s["kinds"][k] = s["kinds"].get(k, 0) + 1
            if s["example"] is None:
                s["example"] = (json.dumps(v)[:60] if isinstance(v, (list, dict)) else str(v)[:60])
    out = []
    for s in stats.values():
        s["kind"] = max(s["kinds"], key=s["kinds"].get) if s["kinds"] else "empty"
        s["fill_rate"] = round(s["present"] / max(len(recs), 1), 2)
        del s["kinds"]
        out.append(s)
    return out


def suggest_mapping(fields: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Deterministic suggestions. A target gets `confirmed: False` whenever the
    match is not an exact alias hit or more than one field qualifies."""
    used: set = set()
    out: Dict[str, Dict[str, Any]] = {}
    by_leaf = [(f, _norm(f["path"].split(".")[-1]), _norm(f["path"])) for f in fields]

    def cands(kind: str, aliases: Tuple[str, ...], exact: bool) -> List[str]:
        res = []
        for f, leaf, full in by_leaf:
            if f["path"] in used or f["kind"] == "empty":
                continue
            if f["kind"] not in COMPATIBLE[kind]:              # meaning, not just the name
                continue
            if kind in ("text", "id") and f["path"].split(".")[0] in ("variants", "specifications", "spec_tabs", "media", "pricing"):
                continue                                       # nested parts of other structures
            hit = (leaf in aliases or full in aliases) if exact else any(
                (len(a) >= 4 and a in leaf) or (len(a) >= 3 and leaf.startswith(a)) for a in aliases)
            if hit:
                res.append(f["path"])
        return res
    # pass 1: exact alias hits for every target (so "Barcode" can't be taken
    # by a partial "code" match first); pass 2: partial matches, unconfirmed
    for exact in (True, False):
        for key, (_, kind, aliases) in TARGETS.items():
            if key in out:
                continue
            c = cands(kind, aliases, exact)
            if not c:
                continue
            out[key] = {"source": c[0], "confidence": ("high" if len(c) == 1 else "medium") if exact else "low",
                        "confirmed": exact and len(c) == 1, "alternatives": c[1:4]}
            used.add(c[0])
    return out


# ───────────────────────────── definitions + adapter ─────────────────────────────

COMPATIBLE = {"text": {"text", "number"}, "id": {"text", "number"}, "number": {"number"}, "images": {"text", "list"},
              "list": {"list"}, "object": {"object"}}


def validate_mapping(mapping: Dict[str, Any], mandatory: List[str], fields: List[str],
                     kinds: Optional[Dict[str, str]] = None) -> Tuple[Dict[str, str], List[str]]:
    if not isinstance(mapping, dict):
        raise SupplierFileError("bad_mapping", "Mapping must be an object.")
    clean: Dict[str, str] = {}
    sources: set = set()
    for k, src in mapping.items():
        if k not in TARGETS:
            raise SupplierFileError("bad_mapping", f"Unknown product field '{str(k)[:40]}'.")
        if src in (None, ""):
            continue
        if not isinstance(src, str) or len(src) > 200 or src.startswith("$") or "__" in src:
            raise SupplierFileError("bad_mapping", f"Unsafe source field for {k}.")
        if src not in fields:
            raise SupplierFileError("bad_mapping", f"'{src[:60]}' is not a field in the sample file.")
        if src in sources:
            other = next(k2 for k2, s2 in clean.items() if s2 == src)
            raise SupplierFileError("bad_mapping", f"'{src[:60]}' is mapped to both {other.replace('_', ' ')} and "
                                    f"{k.replace('_', ' ')} — a column can feed only one product field.")
        kind = (kinds or {}).get(src)
        if kind and kind != "empty" and kind not in COMPATIBLE[TARGETS[k][1]]:
            raise SupplierFileError("bad_mapping", f"'{src[:60]}' holds {kind} values and can't fill {k.replace('_', ' ')} "
                                    f"(needs {' or '.join(sorted(COMPATIBLE[TARGETS[k][1]]))}).")
        sources.add(src)
        clean[k] = src
    mand = sorted(set(CORE_MANDATORY) | {m for m in (mandatory or []) if m in TARGETS})
    missing = [m for m in mand if m not in clean]
    if missing:
        raise SupplierFileError("missing_mandatory", "These required fields have no column: " + ", ".join(missing))
    if not ({"supplier_product_id", "supplier_sku", "barcode"} & set(clean)):
        raise SupplierFileError("no_identifier", "Map at least one of Supplier Product ID, Supplier SKU or Barcode "
                                "so re-imports update the same product instead of creating copies.")
    return clean, mand


def definition_hash(v: Dict[str, Any]) -> str:
    keys = ("format_id", "version", "file_type", "items_path", "mapping", "mandatory", "supplier_name")
    return hashlib.sha256(json.dumps({k: v.get(k) for k in keys}, sort_keys=True, default=str).encode()).hexdigest()[:24]


def get_value(defn: Dict[str, Any], rec: Dict[str, Any], src: str) -> Any:
    if defn["file_type"] != "json":
        return rec.get(src)
    cur: Any = rec
    for part in src.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _put(out: Dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur = out
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def stable_catalogue_id(supplier: str, value: Any) -> str:
    return "sp_" + hashlib.sha256(f"{_norm(supplier)}:{str(value).strip()}".encode()).hexdigest()[:24]


def adapt(defn: Dict[str, Any], rec: Any) -> Dict[str, Any]:
    """Raw supplier record → canonical v2 → core.catalogue validation."""
    if not isinstance(rec, dict):
        return {"internal": None, "errors": ["record is not an object"], "warnings": [], "migrations": []}
    v2: Dict[str, Any] = {}
    errors: List[str] = []
    for key, src in defn["mapping"].items():
        val = get_value(defn, rec, src)
        if val is None or val == "" or val == []:
            if key in defn.get("mandatory", []):
                errors.append(f"{key.replace('_', ' ')} is missing (column '{src[:40]}')")
            continue
        path, kind, _ = TARGETS[key]
        if kind == "number" and not isinstance(val, (int, float)):
            n = cat._num(str(val).replace(",", "").replace("₹", "").replace("%", "").strip())
            if n is None:
                errors.append(f"{key.replace('_', ' ')} '{str(val)[:20]}' is not a number")
                continue
            val = n
        if path == "@catalogue_id":
            v2["catalogue_id"] = stable_catalogue_id(defn["supplier_name"], val)
            _put(v2, "attributes.attrs_supplier_product_id", str(val)[:80])
        elif path == "@images":
            imgs = val if isinstance(val, list) else [s.strip() for s in re.split(r"[,\n|; ]+", str(val)) if s.strip()]
            imgs = [i for i in imgs if isinstance(i, str)]
            if imgs:
                v2.setdefault("media", {})["cover"] = imgs[0]
                v2["media"]["images"] = imgs[:15]
        elif path == "@attributes":
            if isinstance(val, dict):
                for k, v in list(val.items())[:50]:
                    if isinstance(v, (str, int, float, bool)):
                        _put(v2, f"attributes.attrs_{_norm(k)[:40]}", v)
        else:
            if kind == "text":
                val = str(val)
            _put(v2, path, val)
    if not v2.get("catalogue_id"):
        ident = (v2.get("attributes") or {}).get("sku") or (v2.get("attributes") or {}).get("barcode")
        if ident:
            v2["catalogue_id"] = stable_catalogue_id(defn["supplier_name"], f"sku:{ident}")
    res = cat.to_internal(v2, 2)
    if res["internal"] is not None and "stock" not in (v2.get("inventory") or {}):
        res["internal"].pop("stock", None)            # absent ≠ 0: never wipe stock on update
        res["warnings"] = [w for w in res["warnings"] if not w.startswith("stock missing")]
    res["errors"] = errors + res["errors"]
    res["migrations"] = [f"{defn['format_id']}@v{defn['version']}→slangcart.v2"]
    return res


def matches(defn: Dict[str, Any], file_type: str, items_path: Optional[str], columns: List[str],
            sample: List[Any]) -> bool:
    """Structural detection: same file type, same record location, and every
    mapped mandatory source present in the file."""
    if defn["file_type"] != file_type:
        return False
    if file_type == "json":
        if (defn.get("items_path") or None) != (items_path or None):
            return False
        recs = [r for r in sample[:20] if isinstance(r, dict)]
        if not recs:
            return False
        need = [defn["mapping"][m] for m in defn.get("mandatory", []) if m in defn["mapping"]]
        return all(any(get_value(defn, r, s) is not None for r in recs) for s in need)
    cols = set(columns)
    need = {defn["mapping"][m] for m in defn.get("mandatory", []) if m in defn["mapping"]}
    return need <= cols and len(set(defn["mapping"].values()) & cols) >= max(1, int(0.8 * len(defn["mapping"])))


def test_definition(defn: Dict[str, Any], recs: List[Dict[str, Any]], total_rows: int) -> Dict[str, Any]:
    """Dry-run conversion on the sample — staging only, nothing is written."""
    ok, rows = 0, []
    for i, r in enumerate(recs):
        res = adapt(defn, r)
        if res["errors"]:
            if len(rows) < 50:
                rows.append({"row": i + 1, "errors": res["errors"][:3]})
        else:
            ok += 1
    rate = ok / max(len(recs), 1)
    return {"tested_rows": len(recs), "total_rows": total_rows, "valid_rows": ok, "invalid_rows": len(recs) - ok,
            "row_errors": rows, "pass_rate": round(rate, 3), "passed": len(recs) > 0 and rate >= 0.9}


# ───────────────────────────── import-side conversion ─────────────────────────────

def to_json_array(src_path: str, file_type: str, dst_path: str) -> int:
    """Stream CSV/XLSX rows into a JSON array file so the JSON gateway pipeline
    (structure scan, ijson streaming, checkpoints) is reused unchanged."""
    rows = iter_csv(src_path) if file_type == "csv" else iter_xlsx(src_path)
    n = 0
    with open(dst_path, "w", encoding="utf-8") as out:
        out.write("[")
        for r in rows:
            out.write(("," if n else "") + json.dumps(r, ensure_ascii=False, default=str))
            n += 1
        out.write("]")
    return n


# ───────────────────────────── report safety ─────────────────────────────

def safe_cell(v: Any) -> Any:
    """Spreadsheet formula-injection guard for exported reports."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v
