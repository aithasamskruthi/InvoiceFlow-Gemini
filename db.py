"""SQLite persistence: runs (audit trail), PO ledger, vendor master (CSV)."""
import json
import sqlite3
from datetime import datetime

import pandas as pd

import config
from pipeline.utils import norm_name, parse_date

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, created_at TEXT, filename TEXT, file_path TEXT, file_hash TEXT,
  source TEXT, sender TEXT, subject TEXT, extraction_source TEXT, doc_type TEXT,
  vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, invoice_number_norm TEXT, invoice_date TEXT,
  po_number TEXT, po_match TEXT, net_amount REAL, gross_amount REAL,
  decision TEXT, risk TEXT, final_status TEXT, summary TEXT,
  reasons_json TEXT, next_steps_json TEXT, extracted_json TEXT, checks_json TEXT, stages_json TEXT,
  duration_ms INTEGER, reviewer_note TEXT, reviewed_at TEXT, is_seed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pos (
  po_number TEXT PRIMARY KEY, vendor_id TEXT, description TEXT,
  net_amount REAL, consumed_net REAL, status TEXT, issue_date TEXT
);
"""

# Previously paid invoices. They make duplicate detection meaningful from the very first run.
SEED_HISTORY = [
    dict(vendor_id="V001", vendor_name="Apex Office Supplies Pvt Ltd", invoice_number="INV-A-0412",
         invoice_date="2026-10-14", po_number="PO-0900", net=40000.0, gross=47200.0),
    dict(vendor_id="V002", vendor_name="Bluewave Logistics Private Limited", invoice_number="BW/2026/118",
         invoice_date="2026-11-20", po_number="PO-0950", net=62500.0, gross=73750.0),
]

ACTIVE = "('Approved','Pending Review')"


def _conn():
    c = sqlite3.connect(config.DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _exec(sql, params=()):
    c = _conn()
    try:
        c.execute(sql, params)
        c.commit()
    finally:
        c.close()


def _all(sql, params=()):
    c = _conn()
    try:
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally:
        c.close()


def init_db():
    c = _conn()
    try:
        c.executescript(SCHEMA)
        c.commit()
        empty = c.execute("SELECT COUNT(*) FROM pos").fetchone()[0] == 0
    finally:
        c.close()
    if empty:
        seed()


def seed():
    pos = pd.read_csv(config.DATA_DIR / "pos.csv", dtype=str).fillna("")
    c = _conn()
    try:
        for _, r in pos.iterrows():
            c.execute("INSERT OR REPLACE INTO pos VALUES (?,?,?,?,?,?,?)",
                      (r["po_number"], r["vendor_id"], r["description"], float(r["net_amount"]),
                       float(r["consumed_net"]), r["status"], r["issue_date"]))
        for h in SEED_HISTORY:
            c.execute(
                "INSERT OR REPLACE INTO runs (id, created_at, filename, source, vendor_id, vendor_name, "
                "invoice_number, invoice_number_norm, invoice_date, po_number, po_match, net_amount, "
                "gross_amount, decision, risk, final_status, summary, reasons_json, next_steps_json, "
                "extracted_json, checks_json, stages_json, duration_ms, is_seed) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                ("HIST-" + h["invoice_number"].replace("/", "-"), h["invoice_date"] + "T09:00:00",
                 "(payment history)", "History", h["vendor_id"], h["vendor_name"], h["invoice_number"],
                 h["invoice_number"].upper(), h["invoice_date"], h["po_number"], "explicit",
                 h["net"], h["gross"], "Approve", "Low", "Approved",
                 "Previously paid invoice (seeded history used for duplicate detection).",
                 "[]", "[]", "{}", "[]", "[]", 0))
        c.commit()
    finally:
        c.close()


def reset_demo():
    c = _conn()
    try:
        c.executescript("DROP TABLE IF EXISTS runs; DROP TABLE IF EXISTS pos;")
        c.commit()
    finally:
        c.close()
    init_db()


# ---------------- master data ----------------
def get_vendors():
    df = pd.read_csv(config.DATA_DIR / "vendors.csv", dtype=str).fillna("")
    out = []
    for _, r in df.iterrows():
        d = r.to_dict()
        d["aliases"] = [a.strip() for a in d.get("aliases", "").split("|") if a.strip()]
        d["gst_rate"] = float(d.get("gst_rate") or config.DEFAULT_GST_RATE)
        out.append(d)
    return out


def _po(row):
    row["remaining"] = max(0.0, round(row["net_amount"] - row["consumed_net"], 2))
    return row


def get_po(po_number):
    rows = _all("SELECT * FROM pos WHERE po_number=?", (po_number,))
    return _po(rows[0]) if rows else None


def all_pos():
    return [_po(r) for r in _all("SELECT * FROM pos ORDER BY po_number")]


def pos_for_vendor(vendor_id):
    return [_po(r) for r in _all("SELECT * FROM pos WHERE vendor_id=? ORDER BY po_number", (vendor_id,))]


def consume(po_number, net):
    po = get_po(po_number)
    if not po or net is None:
        return
    consumed = round(po["consumed_net"] + net, 2)
    status = "closed" if consumed >= po["net_amount"] else po["status"]
    _exec("UPDATE pos SET consumed_net=?, status=? WHERE po_number=?", (consumed, status, po_number))


# ---------------- duplicate lookups ----------------
def find_exact_duplicates(vendor_id, vendor_name, inv_norm):
    if not inv_norm:
        return []
    rows = _all(f"SELECT id, invoice_date, final_status, vendor_id, vendor_name, source FROM runs "
                f"WHERE invoice_number_norm=? AND final_status IN {ACTIVE}", (inv_norm,))
    hits = []
    for r in rows:
        if vendor_id:
            if r["vendor_id"] == vendor_id:
                hits.append(r)
        elif not r["vendor_id"] and norm_name(r["vendor_name"]) == norm_name(vendor_name):
            hits.append(r)
    return hits


def find_near_duplicates(vendor_id, gross, inv_date_iso, inv_norm):
    if not vendor_id or gross is None or not inv_date_iso:
        return []
    d0 = parse_date(inv_date_iso)
    rows = _all(f"SELECT id, invoice_number, invoice_date, gross_amount, final_status, source FROM runs "
                f"WHERE vendor_id=? AND final_status IN {ACTIVE} AND IFNULL(invoice_number_norm,'')<>?",
                (vendor_id, inv_norm or ""))
    hits = []
    for r in rows:
        d1 = parse_date(r["invoice_date"])
        if r["gross_amount"] is None or d1 is None or d0 is None:
            continue
        if abs(r["gross_amount"] - gross) <= 0.5 and abs((d0 - d1).days) <= config.NEAR_DUP_DAYS:
            hits.append(r)
    return hits


# ---------------- runs ----------------
def save_run(r):
    cols = ("id, created_at, filename, file_path, file_hash, source, sender, subject, extraction_source, "
            "doc_type, vendor_id, vendor_name, invoice_number, invoice_number_norm, invoice_date, po_number, "
            "po_match, net_amount, gross_amount, decision, risk, final_status, summary, reasons_json, "
            "next_steps_json, extracted_json, checks_json, stages_json, duration_ms, is_seed")
    vals = (r["id"], r["created_at"], r["filename"], r["file_path"], r["file_hash"], r["source"],
            r.get("sender"), r.get("subject"), r["extraction_source"], r["doc_type"], r.get("vendor_id"),
            r.get("vendor_name"), r.get("invoice_number"), r.get("invoice_number_norm"), r.get("invoice_date"),
            r.get("po_number"), r.get("po_match"), r.get("net_amount"), r.get("gross_amount"), r["decision"],
            r["risk"], r["final_status"], r["summary"],
            json.dumps(r["reasons"], default=str), json.dumps(r["next_steps"], default=str),
            json.dumps(r["extracted"], default=str), json.dumps(r["checks"], default=str),
            json.dumps(r["stages"], default=str), r["duration_ms"], 0)
    _exec(f"INSERT OR REPLACE INTO runs ({cols}) VALUES ({','.join('?' * 30)})", vals)


def list_runs(include_seed=False):
    where = "" if include_seed else "WHERE is_seed=0"
    return _all("SELECT id, created_at, filename, source, sender, extraction_source, doc_type, vendor_name, "
                "invoice_number, invoice_date, po_number, po_match, net_amount, gross_amount, decision, risk, "
                f"final_status, duration_ms, is_seed FROM runs {where} ORDER BY created_at DESC")


def get_run(run_id):
    rows = _all("SELECT * FROM runs WHERE id=?", (run_id,))
    if not rows:
        return None
    r = rows[0]
    r["reasons"] = json.loads(r.pop("reasons_json") or "[]")
    r["next_steps"] = json.loads(r.pop("next_steps_json") or "[]")
    r["extracted"] = json.loads(r.pop("extracted_json") or "{}")
    r["checks"] = json.loads(r.pop("checks_json") or "[]")
    r["stages"] = json.loads(r.pop("stages_json") or "[]")
    return r


def pending_reviews():
    ids = _all("SELECT id FROM runs WHERE final_status='Pending Review' AND is_seed=0 ORDER BY created_at DESC")
    return [get_run(i["id"]) for i in ids]


def review_run(run_id, decision, note):
    """Human decision on a held invoice. Approving consumes the PO balance (only once)."""
    r = get_run(run_id)
    if not r or r["final_status"] != "Pending Review":
        return False
    final = "Approved" if decision == "Approve" else "Rejected"
    _exec("UPDATE runs SET final_status=?, reviewer_note=?, reviewed_at=? WHERE id=?",
          (final, note, datetime.now().isoformat(timespec="seconds"), run_id))
    if final == "Approved" and r.get("po_number") and r.get("net_amount") is not None:
        consume(r["po_number"], r["net_amount"])
    return True
