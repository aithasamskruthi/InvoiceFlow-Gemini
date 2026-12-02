"""Stage 4: clean raw extracted fields and derive net / tax / gross amounts."""
import config
from .utils import norm_inv, norm_po, parse_amount, parse_date

LABELS = {"vendor_name": "vendor name", "invoice_number": "invoice number",
          "invoice_date": "invoice date", "total": "total amount"}


def normalize(raw, extraction_source="", warnings=None):
    notes = [raw.get("notes")] if raw.get("notes") else []
    date_raw = raw.get("invoice_date")
    date = parse_date(date_raw)
    if date_raw and date is None:
        notes.append(f"Invoice date '{date_raw}' could not be parsed.")

    items = []
    for it in raw.get("line_items") or []:
        items.append({"description": str(it.get("description") or ""),
                      "quantity": parse_amount(it.get("quantity")),
                      "unit_price": parse_amount(it.get("unit_price")),
                      "amount": parse_amount(it.get("amount"))})

    rate = parse_amount(raw.get("tax_rate_percent"))
    inv_no = (str(raw["invoice_number"]).strip() or None) if raw.get("invoice_number") else None
    gstin = str(raw["vendor_gstin"]).strip().upper() if raw.get("vendor_gstin") else None
    bank = "".join(ch for ch in str(raw["bank_account_number"]) if ch.isdigit()) if raw.get("bank_account_number") else None

    inv = {
        "vendor_name": (str(raw["vendor_name"]).strip() or None) if raw.get("vendor_name") else None,
        "vendor_gstin": gstin,
        "invoice_number": inv_no,
        "invoice_number_norm": norm_inv(inv_no),
        "invoice_date": date.isoformat() if date else None,
        "invoice_date_raw": date_raw,
        "po_reference": norm_po(raw.get("po_reference")),
        "po_reference_raw": raw.get("po_reference"),
        "currency": raw.get("currency") or config.CURRENCY,
        "line_items": items,
        "subtotal": parse_amount(raw.get("subtotal")),
        "tax_amount": parse_amount(raw.get("tax_amount")),
        "tax_rate": (rate / 100.0) if rate else None,
        "tax_included": bool(raw.get("tax_included_in_total")),
        "total": parse_amount(raw.get("total")),
        "bank_account": bank or None,
        "confidence": float(raw.get("confidence") or 0.0),
        "notes": " ".join(notes),
        "extraction_source": extraction_source,
        "extraction_warnings": warnings or [],
    }
    inv["missing_fields"] = [f for f in config.REQUIRED_FIELDS if inv.get(f) in (None, "")]
    _derive_amounts(inv)
    return inv


def _derive_amounts(inv):
    """Work out net (pre-tax), tax and gross, whichever way the vendor presented tax."""
    total, sub, tax = inv["total"], inv["subtotal"], inv["tax_amount"]
    rate = inv["tax_rate"] or config.DEFAULT_GST_RATE
    net = tax_v = gross = None
    if sub is not None:
        net = sub
        tax_v = tax if tax is not None else (round(total - sub, 2) if total is not None else None)
        gross = total
        basis = "tax shown separately; net = subtotal"
    elif inv["tax_included"] and total is not None:
        net = round(total / (1 + rate), 2)
        tax_v = round(total - net, 2)
        gross = total
        src = "stated on invoice" if inv["tax_rate"] else "default assumption"
        basis = f"tax embedded in total; backed out at {rate * 100:g}% ({src})"
    elif total is not None and tax is not None:
        net, tax_v, gross = round(total - tax, 2), tax, total
        basis = "net = total - tax"
    elif total is not None:
        net, gross = total, total
        basis = "tax treatment not stated; total used as-is"
    else:
        basis = "no usable amounts found"
    inv.update({"net": net, "tax": tax_v, "gross": gross, "tax_basis": basis})
