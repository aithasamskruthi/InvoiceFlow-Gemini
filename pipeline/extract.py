"""Stage 2-3: read the PDF, classify it (text vs scanned) and extract structured fields.

Extraction order in 'auto' mode:  cache  ->  Gemini  ->  local regex parser (text PDFs only).
The LLM is used for EXTRACTION ONLY. Every decision downstream is deterministic code.
"""
import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path

import pdfplumber

import config

PROMPT = """You are a precise accounts-payable data extraction engine.
Read the vendor invoice and return ONLY one JSON object (no markdown) with exactly these keys:
vendor_name (string|null) - the supplier/seller issuing the invoice, NOT the buyer / Bill To
vendor_gstin (string|null) - the supplier's GSTIN / tax id
invoice_number (string|null)
invoice_date (string|null) - exactly as printed
po_reference (string|null) - purchase order number if printed anywhere
currency (string) - ISO code, default "INR"
line_items (array of {description, quantity, unit_price, amount})
subtotal (number|null) - amount before tax, only if printed
tax_amount (number|null)
tax_rate_percent (number|null)
tax_included_in_total (boolean|null) - true if the invoice says tax is included / inclusive in the total
total (number|null) - final amount payable as printed
bank_account_number (string|null)
confidence (number 0-1) - your confidence that the fields above are correct
notes (string) - anything unclear, illegible or suspicious
Rules: use null when a field is absent or illegible. NEVER guess or invent values, especially
invoice_number and total. Amounts must be plain numbers with no currency symbols or thousands separators."""

KEYS = ["vendor_name", "vendor_gstin", "invoice_number", "invoice_date", "po_reference", "currency",
        "line_items", "subtotal", "tax_amount", "tax_rate_percent", "tax_included_in_total", "total",
        "bank_account_number", "confidence", "notes"]


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_pdf(path):
    """Return (page_count, text_layer_text). Raises if the file is not a readable PDF."""
    with pdfplumber.open(path) as pdf:
        pages = len(pdf.pages)
        text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    return pages, text


def classify(text):
    return "text" if len((text or "").strip()) >= 60 else "scanned"


# ---------------- cache ----------------
def _cache_path(h):
    return config.CACHE_DIR / f"{h}.json"


def load_cache(h):
    p = _cache_path(h)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return None
    return None


def save_cache(h, fields, source):
    _cache_path(h).write_text(json.dumps(
        {"fields": fields, "source": source, "saved_at": datetime.now().isoformat(timespec="seconds")}, indent=2))


# ---------------- Gemini ----------------
def _parse_json(text):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    data = json.loads(t)
    if isinstance(data, list):
        data = data[0]
    return data


def _gemini_extract(path, text, doc_type):
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=config.GEMINI_API_KEY)
    cfg = types.GenerateContentConfig(response_mime_type="application/json", temperature=0)
    if doc_type == "text":
        contents = [PROMPT, "INVOICE TEXT:\n" + text]
    else:
        contents = [PROMPT + "\nThe invoice is a scanned image inside the attached PDF.",
                    types.Part.from_bytes(data=Path(path).read_bytes(), mime_type="application/pdf")]
    last = None
    for _ in range(2):
        try:
            resp = client.models.generate_content(model=config.GEMINI_MODEL, contents=contents, config=cfg)
            return _parse_json(resp.text)
        except Exception as e:  # rate limit, bad JSON, network...
            last = e
            time.sleep(2.5)
    raise last


# ---------------- local fallback parser (text PDFs) ----------------
_AMT = r"([\d,]+\.\d{2})"
_DATE_TOK = (r"(\d{1,2}[-/ ][A-Za-z]{3,9}[-/ ,]*\d{2,4}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2})")


def _find(pattern, text, flags=re.I | re.M):
    m = re.search(pattern, text, flags)
    return m.group(1) if m else None


def _num(s):
    return float(s.replace(",", "")) if s else None


def local_extract(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    vendor = next((l for l in lines if not re.fullmatch(r"(?i)(tax\s+)?invoice", l)), None)
    inv_no = _find(r"(?:Invoice\s*(?:No\.?|Number|#)|Inv\.?\s*(?:No\.?|#)|Bill\s*No\.?)[ \t]*[:\-]?[ \t]*"
                   r"([A-Z0-9][A-Z0-9\-/]*)", text)
    date = (_find(r"Invoice\s*Date[ \t]*[:\-]?[ \t]*" + _DATE_TOK, text)
            or _find(r"\bDated?\b[ \t]*[:\-]?[ \t]*" + _DATE_TOK, text))
    po = _find(r"\b(PO[-\s]?\d{3,6})\b", text)
    gstin = _find(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9])\b", text, 0)
    # tax rate: only from tax lines ("GST @ 18%", "Tax (12%)") or "incl. GST @ 18%", never from item descriptions
    rate = (_find(r"^\s*(?:IGST|CGST|SGST|GST|Tax)\b[^\n]*?(?:@|\()\s*(\d{1,2}(?:\.\d+)?)\s*%", text)
            or _find(r"(?:GST|tax)\s*@\s*(\d{1,2}(?:\.\d+)?)\s*%", text))
    sub = _find(r"^\s*(?:Sub\s*-?\s*total|Taxable\s*(?:Value|Amount)|Net\s*Amount)\b[^\n]*?" + _AMT + r"\s*$", text)
    taxes = re.findall(r"^\s*(?:IGST|CGST|SGST|GST|Tax)\b[^\n]*?" + _AMT + r"\s*$", text, re.I | re.M)
    totals = re.findall(r"^\s*(?:Grand\s*Total|Invoice\s*Total|Total(?:\s*Amount)?(?:\s*(?:Payable|Due))?|"
                        r"Amount\s*Payable)\b[^\n]*?" + _AMT + r"\s*$", text, re.I | re.M)
    included = bool(re.search(r"incl(?:usive|\.|uding)?\s*(?:of\s*)?(?:GST|tax)", text, re.I))
    bank = _find(r"(?:A/C|Account)\s*(?:No\.?|Number)?[ \t]*[:\-]?[ \t]*(\d{9,18})", text)
    items = []
    for l in lines:
        m = re.match(r"^(.+?)\s+(\d+(?:\.\d+)?)\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})$", l)
        if m:
            items.append({"description": m.group(1), "quantity": float(m.group(2)),
                          "unit_price": _num(m.group(3)), "amount": _num(m.group(4))})
    found = sum(x is not None for x in (vendor, inv_no, date, totals[-1] if totals else None))
    return {
        "vendor_name": vendor, "vendor_gstin": gstin, "invoice_number": inv_no, "invoice_date": date,
        "po_reference": po, "currency": "INR", "line_items": items, "subtotal": _num(sub),
        "tax_amount": round(sum(_num(t) for t in taxes), 2) if taxes else None,
        "tax_rate_percent": float(rate) if rate else None, "tax_included_in_total": included or None,
        "total": _num(totals[-1]) if totals else None, "bank_account_number": bank,
        "confidence": round(0.5 + 0.1 * found, 2),
        "notes": "Parsed by the built-in regex fallback parser (no LLM).",
    }


# ---------------- orchestration ----------------
def _clean(data):
    out = {k: data.get(k) for k in KEYS}
    out["line_items"] = data.get("line_items") or []
    out["currency"] = data.get("currency") or "INR"
    try:
        out["confidence"] = float(data.get("confidence")) if data.get("confidence") is not None else 0.7
    except (TypeError, ValueError):
        out["confidence"] = 0.7
    return out


def extract(path, text, doc_type, mode, h):
    """Return {'fields', 'source', 'warnings'}. 'source' is 'none' when nothing could be extracted."""
    warnings = []
    if mode == "auto":
        cached = load_cache(h)
        if cached:
            return {"fields": _clean(cached["fields"]), "source": f"cache ({cached.get('source', 'unknown')})",
                    "warnings": warnings}
    if mode in ("auto", "gemini"):
        if config.GEMINI_API_KEY:
            try:
                fields = _clean(_gemini_extract(path, text, doc_type))
                save_cache(h, fields, "gemini")
                return {"fields": fields, "source": "gemini", "warnings": warnings}
            except Exception as e:
                warnings.append(f"Gemini extraction failed ({type(e).__name__}: {str(e)[:120]}).")
        else:
            warnings.append("No GEMINI_API_KEY configured.")
    if mode in ("auto", "local") and doc_type == "text":
        if mode == "auto" and warnings:
            warnings.append("Fell back to the local regex parser.")
        return {"fields": _clean(local_extract(text)), "source": "local-parser", "warnings": warnings}
    if doc_type == "scanned":
        warnings.append("Scanned invoices need Gemini vision (or a cached extraction); none was available.")
    return {"fields": _clean({}), "source": "none", "warnings": warnings}
