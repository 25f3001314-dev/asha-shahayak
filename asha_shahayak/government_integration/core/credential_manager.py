"""Connector credentials: encrypted at rest, and never returned.

`store` encrypts a secret (or records only an environment reference). `describe` returns
metadata and a short fingerprint. There is deliberately no method that returns a secret:
`use_secret` hands it to a callback (for example request signing) and returns the
callback's result.
"""

import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, TypeVar

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...db.base import utcnow
from ...db.enums import CredentialKind
from ...db.models import ConnectorCredentialMetadata, IntegrationConnector
from ..access import StateScope
from .crypto import CryptoUnavailable, SecretBox

T = TypeVar("T")


class CredentialError(Exception):
    pass


@dataclass(frozen=True)
class CredentialInfo:
    """Everything about a credential except the secret."""

    id: uuid.UUID
    name: str
    kind: str
    storage: str  # "encrypted" or "reference"
    fingerprint: str | None
    expires_at: datetime | None
    revoked: bool


def _info(row: ConnectorCredentialMetadata) -> CredentialInfo:
    return CredentialInfo(
        id=row.id, name=row.name, kind=row.kind,
        storage="encrypted" if row.encrypted_secret is not None else "reference",
        fingerprint=row.fingerprint, expires_at=row.expires_at, revoked=row.revoked_at is not None,
    )


class CredentialManager:
    def __init__(self, db: Session, box: SecretBox, scope: StateScope):
        self.db, self.box, self.scope = db, box, scope

    def _connector(self, connector_id: uuid.UUID) -> IntegrationConnector:
        row = self.db.scalar(
            self.scope.apply(
                sa.select(IntegrationConnector).where(IntegrationConnector.id == connector_id),
                IntegrationConnector,
            )
        )
        if row is None:
            raise CredentialError("connector not found")
        return row

    def store(
        self,
        connector_id: uuid.UUID,
        name: str,
        kind: CredentialKind,
        *,
        secret: str | None = None,
        secret_ref: str | None = None,
        expires_at: datetime | None = None,
        actor_user_id: uuid.UUID | None = None,
    ) -> CredentialInfo:
        if bool(secret) == bool(secret_ref):
            raise CredentialError("give either a secret or a secret_ref")
        connector = self._connector(connector_id)
        try:
            encrypted = self.box.encrypt(secret.encode("utf-8")) if secret else None
            fingerprint = self.box.fingerprint(secret) if secret else None
        except CryptoUnavailable as exc:
            raise CredentialError(str(exc)) from exc
        existing = self.db.scalar(
            sa.select(ConnectorCredentialMetadata).where(
                ConnectorCredentialMetadata.connector_id == connector.id,
                ConnectorCredentialMetadata.name == name,
            )
        )
        if existing is not None:  # rotation: same name, new secret
            existing.encrypted_secret, existing.secret_ref = encrypted, secret_ref
            existing.fingerprint, existing.kind = fingerprint, CredentialKind(kind).value
            existing.expires_at, existing.rotated_at, existing.revoked_at = expires_at, utcnow(), None
            self.db.flush()
            return _info(existing)
        row = ConnectorCredentialMetadata(
            state_code=connector.state_code, connector_id=connector.id, name=name,
            kind=CredentialKind(kind).value, encrypted_secret=encrypted, secret_ref=secret_ref,
            fingerprint=fingerprint, expires_at=expires_at, created_by_user_id=actor_user_id,
        )
        self.db.add(row)
        self.db.flush()
        return _info(row)

    def describe(self, connector_id: uuid.UUID) -> list[CredentialInfo]:
        connector = self._connector(connector_id)
        rows = self.db.scalars(
            sa.select(ConnectorCredentialMetadata)
            .where(ConnectorCredentialMetadata.connector_id == connector.id)
            .order_by(ConnectorCredentialMetadata.name)
        )
        return [_info(row) for row in rows]

    def revoke(self, connector_id: uuid.UUID, name: str) -> None:
        row = self._row(connector_id, name)
        row.revoked_at = utcnow()
        self.db.flush()

    def _row(self, connector_id: uuid.UUID, name: str) -> ConnectorCredentialMetadata:
        connector = self._connector(connector_id)
        row = self.db.scalar(
            sa.select(ConnectorCredentialMetadata).where(
                ConnectorCredentialMetadata.connector_id == connector.id,
                ConnectorCredentialMetadata.name == name,
            )
        )
        if row is None:
            raise CredentialError("credential not found")
        return row

    def use_secret(
        self, connector_id: uuid.UUID, name: str, action: Callable[[bytes], T], *, now: datetime | None = None
    ) -> T:
        """Run `action(secret_bytes)` and return its result. The secret goes no further."""
        row = self._row(connector_id, name)
        if row.revoked_at is not None:
            raise CredentialError("credential is revoked")
        if row.expires_at is not None and row.expires_at <= (now or utcnow()):
            raise CredentialError("credential has expired")
        if row.encrypted_secret is not None:
            try:
                secret = self.box.decrypt(row.encrypted_secret)
            except CryptoUnavailable as exc:
                raise CredentialError(str(exc)) from exc
        else:
            value = os.environ.get(row.secret_ref or "")
            if not value:
                raise CredentialError("the referenced secret is not set in the environment")
            secret = value.encode("utf-8")
        return action(secret)
