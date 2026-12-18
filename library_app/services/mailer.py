import os
import smtplib
import ssl
from email.message import EmailMessage


def check_mail_settings():
    if not os.environ.get("LIBRARY_SMTP_HOST") or not os.environ.get("LIBRARY_SMTP_FROM"):
        raise ValueError("Set LIBRARY_SMTP_HOST and LIBRARY_SMTP_FROM before sending email.")
    mode = os.environ.get("LIBRARY_SMTP_MODE", "starttls")
    if mode not in ("starttls", "ssl"):
        raise ValueError("LIBRARY_SMTP_MODE must be starttls or ssl.")
    default = "465" if mode == "ssl" else "587"
    port = int(os.environ.get("LIBRARY_SMTP_PORT") or default)
    if not 1 <= port <= 65535:
        raise ValueError("Set a valid SMTP port.")
    return mode, port


def send_email(recipient, subject, body):
    mode, port = check_mail_settings()
    message = EmailMessage()
    message["From"] = os.environ["LIBRARY_SMTP_FROM"]
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)

    context = ssl.create_default_context()
    host = os.environ["LIBRARY_SMTP_HOST"]
    connection = (smtplib.SMTP_SSL(host, port, timeout=15, context=context) if mode == "ssl"
                  else smtplib.SMTP(host, port, timeout=15))
    with connection as server:
        if mode == "starttls":
            server.starttls(context=context)
        username = os.environ.get("LIBRARY_SMTP_USER")
        if username:
            server.login(username, os.environ.get("LIBRARY_SMTP_PASSWORD", ""))
        server.send_message(message)
