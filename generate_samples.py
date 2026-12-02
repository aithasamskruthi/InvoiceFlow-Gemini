"""Generates the vendor master, PO register and 14 sample invoice PDFs (one per test scenario).

Run once:  python generate_samples.py
Re-running is safe; it rewrites data/*.csv, invoices/*.pdf and invoices/manifest.json.
"""
import csv
import hashlib
import json
import random
import tempfile
from datetime import datetime
from pathlib import Path

import pymupdf as fitz  # PyMuPDF
from PIL import Image, ImageChops, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

import config
from pipeline.utils import fmt_num

# ------------------------------------------------------------------ master data
VENDORS = [
    dict(vendor_id="V001", legal_name="Apex Office Supplies Pvt Ltd", aliases="Apex Office Supplies|Apex Office",
         status="approved", status_note="", bank_account="50100234567890", tax_id="29AABCA1234F1Z5",
         gst_rate="0.18", email="billing@apexoffice.example", bank_name="HDFC Bank, Bengaluru", ifsc="HDFC0001234",
         address="14 Residency Road|Bengaluru, Karnataka 560025"),
    dict(vendor_id="V002", legal_name="Bluewave Logistics Private Limited", aliases="Bluewave Logistics|Bluewave",
         status="approved", status_note="", bank_account="60200345678901", tax_id="27AABCB2345G1Z6",
         gst_rate="0.18", email="accounts@bluewave.example", bank_name="ICICI Bank, Mumbai", ifsc="ICIC0002345",
         address="Plot 22, MIDC Andheri East|Mumbai, Maharashtra 400093"),
    dict(vendor_id="V003", legal_name="Cedar IT Services LLP", aliases="Cedar IT|Cedar IT Services",
         status="approved", status_note="", bank_account="70300456789012", tax_id="06AABFC3456H1Z7",
         gst_rate="0.18", email="finance@cedarit.example", bank_name="Axis Bank, Gurugram", ifsc="UTIB0003456",
         address="Tower B, Cyber Hub|Gurugram, Haryana 122002"),
    dict(vendor_id="V004", legal_name="Delta Packaging Co.", aliases="Delta Packaging",
         status="approved", status_note="", bank_account="80400567890123", tax_id="24AABCD4567J1Z8",
         gst_rate="0.12", email="sales@deltapack.example", bank_name="SBI, Ahmedabad", ifsc="SBIN0004567",
         address="Survey 41, GIDC Vatva|Ahmedabad, Gujarat 382445"),
    dict(vendor_id="V005", legal_name="Evergreen Facilities Management Pvt Ltd", aliases="Evergreen Facilities|Evergreen FM",
         status="approved", status_note="", bank_account="90500678901234", tax_id="33AABCE5678K1Z9",
         gst_rate="0.18", email="ar@evergreenfm.example", bank_name="Kotak Bank, Chennai", ifsc="KKBK0005678",
         address="88 Anna Salai|Chennai, Tamil Nadu 600002"),
    dict(vendor_id="V006", legal_name="Falcon Stationers", aliases="Falcon Stationery",
         status="blocked", status_note="Blocked by procurement: failed compliance review (Aug 2026).",
         bank_account="11600789012345", tax_id="19AABCF6789L1Z1", gst_rate="0.18",
         email="orders@falcon.example", bank_name="PNB, Kolkata", ifsc="PUNB0006789",
         address="5 Park Street|Kolkata, West Bengal 700016"),
    dict(vendor_id="V007", legal_name="Horizon Catering Services", aliases="Horizon Catering",
         status="approved", status_note="", bank_account="22700890123456", tax_id="07AABCH7890M1Z2",
         gst_rate="0.18", email="events@horizoncatering.example", bank_name="Yes Bank, Delhi", ifsc="YESB0007890",
         address="12 Nehru Place|New Delhi 110019"),
]

POS = [  # po_number, vendor_id, description, net_amount, consumed_net, status, issue_date
    ("PO-0900", "V001", "Printer toner bulk order (Oct)", 40000, 40000, "closed", "2026-09-30"),
    ("PO-0950", "V002", "Warehouse transfers (Nov, paid)", 62500, 62500, "closed", "2026-11-02"),
    ("PO-1001", "V001", "Office stationery and printer consumables", 85000, 0, "open", "2026-11-05"),
    ("PO-1002", "V002", "Freight and logistics services - Nov 2026", 120000, 0, "open", "2026-11-03"),
    ("PO-1003", "V003", "Annual software support - Q4 2026", 50000, 0, "open", "2026-10-28"),
    ("PO-1004", "V004", "Corrugated packaging materials", 64000, 0, "open", "2026-11-08"),
    ("PO-1005", "V005", "Facility management retainer (3 phases)", 200000, 0, "open", "2026-11-01"),
    ("PO-1006", "V001", "Ergonomic office chairs", 30000, 0, "open", "2026-11-12"),
    ("PO-1007", "V007", "Corporate event catering", 100000, 0, "open", "2026-11-10"),
    ("PO-1008", "V002", "Warehouse transfer services (Nov)", 62500, 0, "open", "2026-11-15"),
    ("PO-1009", "V003", "Network cabling and installation", 75000, 0, "open", "2026-11-09"),
    ("PO-1010", "V006", "Bulk stationery order", 25000, 0, "open", "2026-11-04"),
]

V = {v["vendor_id"]: v for v in VENDORS}
UNKNOWN = dict(legal_name="Zenith Trade Links", tax_id="07AAFCZ9876K1Z3", bank_account="30011122233344",
               bank_name="Federal Bank, Delhi", ifsc="FDRL0009876", address="Unit 9, Okhla Phase II|New Delhi 110020")

# ------------------------------------------------------------------ the 14 scenarios
# expect = decision + the key checks that must come out a certain way (verified by tests/run_scenarios.py)
SAMPLES = [
    dict(order=1, file="01_apex_happy_path.pdf", title="Happy path: clean invoice, exact PO match",
         scenario="Clean text PDF, explicit PO, amounts match to the rupee. Everything passes.",
         expected="Approve", expect={"amount_vs_po": "pass", "bank_details": "pass"}, edge=None,
         vendor="V001", layout="A", inv_no="INV-A-1001", date="2026-11-24", po="PO-1001", gst=0.18, tax="separate",
         items=[("A4 copier paper (500 sheets)", 100, 450), ("Toner cartridges", 20, 1500), ("Desk organisers", 50, 200)]),
    dict(order=2, file="02_bluewave_itemised_alias_name.pdf", title="Different layout + vendor name variant + 1% variance",
         scenario="Another vendor's layout (IGST, dd/mm/yyyy). Name printed as 'Pvt. Ltd.' vs 'Private Limited' in the master. "
                  "Invoice is +1.0% over the PO, inside the 2% tolerance.",
         expected="Approve", expect={"vendor_identity": "pass", "amount_vs_po": "pass"}, edge=None,
         vendor="V002", print_name="Bluewave Logistics Pvt. Ltd.", layout="B", inv_no="BW/2026/127", date="2026-11-25",
         po="PO-1002", gst=0.18, tax="separate",
         items=[("Linehaul Mumbai-Delhi (trips)", 2, 45000), ("Last-mile delivery (drops)", 30, 1040)]),
    dict(order=3, file="03_cedar_tax_embedded.pdf", title="Tax embedded in the total",
         scenario="Only a GST-inclusive total (59,000) is shown. The process backs out 18% to get a net of 50,000 "
                  "and matches it to the PO.",
         expected="Approve", expect={"amount_vs_po": "pass"}, edge=None,
         vendor="V003", layout="C", inv_no="CIT-2611-04", date="2026-11-23", po="PO-1003", gst=0.18, tax="inclusive",
         items=[("Annual software support - Q4 2026 (incl. GST)", 1, 59000)]),
    dict(order=4, file="04_delta_bundled_no_po.pdf", title="Bundled line item and no PO number",
         scenario="One bundled lump-sum line and no PO reference. Delta has exactly one open PO that fits, so the PO "
                  "is inferred, but never auto-approved on an inference.",
         expected="Hold", expect={"po_reference": "warn"}, edge=None,
         vendor="V004", layout="C", inv_no="DPC/11/0456", date="2026-11-22", po=None, gst=0.12, tax="separate",
         items=[("Packaging materials as per order (bundled)", 1, 64000)]),
    dict(order=5, file="05a_evergreen_split_part1.pdf", title="EDGE 1a: Split PO, invoice 1 of 3",
         scenario="Phase 1 (80,000) against a 200,000 PO. Partial billing: checked against the PO balance, not the full value.",
         expected="Approve", expect={"amount_vs_po": "pass"}, edge="Edge 1: Split PO",
         vendor="V005", layout="A", inv_no="EFM-2611-001", date="2026-11-10", po="PO-1005", gst=0.18, tax="separate",
         items=[("Facility management retainer - Phase 1 (40%)", 1, 80000)]),
    dict(order=6, file="05b_evergreen_split_part2.pdf", title="EDGE 1b: Split PO, invoice 2 of 3",
         scenario="Phase 2 (70,000). Remaining balance is now 120,000, so this is approved and 50,000 stays open.",
         expected="Approve", expect={"amount_vs_po": "pass"}, edge="Edge 1: Split PO",
         vendor="V005", layout="A", inv_no="EFM-2611-002", date="2026-11-18", po="PO-1005", gst=0.18, tax="separate",
         items=[("Facility management retainer - Phase 2 (35%)", 1, 70000)]),
    dict(order=7, file="05c_evergreen_split_part3_over_balance.pdf", title="EDGE 1c: Split PO, invoice 3 exceeds balance",
         scenario="Phase 3 bills 60,000 but only 50,000 is left on the PO. It would have passed against the full PO value; "
                  "against the real remaining balance it fails.",
         expected="Hold", expect={"amount_vs_po": "fail"}, edge="Edge 1: Split PO",
         vendor="V005", layout="A", inv_no="EFM-2611-003", date="2026-11-26", po="PO-1005", gst=0.18, tax="separate",
         items=[("Facility management retainer - Phase 3 (final)", 1, 60000)]),
    dict(order=8, file="06_apex_changed_bank_account.pdf", title="EDGE 2: Changed bank account (fraud pattern)",
         scenario="Everything else is perfect, but the bank account differs from the vendor master. Classic payment-fraud "
                  "pattern: hold and verify by phone.",
         expected="Hold", expect={"bank_details": "fail", "amount_vs_po": "pass"}, edge="Edge 2: Changed bank details",
         vendor="V001", bank="50100999888777", layout="A", inv_no="INV-A-1002", date="2026-11-26", po="PO-1006",
         gst=0.18, tax="separate", items=[("Ergonomic office chairs", 6, 5000)]),
    dict(order=9, file="07_apex_duplicate_invoice.pdf", title="Exact duplicate of an already paid invoice",
         scenario="Same vendor and invoice number as one paid on 14 Oct (in the payment history). Rejected to prevent double payment.",
         expected="Reject", expect={"duplicate_exact": "fail"}, edge="Bonus: duplicate",
         vendor="V001", layout="A", inv_no="INV-A-0412", date="2026-10-14", po="PO-0900", gst=0.18, tax="separate",
         items=[("Printer toner bulk order", 20, 2000)]),
    dict(order=10, file="08_bluewave_near_duplicate.pdf", title="Near-duplicate: same amount, new number, 4 days later",
         scenario="Different invoice number but the same vendor, the same amount and a date 4 days after a paid invoice. "
                  "Could be a re-issue, so hold, don't reject.",
         expected="Hold", expect={"duplicate_near": "warn", "duplicate_exact": "pass"}, edge="Bonus: near-duplicate",
         vendor="V002", layout="B", inv_no="BW/2026/131", date="2026-11-24", po="PO-1008", gst=0.18, tax="separate",
         items=[("Warehouse transfer services", 1, 62500)]),
    dict(order=11, file="09_cedar_scanned_missing_invoice_no.pdf", title="EDGE 3: Scanned image, invoice number missing",
         scenario="A skewed, noisy scan with no text layer and a blank invoice-number field. Read by vision, the process "
                  "flags the missing field and refuses to guess.",
         expected="Hold", expect={"required_fields": "fail"}, edge="Edge 3: Scanned + missing field",
         vendor="V003", layout="B", inv_no=None, date="2026-11-26", po="PO-1009", gst=0.18, tax="separate", scanned=True,
         items=[("Network cabling and installation", 1, 75000)]),
    dict(order=12, file="10_horizon_embedded_tax_over_po.pdf", title="EDGE 4: Embedded tax pushes net 3% over the PO",
         scenario="Gross 1,21,540 looks close to the PO, but backing out 18% GST gives a net of 1,03,000, which is 3% over "
                  "the 1,00,000 PO and outside tolerance.",
         expected="Hold", expect={"amount_vs_po": "fail"}, edge="Edge 4: Embedded tax over tolerance",
         vendor="V007", layout="C", inv_no="HCS-1187", date="2026-11-25", po="PO-1007", gst=0.18, tax="inclusive",
         items=[("Corporate event catering - 150 guests", 1, 121540)]),
    dict(order=13, file="11_falcon_blocked_vendor.pdf", title="Blocked vendor",
         scenario="A perfectly formatted invoice from a vendor procurement has blocked. Rejected regardless of the PO.",
         expected="Reject", expect={"vendor_status": "fail"}, edge="Bonus: blocked vendor",
         vendor="V006", layout="A", inv_no="FS-7781", date="2026-11-21", po="PO-1010", gst=0.18, tax="separate",
         items=[("Bulk stationery order", 1, 25000)]),
    dict(order=14, file="12_zenith_unknown_vendor.pdf", title="Unknown vendor, no PO",
         scenario="A vendor that is not in the master and quotes no PO. Held for onboarding and verification.",
         expected="Hold", expect={"vendor_identity": "fail", "po_reference": "fail"}, edge="Bonus: unknown vendor",
         vendor=None, layout="B", inv_no="ZTL-0099", date="2026-11-27", po=None, gst=0.18, tax="separate",
         items=[("Consulting services", 1, 18000)]),
]

LAYOUTS = {
    "A": dict(inv="Invoice No:", date="Invoice Date:", po="PO Ref:", sub="Subtotal", tax="GST @ {r}%",
              total="Total", incl="Amount Payable (incl. GST @ {r}%)", datefmt="%d-%b-%Y", band=False,
              title="TAX INVOICE", accent="#1F3A5F"),
    "B": dict(inv="Invoice #:", date="Date:", po="Purchase Order:", sub="Taxable Value", tax="IGST @ {r}%",
              total="Grand Total", incl="Amount Payable (incl. GST @ {r}%)", datefmt="%d/%m/%Y", band=True,
              title="TAX INVOICE", accent="#0B6E4F"),
    "C": dict(inv="Inv. No.:", date="Dated:", po="Your Order No:", sub="Net Amount", tax="Tax ({r}%)",
              total="Invoice Total", incl="Amount Payable (incl. GST @ {r}%)", datefmt="%Y-%m-%d", band=False,
              title="INVOICE", accent="#6B2D5C"),
}


def _qty(q):
    return str(int(q)) if float(q) == int(q) else str(q)


def compute(s):
    items = [(d, q, r, round(q * r, 2)) for d, q, r in s["items"]]
    sub = round(sum(i[3] for i in items), 2)
    if s["tax"] == "separate":
        tax = round(sub * s["gst"], 2)
        return items, sub, tax, round(sub + tax, 2)
    return items, sub, None, sub  # inclusive: line amounts already contain tax


def draw(c, s, vend):
    L = LAYOUTS[s["layout"]]
    items, sub, tax, total = compute(s)
    W, H = A4
    accent = colors.HexColor(L["accent"])
    name = s.get("print_name") or vend["legal_name"]
    y = H - 50
    if L["band"]:
        c.setFillColor(accent)
        c.rect(0, H - 80, W, 80, fill=1, stroke=0)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 18)
        c.drawString(40, H - 48, name)
        c.setFillColor(colors.black)
        y = H - 100
    else:
        c.setFillColor(accent)
        c.setFont("Helvetica-Bold", 17)
        c.drawString(40, y, name)
        c.setFillColor(colors.black)
        y -= 16
    c.setFont("Helvetica", 9)
    for line in vend["address"].split("|"):
        c.drawString(40, y, line)
        y -= 12
    c.drawString(40, y, f"GSTIN: {vend['tax_id']}")
    y -= 26
    c.setFont("Helvetica-Bold", 13)
    c.drawString(40, y, L["title"])
    y -= 24
    date_str = datetime.strptime(s["date"], "%Y-%m-%d").strftime(L["datefmt"])
    rows = [(L["inv"], s["inv_no"] or "________"), (L["date"], date_str)]
    if s["po"]:
        rows.append((L["po"], s["po"]))
    rows += [("Bill To:", config.BUYER_NAME), ("Currency:", "INR")]
    for lab, val in rows:
        c.setFont("Helvetica-Bold", 10)
        c.drawString(40, y, lab)
        c.setFont("Helvetica", 10)
        c.drawString(150, y, val)
        y -= 15
    y -= 12
    c.setFillColor(colors.HexColor("#EDEDED"))
    c.rect(40, y - 4, 515, 16, fill=1, stroke=0)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(44, y, "Description")
    c.drawRightString(360, y, "Qty")
    c.drawRightString(440, y, "Rate")
    c.drawRightString(550, y, "Amount")
    y -= 18
    c.setFont("Helvetica", 9)
    for d, q, r, a in items:
        c.drawString(44, y, d)
        c.drawRightString(360, y, _qty(q))
        c.drawRightString(440, y, fmt_num(r))
        c.drawRightString(550, y, fmt_num(a))
        y -= 14
    c.line(40, y + 4, 555, y + 4)
    y -= 12
    rate_s = f"{s['gst'] * 100:g}"

    def trow(label, val, bold=False, x=380):
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 10)
        c.drawString(x, y, label)
        c.drawRightString(550, y, fmt_num(val))

    if s["tax"] == "separate":
        trow(L["sub"], sub)
        y -= 14
        trow(L["tax"].format(r=rate_s), tax)
        y -= 16
        trow(L["total"], total, bold=True)
    else:
        trow(L["incl"].format(r=rate_s), total, bold=True, x=290)
    y -= 40
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, y, "Bank Details")
    y -= 14
    c.setFont("Helvetica", 9)
    acct = s.get("bank") or vend["bank_account"]
    for line in (f"Bank: {vend['bank_name']}", f"A/C No: {acct}", f"IFSC: {vend['ifsc']}",
                 "Payment Terms: Net 30 days", "This is a computer generated invoice."):
        c.drawString(40, y, line)
        y -= 12


def make_scanned(src_pdf, out_pdf):
    """Rasterise the page, skew it slightly and add noise, then save as an image-only PDF (no text layer)."""
    doc = fitz.open(src_pdf)
    pix = doc[0].get_pixmap(dpi=110)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples).convert("L")
    img = img.rotate(1.1, expand=True, fillcolor=255, resample=Image.BICUBIC)
    noise = Image.effect_noise(img.size, 14)
    img = ImageChops.add(img, noise, scale=1, offset=-128)
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    img.convert("RGB").save(out_pdf, "PDF", resolution=110)
    doc.close()


def main():
    config.INVOICE_DIR.mkdir(exist_ok=True)
    config.DATA_DIR.mkdir(exist_ok=True)
    config.CACHE_DIR.mkdir(exist_ok=True)
    # --- data files
    with open(config.DATA_DIR / "vendors.csv", "w", newline="") as f:
        cols = ["vendor_id", "legal_name", "aliases", "status", "status_note", "bank_account", "tax_id",
                "gst_rate", "email", "bank_name", "ifsc", "address"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(VENDORS)
    with open(config.DATA_DIR / "pos.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["po_number", "vendor_id", "description", "net_amount", "consumed_net", "status", "issue_date"])
        w.writerows(POS)
    # --- invoices
    manifest = []
    for s in SAMPLES:
        vend = V[s["vendor"]] if s["vendor"] else UNKNOWN
        out = config.INVOICE_DIR / s["file"]
        if s.get("scanned"):
            tmp = Path(tempfile.mkdtemp()) / "tmp.pdf"
            c = canvas.Canvas(str(tmp), pagesize=A4, invariant=1)
            draw(c, s, vend)
            c.save()
            make_scanned(tmp, out)
            _seed_cache(out, s, vend)
        else:
            c = canvas.Canvas(str(out), pagesize=A4, invariant=1)
            draw(c, s, vend)
            c.save()
        manifest.append({k: s[k] for k in ("order", "file", "title", "scenario", "expected", "expect", "edge")})
        print("wrote", out.name)
    (config.INVOICE_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"\n{len(SAMPLES)} sample invoices + data/vendors.csv + data/pos.csv + manifest.json written.")


def _seed_cache(pdf_path, s, vend):
    """Pre-seed the extraction cache for the scanned sample so the demo is safe offline.
    The first fresh Gemini run (mode 'Gemini only') overwrites this entry with a real extraction."""
    items, sub, tax, total = compute(s)
    L = LAYOUTS[s["layout"]]
    fields = {
        "vendor_name": vend["legal_name"], "vendor_gstin": vend["tax_id"], "invoice_number": None,
        "invoice_date": datetime.strptime(s["date"], "%Y-%m-%d").strftime(L["datefmt"]),
        "po_reference": s["po"], "currency": "INR",
        "line_items": [{"description": d, "quantity": q, "unit_price": r, "amount": a} for d, q, r, a in items],
        "subtotal": sub, "tax_amount": tax, "tax_rate_percent": s["gst"] * 100, "tax_included_in_total": False,
        "total": total, "bank_account_number": vend["bank_account"], "confidence": 0.78,
        "notes": "Scanned image. The invoice number field is blank/illegible.",
    }
    h = hashlib.sha256(Path(pdf_path).read_bytes()).hexdigest()
    (config.CACHE_DIR / f"{h}.json").write_text(json.dumps(
        {"fields": fields, "source": "pre-seeded demo cache", "saved_at": datetime.now().isoformat(timespec="seconds")},
        indent=2))


if __name__ == "__main__":
    main()
