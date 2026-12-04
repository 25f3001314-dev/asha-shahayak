"""Sign-in, token rotation, sessions and user administration.

Every method here is one unit of work and commits itself. That matters for the failure
paths: a failed-login counter and its audit row must persist even though the call then
raises, which a "commit when the request ends normally" scheme would roll back.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..config import Settings
from ..db.enums import AuditOutcome, Role, SessionKind
from ..db.models import AuthSession, User
from .passwords import (
    dummy_hash,
    hash_password,
    needs_rehash,
    validate_new_password,
    verify_password,
)
from .permissions import permissions_for
from .principal import Principal
from .tokens import (
    AuthError,
    TokenInvalid,
    decode_access_token,
    hash_token,
    issue_access_token,
    new_refresh_token,
    signing_key,
)

USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._@-]{2,79}$")


class UserExists(ValueError):
    pass


class InvalidCredentials(AuthError):
    status_code = 401
    detail = "invalid username or password"  # same text for unknown user, bad password, lock


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    expires_in: int
    session_id: uuid.UUID
    user: User
    refresh_token: str | None = None


def normalise_username(username: str) -> str:
    return username.strip().lower()


class AuthService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def now(self) -> datetime:
        return self._clock()

    # --- users --------------------------------------------------------------------
    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: Role | str,
        display_name: str | None = None,
        state_code: str | None = None,
        district_code: str | None = None,
        block_code: str | None = None,
        asha_id: str | None = None,
        actor: Principal | None = None,
    ) -> User:
        username = normalise_username(username)
        if not USERNAME_PATTERN.match(username):
            raise ValueError(
                "username must be 3-80 characters: lowercase letters, digits, . _ @ -"
            )
        role = Role(role)
        asha_id = asha_id.strip().upper() if asha_id and asha_id.strip() else None
        if role is Role.ASHA and not asha_id:
            raise ValueError("an ASHA account needs an asha_id")
        validate_new_password(
            password, username=username, min_length=self.settings.password_min_length
        )
        user = User(
            username=username,
            display_name=display_name,
            password_hash=self._hash(password),
            role=role.value,
            state_code=state_code.strip().upper() if state_code else None,
            district_code=district_code.strip().upper() if district_code else None,
            block_code=block_code.strip().upper() if block_code else None,
            asha_id=asha_id,
        )
        self.db.add(user)
        try:
            self.db.flush()
        except IntegrityError as error:
            self.db.rollback()
            raise UserExists("username already exists") from error
        record_audit(
            self.db,
            action="user.create",
            principal=actor,
            actor_label=None if actor else "system",
            resource_type="user",
            resource_id=str(user.id),
            detail={"role": role.value, "username": username},
        )
        self.db.commit()
        return user

    def set_active(self, user_id: uuid.UUID, active: bool, *, actor: Principal | None) -> User:
        user = self.db.get(User, user_id)
        if user is None:
            raise LookupError("user not found")
        user.is_active = active
        if not active:
            self._revoke_all(user.id, "user_deactivated")
        record_audit(
            self.db,
            action="user.activate" if active else "user.deactivate",
            principal=actor,
            resource_type="user",
            resource_id=str(user.id),
        )
        self.db.commit()
        return user

    def list_users(self, *, limit: int = 50, offset: int = 0) -> list[User]:
        limit = max(1, min(limit, 200))
        return list(
            self.db.scalars(sa.select(User).order_by(User.username).limit(limit).offset(max(0, offset)))
        )

    def has_users(self) -> bool:
        return self.db.scalar(sa.select(sa.func.count()).select_from(User)) > 0

    def _hash(self, password: str) -> str:
        s = self.settings
        return hash_password(
            password, n=s.password_scrypt_n, r=s.password_scrypt_r, p=s.password_scrypt_p
        )

    # --- sign in ------------------------------------------------------------------
    def authenticate(self, username: str, password: str) -> User:
        s = self.settings
        username = normalise_username(username)
        user = self.db.scalar(sa.select(User).where(User.username == username))
        if user is None:
            # Spend the same time as a real check, so response time doesn't reveal accounts.
            verify_password(
                password, dummy_hash(s.password_scrypt_n, s.password_scrypt_r, s.password_scrypt_p)
            )
            self._audit_login_failure(None, username, "unknown_user")
            raise InvalidCredentials()
        now = self.now()
        if user.locked_until is not None and user.locked_until > now:
            # Same cost as any other failure, so a locked account is not detectable by timing.
            verify_password(
                password, dummy_hash(s.password_scrypt_n, s.password_scrypt_r, s.password_scrypt_p)
            )
            self._audit_login_failure(user, username, "locked")
            raise InvalidCredentials()
        if not verify_password(password, user.password_hash):
            user.failed_login_count += 1
            if user.failed_login_count >= s.login_max_failed_attempts:
                user.locked_until = now + timedelta(seconds=s.login_lockout_seconds)
                user.failed_login_count = 0
            self._audit_login_failure(user, username, "bad_password")
            raise InvalidCredentials()
        if not user.is_active:
            self._audit_login_failure(user, username, "inactive")
            raise InvalidCredentials()
        user.failed_login_count = 0
        user.locked_until = None
        if needs_rehash(
            user.password_hash,
            n=s.password_scrypt_n,
            r=s.password_scrypt_r,
            p=s.password_scrypt_p,
        ):
            user.password_hash = self._hash(password)
        return user

    def _audit_login_failure(self, user: User | None, username: str, reason: str) -> None:
        record_audit(
            self.db,
            action="auth.login",
            outcome=AuditOutcome.DENIED,
            actor_label=f"login:{username[:60]}",
            resource_type="user",
            resource_id=str(user.id) if user else None,
            detail={"reason": reason},
        )
        self.db.commit()  # persist the counter and the audit row, then the caller raises

    def login(
        self, username: str, password: str, *, kind: SessionKind = SessionKind.API
    ) -> TokenPair:
        signing_key(self.settings)  # fail closed with 503 before touching credentials
        user = self.authenticate(username, password)
        s = self.settings
        now = self.now()
        if kind is SessionKind.API:
            refresh_token, refresh_hash = new_refresh_token()
            session_ttl, access_ttl = s.refresh_token_ttl_seconds, s.access_token_ttl_seconds
        else:
            refresh_token, refresh_hash = None, None
            session_ttl = access_ttl = s.dashboard_session_ttl_seconds
        record = AuthSession(
            user_id=user.id,
            kind=kind.value,
            refresh_token_hash=refresh_hash,
            created_at=now,
            expires_at=now + timedelta(seconds=session_ttl),
            last_used_at=now,
        )
        self.db.add(record)
        user.last_login_at = now
        self.db.flush()
        record_audit(
            self.db,
            action="auth.login",
            actor_label=user.username,
            resource_type="session",
            resource_id=str(record.id),
            detail={"kind": kind.value, "role": user.role},
        )
        access = issue_access_token(
            s,
            user_id=user.id,
            session_id=record.id,
            role=user.role,
            ttl_seconds=access_ttl,
            now=now,
        )
        self.db.commit()
        return TokenPair(access, access_ttl, record.id, user, refresh_token)

    def refresh(self, refresh_token: str) -> TokenPair:
        signing_key(self.settings)
        digest = hash_token(refresh_token)
        now = self.now()
        record = self.db.scalar(
            sa.select(AuthSession).where(AuthSession.refresh_token_hash == digest)
        )
        if record is None:
            replayed = self.db.scalar(
                sa.select(AuthSession).where(AuthSession.previous_refresh_token_hash == digest)
            )
            if replayed is not None and replayed.revoked_at is None:
                # A rotated-out token came back: assume it leaked and end the session.
                replayed.revoked_at = now
                replayed.revoked_reason = "refresh_token_reuse"
                record_audit(
                    self.db,
                    action="auth.refresh",
                    outcome=AuditOutcome.DENIED,
                    actor_label="refresh",
                    resource_type="session",
                    resource_id=str(replayed.id),
                    detail={"reason": "token_reuse_detected"},
                )
                self.db.commit()
            raise TokenInvalid()
        user = self.db.get(User, record.user_id)
        if (
            record.revoked_at is not None
            or record.expires_at <= now
            or user is None
            or not user.is_active
        ):
            raise TokenInvalid()
        s = self.settings
        new_token, new_hash = new_refresh_token()
        record.previous_refresh_token_hash = record.refresh_token_hash
        record.refresh_token_hash = new_hash
        record.last_used_at = now
        access = issue_access_token(
            s,
            user_id=user.id,
            session_id=record.id,
            role=user.role,
            ttl_seconds=s.access_token_ttl_seconds,
            now=now,
        )
        record_audit(
            self.db,
            action="auth.refresh",
            actor_label=user.username,
            resource_type="session",
            resource_id=str(record.id),
        )
        self.db.commit()
        return TokenPair(access, s.access_token_ttl_seconds, record.id, user, new_token)

    def logout(self, session_id: uuid.UUID, *, principal: Principal | None = None) -> None:
        record = self.db.get(AuthSession, session_id)
        if record is not None and record.revoked_at is None:
            record.revoked_at = self.now()
            record.revoked_reason = "logout"
            record_audit(
                self.db,
                action="auth.logout",
                principal=principal,
                resource_type="session",
                resource_id=str(session_id),
            )
            self.db.commit()

    def _revoke_all(self, user_id: uuid.UUID, reason: str) -> None:
        self.db.execute(
            sa.update(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=self.now(), revoked_reason=reason)
        )

    # --- token -> principal -------------------------------------------------------
    def principal_from_access_token(self, token: str, *, auth_method: str = "bearer") -> Principal:
        claims = decode_access_token(self.settings, token)
        try:
            session_id = uuid.UUID(claims["sid"])
            user_id = uuid.UUID(claims["sub"])
        except (ValueError, KeyError) as error:
            raise TokenInvalid() from error
        row = self.db.execute(
            sa.select(AuthSession, User)
            .join(User, User.id == AuthSession.user_id)
            .where(AuthSession.id == session_id, User.id == user_id)
        ).first()
        if row is None:
            raise TokenInvalid()
        record, user = row
        # The session row, not the token, decides: logout and deactivation bite at once.
        if record.revoked_at is not None or record.expires_at <= self.now() or not user.is_active:
            raise TokenInvalid()
        role = Role(user.role)
        return Principal(
            username=user.username,
            role=role,
            permissions=permissions_for(role),
            auth_method=auth_method,
            user_id=user.id,
            session_id=record.id,
            state_code=user.state_code,
            district_code=user.district_code,
            block_code=user.block_code,
            asha_id=user.asha_id,
        )

    # --- maintenance --------------------------------------------------------------
    def bootstrap_admin(self, username: str, password: str) -> bool:
        """Create the first admin if (and only if) no user exists yet."""
        if self.has_users():
            return False
        self.create_user(
            username=username, password=password, role=Role.ADMIN, display_name="Administrator"
        )
        return True

    def purge_old_sessions(self, *, older_than: datetime) -> int:
        result = self.db.execute(
            sa.delete(AuthSession).where(
                sa.or_(AuthSession.expires_at < older_than, AuthSession.revoked_at < older_than)
            )
        )
        self.db.commit()
        return result.rowcount or 0
