"""Hosted online payment provider integration."""

import hashlib
import hmac
import json
import os
import time

import requests


class PaymentProviderError(ValueError):
    """Raised when hosted payment configuration or the provider response is invalid."""


class StripeCheckoutProvider:
    base_url = "https://api.stripe.com/v1"

    def __init__(self):
        self.secret_key = os.environ.get("LIBRARY_STRIPE_SECRET_KEY", "").strip()
        if not self.secret_key:
            raise PaymentProviderError("Online payments are not configured. Set LIBRARY_STRIPE_SECRET_KEY.")
        self.currency = os.environ.get("LIBRARY_PAYMENT_CURRENCY", "inr").lower()
        if len(self.currency) != 3 or not self.currency.isalpha():
            raise PaymentProviderError("Set LIBRARY_PAYMENT_CURRENCY to a valid three-letter currency code.")

    def _request(self, method, path, **kwargs):
        try:
            response = requests.request(
                method, f"{self.base_url}{path}", auth=(self.secret_key, ""), timeout=10, **kwargs
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise PaymentProviderError("The online payment provider is unavailable.") from exc
        if not isinstance(payload, dict) or payload.get("error"):
            raise PaymentProviderError("The online payment provider rejected the request.")
        return payload

    def create_checkout_session(self, amount_cents, description, success_url, cancel_url, borrow_id):
        payload = self._request(
            "POST", "/checkout/sessions", data={
                "mode": "payment",
                "success_url": success_url,
                "cancel_url": cancel_url,
                "client_reference_id": str(borrow_id),
                "payment_method_types[0]": "card",
                "line_items[0][price_data][currency]": self.currency,
                "line_items[0][price_data][unit_amount]": amount_cents,
                "line_items[0][price_data][product_data][name]": description,
                "line_items[0][quantity]": 1,
                "metadata[borrow_id]": str(borrow_id),
            },
        )
        if not payload.get("id") or not payload.get("url"):
            raise PaymentProviderError("The payment provider returned an incomplete checkout session.")
        return payload

    def retrieve_checkout_session(self, session_id):
        if not session_id or len(session_id) > 255:
            raise PaymentProviderError("Invalid checkout session.")
        return self._request("GET", f"/checkout/sessions/{session_id}")

    @staticmethod
    def verify_webhook(payload, signature):
        secret = os.environ.get("LIBRARY_STRIPE_WEBHOOK_SECRET", "").strip()
        if not secret or not signature:
            raise PaymentProviderError("Stripe webhook verification is not configured.")
        values = {}
        for item in signature.split(","):
            key, _, value = item.partition("=")
            values.setdefault(key, []).append(value)
        timestamp = values.get("t", [""])[0]
        try:
            if abs(time.time() - int(timestamp)) > 300:
                raise PaymentProviderError("The Stripe webhook timestamp is outside the allowed window.")
        except ValueError as exc:
            raise PaymentProviderError("The Stripe webhook signature is invalid.") from exc
        signed = f"{timestamp}.{payload.decode('utf-8')}".encode("utf-8")
        expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(expected, value) for value in values.get("v1", ())):
            raise PaymentProviderError("The Stripe webhook signature is invalid.")
        try:
            event = json.loads(payload)
        except ValueError as exc:
            raise PaymentProviderError("The Stripe webhook payload is invalid.") from exc
        if not isinstance(event, dict):
            raise PaymentProviderError("The Stripe webhook payload is invalid.")
        return event
