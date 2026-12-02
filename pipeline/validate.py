"""Stage 7: deterministic rule engine. Every rule returns one check with a status, severity and reason.

status:   pass | info (non-blocking note) | warn (-> human review) | fail (-> review, or reject if outcome='reject')
severity: low | medium | high | critical
"""
import config
import db
from .utils import fmt_inr, mask_acct, tolerance, parse_date

LABELS = {"vendor_name": "vendor name", "invoice_number": "invoice number",
          "invoice_date": "invoice date", "total": "total amount"}


def C(cid, name, status, detail, severity="low", outcome=None, action=None):
    return {"id": cid, "name": name, "status": status, "detail": detail,
            "severity": severity, "outcome": outcome, "action": action}


def validate(inv, vm, pm):
    vendor, po = vm["vendor"], pm["po"]
    net = inv["net"]
    checks = []

    # 1. Required fields -------------------------------------------------
    if inv["missing_fields"]:
        miss = ", ".join(LABELS[f] for f in inv["missing_fields"])
        checks.append(C("required_fields", "Required fields present", "fail",
                        f"Missing: {miss}. The process never guesses missing values.", "high", "hold",
                        f"Ask the vendor to resend the invoice with the {miss}, or enter it manually after "
                        f"checking the original document."))
    else:
        checks.append(C("required_fields", "Required fields present", "pass",
                        "Vendor name, invoice number, invoice date and total were all found."))

    # 2. Extraction quality ---------------------------------------------
    src, warns = inv["extraction_source"], inv["extraction_warnings"]
    if src == "none":
        checks.append(C("extraction_quality", "Extraction quality", "fail",
                        "Nothing could be extracted. " + " ".join(warns), "high", "hold",
                        "Open the PDF manually, or re-run with a Gemini key / better scan."))
    elif inv["confidence"] < config.MIN_EXTRACTION_CONFIDENCE:
        checks.append(C("extraction_quality", "Extraction quality", "warn",
                        f"Extraction confidence {inv['confidence']:.2f} is below the "
                        f"{config.MIN_EXTRACTION_CONFIDENCE:.2f} threshold (source: {src}).", "medium", "hold",
                        "Have a person confirm the extracted values against the PDF."))
    else:
        extra = (" Note: " + " ".join(warns)) if warns else ""
        checks.append(C("extraction_quality", "Extraction quality", "pass" if not warns else "info",
                        f"Confidence {inv['confidence']:.2f} (source: {src}).{extra}"))

    # 3. Vendor identity -------------------------------------------------
    best = vm["candidates"][0] if vm["candidates"] else None
    if vm["status"] == "matched":
        checks.append(C("vendor_identity", "Vendor is in the vendor master", "pass",
                        f"'{inv['vendor_name']}' matched {vendor['legal_name']} ({vendor['vendor_id']}), "
                        f"name score {vm['score']}."))
    elif vm["status"] == "review":
        checks.append(C("vendor_identity", "Vendor is in the vendor master", "warn",
                        f"'{inv['vendor_name']}' is only a partial match to {vendor['legal_name']} "
                        f"({vendor['vendor_id']}), score {vm['score']}. {vm['note']}", "medium", "hold",
                        "Confirm this is the same legal entity before paying."))
    else:
        hint = f" Closest master entry: {best['name']} (score {best['score']})." if best else ""
        checks.append(C("vendor_identity", "Vendor is in the vendor master", "fail",
                        f"'{inv['vendor_name']}' is not in the approved vendor master.{hint}", "high", "hold",
                        "Do not pay. Route the vendor through onboarding and verification first."))

    # 4. Vendor status ---------------------------------------------------
    if vendor is None:
        checks.append(C("vendor_status", "Vendor is approved (not blocked)", "info", "Not checked: vendor not recognised."))
    elif vendor["status"].lower() == "blocked":
        checks.append(C("vendor_status", "Vendor is approved (not blocked)", "fail",
                        f"{vendor['legal_name']} is BLOCKED in the vendor master. {vendor.get('status_note', '')}".strip(),
                        "critical", "reject", "Do not pay. Escalate to procurement / compliance."))
    elif vendor["status"].lower() != "approved":
        checks.append(C("vendor_status", "Vendor is approved (not blocked)", "fail",
                        f"Vendor status is '{vendor['status']}', not approved.", "high", "hold",
                        "Ask procurement to confirm the vendor's status."))
    else:
        checks.append(C("vendor_status", "Vendor is approved (not blocked)", "pass",
                        f"{vendor['legal_name']} is an approved vendor."))

    # 5. Tax id ----------------------------------------------------------
    if vendor is None:
        checks.append(C("tax_id", "GSTIN matches vendor master", "info", "Not checked: vendor not recognised."))
    elif not inv["vendor_gstin"]:
        checks.append(C("tax_id", "GSTIN matches vendor master", "info", "No GSTIN printed on the invoice."))
    elif vendor["tax_id"] and inv["vendor_gstin"] != vendor["tax_id"].upper():
        checks.append(C("tax_id", "GSTIN matches vendor master", "fail",
                        f"GSTIN on invoice ({inv['vendor_gstin']}) differs from the master ({vendor['tax_id']}).",
                        "high", "hold", "Verify the vendor's tax registration before paying."))
    else:
        checks.append(C("tax_id", "GSTIN matches vendor master", "pass", f"GSTIN {inv['vendor_gstin']} matches."))

    # 6. PO reference ----------------------------------------------------
    st = pm["status"]
    if st == "explicit":
        checks.append(C("po_reference", "Purchase order found", "pass",
                        f"{po['po_number']} quoted on the invoice and it belongs to {vendor['legal_name']}."))
    elif st == "inferred":
        checks.append(C("po_reference", "Purchase order found", "warn",
                        f"No PO number on the invoice. The only open PO of this vendor that fits the amount is "
                        f"{po['po_number']} ({po['description']}); it is inferred, not confirmed.", "medium", "hold",
                        f"Confirm with the requester that this relates to {po['po_number']}, then approve."))
    elif st == "ambiguous":
        checks.append(C("po_reference", "Purchase order found", "fail",
                        f"No PO number on the invoice and several open POs could fit: {', '.join(pm['candidates'])}.",
                        "medium", "hold", "Ask the vendor or requester which PO this invoice belongs to."))
    elif st == "not_found":
        sug = f" Did you mean {pm['candidates'][0]}?" if pm["candidates"] else ""
        checks.append(C("po_reference", "Purchase order found", "fail",
                        f"{inv['po_reference']} does not exist in the PO register.{sug}", "high", "hold",
                        "Ask the vendor to correct the PO number."))
    elif st == "wrong_vendor":
        owner = next((v["legal_name"] for v in db.get_vendors() if v["vendor_id"] == po["vendor_id"]), "another vendor")
        who = vendor["legal_name"] if vendor else f"unrecognised vendor '{inv['vendor_name']}'"
        checks.append(C("po_reference", "Purchase order found", "fail",
                        f"{po['po_number']} belongs to {owner}, but the invoice is from {who}. "
                        f"Possible mis-keyed PO or fraud.", "critical", "hold",
                        "Do not pay. Contact the PO owner and the vendor to verify."))
    else:
        checks.append(C("po_reference", "Purchase order found", "fail",
                        "No PO number on the invoice and no open PO of this vendor can be inferred.",
                        "high", "hold", "Request a PO from the budget owner (no PO, no pay)."))

    # 7. PO status / balance ----------------------------------------------
    if po is None:
        checks.append(C("po_balance", "PO is open with balance", "info", "Not checked: no PO matched."))
    elif po["status"] != "open":
        checks.append(C("po_balance", "PO is open with balance", "fail",
                        f"{po['po_number']} is {po['status']} (fully invoiced).", "high", "reject",
                        "Reject. If the work is genuine, the buyer must raise a new PO."))
    elif po["remaining"] <= 0:
        checks.append(C("po_balance", "PO is open with balance", "fail",
                        f"{po['po_number']} has no remaining balance.", "high", "reject",
                        "Reject. A PO amendment is needed before anything more is paid."))
    else:
        checks.append(C("po_balance", "PO is open with balance", "pass",
                        f"{po['po_number']} is open with {fmt_inr(po['remaining'])} of "
                        f"{fmt_inr(po['net_amount'])} remaining."))

    # 8. Amount vs PO (tolerance + partial billing) -------------------------
    if po is None or net is None:
        checks.append(C("amount_vs_po", "Amount within PO balance and tolerance", "info",
                        "Not checked: no PO matched or no amount extracted."))
    elif po["remaining"] <= 0:
        checks.append(C("amount_vs_po", "Amount within PO balance and tolerance", "fail",
                        f"No balance left on {po['po_number']} to invoice against.", "high", "hold"))
    else:
        rem = po["remaining"]
        tol = tolerance(rem)
        diff = round(net - rem, 2)
        pct = diff / rem * 100
        basis = f" (net derived: {inv['tax_basis']})" if "embedded" in inv["tax_basis"] else ""
        if diff > tol:
            checks.append(C("amount_vs_po", "Amount within PO balance and tolerance", "fail",
                            f"Invoice net {fmt_inr(net)} exceeds the PO's remaining balance {fmt_inr(rem)} by "
                            f"{fmt_inr(diff)} ({pct:+.1f}%), beyond the allowed tolerance of {fmt_inr(tol)}.{basis}",
                            "high", "hold",
                            "Ask the vendor for a corrected invoice, or get a PO amendment approved first."))
        elif abs(diff) <= tol:
            checks.append(C("amount_vs_po", "Amount within PO balance and tolerance", "pass",
                            f"Invoice net {fmt_inr(net)} vs PO balance {fmt_inr(rem)}: variance "
                            f"{fmt_inr(diff)} ({pct:+.1f}%) is inside the tolerance of {fmt_inr(tol)}.{basis}"))
        else:
            share = net / po["net_amount"] * 100
            checks.append(C("amount_vs_po", "Amount within PO balance and tolerance", "pass",
                            f"Partial billing: {fmt_inr(net)} is {share:.0f}% of the {fmt_inr(po['net_amount'])} PO; "
                            f"{fmt_inr(rem - net)} stays open after this invoice.{basis}"))

    # 9. Arithmetic ------------------------------------------------------
    issues = []
    items, sub, tax, total, rate = inv["line_items"], inv["subtotal"], inv["tax_amount"], inv["total"], inv["tax_rate"]
    isum = round(sum(i["amount"] for i in items if i["amount"] is not None), 2) if items else None
    if isum is not None and sub is not None and abs(isum - sub) > 1:
        issues.append(f"line items add up to {fmt_inr(isum)} but the subtotal says {fmt_inr(sub)}")
    if isum is not None and sub is None and inv["tax_included"] and total is not None and abs(isum - total) > 1:
        issues.append(f"line items add up to {fmt_inr(isum)} but the total says {fmt_inr(total)}")
    if sub is not None and tax is not None and total is not None and abs(sub + tax - total) > 1:
        issues.append(f"subtotal + tax = {fmt_inr(sub + tax)} but the total says {fmt_inr(total)}")
    if sub is not None and tax is not None and rate and abs(sub * rate - tax) > max(1.0, sub * 0.005):
        issues.append(f"tax {fmt_inr(tax)} is not {rate * 100:g}% of the subtotal")
    if issues:
        checks.append(C("arithmetic", "Invoice arithmetic reconciles", "fail", "; ".join(issues).capitalize() + ".",
                        "medium", "hold", "Ask the vendor to correct the invoice."))
    elif isum is None and sub is None and total is None:
        checks.append(C("arithmetic", "Invoice arithmetic reconciles", "info", "Nothing to reconcile."))
    else:
        checks.append(C("arithmetic", "Invoice arithmetic reconciles", "pass",
                        "Line items, subtotal, tax and total are consistent."))

    # 10. Exact duplicate -------------------------------------------------
    dups = db.find_exact_duplicates(vendor["vendor_id"] if vendor else None, inv["vendor_name"],
                                    inv["invoice_number_norm"])
    if not inv["invoice_number_norm"]:
        checks.append(C("duplicate_exact", "Not a duplicate invoice", "info",
                        "Cannot check for duplicates without an invoice number."))
    elif dups:
        d = dups[0]
        checks.append(C("duplicate_exact", "Not a duplicate invoice", "fail",
                        f"Invoice {inv['invoice_number']} from this vendor was already processed "
                        f"(run {d['id']}, dated {d['invoice_date']}, status {d['final_status']}).",
                        "critical", "reject", "Reject. Paying it again would be a duplicate payment."))
    else:
        checks.append(C("duplicate_exact", "Not a duplicate invoice", "pass",
                        f"Invoice number {inv['invoice_number']} has not been seen for this vendor."))

    # 11. Near duplicate --------------------------------------------------
    if dups:
        checks.append(C("duplicate_near", "No near-duplicate (same amount, close date)", "info",
                        "Skipped: exact duplicate already found."))
    else:
        near = db.find_near_duplicates(vendor["vendor_id"] if vendor else None, inv["gross"],
                                       inv["invoice_date"], inv["invoice_number_norm"])
        if near:
            n = near[0]
            checks.append(C("duplicate_near", "No near-duplicate (same amount, close date)", "warn",
                            f"Same vendor and same amount ({fmt_inr(inv['gross'])}) as invoice {n['invoice_number']} "
                            f"dated {n['invoice_date']}, but a different invoice number.", "high", "hold",
                            "Confirm with the vendor that this is a separate delivery, not a re-issued invoice."))
        else:
            checks.append(C("duplicate_near", "No near-duplicate (same amount, close date)", "pass",
                            f"No invoice with the same amount within {config.NEAR_DUP_DAYS} days."))

    # 12. Bank details ----------------------------------------------------
    if vendor is None:
        checks.append(C("bank_details", "Bank account matches vendor master", "info", "Not checked: vendor not recognised."))
    elif not inv["bank_account"]:
        checks.append(C("bank_details", "Bank account matches vendor master", "info",
                        "No bank account printed on the invoice; payment will use the account on file."))
    elif vendor["bank_account"] and inv["bank_account"] != vendor["bank_account"]:
        checks.append(C("bank_details", "Bank account matches vendor master", "fail",
                        f"Account on invoice ({mask_acct(inv['bank_account'])}) differs from the account on file "
                        f"({mask_acct(vendor['bank_account'])}). Changed bank details are a classic payment-fraud pattern.",
                        "critical", "hold",
                        "Do not pay. Verify the change by phoning the vendor on the number in the vendor master "
                        "(not the one on the invoice)."))
    else:
        checks.append(C("bank_details", "Bank account matches vendor master", "pass",
                        f"Account {mask_acct(inv['bank_account'])} matches the account on file."))
    return checks
