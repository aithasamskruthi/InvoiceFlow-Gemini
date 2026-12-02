"""Stage 5-6: match the invoice to a vendor in the master list and to a purchase order."""
import difflib

from rapidfuzz import fuzz

import config
import db
from .utils import norm_name, tolerance


def match_vendor(inv):
    vendors = db.get_vendors()
    name = norm_name(inv["vendor_name"])
    scored = []
    for v in vendors:
        names = [v["legal_name"]] + v["aliases"]
        sc = max((fuzz.token_sort_ratio(name, norm_name(n)) for n in names), default=0) if name else 0
        scored.append((sc, v))
    scored.sort(key=lambda x: -x[0])
    top_score, top = scored[0] if scored else (0, None)
    cands = [{"vendor_id": v["vendor_id"], "name": v["legal_name"], "score": round(s)} for s, v in scored[:3]]

    gst = inv.get("vendor_gstin")
    by_gstin = next((v for v in vendors if gst and v["tax_id"] and v["tax_id"].upper() == gst), None)

    if top_score >= config.VENDOR_MATCH_PASS:
        return {"status": "matched", "vendor": top, "score": round(top_score), "via": "name",
                "note": "", "candidates": cands}
    if top_score >= config.VENDOR_MATCH_REVIEW:
        return {"status": "review", "vendor": top, "score": round(top_score), "via": "name",
                "note": "Name is only a partial match.", "candidates": cands}
    if by_gstin:
        return {"status": "review", "vendor": by_gstin, "score": round(top_score), "via": "gstin",
                "note": f"Name does not match, but the GSTIN belongs to {by_gstin['legal_name']}.",
                "candidates": cands}
    return {"status": "unknown", "vendor": None, "score": round(top_score), "via": None,
            "note": "", "candidates": cands}


def match_po(inv, vm):
    vendor = vm["vendor"] if vm["status"] in ("matched", "review") else None
    ref, net = inv["po_reference"], inv["net"]

    if ref:
        po = db.get_po(ref)
        if po is None:
            close = difflib.get_close_matches(ref, [p["po_number"] for p in db.all_pos()], n=1, cutoff=0.7)
            return {"status": "not_found", "po": None, "candidates": close,
                    "note": f"{ref} does not exist in the PO register."}
        if vendor is None or po["vendor_id"] != vendor["vendor_id"]:
            return {"status": "wrong_vendor", "po": po, "candidates": [],
                    "note": f"{ref} belongs to a different vendor."}
        return {"status": "explicit", "po": po, "candidates": [], "note": "PO quoted on the invoice."}

    if vendor and net is not None:
        cands = [p for p in db.pos_for_vendor(vendor["vendor_id"])
                 if p["status"] == "open" and p["remaining"] > 0
                 and p["remaining"] + tolerance(p["remaining"]) >= net]
        if len(cands) == 1:
            return {"status": "inferred", "po": cands[0], "candidates": [cands[0]["po_number"]],
                    "note": "No PO on the invoice; one open PO of this vendor fits the amount."}
        if len(cands) > 1:
            return {"status": "ambiguous", "po": None, "candidates": [p["po_number"] for p in cands],
                    "note": "No PO on the invoice and several open POs could fit."}
    return {"status": "none", "po": None, "candidates": [], "note": "No PO on the invoice and none can be inferred."}
