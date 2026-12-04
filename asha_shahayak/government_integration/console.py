"""Integration administration console: what an administrator sees and does.

All of it is configuration and observation. Nothing here moves money, approves a claim, or
changes a connector to a connected status. Secrets go in through `store_secret` and are never
returned: the console shows a name, kind, storage type and a short fingerprint only.
"""

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from cryptography import x509
from sqlalchemy.orm import Session

from ..config import Settings
from ..db.base import utcnow
from ..db.enums import ConnectorStatus, CredentialKind, DeadLetterStatus, IntegrationStatus, SourceMode, SyncJobStatus
from ..db.models import (
    ConnectorStatusHistory, ConnectorSyncRun, DeadLetterItem, IntegrationConnector, IntegrationErrorLog,
    StateConnectorConfiguration, SyncJob,
)
from .access import StateScope
from .adapters.government_systems import (
    PfmsAdapter, SYSTEM_SPECS, SettingsProblem, environment_section, require_valid_settings,
)
from .core.credential_manager import CredentialManager
from .core.crypto import SecretBox
from .core.integration_config import save_config
from .core.integration_health import record_health_report
from .service import ConnectorService
from .status import may_contact_external
from .transports.rest_client import HttpTransport
from ..connectors.base import HealthReport

SYNTHETIC_PREFIX = "SYNTHETIC (mock server, not a government system): "
MAX_RETRY_BATCH = 50
_MAX_CERT_BYTES = 16 * 1024


class ConsoleError(Exception):
    """A console action was refused. The message is safe to show."""


class ConsoleService:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox, settings: Settings):
        self.db, self.scope, self.box, self.settings = db, scope, box, settings
        self.credentials = CredentialManager(db, box, scope)

    # --- lookup ---------------------------------------------------------------------------
    def connector(self, code: str, state_code: str | None = None) -> IntegrationConnector:
        statement = sa.select(IntegrationConnector).where(IntegrationConnector.connector_code == code.strip().lower())
        if state_code:
            statement = statement.where(IntegrationConnector.state_code == state_code.strip().upper())
        rows = list(self.db.scalars(self.scope.apply(statement, IntegrationConnector)).all())
        if not rows:
            raise LookupError("not found")
        if len(rows) > 1:
            raise ConsoleError("several states have this connector; give state_code")
        return rows[0]

    def active_config(self, connector: IntegrationConnector) -> StateConnectorConfiguration | None:
        return self.db.scalar(sa.select(StateConnectorConfiguration).where(
            StateConnectorConfiguration.state_code == connector.state_code,
            StateConnectorConfiguration.connector_code == connector.connector_code,
            StateConnectorConfiguration.is_active.is_(True)))

    # --- the twelve display fields --------------------------------------------------------
    def authentication_status(self, connector: IntegrationConnector) -> str:
        if connector.mode != SourceMode.LIVE.value:
            return "not_applicable"
        infos = self.credentials.describe(connector.id)
        if not infos:
            return "no_credentials"
        now = utcnow()
        usable = [i for i in infos if not i.revoked and not (i.expires_at and i.expires_at <= now)]
        if not usable:
            return "credentials_unusable"
        detail = connector.last_health_detail or ""
        if connector.last_health_ok and detail.startswith(SYNTHETIC_PREFIX):
            return "tested_against_mock_only"
        if connector.last_health_ok:
            return "tested"
        return "credentials_stored_untested"

    def summary(self, connector: IntegrationConnector) -> dict[str, Any]:
        runs = ConnectorSyncRun
        done = (IntegrationStatus.SUCCESS.value, IntegrationStatus.PARTIAL.value)
        last_ok = self.db.scalar(sa.select(sa.func.max(runs.finished_at)).where(
            runs.connector_id == connector.id, runs.status.in_(done)))
        last_failed = self.db.scalar(sa.select(sa.func.max(runs.started_at)).where(
            runs.connector_id == connector.id, runs.status == IntegrationStatus.FAILED.value))
        imported, rejected, total, failed = self.db.execute(sa.select(
            sa.func.coalesce(sa.func.sum(runs.records_accepted), 0),
            sa.func.coalesce(sa.func.sum(runs.records_rejected), 0), sa.func.count(),
            sa.func.coalesce(sa.func.sum(sa.case((runs.status == IntegrationStatus.FAILED.value, 1), else_=0)), 0),
        ).where(runs.connector_id == connector.id)).one()
        pending = self.db.scalar(sa.select(sa.func.count()).select_from(SyncJob).where(
            SyncJob.connector_id == connector.id,
            SyncJob.status.in_([SyncJobStatus.QUEUED.value, SyncJobStatus.RUNNING.value,
                                SyncJobStatus.FAILED.value]))) or 0
        config = self.active_config(connector)
        settings = (config.settings or {}) if config else {}
        return {
            "connector_name": connector.system_name,
            "state": connector.state_code,
            "external_system": connector.connector_code,
            "integration_mode": connector.mode,
            "environment": settings.get("environment") if connector.mode == SourceMode.LIVE.value else None,
            "connection_status": connector.status,
            "authentication_status": self.authentication_status(connector),
            "last_successful_sync": last_ok.isoformat() if last_ok else None,
            "last_failure": last_failed.isoformat() if last_failed else None,
            "records_imported": int(imported), "records_rejected": int(rejected),
            "pending_jobs": int(pending),
            "error_rate": round(int(failed) / int(total), 3) if total else None,
            "enabled": connector.enabled,
            "is_synthetic": connector.mode == SourceMode.MOCK.value,
            "status_reason": connector.status_reason,
        }

    def list_connectors(self) -> "list[dict[str, Any]]":
        return [self.summary(c) for c in ConnectorService(self.db, self.scope).list()]

    # --- configuration --------------------------------------------------------------------
    def configure(self, connector: IntegrationConnector, new_settings: Mapping[str, Any], *,
                  actor_user_id: uuid.UUID | None) -> StateConnectorConfiguration:
        """Save a new configuration version. Refused if it holds a secret-looking key, an unsafe
        URL, a bad IP list or SFTP block, or anything that would start a payment."""
        if connector.mode != SourceMode.LIVE.value:
            raise ConsoleError("only a live connector has endpoint configuration")
        try:
            require_valid_settings(new_settings)
        except SettingsProblem as error:
            raise ConsoleError(str(error)) from error
        return save_config(self.db, self.scope, connector.connector_code, dict(new_settings),
                           state_code=connector.state_code, actor_user_id=actor_user_id)

    def set_schedule(self, connector: IntegrationConnector, interval_minutes: int | None, *,
                     actor_user_id: uuid.UUID | None) -> StateConnectorConfiguration:
        """`None` turns polling off. The scheduler reads `poll_interval_minutes`."""
        config = self.active_config(connector)
        merged = dict(config.settings) if config else {}
        if interval_minutes is None:
            merged.pop("poll_interval_minutes", None)
        else:
            merged["poll_interval_minutes"] = interval_minutes
        return self.configure(connector, merged, actor_user_id=actor_user_id)

    # --- secrets (write only) -------------------------------------------------------------
    def store_secret(self, connector: IntegrationConnector, name: str, kind: CredentialKind, *,
                     secret: str | None, secret_ref: str | None, expires_at: datetime | None,
                     actor_user_id: uuid.UUID | None):
        if connector.mode != SourceMode.LIVE.value:
            raise ConsoleError("only a live connector holds credentials")
        info = self.credentials.store(connector.id, name, kind, secret=secret, secret_ref=secret_ref,
                                      expires_at=expires_at, actor_user_id=actor_user_id)
        return info

    def upload_certificate(self, connector: IntegrationConnector, name: str, pem: str, *,
                           actor_user_id: uuid.UUID | None):
        """Accept a public certificate in PEM form. A private key is refused outright."""
        if "PRIVATE KEY" in pem.upper():
            raise ConsoleError("upload the public certificate only; never a private key")
        if len(pem.encode("utf-8")) > _MAX_CERT_BYTES:
            raise ConsoleError("certificate is too large")
        try:
            certificate = x509.load_pem_x509_certificate(pem.encode("utf-8"))
        except ValueError as error:
            raise ConsoleError("not a valid PEM certificate") from error
        return self.store_secret(connector, name, CredentialKind.CERTIFICATE, secret=pem, secret_ref=None,
                                 expires_at=certificate.not_valid_after_utc, actor_user_id=actor_user_id)

    # --- connectivity ---------------------------------------------------------------------
    def test_connectivity(self, connector: IntegrationConnector, transport: HttpTransport) -> dict[str, Any]:
        """Check configuration, then try to authenticate. A connector that may not contact the
        outside is not contacted. An answer from the mock server is recorded as SYNTHETIC and never
        counts as a connection. This method never changes the connector's status."""
        config = self.active_config(connector)
        settings = (config.settings or {}) if config else {}
        base = {"connector": connector.connector_code, "environment": settings.get("environment", "sandbox")}
        if connector.mode != SourceMode.LIVE.value:
            return {**base, "contacted": False, "result": "not_applicable",
                    "message": "this connector does not call an external system"}
        if not config:
            return {**base, "contacted": False, "result": "NOT_CONFIGURED", "message": "no configuration saved"}
        problems = _problems(settings)
        if problems:
            self._record_health(connector, False, "invalid configuration: " + "; ".join(problems))
            return {**base, "contacted": False, "result": "invalid_configuration", "problems": problems}
        if not may_contact_external(connector.status):
            return {**base, "contacted": False, "result": connector.status.upper(),
                    "message": f"status is {connector.status}; no external system is contacted"}
        if connector.connector_code != "pfms":
            spec = SYSTEM_SPECS.get(connector.connector_code)
            return {**base, "contacted": False, "result": "DOCUMENTATION_PENDING",
                    "message": spec.reason if spec else "no documented interface for this connector"}

        def secret(name: str) -> str:
            return self.credentials.use_secret(connector.id, name, lambda raw: raw.decode("utf-8"))

        adapter = PfmsAdapter(settings, status=ConnectorStatus(connector.status), transport=transport,
                              secret_provider=secret, max_retries=1)
        result = adapter.get_access_token()
        message = result.message or ("authentication succeeded" if result.ok else result.status.value)
        if result.synthetic:
            message = SYNTHETIC_PREFIX + message
        self._record_health(connector, result.ok, message)
        return {**base, "contacted": result.status.value not in ("NOT_CONFIGURED",),
                "result": result.status.value, "synthetic": result.synthetic,
                "error_code": result.error_code, "message": message[:240],
                "counts_as_connection": False}  # a test never changes status

    def _record_health(self, connector: IntegrationConnector, ok: bool, detail: str) -> None:
        record_health_report(self.db, self.scope, connector, HealthReport(ok, SourceMode(connector.mode), detail))

    # --- logs, retries, disable, diagnostics ----------------------------------------------
    def logs(self, connector: IntegrationConnector, limit: int = 50) -> dict[str, list[dict[str, Any]]]:
        limit = max(1, min(limit, 200))
        runs = self.db.scalars(sa.select(ConnectorSyncRun).where(ConnectorSyncRun.connector_id == connector.id)
                               .order_by(ConnectorSyncRun.started_at.desc()).limit(limit))
        errors = self.db.scalars(sa.select(IntegrationErrorLog).where(IntegrationErrorLog.connector_id == connector.id)
                                 .order_by(IntegrationErrorLog.occurred_at.desc()).limit(limit))
        history = self.db.scalars(sa.select(ConnectorStatusHistory).where(
            ConnectorStatusHistory.connector_id == connector.id)
            .order_by(ConnectorStatusHistory.occurred_at.desc()).limit(limit))
        return {
            "sync_runs": [{"started_at": r.started_at.isoformat(), "operation": r.operation, "status": r.status,
                           "attempt": r.attempt, "received": r.records_received, "accepted": r.records_accepted,
                           "rejected": r.records_rejected, "error_code": r.error_code} for r in runs],
            "errors": [{"occurred_at": e.occurred_at.isoformat(), "error_code": e.error_code,
                        "severity": e.severity, "message": e.message[:240], "retryable": e.retryable} for e in errors],
            "status_history": [{"occurred_at": h.occurred_at.isoformat(), "from": h.previous_status,
                                "to": h.new_status, "reason": h.reason} for h in history],
        }

    def retry_failed_jobs(self, connector: IntegrationConnector, *, now: datetime | None = None) -> int:
        """Make failed and dead jobs of this connector due now. Only a connector that is enabled
        and, if live, allowed to contact the outside gets its jobs back."""
        if not connector.enabled or connector.status == ConnectorStatus.DISABLED.value:
            raise ConsoleError("the connector is disabled")
        if connector.mode == SourceMode.LIVE.value and not may_contact_external(connector.status):
            raise ConsoleError(f"status is {connector.status}; jobs cannot run until it is configured")
        now = now or utcnow()
        jobs = list(self.db.scalars(sa.select(SyncJob).where(
            SyncJob.connector_id == connector.id,
            SyncJob.status.in_([SyncJobStatus.FAILED.value, SyncJobStatus.DEAD.value]))
            .order_by(SyncJob.created_at).limit(MAX_RETRY_BATCH)))
        for job in jobs:
            if job.status == SyncJobStatus.DEAD.value:
                job.attempt, job.finished_at = 0, None
            job.status, job.run_after, job.last_error = SyncJobStatus.QUEUED.value, now, None
        self.db.flush()
        return len(jobs)

    def disable(self, connector: IntegrationConnector, reason: str, *, actor_user_id: uuid.UUID | None) -> None:
        if connector.status == ConnectorStatus.DISABLED.value:
            raise ConsoleError("the connector is already disabled")
        ConnectorService(self.db, self.scope).transition(
            connector, ConnectorStatus.DISABLED, reason=reason, actor_user_id=actor_user_id)
        connector.enabled = False
        self.db.flush()

    def diagnostics(self, connector: IntegrationConnector) -> dict[str, Any]:
        """A report for support. Secret values are not in it and cannot be: nothing here reads one."""
        config = self.active_config(connector)
        settings = dict((config.settings or {}) if config else {})
        dead = self.db.scalar(sa.select(sa.func.count()).select_from(DeadLetterItem).where(
            DeadLetterItem.connector_id == connector.id, DeadLetterItem.status == DeadLetterStatus.OPEN.value)) or 0
        return {
            "generated_at": utcnow().isoformat(), "summary": self.summary(connector),
            "configuration_version": config.version if config else None, "configuration": settings,
            "configuration_problems": _problems(settings) if settings else [],
            "credentials": [{"name": i.name, "kind": i.kind, "storage": i.storage, "fingerprint": i.fingerprint,
                             "expires_at": i.expires_at.isoformat() if i.expires_at else None, "revoked": i.revoked}
                            for i in self.credentials.describe(connector.id)],
            "authorization_recorded": bool(connector.authorization_reference),
            "production_test_recorded": connector.production_test_passed_at is not None,
            "open_dead_letters": int(dead), "last_health": {
                "ok": connector.last_health_ok, "detail": connector.last_health_detail,
                "at": connector.last_health_at.isoformat() if connector.last_health_at else None},
            "recent": self.logs(connector, 20),
            "environment_section_present": bool(environment_section(settings)),
        }


def _problems(settings: Mapping[str, Any]) -> list[str]:
    from .adapters.government_systems import validate_connector_settings

    return validate_connector_settings(settings)
