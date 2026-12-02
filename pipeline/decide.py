"""Stage 8-9: turn the list of checks into a decision, a risk level, reasons and next steps."""
from .utils import fmt_inr

SEV = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
RISK = {0: "Low", 1: "Low", 2: "Medium", 3: "High", 4: "Critical"}
APPROVE_FACTS = ("vendor_identity", "po_reference", "amount_vs_po", "duplicate_exact", "bank_details")


def decide(checks):
    bad = [c for c in checks if c["status"] in ("warn", "fail")]
    if any(c["status"] == "fail" and c["outcome"] == "reject" for c in bad):
        decision = "Reject"
    elif bad:
        decision = "Hold"
    else:
        decision = "Approve"
    bad.sort(key=lambda c: -SEV[c["severity"]])
    risk = RISK[max((SEV[c["severity"]] for c in bad), default=0)]
    if decision == "Approve":
        reasons = [c["detail"] for c in checks if c["id"] in APPROVE_FACTS and c["status"] == "pass"]
    else:
        reasons = [f"{c['name']}: {c['detail']}" for c in bad]
    steps, seen = [], set()
    for c in bad:
        if c.get("action") and c["action"] not in seen:
            seen.add(c["action"])
            steps.append(c["action"])
    return {"decision": decision, "risk": risk, "reasons": reasons, "next_steps": steps, "problems": bad}


def template_summary(d, inv, vm, pm):
    vendor = inv["vendor_name"] or "an unidentified vendor"
    num = inv["invoice_number"] or "(no number)"
    if d["decision"] == "Approve":
        po = pm["po"]["po_number"]
        return (f"Approved for payment. Invoice {num} from {vendor} for {fmt_inr(inv['gross'])} "
                f"(net {fmt_inr(inv['net'])}) matches {po}, is not a duplicate, and the vendor and bank details "
                f"agree with the vendor master.")
    top = d["problems"][0]
    extra = len(d["problems"]) - 1
    more = f" Plus {extra} other issue{'s' if extra > 1 else ''}." if extra else ""
    if d["decision"] == "Reject":
        return f"Rejected. Invoice {num} from {vendor}: {top['detail']}{more}"
    nxt = f" Next step: {d['next_steps'][0]}" if d["next_steps"] else ""
    return f"Held for human review. Invoice {num} from {vendor}: {top['detail']}{more}{nxt}"
