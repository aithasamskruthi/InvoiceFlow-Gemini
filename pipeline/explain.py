"""Optional: let Gemini rewrite the decision in plain English. It may only restate the given facts."""
import json

import config


def ai_summary(d, inv):
    if not config.GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types
        facts = {
            "decision": d["decision"], "risk": d["risk"], "vendor": inv["vendor_name"],
            "invoice_number": inv["invoice_number"], "net_amount": inv["net"], "gross_amount": inv["gross"],
            "problems": [{"check": c["name"], "detail": c["detail"]} for c in d["problems"]],
            "next_steps": d["next_steps"],
        }
        prompt = ("Write ONE short paragraph (max 70 words) for a finance manager explaining this "
                  "accounts-payable decision in plain English. Use ONLY the facts in the JSON. Do not add "
                  "numbers, reasons or advice that are not in it. No markdown.\n" + json.dumps(facts, default=str))
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        resp = client.models.generate_content(
            model=config.GEMINI_MODEL, contents=prompt,
            config=types.GenerateContentConfig(temperature=0.2))
        text = (resp.text or "").strip()
        return text or None
    except Exception:
        return None
