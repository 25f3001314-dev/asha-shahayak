"""Password hashing with scrypt from the standard library (no extra dependency).

Stored format: scrypt$N$r$p$salt$hash  (salt and hash are unpadded URL-safe base64).
The parameters travel with the hash, so the cost can be raised later and old hashes
are upgraded the next time their owner signs in.
"""

import base64
import hashlib
import hmac
import secrets
from functools import lru_cache

_SCHEME = "scrypt"
_DKLEN = 32
MAX_PASSWORD_LENGTH = 256  # bounds the work an attacker can force per request


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _maxmem(n: int, r: int, p: int) -> int:
    return 2 * 128 * n * r + 128 * r * p + 2**20


def hash_password(password: str, *, n: int, r: int, p: int) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=_DKLEN, maxmem=_maxmem(n, r, p)
    )
    return f"{_SCHEME}${n}${r}${p}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != _SCHEME:
            return False
        n, r, p = int(n), int(r), int(p)
        expected = _unb64(digest)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt),
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=_maxmem(n, r, p),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def needs_rehash(stored: str, *, n: int, r: int, p: int) -> bool:
    try:
        _, stored_n, stored_r, stored_p, *_ = stored.split("$")
        return (int(stored_n), int(stored_r), int(stored_p)) != (n, r, p)
    except ValueError:
        return True


@lru_cache(maxsize=8)
def dummy_hash(n: int, r: int, p: int) -> str:
    """A throwaway hash so an unknown username costs the same time as a wrong password."""
    return hash_password(secrets.token_urlsafe(16), n=n, r=r, p=p)


def validate_new_password(password: str, *, username: str, min_length: int) -> None:
    """Length is what matters (NIST 800-63B); no composition rules."""
    if len(password) < min_length:
        raise ValueError(f"password must be at least {min_length} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")
    if password.strip().lower() == username.strip().lower():
        raise ValueError("password must not equal the username")
