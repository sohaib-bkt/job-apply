import imaplib
import smtplib
import time
from email import message_from_bytes
from email.message import EmailMessage
from pathlib import Path

from config import GMAIL_ADDRESS, GMAIL_APP_PASSWORD


def _append_to_sent(msg_bytes):
    """Copy the sent message into the Gmail Sent folder via IMAP, if not already there."""
    pw = GMAIL_APP_PASSWORD.replace(" ", "")
    try:
        imap = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        imap.login(GMAIL_ADDRESS, pw)

        # Find the Sent folder by its \\Sent flag (language-independent).
        sent_folder = None
        _, folders = imap.list()
        for f in folders:
            line = f.decode(errors="replace")
            flags_part = line.split(")")[0] if ")" in line else ""
            parts = line.split('"')
            name = parts[-2] if len(parts) >= 3 else None
            if name and "\\Sent" in flags_part:
                sent_folder = name
                break
        if sent_folder is None:
            for f in folders:
                line = f.decode(errors="replace")
                parts = line.split('"')
                name = parts[-2] if len(parts) >= 3 else None
                if name and ("sent" in name.lower() or "envoy" in name.lower()):
                    sent_folder = name
                    break
        if not sent_folder:
            imap.logout()
            return

        quoted = '"' + sent_folder + '"'
        imap.select(quoted)

        # Dedup: if a message with the same Subject already exists in Sent, skip.
        m = message_from_bytes(msg_bytes)
        subject = (m.get("Subject") or "").strip()
        already_exists = False
        if subject:
            try:
                # Use a token (first few words) to match; full unicode subject
                # is hard to search via imaplib, so scan recent messages.
                _, allids = imap.search(None, "ALL")
                ids = allids[0].split()
                for mid in ids[-30:]:
                    _, md = imap.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT)])")
                    hdr = md[0][1].decode(errors="replace") if (md and md[0]) else ""
                    # compare normalized (lowercase, collapse whitespace)
                    if subject.lower() in hdr.lower():
                        already_exists = True
                        break
            except Exception:
                already_exists = False

        if not already_exists:
            imap.append(quoted, "\\Seen", imaplib.Time2Internaldate(time.time()), msg_bytes)

        imap.logout()
    except Exception as e:
        print(f"Warning: could not save to Sent folder via IMAP: {e}")


def send_email(to_addr, subject, body, attachment_path):
    msg = EmailMessage()
    msg["From"] = f"Sohaib Bouktiba <{GMAIL_ADDRESS}>"
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body, charset="utf-8")
    ap = Path(attachment_path)
    if ap.exists():
        msg.add_attachment(
            ap.read_bytes(),
            maintype="application",
            subtype="pdf",
            filename=ap.name,
        )
    raw = msg.as_bytes()
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=60) as s:
        s.starttls()
        s.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD.replace(" ", ""))
        s.send_message(msg)
    # Ensure it shows up in the Sent folder (only if not already saved by Gmail).
    _append_to_sent(raw)
