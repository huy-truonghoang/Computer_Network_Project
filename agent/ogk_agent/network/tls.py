"""Check the authenticated leaf on the actual socket before any HTTP/WS bytes."""
import hashlib
import hmac
import os
import re
import ssl
from urllib.parse import urlsplit


class PinnedContext(ssl.SSLContext):
    def __new__(cls):
        return super().__new__(cls, ssl.PROTOCOL_TLS_CLIENT)

    def __init__(self):
        value = os.environ.get("OGK_CERT_SHA256", "").strip()
        if not re.fullmatch("[0-9a-fA-F]{64}", value):
            raise ValueError("OGK_CERT_SHA256 must contain the 64 hex digits of the leaf DER SHA-256")
        self._expected = bytes.fromhex(value)
        self.minimum_version = ssl.TLSVersion.TLSv1_2
        ca = os.environ.get("OGK_TLS_CA_FILE")
        if ca:
            self.load_verify_locations(cafile=ca)
        else:
            self.load_default_certs()

    def wrap_socket(self, *args, **kwargs):
        peer = super().wrap_socket(*args, **kwargs)
        try:
            digest = hashlib.sha256(peer.getpeercert(binary_form=True)).digest()
            if not hmac.compare_digest(self._expected, digest):
                raise ssl.SSLCertVerificationError("Agent certificate pin mismatch")
            return peer
        except BaseException:
            peer.close()
            raise


def transport_context(url: str) -> PinnedContext | None:
    parts = urlsplit(url)
    if parts.scheme in ("https", "wss"):
        return PinnedContext()
    if (parts.scheme in ("http", "ws") and parts.hostname in ("127.0.0.1", "::1")
            and "OGK_CERT_SHA256" not in os.environ and os.getenv("OGK_REQUIRE_TLS") != "1"):
        return None  # T04/T07 loopback console lab only.
    raise ValueError("Agent requires pinned TLS")
