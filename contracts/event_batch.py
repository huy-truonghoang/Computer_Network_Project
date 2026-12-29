"""Shared wire rules for T10/T11 event batches."""

from collections.abc import Sequence
from hashlib import sha256
from uuid import UUID

BATCH_LIMIT = 100
BATCH_ENDPOINT = "/events/batch"


def batch_key(event_ids: Sequence[str]) -> str:
    """SHA-256 hex of canonical UUIDs joined by LF, in send order."""
    if not 1 <= len(event_ids) <= BATCH_LIMIT:
        raise ValueError("Invalid Event batch size")
    if any(not isinstance(item, str) or str(UUID(item)) != item for item in event_ids):
        raise ValueError("Expected canonical Event UUIDs")
    if len(set(event_ids)) != len(event_ids):
        raise ValueError("Duplicate Event UUID in batch")
    return sha256("\n".join(event_ids).encode("ascii")).hexdigest()
