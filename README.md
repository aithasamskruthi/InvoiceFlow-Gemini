# InvoiceIQ: PDF invoice in, reasoned decision out

Zamp AI Solutions Analyst case study, **PS-1 (Invoice processing)**.
Stack: Python, Streamlit, SQLite, Gemini (extraction + wording only), pdfplumber, PyMuPDF, rapidfuzz.

## Run it (5 minutes)

```bash
python -m venv venv
venv\Scripts\activate            # Windows   (Mac/Linux: source venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env           # Mac/Linux: cp .env.example .env   then paste your GEMINI_API_KEY
python tests/run_scenarios.py    # optional: checks all 14 scenarios, should end with ALL SCENARIOS PASSED
streamlit run app.py
```
The sample invoices, vendor master and PO register are already generated. `python generate_samples.py` recreates them.

## What it does

`PDF -> classify (text/scan) -> extract -> normalise -> match vendor -> match PO -> 12 rule checks -> decision -> explanation -> audit trail`

* **Live run view:** each of the 10 stages appears as it executes, with timing and detail.
* **Dashboard:** KPIs, charts, filterable run history, CSV export, click-through to the full reasoning for any run.
* **Review queue:** held invoices wait for a human; approve/reject needs a note and is logged. Approving updates the PO ledger.
* **Email intake:** `Process invoice -> Email intake`. Real IMAP if configured in `.env`, otherwise "Simulate incoming email" (clearly labelled as simulated).
* **Decisions:** Approve / Hold for review / Reject, always with a plain-English reason and next steps.

**Design principle:** the LLM does *extraction and wording only*. All decisions are deterministic Python (`pipeline/validate.py`, `pipeline/decide.py`). Any doubt goes to a human.

## The 14 test scenarios (`invoices/`)

| # | Scenario | Expected |
|---|---|---|
| 1 | Clean invoice, exact PO match | Approve |
| 2 | Different layout, "Pvt. Ltd." vs "Private Limited", +1% variance (inside tolerance) | Approve |
| 3 | Tax embedded in total (net backed out) | Approve |
| 4 | Bundled line, no PO number (PO inferred) | Hold |
| 5a/b | **Edge 1: Split PO**, phases 1 and 2 against one PO | Approve, Approve |
| 5c | **Edge 1: Split PO**, phase 3 exceeds the remaining balance | Hold |
| 6 | **Edge 2: Changed bank account** | Hold |
| 7 | Exact duplicate of a paid invoice | Reject |
| 8 | Near-duplicate (same amount, new number, 4 days later) | Hold |
| 9 | **Edge 3: Scanned image, invoice number missing** | Hold |
| 10 | **Edge 4: Embedded tax pushes net 3% over the PO** | Hold |
| 11 | Blocked vendor | Reject |
| 12 | Unknown vendor, no PO | Hold |

Use **Reset demo data** in the sidebar to replay (running an invoice twice correctly triggers the duplicate check).
Suggested live-demo order: 1, 5a, 5b, 5c, 6, 9, 10 (then 7 or 11 if time allows).

## Extraction modes (sidebar)

| Mode | Behaviour |
|---|---|
| **Auto** (default) | Cached extraction, else Gemini, else the local regex parser (text PDFs only). |
| **Gemini only** | Always calls Gemini fresh and refreshes the cache. Use this to show the real LLM extraction. |
| **Local parser only** | No API at all. |

Honest notes you should be ready to explain:
* The **scanned sample (#9) ships with a pre-seeded cache entry** so the demo can't fail offline. Run it once with **Gemini only** to replace it with a real vision extraction, and say so in the interview.
* Gemini results are cached by file hash, so repeated demo runs are instant and don't burn free-tier quota.
* The Gemini code path could not be exercised in the build sandbox (no outbound access). **Test it once with your key before you record the video.** If your model name errors, change `GEMINI_MODEL` in `.env`.
* Vendor master, PO register and payment history are synthetic (`data/`). No external registries are called.

## Assumptions (also shown in the app under "How it works")

1. Single currency (INR).
2. Tolerance: invoice net may differ from the PO's **remaining balance** by 2% or Rs 500, whichever is larger.
3. Partial billing is normal: billing less than the balance passes, billing more fails.
4. Tax separate: net = subtotal. Tax embedded: net = total / (1 + rate), using the rate printed on the invoice, else 18%.
5. Exact duplicate = same vendor + invoice number. Near-duplicate = same vendor + same gross + within 7 days.
6. PO inferred only if exactly one open PO of the vendor fits, and it is still held for confirmation.
7. Vendor name score >= 90 matched, 75 to 89 partial (human confirms), below 75 unknown.
8. Missing required fields are never guessed.

All numbers live in `config.py`.

## Deploying (Streamlit Community Cloud)

Push the folder to GitHub (the `.gitignore` already excludes `.env`), create the app at share.streamlit.io, and add
`GEMINI_API_KEY = "..."` under **Settings -> Secrets**. The SQLite database is recreated and re-seeded on first load.

## Project layout

```
app.py                  Streamlit UI (process, dashboard, review queue, how it works)
config.py               settings + business assumptions
db.py                   SQLite: runs/audit trail, PO ledger, duplicate lookups
email_intake.py         IMAP intake (optional)
generate_samples.py     builds data/*.csv and the 14 invoice PDFs
pipeline/               extract, normalize, match, validate, decide, explain, runner
tests/run_scenarios.py  runs all 14 scenarios and asserts the expected outcomes
data/                   vendors.csv, pos.csv        invoices/  sample PDFs + manifest.json
cache/                  extraction cache (by file hash)
```

## What I'd build next
Real registry/sanctions checks, a three-way match against goods-receipt notes, learning vendor layouts from approved history, an ERP write-back, and a confidence-calibrated auto-approve threshold.
