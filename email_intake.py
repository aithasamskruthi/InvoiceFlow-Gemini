"""Email intake: pull PDF attachments from an inbox (IMAP) and push each one through the same pipeline.

Setup (Gmail): enable IMAP, create an App Password, then put IMAP_USER / IMAP_PASSWORD in .env.
CLI:  python email_intake.py        (processes all UNSEEN messages that carry PDFs)
In the app: Process invoice -> Email intake -> "Check inbox now".
"""
import email
import imaplib
import uuid
from email.header import decode_header, make_header

import config
from pipeline.runner import run_pipeline


def configured():
    return bool(config.IMAP_HOST and config.IMAP_USER and config.IMAP_PASSWORD)


def _dec(value):
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def fetch_and_process(mode="auto", ai_summary=True, limit=10):
    """Return a list of result dicts (one per PDF attachment found in unseen mail)."""
    if not configured():
        raise RuntimeError("IMAP is not configured. Set IMAP_USER and IMAP_PASSWORD in .env")
    results = []
    box = imaplib.IMAP4_SSL(config.IMAP_HOST)
    try:
        box.login(config.IMAP_USER, config.IMAP_PASSWORD)
        box.select("INBOX")
        _, data = box.search(None, "UNSEEN")
        for num in (data[0].split() if data and data[0] else [])[:limit]:
            _, msgdata = box.fetch(num, "(RFC822)")
            msg = email.message_from_bytes(msgdata[0][1])
            sender, subject = _dec(msg.get("From")), _dec(msg.get("Subject"))
            for part in msg.walk():
                fname = _dec(part.get_filename() or "")
                if fname.lower().endswith(".pdf"):
                    tmp = config.UPLOAD_DIR / f"inbox_{uuid.uuid4().hex[:6]}_{fname}"
                    tmp.write_bytes(part.get_payload(decode=True))
                    results.append(run_pipeline(tmp, source="Email", sender=sender, subject=subject,
                                                mode=mode, ai_summary=ai_summary, original_name=fname))
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return results


if __name__ == "__main__":
    import db
    db.init_db()
    for r in fetch_and_process():
        print(r["id"], r["filename"], r["decision"], "-", r["summary"][:100])
