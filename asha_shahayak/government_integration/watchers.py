"""Source watchers: one small, named watcher per place payment information can come from.

A watcher is a registration, not a new engine. It names a source (the ANM voucher feed, the
BCPM MIS file, MOIC approvals, BAM processing, FAMS/PFMS and bank responses, a mock live feed),
the payment stages that source can speak about, and how to build the existing connector for it.
Running a watcher goes through the same `SyncEngine` as every other import, so the ledger rules
do not change: mock data stays synthetic, a file counts only when a named officer attests it,
and nothing is invented. Adding a state or a new source is one `register` call.

Every watcher reports three things: when it last saw anything, how healthy its connection is,
and how many events it has produced (real and synthetic counted apart).

Honest limit: this platform has no connection to any government system. Watching a live portal
in real time needs the system owner's written permission, an interface specification and
credentials. Until a connector is moved to a connected status by an administrator who has
recorded that authorisation, a watcher can only run on demand, from a mock source or from an
uploaded file. A watcher never contacts anything on its own.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..config import Settings
from ..connectors.base import Connector, ConnectorError, HealthReport
from ..db.base import utcnow
from ..db.enums import ConnectorStatus, IntegrationStatus, SourceMode
from ..db.models import ConnectorSyncRun, IntegrationConnector, PaymentEventLedger
from .access import StateScope
from .adapters import FILE_ADAPTERS, LIVE_STATUS, MOCK_ADAPTERS, MOCK_NOTICE, SYSTEM_NAMES, UpAdapter, get_adapter
from .core.crypto import SecretBox
from .service import ConnectorService
from .status import may_contact_external
from .synchronization import SyncEngine, SyncRefused, SyncResult
from .tracking.event_store import ObservedEvent
from .tracking.stages import stage_for

LIVE_PERMISSION_NOTE = (
    "Real-time watching of a live government portal needs written permission from the system "
    "owner, an interface specification and credentials. None exist here, so this watcher runs "
    "only on demand, from a mock source or an uploaded file."
)


class WatcherError(Exception):
    """A watcher cannot be run as asked. The message is safe to show."""


class ScriptedMockConnector(UpAdapter):
    """A mock feed that replays the events it is given, so a demonstration can show a journey
    with chosen dates. Everything it yields is MOCK, which the ledger stores as synthetic and
    the database will never let be confirmed. It has no live version."""

    name = "mock_live_feed"
    mode = SourceMode.MOCK
    system = "mock_live_feed"

    def __init__(self, events: list[ObservedEvent] = ()) -> None:  # type: ignore[assignment]
        self.events = list(events)
        if any(e.source_mode is not SourceMode.MOCK for e in self.events):
            raise ValueError("a mock feed can only replay MOCK events")

    def health_check(self) -> HealthReport:
        return HealthReport(True, self.mode, MOCK_NOTICE)

    def live_status(self) -> tuple[ConnectorStatus, str]:
        return ConnectorStatus.NOT_CONFIGURED, "The mock feed is for demonstrations only and has no live version."

    def _events(self, cursor: str | None):
        token = f"scripted:{len(self.events)}:{self.events[-1].external_event_id if self.events else ''}"
        return ([], cursor) if cursor == token else (list(self.events), token)


@dataclass(frozen=True)
class SourceWatcher:
    code: str
    title_en: str
    title_hi: str
    #: `external_system` its events carry in the ledger. None: the mock feed, which covers every
    #: system but only ever produces synthetic events.
    ledger_system: str | None
    #: Payment stages (tracking/stages.py numbers) this source can be evidence for.
    stages: tuple[int, ...]
    #: Key of the existing adapters (FILE_ADAPTERS, MOCK_ADAPTERS, LIVE_STATUS), or None.
    adapter_system: str | None = None
    #: Builds the connector for a mode. Default: the existing adapter for `adapter_system`.
    factory: Callable[[SourceMode, dict[str, Any]], Connector] | None = None
    #: Connector row codes used to record its runs, by mode.
    connector_codes: dict[SourceMode, str] = field(default_factory=dict)
    live_note: str = LIVE_PERMISSION_NOTE

    def connector_code(self, mode: SourceMode) -> str:
        try:
            return self.connector_codes[mode]
        except KeyError:
            raise WatcherError(f"{self.code} has no {mode.value} source") from None

    def build(self, mode: SourceMode, options: dict[str, Any]) -> Connector:
        try:
            if self.factory is not None:
                return self.factory(mode, options)
            if self.adapter_system is None:
                raise WatcherError(f"{self.code} has no connector")
            return get_adapter(self.adapter_system, mode, **options)  # LIVE always raises
        except ConnectorError as error:
            raise WatcherError(f"{self.code}: {error}") from error
        except TypeError as error:
            raise WatcherError(f"{self.code}: the {mode.value} source needs different options") from error


@dataclass
class WatcherStatus:
    code: str
    title_en: str
    title_hi: str
    stages: tuple[int, ...]
    #: never_seen | ok | stale | failing | not_configured
    health: str
    health_note: str
    last_seen_at: datetime | None
    events_real: int
    events_synthetic: int
    last_run_status: str | None
    #: True only when a connector row of this watcher is in a connected status. Nothing here sets it.
    connected_to_government: bool
    live_status: str | None
    live_note: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code, "title": self.title_en, "title_hi": self.title_hi, "stages": list(self.stages),
            "health": self.health, "health_note": self.health_note,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "events_produced": {"real": self.events_real, "synthetic": self.events_synthetic},
            "last_run_status": self.last_run_status, "connected_to_government": self.connected_to_government,
            "live_status": self.live_status, "live_note": self.live_note,
        }


class WatcherRegistry:
    def __init__(self) -> None:
        self._watchers: dict[str, SourceWatcher] = {}

    def register(self, watcher: SourceWatcher) -> None:
        if watcher.code in self._watchers:
            raise WatcherError(f"{watcher.code} is already registered")
        if not watcher.stages or any(not 1 <= s <= 11 for s in watcher.stages):
            raise WatcherError("a watcher needs stage numbers between 1 and 11")
        if not watcher.connector_codes:
            raise WatcherError("a watcher needs at least one connector code")
        self._watchers[watcher.code] = watcher

    def get(self, code: str) -> SourceWatcher:
        try:
            return self._watchers[code]
        except KeyError:
            raise WatcherError(f"no watcher named {code}") from None

    def codes(self) -> list[str]:
        return list(self._watchers)

    def all(self) -> list[SourceWatcher]:
        return list(self._watchers.values())

    # --- what a watcher has seen --------------------------------------------------------
    def status(self, db: Session, scope: StateScope, watcher: SourceWatcher, *,
               now: datetime | None = None, state_code: str | None = None) -> WatcherStatus:
        now = now or utcnow()
        state = scope.write_state(state_code)
        counts = {True: 0, False: 0}
        last_seen: datetime | None = None
        for event_type, new_status, synthetic, n, seen in db.execute(
            scope.apply(sa.select(PaymentEventLedger.event_type, PaymentEventLedger.new_status,
                                  PaymentEventLedger.is_synthetic, sa.func.count(),
                                  sa.func.max(PaymentEventLedger.received_at)), PaymentEventLedger)
            .where(*([PaymentEventLedger.external_system == watcher.ledger_system]
                     if watcher.ledger_system else [PaymentEventLedger.is_synthetic.is_(True)]),
                   PaymentEventLedger.state_code == state)
            .group_by(PaymentEventLedger.event_type, PaymentEventLedger.new_status, PaymentEventLedger.is_synthetic)
        ).all():
            hit = stage_for(event_type, new_status)
            if hit is None or hit.number not in watcher.stages:
                continue
            counts[bool(synthetic)] += n
            last_seen = seen if last_seen is None or seen > last_seen else last_seen
        rows = list(db.scalars(scope.apply(sa.select(IntegrationConnector), IntegrationConnector).where(
            IntegrationConnector.state_code == state,
            IntegrationConnector.connector_code.in_(list(watcher.connector_codes.values())))))
        health, note, run_status = _health(db, rows, last_seen, now)
        live = LIVE_STATUS.get(watcher.adapter_system or "")
        return WatcherStatus(
            watcher.code, watcher.title_en, watcher.title_hi, watcher.stages, health, note, last_seen,
            counts[False], counts[True], run_status,
            any(may_contact_external(r.status) for r in rows if r.mode == SourceMode.LIVE.value),
            live[0].value if live else None, watcher.live_note)

    def overview(self, db: Session, scope: StateScope, *, now: datetime | None = None,
                 state_code: str | None = None) -> list[dict[str, Any]]:
        return [self.status(db, scope, w, now=now, state_code=state_code).as_dict() for w in self.all()]

    # --- running a watcher, on demand ---------------------------------------------------
    def run(self, db: Session, scope: StateScope, box: SecretBox, settings: Settings, watcher: SourceWatcher, *,
            mode: SourceMode = SourceMode.MOCK, actor_identity: str, options: dict[str, Any] | None = None,
            attested_by: str | None = None, now: datetime | None = None,
            state_code: str | None = None) -> SyncResult:
        """One synchronisation through the ordinary sync engine. LIVE is refused: no live adapter exists."""
        if mode is SourceMode.LIVE:
            raise WatcherError(f"{watcher.code} cannot run live. {watcher.live_note}")
        connector_code = watcher.connector_code(mode)
        adapter = watcher.build(mode, dict(options or {}))
        row = self._connector_row(db, scope, watcher, connector_code, mode, state_code)
        try:
            return SyncEngine(db, scope, box, settings).run(
                row, adapter, actor_identity=actor_identity, attested_by=attested_by, now=now)
        except SyncRefused as refusal:
            raise WatcherError(str(refusal)) from refusal

    @staticmethod
    def _connector_row(db: Session, scope: StateScope, watcher: SourceWatcher, code: str, mode: SourceMode,
                       state_code: str | None) -> IntegrationConnector:
        state = scope.write_state(state_code)
        row = db.scalar(sa.select(IntegrationConnector).where(
            IntegrationConnector.state_code == state, IntegrationConnector.connector_code == code))
        if row is None:
            row = ConnectorService(db, scope).create(code, watcher.title_en, mode, state_code=state)
        return row


def _health(db: Session, rows: list[IntegrationConnector], last_seen: datetime | None,
            now: datetime) -> tuple[str, str, str | None]:
    if not rows:
        return ("never_seen" if last_seen is None else "ok",
                "No connector has been set up for this watcher yet." if last_seen is None
                else "Events exist but no connector run is recorded.", None)
    latest = db.scalar(sa.select(ConnectorSyncRun).where(ConnectorSyncRun.connector_id.in_([r.id for r in rows]))
                       .order_by(ConnectorSyncRun.started_at.desc()).limit(1))
    if latest is None:
        return "never_seen", "Set up, but it has not run yet.", None
    if latest.status == IntegrationStatus.FAILED.value:
        return "failing", f"The last run failed ({latest.error_code or 'error'}).", latest.status
    stamp = latest.finished_at or latest.started_at
    if stamp is not None and (now - stamp).total_seconds() > 48 * 3600:
        return "stale", "The last successful run is more than 48 hours old.", latest.status
    return "ok", "The last run finished.", latest.status


def default_registry() -> WatcherRegistry:
    """The sources this platform knows today. A new source or state is another `register` call."""
    registry = WatcherRegistry()

    def codes(system: str) -> dict[SourceMode, str]:
        out = {}
        if system in MOCK_ADAPTERS:
            out[SourceMode.MOCK] = f"{system}_mock"
        if system in FILE_ADAPTERS:
            out[SourceMode.FILE_IMPORT] = f"{system}_file"
        return out

    for code, en, hi, ledger, stages, system in (
        ("anm_voucher_feed", "ANM voucher feed (ASHA Incentive App)", "ANM वाउचर फ़ीड", "up_asha_incentive_app", (1, 2),
         "asha_incentive_app"),
        ("bcpm_mis_file", "BCPM MIS file", "BCPM MIS फ़ाइल", "up_bcpm_mis", (3, 4), "bcpm_mis"),
        ("moic_approvals", "MOIC approvals", "MOIC स्वीकृति", "up_bcpm_mis", (5,), "bcpm_mis"),
        ("bam_processing", "BAM financial processing", "BAM वित्तीय प्रक्रिया", "up_bcpm_mis", (6,), "bcpm_mis"),
        ("fams_pfms_response", "FAMS and PFMS responses", "FAMS और PFMS का जवाब", "up_bank_response", (7, 8, 9),
         "bank_response"),
        ("bank_response_file", "Bank payment response file", "बैंक का रिस्पॉन्स फ़ाइल", "up_bank_response", (10, 11),
         "bank_response"),
    ):
        registry.register(SourceWatcher(
            code=code, title_en=en, title_hi=hi, ledger_system=ledger, stages=stages, adapter_system=system,
            connector_codes=codes(system)))
    registry.register(SourceWatcher(
        code="mock_live_feed", title_en="Mock live feed (demonstration only)", title_hi="डेमो फ़ीड (केवल उदाहरण के लिए)",
        ledger_system=None, stages=tuple(range(1, 12)),
        factory=lambda mode, options: ScriptedMockConnector(**options),
        connector_codes={SourceMode.MOCK: "mock_live_feed_mock"}))
    return registry


__all__ = ["LIVE_PERMISSION_NOTE", "SourceWatcher", "WatcherError", "WatcherRegistry", "WatcherStatus",
           "ScriptedMockConnector", "SYSTEM_NAMES", "default_registry"]
