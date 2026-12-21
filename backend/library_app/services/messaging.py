"""SMS and WhatsApp delivery through the Twilio Messages API."""

import base64
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def send_message(recipient, body, channel="sms"):
    if channel not in ("sms", "whatsapp"):
        raise ValueError("Choose SMS or WhatsApp.")
    account_sid = os.environ.get("LIBRARY_TWILIO_ACCOUNT_SID", "")
    auth_token = os.environ.get("LIBRARY_TWILIO_AUTH_TOKEN", "")
    sender = os.environ.get("LIBRARY_TWILIO_WHATSAPP_FROM" if channel == "whatsapp" else "LIBRARY_TWILIO_FROM", "")
    if not account_sid or not auth_token or not sender:
        raise ValueError(f"Configure Twilio credentials and LIBRARY_TWILIO_{'WHATSAPP_FROM' if channel == 'whatsapp' else 'FROM'} before sending messages.")
    recipient = str(recipient).strip()
    if not recipient.startswith("+") or not recipient[1:].replace(" ", "").isdigit():
        raise ValueError("Recipient phone numbers must use international format, for example +919876543210.")
    if channel == "whatsapp" and not sender.startswith("whatsapp:"):
        sender = f"whatsapp:{sender}"
    destination = recipient if channel == "sms" else (recipient if recipient.startswith("whatsapp:") else f"whatsapp:{recipient}")
    endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    payload = urlencode({"To": destination, "From": sender, "Body": body}).encode()
    credentials = base64.b64encode(f"{account_sid}:{auth_token}".encode()).decode()
    request = Request(endpoint, data=payload, headers={"Authorization": f"Basic {credentials}"}, method="POST")
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, OSError, json.JSONDecodeError) as exc:
        raise OSError("The SMS/WhatsApp provider could not accept the message.") from exc
    if result.get("status") in ("failed", "undelivered"):
        raise OSError("The SMS/WhatsApp provider rejected the message.")
    return result.get("sid")
