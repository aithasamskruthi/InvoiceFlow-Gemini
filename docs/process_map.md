# Process map

```
[1 INTAKE]   upload / email attachment
[2 CLASSIFY] text layer? yes -> text path, no -> scanned (Gemini vision)
[3 EXTRACT]  cache -> Gemini -> local parser  => strict JSON (+ confidence, missing fields)
[4 NORMALISE] names, dates, amounts; derive net / tax / gross (tax separate or embedded)
[5 VENDOR]   fuzzy match vs vendor master (+ GSTIN signal)
[6 PO]       explicit ref -> else infer only if exactly one open PO fits
[7 VALIDATE] 12 deterministic checks: required fields, extraction quality, vendor identity, vendor status,
             GSTIN, PO found, PO balance, amount vs remaining balance (tolerance / partial billing),
             arithmetic, exact duplicate, near duplicate, bank details
[8 DECIDE]   reject-class fail -> Reject ; any other warn/fail -> Hold ; else Approve
[9 EXPLAIN]  plain-English summary (template, optionally rephrased by Gemini from verified facts)
[10 STORE]   audit trail, PO ledger update on approval, review queue for holds
```

| Outcome | Triggers |
|---|---|
| Reject | blocked vendor, exact duplicate, PO closed / no balance |
| Hold | unknown / partial vendor, bank mismatch, over balance + tolerance, no / inferred / foreign PO, missing field, near-duplicate, arithmetic mismatch, low confidence |
| Approve | every check passes |

Edge cases: (1) split PO across 3 invoices, (2) changed bank account, (3) scanned invoice with missing invoice number,
(4) embedded tax pushing net 3% over the PO. Bonus: exact + near duplicates, blocked vendor, unknown vendor, inferred PO.
