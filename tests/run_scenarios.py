"""Runs all 14 sample invoices in order against a fresh temp database and checks every expected outcome.

    python tests/run_scenarios.py
Uses cache + local parser only (no Gemini calls), so it is fast, free and deterministic.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402

config.GEMINI_API_KEY = ""
config.STAGE_DELAY = 0
tmp = Path(tempfile.mkdtemp())
config.DB_PATH = tmp / "test.db"
config.UPLOAD_DIR = tmp / "uploads"
config.UPLOAD_DIR.mkdir()

import db  # noqa: E402
from pipeline.runner import run_pipeline  # noqa: E402

db.reset_demo()
manifest = json.loads((config.INVOICE_DIR / "manifest.json").read_text())
failures = 0
print(f"{'#':>2}  {'file':<44} {'expected':<8} {'actual':<8} extraction       result")
for m in manifest:
    r = run_pipeline(config.INVOICE_DIR / m["file"], mode="auto", ai_summary=False)
    by_id = {c["id"]: c["status"] for c in r["checks"]}
    problems = []
    if r["decision"] != m["expected"]:
        problems.append(f"decision {r['decision']} != {m['expected']}")
    for cid, st in m["expect"].items():
        if by_id.get(cid) != st:
            problems.append(f"{cid}={by_id.get(cid)} (wanted {st})")
    ok = not problems
    failures += (not ok)
    print(f"{m['order']:>2}  {m['file']:<44} {m['expected']:<8} {r['decision']:<8} {r['extraction_source']:<15} "
          f"{'PASS' if ok else 'FAIL: ' + '; '.join(problems)}")
    if not ok:
        for c in r["checks"]:
            if c["status"] in ("warn", "fail"):
                print("      -", c["id"], c["status"], c["detail"])

print("\nPO ledger after run:")
for p in db.all_pos():
    print(f"  {p['po_number']}  consumed {p['consumed_net']:>10,.2f} / {p['net_amount']:>10,.2f}  {p['status']}")
print("\nALL SCENARIOS PASSED" if not failures else f"\n{failures} SCENARIO(S) FAILED")
sys.exit(1 if failures else 0)
