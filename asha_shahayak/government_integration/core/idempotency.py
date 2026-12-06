"""Deterministic hashes and keys so a repeated delivery is recognised, never double-counted."""

import hashlib
import json
from typing import Any


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def payload_hash(payload: Any) -> str:
    """SHA-256 of the canonical JSON form, so key order does not change the hash."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def idempotency_key(state_code: str, system: str, *parts: object) -> str:
    """Stable key for one external fact. The state and system are part of it, so two states
    can never collide."""
    material = "\x1f".join([state_code.upper(), system, *[str(p) for p in parts]])
    return f"{state_code.upper()}:{system}:{hashlib.sha256(material.encode('utf-8')).hexdigest()[:40]}"
