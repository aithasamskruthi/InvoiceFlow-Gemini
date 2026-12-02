"""InvoiceIQ: PDF invoice -> reasoned decision. Streamlit UI: live run view, dashboard, review queue."""
import json
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

import config
import db
import email_intake
from pipeline.runner import STAGES, iter_pipeline, run_pipeline
from pipeline.utils import fmt_inr

st.set_page_config(page_title="InvoiceIQ - AP Automation", page_icon="🧾", layout="wide")
db.init_db()

st.markdown("""
<style>
.decision{padding:18px 22px;border-radius:14px;margin:6px 0 14px 0;border:1px solid;}
.decision h2{margin:0;font-size:1.5rem;}
.decision p{margin:8px 0 0 0;font-size:1.02rem;line-height:1.45;}
.decision.ok{background:#e8f7ee;border-color:#2e9e5b;color:#0d3b22;}
.decision.warn{background:#fff6e0;border-color:#e0a100;color:#4a3500;}
.decision.bad{background:#fdeaea;border-color:#d33;color:#4a0f0f;}
.pill{display:inline-block;padding:2px 10px;border-radius:999px;font-size:.78rem;font-weight:600;}
.pill.ok{background:#d6f1e1;color:#0d3b22;} .pill.warn{background:#ffeab8;color:#4a3500;} .pill.bad{background:#f9cccc;color:#4a0f0f;}
</style>""", unsafe_allow_html=True)

MODES = {"Auto: cache, then Gemini, then local parser": "auto",
         "Gemini only (fresh call, ignores cache)": "gemini",
         "Local parser only (text PDFs, no API)": "local"}
ICON = {"pass": "✅", "info": "ℹ️", "warn": "⚠️", "fail": "❌"}
DEC_STYLE = {"Approve": ("ok", "APPROVED FOR PAYMENT"), "Hold": ("warn", "HELD FOR HUMAN REVIEW"),
             "Reject": ("bad", "REJECTED")}


# ------------------------------------------------------------------ helpers
@st.cache_data(show_spinner=False)
def load_manifest(_mtime):
    p = config.INVOICE_DIR / "manifest.json"
    return json.loads(p.read_text()) if p.exists() else []


def manifest():
    p = config.INVOICE_DIR / "manifest.json"
    return load_manifest(p.stat().st_mtime if p.exists() else 0)


@st.cache_data(show_spinner=False)
def pdf_preview(path, _mtime):
    try:
        import pymupdf
        doc = pymupdf.open(path)
        png = doc[0].get_pixmap(dpi=100).tobytes("png")
        doc.close()
        return png
    except Exception:
        return None


def preview(path):
    p = Path(path or "")
    return pdf_preview(str(p), p.stat().st_mtime) if p.exists() else None


def live_run(path, source, sender=None, subject=None, original_name=None):
    """Run the pipeline and draw each stage as it executes."""
    st.subheader("Live run")
    bar = st.progress(0.0)
    holders, result = {}, None
    for ev in iter_pipeline(path, source=source, mode=MODE, ai_summary=AI_SUMMARY, sender=sender,
                            subject=subject, original_name=original_name):
        if ev["type"] == "stage":
            if ev["status"] == "running":
                holders[ev["key"]] = st.status(f"{ev['label']} ...", state="running", expanded=False)
            else:
                h = holders[ev["key"]]
                icon = {"ok": "✅", "warn": "⚠️", "error": "❌"}[ev["status"]]
                h.update(label=f"{icon} {ev['label']}: {ev['summary']}  ·  {ev['ms']} ms",
                         state="error" if ev["status"] == "error" else "complete",
                         expanded=ev["key"] in ("validate", "decide", "explain"))
                with h:
                    st.markdown(ev["detail"] or "_no detail_")
            bar.progress(min(1.0, ev["progress"]))
        else:
            result = ev["result"]
    bar.empty()
    return result


def render_result(r):
    cls, label = DEC_STYLE[r["decision"]]
    st.markdown(f'<div class="decision {cls}"><h2>{label}</h2><p>{r["summary"]}</p></div>', unsafe_allow_html=True)
    ex = r.get("extracted") or {}
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Vendor", r.get("vendor_name") or "-")
    c2.metric("Invoice no.", r.get("invoice_number") or "missing")
    c3.metric("PO", f"{r.get('po_number') or '-'}", r.get("po_match") if r.get("po_match") not in (None, "none") else None,
              delta_color="off")
    c4.metric("Net / Gross", f"{fmt_inr(r.get('net_amount'))}", f"gross {fmt_inr(r.get('gross_amount'))}", delta_color="off")
    c5.metric("Risk", r["risk"], r["final_status"], delta_color="off")

    t1, t2, t3, t4, t5 = st.tabs(["Why this decision", "Extracted data", "Next steps", "Document", "Audit trail"])
    with t1:
        bad = [c for c in r["checks"] if c["status"] in ("fail", "warn")]
        good = [c for c in r["checks"] if c["status"] in ("pass", "info")]
        if bad:
            st.markdown("##### Needs attention")
            for c in sorted(bad, key=lambda c: -["info", "low", "medium", "high", "critical"].index(c["severity"])):
                st.markdown(f"{ICON[c['status']]} **{c['name']}** · _{c['severity']} severity_  \n{c['detail']}")
        with st.expander(f"Passed / informational ({len(good)})", expanded=not bad):
            for c in good:
                st.markdown(f"{ICON[c['status']]} **{c['name']}**  \n{c['detail']}")
    with t2:
        if ex:
            rows = [("Vendor (as printed)", ex.get("vendor_name")), ("Vendor GSTIN", ex.get("vendor_gstin")),
                    ("Invoice number", ex.get("invoice_number")), ("Invoice date", ex.get("invoice_date")),
                    ("PO reference", ex.get("po_reference")), ("Net (pre-tax)", fmt_inr(ex.get("net"))),
                    ("Tax", fmt_inr(ex.get("tax"))), ("Gross", fmt_inr(ex.get("gross"))),
                    ("Amount basis", ex.get("tax_basis")), ("Bank account", ex.get("bank_account")),
                    ("Extraction source", r.get("extraction_source")), ("Extraction confidence", ex.get("confidence")),
                    ("Missing required", ", ".join(ex.get("missing_fields") or []) or "none")]
            st.dataframe(pd.DataFrame([(a, "" if b is None else str(b)) for a, b in rows], columns=["Field", "Value"]),
                         hide_index=True)
            if ex.get("line_items"):
                st.markdown("**Line items**")
                st.dataframe(pd.DataFrame(ex["line_items"]), hide_index=True)
    with t3:
        if r["next_steps"]:
            for s in r["next_steps"]:
                st.markdown(f"- {s}")
        elif r["decision"] == "Approve":
            st.success("Nothing to do. Ready for payment run.")
        if r.get("reviewer_note"):
            st.info(f"Reviewer note ({r.get('reviewed_at')}): {r['reviewer_note']}")
    with t4:
        img = preview(r.get("file_path"))
        if img:
            st.image(img, width=520, caption=r.get("filename"))
        else:
            st.caption("Preview not available.")
    with t5:
        if r["stages"]:
            df = pd.DataFrame(r["stages"])[["label", "status", "summary", "ms"]]
            df.columns = ["Stage", "Status", "Result", "ms"]
            st.dataframe(df, hide_index=True)
        st.caption(f"Run {r['id']} · {r['created_at']} · source: {r['source']}"
                   + (f" · from {r['sender']}" if r.get("sender") else "") + f" · total {r['duration_ms']} ms")


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.markdown("## 🧾 InvoiceIQ")
    st.caption("PDF invoice in, reasoned decision out.")
    PAGE = st.radio("Navigate", ["Process invoice", "Dashboard", "Review queue", "How it works"],
                    label_visibility="collapsed")
    st.divider()
    MODE = MODES[st.selectbox("Extraction mode", list(MODES))]
    AI_SUMMARY = st.toggle("AI-written summary (Gemini)", value=bool(config.GEMINI_API_KEY))
    st.caption(("🟢 Gemini key loaded · " + config.GEMINI_MODEL) if config.GEMINI_API_KEY
               else "🟠 No Gemini key: using cache + local parser")
    n_pending = len(db.pending_reviews())
    st.caption(f"📝 {n_pending} invoice(s) waiting for review")
    st.divider()
    if st.button("Reset demo data", help="Clears all runs and restores the PO ledger"):
        db.reset_demo()
        st.session_state.pop("last_run", None)
        st.rerun()

# ------------------------------------------------------------------ page: process
if PAGE == "Process invoice":
    st.title("Process an invoice")
    st.caption("Upload a PDF, pick a sample scenario, or simulate an email. Every stage runs live below.")
    tab_up, tab_sample, tab_mail = st.tabs(["⬆️ Upload PDF", "🧪 Sample scenarios", "📧 Email intake"])
    req = None

    with tab_up:
        f = st.file_uploader("Vendor invoice (PDF, text or scanned)", type=["pdf"])
        if f and st.button("Process uploaded invoice", type="primary", key="run_upload"):
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
            tmp.write(f.getvalue())
            tmp.close()
            req = dict(path=tmp.name, source="Upload", original_name=f.name)

    with tab_sample:
        ms = manifest()
        if not ms:
            st.warning("No samples found. Run `python generate_samples.py` first.")
        else:
            labels = {f"{m['order']:02d} · {m['title']}": m for m in ms}
            choice = st.selectbox("Scenario", list(labels), key="sample_choice")
            m = labels[choice]
            cls = {"Approve": "ok", "Hold": "warn", "Reject": "bad"}[m["expected"]]
            st.markdown(f"{m['scenario']}  \nExpected: <span class='pill {cls}'>{m['expected']}</span>"
                        + (f" &nbsp; <span class='pill warn'>{m['edge']}</span>" if m["edge"] else ""),
                        unsafe_allow_html=True)
            st.caption("Tip: run the 05a, 05b, 05c split-PO invoices in that order. Use *Reset demo data* to replay.")
            cA, cB = st.columns(2)
            if cA.button("Run this scenario", type="primary", key="run_sample"):
                req = dict(path=str(config.INVOICE_DIR / m["file"]), source="Sample")
            if cB.button("Run all 14 in order (resets data first)", key="run_batch"):
                db.reset_demo()
                prog = st.progress(0.0, text="Running batch...")
                rows = []
                for i, mm in enumerate(ms, 1):
                    r = run_pipeline(config.INVOICE_DIR / mm["file"], source="Sample", mode=MODE, ai_summary=False)
                    rows.append({"#": mm["order"], "Scenario": mm["title"], "Expected": mm["expected"],
                                 "Actual": r["decision"], "Match": "✅" if r["decision"] == mm["expected"] else "❌"})
                    prog.progress(i / len(ms), text=f"{i}/{len(ms)} processed")
                prog.empty()
                st.dataframe(pd.DataFrame(rows), hide_index=True)
                st.success("Batch complete. Open the Dashboard to explore the runs.")

    with tab_mail:
        if email_intake.configured():
            st.success(f"IMAP configured for {config.IMAP_USER}.")
            if st.button("Check inbox now", key="check_inbox"):
                try:
                    res = email_intake.fetch_and_process(mode=MODE, ai_summary=AI_SUMMARY)
                    st.write(f"Processed {len(res)} attachment(s).")
                    if res:
                        st.dataframe(pd.DataFrame([{"Run": r["id"], "File": r["filename"], "From": r.get("sender"),
                                                    "Decision": r["decision"]} for r in res]), hide_index=True)
                except Exception as e:
                    st.error(f"Inbox check failed: {e}")
        else:
            st.info("Real inbox not configured (set IMAP_USER / IMAP_PASSWORD in .env). "
                    "You can still simulate an incoming email below.")
        ms2 = manifest()
        if ms2:
            sim = st.selectbox("Simulate an email carrying...", [f"{m['order']:02d} · {m['title']}" for m in ms2],
                               key="sim_choice")
            if st.button("Simulate incoming email", key="run_sim"):
                m = ms2[int(sim.split(" ")[0]) - 1]
                req = dict(path=str(config.INVOICE_DIR / m["file"]), source="Email (simulated)",
                           sender="billing@vendor.example", subject=f"Invoice attached: {m['file']}")

    live = st.container()
    if req:
        with live:
            res = live_run(**req)
        st.session_state["last_run"] = res["id"]
    if st.session_state.get("last_run"):
        rec = db.get_run(st.session_state["last_run"])
        if rec:
            st.divider()
            st.subheader("Result")
            render_result(rec)

# ------------------------------------------------------------------ page: dashboard
elif PAGE == "Dashboard":
    st.title("Dashboard")
    show_seed = st.toggle("Include seeded payment history", value=False)
    runs = db.list_runs(include_seed=show_seed)
    if not runs:
        st.info("No runs yet. Process an invoice or run the sample batch.")
    else:
        df = pd.DataFrame(runs)
        real = df[df["is_seed"] == 0]
        k = st.columns(6)
        k[0].metric("Processed", len(real))
        k[1].metric("Auto-approved", int((real["decision"] == "Approve").sum()))
        k[2].metric("Held for review", int((real["decision"] == "Hold").sum()))
        k[3].metric("Rejected", int((real["decision"] == "Reject").sum()))
        k[4].metric("Avg time", f"{int(real['duration_ms'].mean()) if len(real) else 0} ms")
        k[5].metric("Value approved", fmt_inr(real.loc[real["final_status"] == "Approved", "net_amount"].sum()))
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Decisions**")
            st.bar_chart(real["decision"].value_counts())
        with c2:
            st.markdown("**By source**")
            st.bar_chart(real["source"].value_counts())
        f1, f2, f3 = st.columns(3)
        dec = f1.multiselect("Decision", ["Approve", "Hold", "Reject"])
        src = f2.multiselect("Source", sorted(df["source"].dropna().unique()))
        fin = f3.multiselect("Status", sorted(df["final_status"].dropna().unique()))
        view = df
        if dec:
            view = view[view["decision"].isin(dec)]
        if src:
            view = view[view["source"].isin(src)]
        if fin:
            view = view[view["final_status"].isin(fin)]
        table = view[["id", "created_at", "filename", "source", "vendor_name", "invoice_number", "po_number",
                      "net_amount", "gross_amount", "decision", "risk", "final_status", "extraction_source",
                      "duration_ms"]]
        st.dataframe(table, hide_index=True)
        st.download_button("Download runs as CSV", table.to_csv(index=False), "invoice_runs.csv", "text/csv")
        st.divider()
        ids = {f"{r['id']} · {r['filename']} · {r['decision']}": r["id"] for r in runs if not r["is_seed"]}
        if ids:
            pick = st.selectbox("Open a run", list(ids))
            rec = db.get_run(ids[pick])
            if rec:
                render_result(rec)

# ------------------------------------------------------------------ page: review queue
elif PAGE == "Review queue":
    st.title("Review queue")
    st.caption("Invoices the process would not approve on its own. A human decides; the decision is logged.")
    pend = db.pending_reviews()
    if not pend:
        st.success("Nothing waiting. All caught up.")
    for r in pend:
        cls, label = DEC_STYLE[r["decision"]]
        with st.expander(f"{r['filename']} · {r.get('vendor_name') or 'unknown vendor'} · "
                         f"{fmt_inr(r.get('gross_amount'))} · risk {r['risk']}", expanded=False):
            st.markdown(f'<div class="decision {cls}"><p>{r["summary"]}</p></div>', unsafe_allow_html=True)
            for c in [c for c in r["checks"] if c["status"] in ("fail", "warn")]:
                st.markdown(f"{ICON[c['status']]} **{c['name']}**: {c['detail']}")
            for s in r["next_steps"]:
                st.markdown(f"➡️ {s}")
            note = st.text_input("Reviewer note (required)", key=f"note_{r['id']}")
            a, b, _ = st.columns([1, 1, 4])
            if a.button("Approve", key=f"ap_{r['id']}", type="primary"):
                if note.strip():
                    db.review_run(r["id"], "Approve", note.strip())
                    st.rerun()
                else:
                    st.warning("Add a note explaining why.")
            if b.button("Reject", key=f"rj_{r['id']}"):
                if note.strip():
                    db.review_run(r["id"], "Reject", note.strip())
                    st.rerun()
                else:
                    st.warning("Add a note explaining why.")

# ------------------------------------------------------------------ page: how it works
else:
    st.title("How it works")
    st.markdown("""
**Invoice PDF → structured data → matched to vendor and PO → rule checks → decision with reasons → audit trail.**

| # | Stage | What happens |
|---|---|---|
""" + "\n".join(f"| {i} | {lab} | {desc} |" for i, (lab, desc) in enumerate(zip(
        [s[1] for s in STAGES],
        ["Accept the PDF, store it, hash it.",
         "Text layer present? Otherwise treat as a scan (vision path).",
         "LLM reads the document into strict JSON. Cache first, local regex parser as a fallback.",
         "Clean names/dates and derive net, tax, gross (tax separate or embedded).",
         "Fuzzy match against the vendor master (Pvt Ltd = Private Limited).",
         "Explicit PO, or infer only when exactly one open PO fits.",
         "12 deterministic rules, each with status, severity and a plain-English reason.",
         "Any reject-class failure → Reject; any other issue → Hold; else Approve.",
         "Written summary from verified facts (Gemini may rephrase, never decide).",
         "Everything saved: extracted data, every check, timings, human overrides."]), 1)) + """

**Design principle:** the LLM does *extraction and wording only*. Every decision is plain code you can read, test and explain.
When in doubt, a human decides: a wrongly approved invoice costs far more than a wrongly held one.
""")
    st.subheader("Decision rules")
    st.markdown("""
| Outcome | Triggers |
|---|---|
| **Reject** | Vendor blocked · exact duplicate of a processed invoice · PO closed / no balance |
| **Hold for review** | Unknown or partial-match vendor · bank account differs · amount over PO balance + tolerance · no PO / inferred PO / PO of another vendor · missing required field · near-duplicate · arithmetic mismatch · low extraction confidence |
| **Approve** | Every check passes |
""")
    st.subheader("Assumptions")
    st.markdown(f"""
1. Single currency (INR).
2. **Tolerance:** invoice net may differ from the PO's remaining balance by ±{config.TOLERANCE_PCT:g}% or ₹{config.TOLERANCE_ABS:g}, whichever is larger.
3. **Partial billing:** invoices are checked against the PO's **remaining balance**, not its full value. Billing less than the balance is fine; billing more is not.
4. **Tax:** if tax is shown separately, net = subtotal. If embedded, net = total ÷ (1 + rate) using the rate on the invoice, else {config.DEFAULT_GST_RATE * 100:g}%.
5. **Exact duplicate:** same vendor + same invoice number. **Near-duplicate:** same vendor, same gross amount, within {config.NEAR_DUP_DAYS} days, different number.
6. **PO inference:** only when exactly one open PO of the vendor can absorb the amount, and even then the invoice is held for confirmation.
7. **Vendor name:** fuzzy score ≥ {config.VENDOR_MATCH_PASS} matched, {config.VENDOR_MATCH_REVIEW}–{config.VENDOR_MATCH_PASS - 1} partial (human confirms), below that unknown.
8. Missing required fields (vendor, invoice number, date, total) are **never guessed**.
9. Vendor master, PO register and payment history are synthetic test data in `data/`.
""")
    st.subheader("Test data")
    t1, t2 = st.tabs(["Vendor master", "PO ledger (live)"])
    with t1:
        vd = pd.DataFrame(db.get_vendors()).drop(columns=["aliases"], errors="ignore")
        st.dataframe(vd, hide_index=True)
    with t2:
        st.dataframe(pd.DataFrame(db.all_pos()), hide_index=True)
