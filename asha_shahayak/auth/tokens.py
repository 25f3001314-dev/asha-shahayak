"""Access tokens (signed JWT), opaque refresh tokens and the dashboard CSRF token."""

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import jwt

from ..config import Settings

ALGORITHM = "HS256"
MIN_KEY_LENGTH = 32


class AuthError(Exception):
    """Base class: carries the HTTP status to answer with."""

    status_code = 401
    detail = "authentication failed"


class AuthNotConfigured(AuthError):
    status_code = 503
    detail = "authentication is not configured on this server"


class TokenInvalid(AuthError):
    status_code = 401
    detail = "invalid or expired token"


def signing_key(settings: Settings) -> str:
    key = settings.auth_secret_key.get_secret_value()
    if len(key) < MIN_KEY_LENGTH:
        raise AuthNotConfigured()
    return key


def auth_is_configured(settings: Settings) -> bool:
    return len(settings.auth_secret_key.get_secret_value()) >= MIN_KEY_LENGTH


def issue_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    role: str,
    ttl_seconds: int,
    now: datetime | None = None,
) -> str:
    issued = now or datetime.now(timezone.utc)
    claims = {
        "iss": settings.auth_issuer,
        "sub": str(user_id),
        "sid": str(session_id),
        "role": role,  # informational only: the database role is what authorises
        "typ": "access",
        "iat": int(issued.timestamp()),
        "exp": int((issued + timedelta(seconds=ttl_seconds)).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, signing_key(settings), algorithm=ALGORITHM)


def decode_access_token(settings: Settings, token: str) -> dict:
    try:
        claims = jwt.decode(
            token,
            signing_key(settings),
            algorithms=[ALGORITHM],  # never trust the token's own "alg" header
            issuer=settings.auth_issuer,
            options={"require": ["exp", "iat", "iss", "sub", "sid"]},
        )
    except AuthNotConfigured:
        raise
    except jwt.PyJWTError as error:
        raise TokenInvalid() from error
    if claims.get("typ") != "access":
        raise TokenInvalid()
    return claims


def hash_token(token: str) -> str:
    """Refresh tokens are 384 bits of randomness, so a plain SHA-256 is enough to store."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_refresh_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(48)
    return token, hash_token(token)


def csrf_token(settings: Settings, session_id: uuid.UUID) -> str:
    """Derived from the session, so it needs no storage and changes with each login."""
    key = signing_key(settings).encode("utf-8")
    return hmac.new(key, f"csrf:{session_id}".encode("utf-8"), hashlib.sha256).hexdigest()


def csrf_is_valid(settings: Settings, session_id: uuid.UUID, supplied: str | None) -> bool:
    if not supplied:
        return False
    return hmac.compare_digest(
        csrf_token(settings, session_id).encode("utf-8"), supplied.encode("utf-8")
    )
