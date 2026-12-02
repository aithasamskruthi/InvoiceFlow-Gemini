"""Central settings and business assumptions. Change numbers here, nowhere else."""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
INVOICE_DIR = BASE_DIR / "invoices"
UPLOAD_DIR = BASE_DIR / "uploads"
CACHE_DIR = BASE_DIR / "cache"
DB_PATH = BASE_DIR / "invoice_ap.db"
for _d in (DATA_DIR, INVOICE_DIR, UPLOAD_DIR, CACHE_DIR):
    _d.mkdir(exist_ok=True)


def _get(name, default=""):
    """Read a setting from the environment, then from Streamlit secrets (for deployment)."""
    val = os.getenv(name)
    if val:
        return val
    try:
        import streamlit as st
        return str(st.secrets.get(name, default))
    except Exception:
        return default


# ---- Gemini ----
GEMINI_API_KEY = _get("GEMINI_API_KEY")
GEMINI_MODEL = _get("GEMINI_MODEL", "gemini-2.5-flash")

# ---- Optional email intake ----
IMAP_HOST = _get("IMAP_HOST", "imap.gmail.com")
IMAP_USER = _get("IMAP_USER")
IMAP_PASSWORD = _get("IMAP_PASSWORD")

# ---- Business assumptions (documented in the app + README) ----
BUYER_NAME = "Northwind Manufacturing Pvt Ltd"
CURRENCY = "INR"
TOLERANCE_PCT = 2.0            # invoice may differ from PO balance by +/- 2 %
TOLERANCE_ABS = 500.0          # ... or Rs 500, whichever is larger
DEFAULT_GST_RATE = 0.18        # used only when tax is embedded and the invoice states no rate
NEAR_DUP_DAYS = 7              # same vendor + same amount within N days = near-duplicate
VENDOR_MATCH_PASS = 90         # fuzzy name score >= 90 -> matched
VENDOR_MATCH_REVIEW = 75       # 75-89 -> partial match, human confirms; < 75 -> unknown
MIN_EXTRACTION_CONFIDENCE = 0.6
REQUIRED_FIELDS = ["vendor_name", "invoice_number", "invoice_date", "total"]

# Small pause between stages so the live run view is watchable in a demo (set 0 for tests)
STAGE_DELAY = 0.35
