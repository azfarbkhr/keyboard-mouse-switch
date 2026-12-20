"""Copy a one-time setup bundle over a trusted channel."""
import base64
import binascii
import ipaddress
import json

from common import normalize_fingerprint


def make_invite(kind, host, port, pin, secret):
    bundle = json.dumps([kind, host, port, pin, secret], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(bundle).decode()


def read_invite(code, expected_kind):
    if len(code) > 1024:
        raise ValueError("Pairing code is too long.")
    try:
        kind, host, port, pin, secret = json.loads(
            base64.b64decode(code.strip(), altchars=b"-_", validate=True)
        )
        if kind != expected_kind or not isinstance(host, str):
            raise ValueError
        host = str(ipaddress.IPv4Address(host))
        pin = normalize_fingerprint(pin)
        if len(pin) != 64 or any(char not in "0123456789ABCDEF" for char in pin):
            raise ValueError
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError
        if not isinstance(secret, str) or not 1 <= len(secret) <= 128 or not secret.isascii():
            raise ValueError
        return host, port, pin, secret
    except (ValueError, TypeError, AttributeError, binascii.Error) as exc:
        raise ValueError("Paste a pairing code copied from the other machine's dashboard.") from exc
