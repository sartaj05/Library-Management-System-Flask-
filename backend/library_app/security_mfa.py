"""Dependency-free RFC 6238 time-based one-time passwords."""

import base64
import hashlib
import hmac
import struct
import time
from secrets import token_bytes
from urllib.parse import quote


def new_secret():
    return base64.b32encode(token_bytes(20)).decode("ascii").rstrip("=")


def _code(secret, timestamp=None):
    timestamp = int(time.time() if timestamp is None else timestamp)
    counter = timestamp // 30
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def verify_totp(secret, code, timestamp=None):
    if not secret or not isinstance(code, str) or not code.isdigit() or len(code) != 6:
        return False
    timestamp = int(time.time() if timestamp is None else timestamp)
    return any(
        hmac.compare_digest(_code(secret, timestamp + offset), code)
        for offset in (-30, 0, 30)
    )


def provisioning_uri(secret, email, issuer="Library Management System"):
    label = quote(f"{issuer}:{email}")
    return (
        f"otpauth://totp/{label}?secret={quote(secret)}"
        f"&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"
    )

