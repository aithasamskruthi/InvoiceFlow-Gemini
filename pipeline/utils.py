"""Small shared helpers: parsing, normalisation, formatting."""
import re
from datetime import datetime

import config

_DATE_FORMATS = [
    "%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y", "%d %B %Y",
    "%b %d, %Y", "%B %d, %Y", "%d.%m.%Y", "%d-%b-%y", "%d/%m/%y",
]


def parse_date(s):
    """Return a date or None. Day-first formats (Indian convention) are tried before others."""
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(v):
    """'Rs. 1,00,300.00' -> 100300.0 ; returns None if not a number."""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"(?i)\b(?:inr|rs)\b\.?|₹", "", str(v)).replace(",", "")
    s = re.sub(r"[^\d.\-]", "", s)
    if s in ("", "-", "."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


_ABBR = {"pvt": "private", "ltd": "limited", "co": "company", "corp": "corporation",
         "inc": "incorporated"}


def norm_name(s):
    """Lower-case, strip punctuation, expand Pvt/Ltd/Co so 'Pvt. Ltd.' == 'Private Limited'."""
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(_ABBR.get(t, t) for t in s.split())


def norm_inv(s):
    return re.sub(r"\s+", "", str(s)).upper() if s else None


def norm_po(s):
    if not s:
        return None
    m = re.search(r"(?i)PO\s*[-_/]?\s*(\d+)", str(s))
    return f"PO-{m.group(1)}" if m else str(s).strip().upper()


def mask_acct(a):
    return f"ending {a[-4:]}" if a else "none"


def fmt_num(x):
    """Indian digit grouping without a currency symbol: 1234567.5 -> 12,34,567.50"""
    if x is None:
        return "-"
    neg = x < 0
    whole, frac = f"{abs(x):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if neg else "") + whole + "." + frac


def fmt_inr(x):
    return "-" if x is None else ("₹" + fmt_num(x) if x >= 0 else "-₹" + fmt_num(-x))


def tolerance(base):
    """Allowed difference: 2 % of the base or Rs 500, whichever is larger."""
    return round(max(abs(base or 0) * config.TOLERANCE_PCT / 100.0, config.TOLERANCE_ABS), 2)
