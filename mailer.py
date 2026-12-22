"""Optional email notice for contact messages. The database copy is the record."""
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

log = logging.getLogger(__name__)
SETTINGS = ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "CONTACT_TO")


def send_contact(name, email, topic, message):
    """Return True if sent. Never raises: the message is already saved."""
    config = {key: (os.getenv(key) or "").strip() for key in SETTINGS}
    if not all(config.values()):
        return False
    try:
        mail = EmailMessage()
        mail["Subject"] = f"Questify contact ({topic}) from {name}"
        mail["From"] = config["SMTP_USERNAME"]
        mail["To"] = config["CONTACT_TO"]
        mail["Reply-To"] = email
        mail.set_content(f"Name: {name}\nEmail: {email}\nTopic: {topic}\n\n{message}\n")

        port = int(config["SMTP_PORT"])
        context = ssl.create_default_context()
        if port == 465:
            server = smtplib.SMTP_SSL(config["SMTP_HOST"], port, timeout=10, context=context)
        else:
            server = smtplib.SMTP(config["SMTP_HOST"], port, timeout=10)
        with server:
            if port != 465:
                server.starttls(context=context)
            server.login(config["SMTP_USERNAME"], config["SMTP_PASSWORD"])
            server.send_message(mail)
        return True
    except Exception as exc:  # any mail failure is non-fatal
        log.warning("Contact email not sent: %s", type(exc).__name__)
        return False
