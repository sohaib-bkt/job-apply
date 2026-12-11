import smtplib
import ssl
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from pathlib import Path

from config import gmail_credentials


class BeforeDelivery(Exception):
    """SMTP did not accept a message. It is safe to release this claim."""


def recipient(value):
    try:
        addr = Address(addr_spec=value)
        if not addr.username or not addr.domain:
            raise ValueError
    except (ValueError, IndexError, HeaderParseError) as err:
        raise ValueError("Enter one complete recipient email address.") from err
    return addr


def build_message(to_addr, subject, body, attachment_path, attachment_bytes, sender):
    if not attachment_bytes:
        raise ValueError("The resume attachment is empty.")
    msg = EmailMessage()
    msg["From"] = Address("Sohaib Bouktiba", addr_spec=recipient(sender).addr_spec)
    msg["To"] = recipient(to_addr)
    msg["Subject"] = subject
    msg.set_content(body, charset="utf-8")
    msg.add_attachment(attachment_bytes, maintype="application", subtype="pdf", filename=Path(attachment_path).name)
    msg.as_bytes()  # Validate serialization before claiming a queue entry.
    return msg


def deliver(msg, credentials):
    connection = None
    try:
        try:
            connection = smtplib.SMTP("smtp.gmail.com", 587, timeout=60)
            connection.starttls(context=ssl.create_default_context())
            connection.login(*credentials)
        except Exception as err:
            raise BeforeDelivery("Gmail connection or authentication failed before delivery.") from err
        try:
            connection.send_message(msg)
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as err:
            raise BeforeDelivery("Gmail rejected the message.") from err
    finally:
        if connection:
            # A QUIT failure after successful DATA cannot undo acceptance.
            try:
                connection.quit()
            except (OSError, smtplib.SMTPException):
                connection.close()


def send_email(to_addr, subject, body, attachment_path, attachment_bytes=None):
    credentials = gmail_credentials()
    data = Path(attachment_path).read_bytes() if attachment_bytes is None else attachment_bytes
    deliver(build_message(to_addr, subject, body, attachment_path, data, credentials[0]), credentials)
