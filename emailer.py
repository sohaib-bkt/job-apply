import smtplib
from email.message import EmailMessage
from pathlib import Path

from config import GMAIL_ADDRESS, GMAIL_APP_PASSWORD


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
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=60) as s:
        s.starttls()
        s.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD.replace(" ", ""))
        s.send_message(msg)
    # Gmail saves SMTP-authenticated sends to the Sent folder natively.
