"""Encryption at rest and keyed hashing for the integration layer.

Fails closed: with no key configured nothing is encrypted and the caller gets an error,
never plaintext storage.
"""

import hashlib
import hmac

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from ...config import Settings


class CryptoUnavailable(Exception):
    """No key is configured, or a ciphertext cannot be read with the configured keys."""


class SecretBox:
    def __init__(self, settings: Settings):
        raw = settings.integration_encryption_keys.get_secret_value()
        keys = [k.strip() for k in raw.split(",") if k.strip()]
        try:
            self._fernet = MultiFernet([Fernet(k) for k in keys]) if keys else None
        except (ValueError, TypeError) as exc:
            raise CryptoUnavailable("ASHA_INTEGRATION_ENCRYPTION_KEYS is not a valid Fernet key list") from exc
        self._hash_key = settings.integration_hash_key.get_secret_value().encode("utf-8")

    def encrypt(self, plaintext: bytes) -> bytes:
        if self._fernet is None:
            raise CryptoUnavailable("no integration encryption key is configured")
        return self._fernet.encrypt(plaintext)

    def decrypt(self, ciphertext: bytes) -> bytes:
        if self._fernet is None:
            raise CryptoUnavailable("no integration encryption key is configured")
        try:
            return self._fernet.decrypt(ciphertext)
        except InvalidToken as exc:
            raise CryptoUnavailable("ciphertext cannot be read with the configured keys") from exc

    def keyed_hash(self, value: str, purpose: str) -> str:
        """HMAC-SHA256 of `value`, domain-separated by `purpose`. Deterministic, so equal
        identifiers can be matched without storing them."""
        if not self._hash_key:
            raise CryptoUnavailable("no integration hash key is configured")
        message = f"{purpose}\x00{value.strip()}".encode("utf-8")
        return hmac.new(self._hash_key, message, hashlib.sha256).hexdigest()

    def fingerprint(self, secret: str) -> str:
        return self.keyed_hash(secret, "fingerprint")[:12]


def mask_identifier(value: str, keep: int = 4) -> str:
    """Show only the last `keep` characters: `********1234`."""
    value = value.strip()
    if len(value) <= keep:
        return "*" * len(value)
    return "*" * (len(value) - keep) + value[-keep:]
