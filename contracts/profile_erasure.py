"""Capability limited to checking and acknowledging cleanup of one enrollment."""
import hmac


def cleanup_token(command_key: bytes) -> str:
    return hmac.digest(command_key, b"openguardkids/profile-erasure/v1", "sha256").hex()
