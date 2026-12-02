"""Orchestrates the 10 stages and yields live events for the UI.

iter_pipeline() is a generator: it yields {"type": "stage", ...} events (running / ok / warn / error)
and finally {"type": "result", "result": {...}}.  run_pipeline() simply consumes it.
"""
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path

import config
import db
from . import decide as decide_mod
from . import explain, extract, match, normalize, validate
from .utils import fmt_inr

STAGES = [
    ("intake", "Intake"), ("classify", "Classify document"), ("extract", "Extract fields"),
    ("normalize", "Normalise amounts"), ("vendor", "Match vendor"), ("po", "Match purchase order"),
    ("validate", "Validate rules"), ("decide", "Decide"), ("explain", "Explain"), ("store", "Store audit trail"),
]
N = len(STAGES)


def iter_pipeline(path, source="Upload", mode="auto", ai_summary=True, sender=None, subject=None,
                  original_name=None):
    t_all = time.time()
    path = Path(path)
    name = original_name or path.name
    run_id = uuid.uuid4().hex[:8].upper()
    stages = []
    cur = {"idx": 1, "t0": time.time()}

    def begin(idx):
        time.sleep(config.STAGE_DELAY)
        cur.update(idx=idx, t0=time.time())
        key, label = STAGES[idx - 1]
        return {"type": "stage", "key": key, "label": label, "status": "running", "summary": "",
                "detail": "", "ms": 0, "progress": (idx - 1) / N, "data": None}

    def finish(idx, status, summary, detail, data=None):
        key, label = STAGES[idx - 1]
        ms = int((time.time() - cur["t0"]) * 1000)
        stages.append({"key": key, "label": label, "status": status, "summary": summary,
                       "detail": detail, "ms": ms})
        return {"type": "stage", "key": key, "label": label, "status": status, "summary": summary,
                "detail": detail, "ms": ms, "progress": idx / N, "data": data}

    try:
        # 1 ---- intake
        yield begin(1)
        if not path.exists():
            raise FileNotFoundError(f"File not found: {path}")
        if path.suffix.lower() != ".pdf":
            raise ValueError("Only PDF invoices are supported.")
        dest = config.UPLOAD_DIR / f"{run_id}_{name}"
        shutil.copy(path, dest)
        h = extract.file_hash(dest)
        pages, text = extract.read_pdf(dest)
        yield finish(1, "ok", f"PDF accepted, {pages} page(s)",
                     f"- File: `{name}`\n- Source: **{source}**" + (f" from `{sender}`" if sender else "") +
                     (f"\n- Subject: {subject}" if subject else "") +
                     f"\n- SHA-256: `{h[:16]}...` (used for the extraction cache)")

        # 2 ---- classify
        yield begin(2)
        doc_type = extract.classify(text)
        if doc_type == "text":
            yield finish(2, "ok", "Text PDF",
                         f"A text layer with {len(text.strip()):,} characters was found, so the fields can be read directly.")
        else:
            yield finish(2, "warn", "Scanned image",
                         "No usable text layer. This is a scan, so extraction needs vision (Gemini reads the page image).")

        # 3 ---- extract
        yield begin(3)
        ex = extract.extract(dest, text, doc_type, mode, h)
        f = ex["fields"]
        got = [k for k in ("vendor_name", "invoice_number", "invoice_date", "po_reference", "subtotal",
                           "tax_amount", "total", "bank_account_number") if f.get(k) not in (None, "")]
        status = "error" if ex["source"] == "none" else ("warn" if ex["warnings"] else "ok")
        yield finish(3, status, f"via {ex['source']}, confidence {f['confidence']:.2f}",
                     f"- Fields found: {', '.join(got) or 'none'}\n- Line items: {len(f['line_items'])}" +
                     "".join(f"\n- :orange[{w}]" for w in ex["warnings"]) +
                     (f"\n- Model notes: {f['notes']}" if f.get("notes") else ""),
                     data=f)

        # 4 ---- normalise
        yield begin(4)
        inv = normalize.normalize(f, ex["source"], ex["warnings"])
        miss = inv["missing_fields"]
        yield finish(4, "warn" if miss else "ok",
                     f"Net {fmt_inr(inv['net'])} | Tax {fmt_inr(inv['tax'])} | Gross {fmt_inr(inv['gross'])}",
                     f"- Invoice date parsed as `{inv['invoice_date']}`\n- Amount basis: {inv['tax_basis']}" +
                     (f"\n- :red[Missing required: {', '.join(miss)}]" if miss else ""))

        # 5 ---- vendor
        yield begin(5)
        vm = match.match_vendor(inv)
        v = vm["vendor"]
        if vm["status"] == "matched":
            yield finish(5, "ok", f"{v['legal_name']} ({v['vendor_id']}), score {vm['score']}",
                         f"Fuzzy name match after normalising Pvt/Ltd/Co. Master status: **{v['status']}**.")
        elif vm["status"] == "review":
            yield finish(5, "warn", f"Partial match: {v['legal_name']}, score {vm['score']}", vm["note"])
        else:
            c0 = vm["candidates"][0] if vm["candidates"] else None
            yield finish(5, "error", "Unknown vendor",
                         f"No master entry above the review threshold. Closest: {c0['name']} ({c0['score']})." if c0 else "")

        # 6 ---- PO
        yield begin(6)
        pm = match.match_po(inv, vm)
        po = pm["po"]
        st_map = {"explicit": "ok", "inferred": "warn", "ambiguous": "warn"}
        title = {"explicit": f"{po['po_number']} (explicit)" if po else "",
                 "inferred": f"{po['po_number']} (inferred)" if po else "",
                 "ambiguous": "Ambiguous: " + ", ".join(pm["candidates"]),
                 "not_found": "PO not found", "wrong_vendor": "PO belongs to another vendor",
                 "none": "No PO"}[pm["status"]]
        det = pm["note"]
        if po:
            det += (f"\n- {po['po_number']}: {po['description']}\n- PO net {fmt_inr(po['net_amount'])}, already invoiced "
                    f"{fmt_inr(po['consumed_net'])}, remaining **{fmt_inr(po['remaining'])}**, status {po['status']}")
        yield finish(6, st_map.get(pm["status"], "error"), title, det)

        # 7 ---- validate
        yield begin(7)
        checks = validate.validate(inv, vm, pm)
        n_pass = sum(c["status"] in ("pass", "info") for c in checks)
        n_warn = sum(c["status"] == "warn" for c in checks)
        n_fail = sum(c["status"] == "fail" for c in checks)
        yield finish(7, "ok" if not (n_warn or n_fail) else ("error" if n_fail else "warn"),
                     f"{n_pass} passed, {n_warn} warning(s), {n_fail} failed",
                     "\n".join(f"- {'✅' if c['status'] == 'pass' else 'ℹ️' if c['status'] == 'info' else '⚠️' if c['status'] == 'warn' else '❌'} "
                               f"**{c['name']}**: {c['detail']}" for c in checks), data=checks)

        # 8 ---- decide
        yield begin(8)
        d = decide_mod.decide(checks)
        yield finish(8, {"Approve": "ok", "Hold": "warn", "Reject": "error"}[d["decision"]],
                     f"{d['decision'].upper()} | risk {d['risk']}",
                     "Rules: any fail marked reject -> Reject; any other warning or fail -> Hold for review; "
                     "otherwise Approve. When in doubt, a human decides.")

        # 9 ---- explain
        yield begin(9)
        summary, how = None, "template"
        if ai_summary and mode != "local":
            summary = explain.ai_summary(d, inv)
            how = "Gemini (restating verified facts only)" if summary else "template"
        if not summary:
            summary = decide_mod.template_summary(d, inv, vm, pm)
        yield finish(9, "ok", f"Written by {how}", summary)

        # 10 --- store
        yield begin(10)
        final_status = {"Approve": "Approved", "Hold": "Pending Review", "Reject": "Rejected"}[d["decision"]]
        po_number = po["po_number"] if po and pm["status"] in ("explicit", "inferred") else inv["po_reference"]
        result = {
            "id": run_id, "created_at": datetime.now().isoformat(timespec="seconds"), "filename": name,
            "file_path": str(dest), "file_hash": h, "source": source, "sender": sender, "subject": subject,
            "extraction_source": ex["source"], "doc_type": doc_type,
            "vendor_id": v["vendor_id"] if v else None, "vendor_name": (v["legal_name"] if v else inv["vendor_name"]),
            "invoice_number": inv["invoice_number"], "invoice_number_norm": inv["invoice_number_norm"],
            "invoice_date": inv["invoice_date"], "po_number": po_number, "po_match": pm["status"],
            "net_amount": inv["net"], "gross_amount": inv["gross"], "decision": d["decision"], "risk": d["risk"],
            "final_status": final_status, "summary": summary, "reasons": d["reasons"],
            "next_steps": d["next_steps"], "extracted": inv, "checks": checks,
        }
        ledger = ""
        if d["decision"] == "Approve" and po_number:
            db.consume(po_number, inv["net"])
            ledger = f" PO ledger updated: {po_number} consumed +{fmt_inr(inv['net'])}."
        result["duration_ms"] = int((time.time() - t_all) * 1000)
        stages_snapshot = list(stages)
        yield finish(10, "ok", f"Saved as run {run_id}",
                     "Full audit trail stored: extracted data, every check, timings, decision." + ledger)
        result["stages"] = stages_snapshot + [stages[-1]]
        db.save_run(result)
        yield {"type": "result", "result": result}

    except Exception as e:  # never crash a live demo: convert any failure into a Hold with a clear reason
        key, label = STAGES[cur["idx"] - 1]
        yield finish(cur["idx"], "error", "Failed", f"{type(e).__name__}: {e}")
        result = _error_result(run_id, path, name, source, sender, subject, stages, e, t_all)
        try:
            db.save_run(result)
        except Exception:
            pass
        yield {"type": "result", "result": result}


def _error_result(run_id, path, name, source, sender, subject, stages, err, t_all):
    check = {"id": "pipeline_error", "name": "Document could be processed", "status": "fail",
             "detail": f"{type(err).__name__}: {err}", "severity": "high", "outcome": "hold",
             "action": "Open the document manually, or re-submit a valid PDF."}
    return {
        "id": run_id, "created_at": datetime.now().isoformat(timespec="seconds"), "filename": name,
        "file_path": str(path), "file_hash": "", "source": source, "sender": sender, "subject": subject,
        "extraction_source": "none", "doc_type": "unknown", "vendor_id": None, "vendor_name": None,
        "invoice_number": None, "invoice_number_norm": None, "invoice_date": None, "po_number": None,
        "po_match": "none", "net_amount": None, "gross_amount": None, "decision": "Hold", "risk": "High",
        "final_status": "Pending Review",
        "summary": f"Held for human review. The document could not be processed automatically ({err}).",
        "reasons": [check["detail"]], "next_steps": [check["action"]], "extracted": {}, "checks": [check],
        "stages": list(stages), "duration_ms": int((time.time() - t_all) * 1000),
    }


def run_pipeline(path, **kw):
    result = None
    for ev in iter_pipeline(path, **kw):
        if ev["type"] == "result":
            result = ev["result"]
    return result
