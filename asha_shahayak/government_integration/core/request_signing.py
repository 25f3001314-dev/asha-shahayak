"""HMAC-SHA256 request signing for outbound calls and inbound webhooks.

The signed string binds method, path, timestamp, nonce and the body hash, so a captured
signature cannot be reused for another request, and a stale timestamp is refused.
"""

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timezone

DEFAULT_TOLERANCE_SECONDS = 300


class SignatureError(Exception):
    pass


@dataclass(frozen=True)
class SignedHeaders:
    timestamp: str
    nonce: str
    signature: str

    def as_headers(self) -> dict[str, str]:
        return {
            "X-Asha-Timestamp": self.timestamp,
            "X-Asha-Nonce": self.nonce,
            "X-Asha-Signature": self.signature,
        }


def _canonical(method: str, path: str, timestamp: str, nonce: str, body: bytes) -> bytes:
    body_hash = hashlib.sha256(body).hexdigest()
    return "\n".join([method.upper(), path, timestamp, nonce, body_hash]).encode("utf-8")


def sign_request(
    secret: bytes, method: str, path: str, body: bytes, *, nonce: str, now: datetime | None = None
) -> SignedHeaders:
    now = now or datetime.now(timezone.utc)
    timestamp = str(int(now.timestamp()))
    digest = hmac.new(secret, _canonical(method, path, timestamp, nonce, body), hashlib.sha256)
    return SignedHeaders(timestamp, nonce, digest.hexdigest())


def verify_request(
    secret: bytes,
    method: str,
    path: str,
    body: bytes,
    *,
    timestamp: str,
    nonce: str,
    signature: str,
    now: datetime | None = None,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
) -> None:
    """Raise SignatureError unless the signature is valid and the timestamp is fresh."""
    now = now or datetime.now(timezone.utc)
    try:
        age = abs(int(now.timestamp()) - int(timestamp))
    except (TypeError, ValueError):
        raise SignatureError("timestamp is not valid") from None
    if age > tolerance_seconds:
        raise SignatureError("timestamp is outside the allowed window")
    expected = hmac.new(secret, _canonical(method, path, timestamp, nonce, body), hashlib.sha256)
    if not hmac.compare_digest(expected.hexdigest(), str(signature)):
        raise SignatureError("signature does not match")
