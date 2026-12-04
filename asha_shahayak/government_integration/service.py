"""Connector rows and their status. The only place a status is changed."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..db.base import utcnow
from ..db.enums import ConnectorStatus, SourceMode
from ..db.models import ConnectorStatusHistory, IntegrationConnector
from .access import StateScope
from .status import StatusError, check_transition


class ConnectorService:
    def __init__(self, db: Session, scope: StateScope):
        self.db, self.scope = db, scope

    def create(
        self,
        connector_code: str,
        system_name: str,
        mode: SourceMode,
        *,
        state_code: str | None = None,
        initial_status: ConnectorStatus = ConnectorStatus.NOT_CONFIGURED,
        actor_user_id: uuid.UUID | None = None,
    ) -> IntegrationConnector:
        if initial_status not in (
            ConnectorStatus.NOT_CONFIGURED,
            ConnectorStatus.DOCUMENTATION_PENDING,
            ConnectorStatus.AUTHORIZATION_PENDING,
        ):
            raise StatusError("a connector starts before configuration, never connected")
        row = IntegrationConnector(
            state_code=self.scope.write_state(state_code), connector_code=connector_code.strip().lower(),
            system_name=system_name, mode=SourceMode(mode).value, status=initial_status.value,
        )
        self.db.add(row)
        self.db.flush()
        self.db.add(
            ConnectorStatusHistory(
                state_code=row.state_code, connector_id=row.id, previous_status=None,
                new_status=row.status, reason="created", actor_user_id=actor_user_id,
            )
        )
        self.db.flush()
        return row

    def get(self, connector_id: uuid.UUID) -> IntegrationConnector | None:
        return self.db.scalar(
            self.scope.apply(
                sa.select(IntegrationConnector).where(IntegrationConnector.id == connector_id),
                IntegrationConnector,
            )
        )

    def list(self) -> list[IntegrationConnector]:
        return list(
            self.db.scalars(
                self.scope.apply(sa.select(IntegrationConnector), IntegrationConnector).order_by(
                    IntegrationConnector.state_code, IntegrationConnector.connector_code
                )
            )
        )

    def record_authorization(
        self, connector: IntegrationConnector, reference: str, user_id: uuid.UUID
    ) -> None:
        """Record the written permission (letter or approval number) and who entered it."""
        self.scope.require(connector.state_code)
        if not reference.strip():
            raise StatusError("an authorisation reference is required")
        connector.authorization_reference = reference.strip()
        connector.authorized_by_user_id = user_id
        self.db.flush()

    def record_production_test(
        self, connector: IntegrationConnector, *, passed: bool, evidence: str, at: datetime | None = None
    ) -> None:
        """Record the outcome of an authorised production test. A failed test clears any
        earlier pass, so a stale pass cannot be used later."""
        self.scope.require(connector.state_code)
        if passed:
            if not connector.authorization_reference or connector.authorized_by_user_id is None:
                raise StatusError("record the authorisation before a production test")
            if SourceMode(connector.mode) is not SourceMode.LIVE:
                raise StatusError("only a live connector has a production test")
            if not evidence.strip():
                raise StatusError("production test evidence is required")
            connector.production_test_passed_at = at or utcnow()
            connector.production_test_evidence = evidence.strip()
        else:
            connector.production_test_passed_at = None
            connector.production_test_evidence = None
        self.db.flush()

    def transition(
        self,
        connector: IntegrationConnector,
        new_status: ConnectorStatus,
        *,
        reason: str,
        actor_user_id: uuid.UUID | None = None,
        evidence_reference: str | None = None,
    ) -> IntegrationConnector:
        self.scope.require(connector.state_code)
        new_status = ConnectorStatus(new_status)
        check_transition(
            connector.status, new_status, mode=connector.mode,
            authorization_reference=connector.authorization_reference,
            authorized_by=connector.authorized_by_user_id,
            production_test_passed=connector.production_test_passed_at is not None
            and bool(connector.production_test_evidence),
        )
        previous, connector.status, connector.status_reason = connector.status, new_status.value, reason
        self.db.add(
            ConnectorStatusHistory(
                state_code=connector.state_code, connector_id=connector.id, previous_status=previous,
                new_status=new_status.value, reason=reason, evidence_reference=evidence_reference,
                actor_user_id=actor_user_id,
            )
        )
        self.db.flush()
        return connector
