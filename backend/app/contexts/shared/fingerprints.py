import hashlib
import json


def canonical_payload_sha256(payload: object) -> str:
    """Compute the canonical JSON digest used by persisted ingestion records."""
    canonical = json.dumps(payload, default=str, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
