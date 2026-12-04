"""StateConnectorRegistry: states are data plus adapters, never branches in the engine.

Onboarding a state means registering a StateProfile and, if it has one, an adapter factory per
(system, mode). Nothing in the common payment engine, ledger, tracking or reconciliation is
touched: they receive a connector and an event, and never ask which state it came from.
"""

import uuid
from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ...connectors.base import Connector
from ...db.enums import ConnectorStatus, SourceMode
from ...db.models import SchemeMapping
from ..access import StateScope
from ..adapters import LIVE_STATUS, MOCK_ADAPTERS, FILE_ADAPTERS
from ..adapters.government_systems import ADAPTERS as GOVERNMENT_SYSTEM_ADAPTERS, SYSTEM_SPECS
from ..core.integration_config import save_config
from ..service import ConnectorService
from .base import VERIFIED, StateProfile


class StateRegistryError(Exception):
    pass


AdapterFactory = Callable[..., Connector]


class StateConnectorRegistry:
    def __init__(self) -> None:
        self._profiles: dict[str, StateProfile] = {}
        self._factories: dict[tuple[str, str, SourceMode], AdapterFactory] = {}

    # --- registration ---------------------------------------------------------------------
    def register_state(self, profile: StateProfile, adapters: dict[tuple[str, SourceMode | str], AdapterFactory] | None = None) -> None:
        if profile.state_code in self._profiles:
            raise StateRegistryError(f"{profile.state_code} is already registered")
        problems = profile.validate()
        if problems:
            raise StateRegistryError("; ".join(problems))
        self._profiles[profile.state_code] = profile
        for (system, mode), factory in (adapters or {}).items():
            self.register_adapter(profile.state_code, system, mode, factory)

    def register_adapter(self, state_code: str, system: str, mode: SourceMode | str, factory: AdapterFactory) -> None:
        code = state_code.strip().upper()
        if code not in self._profiles:
            raise StateRegistryError(f"register the state {code} first")
        key = (code, system.strip().lower(), SourceMode(mode))
        if key in self._factories:
            raise StateRegistryError(f"{system} ({key[2].value}) is already registered for {code}")
        self._factories[key] = factory

    # --- lookup ---------------------------------------------------------------------------
    def states(self) -> list[str]:
        return sorted(self._profiles)

    def profile(self, state_code: str) -> StateProfile:
        try:
            return self._profiles[state_code.strip().upper()]
        except KeyError:
            raise StateRegistryError(f"{state_code} is not a registered state") from None

    def adapter(self, state_code: str, system: str, mode: SourceMode | str, **options: Any) -> Connector:
        """An adapter for the state, or an explicit refusal. A state is never given another
        state's adapter, and an unregistered live system is never faked."""
        code, system, mode = state_code.strip().upper(), system.strip().lower(), SourceMode(mode)
        self.profile(code)
        factory = self._factories.get((code, system, mode))
        if factory is None:
            if mode is SourceMode.LIVE and system in GOVERNMENT_SYSTEM_ADAPTERS:
                return GOVERNMENT_SYSTEM_ADAPTERS[system](**options)  # honest pending adapter
            raise StateRegistryError(f"{code} has no {mode.value} adapter for {system}")
        return factory(**options)

    # --- persistence ----------------------------------------------------------------------
    def persist(self, db: Session, scope: StateScope, state_code: str, *, actor_user_id: uuid.UUID | None = None) -> dict:
        """Save the profile (non-secret) as the state's active configuration, record verified scheme
        mappings, and create a LIVE connector row for each system at its honest pending status."""
        profile = self.profile(state_code)
        config = save_config(db, scope, "state_profile", profile.settings(), state_code=profile.state_code,
                             actor_user_id=actor_user_id)
        mappings = 0
        for head in profile.incentive_heads:
            if head.verification != VERIFIED:
                continue  # samples and unverified entries are never written as mappings
            exists = db.scalar(sa.select(SchemeMapping.id).where(
                SchemeMapping.state_code == profile.state_code, SchemeMapping.source_system == head.source_system,
                SchemeMapping.external_scheme_code == head.external_scheme_code,
                SchemeMapping.external_head_code == head.external_head_code, SchemeMapping.valid_from == head.valid_from))
            if exists is None:
                db.add(SchemeMapping(
                    state_code=profile.state_code, source_system=head.source_system, scheme_code=head.scheme_code,
                    incentive_head_code=head.code, external_scheme_code=head.external_scheme_code,
                    external_head_code=head.external_head_code, valid_from=head.valid_from))
                mappings += 1
        db.flush()
        created = self._provision(db, scope, profile)
        return {"config_version": config.version, "scheme_mappings_added": mappings, "connectors_created": created}

    def _provision(self, db: Session, scope: StateScope, profile: StateProfile) -> list[str]:
        service = ConnectorService(db, scope)
        existing = {c.connector_code for c in service.list() if c.state_code == profile.state_code}
        created = []
        for system in profile.government_systems:
            if system.code in existing:
                continue
            if system.code in SYSTEM_SPECS:
                status, reason = SYSTEM_SPECS[system.code].status, SYSTEM_SPECS[system.code].reason
            elif system.code in LIVE_STATUS:
                status, reason = LIVE_STATUS[system.code]
            else:
                status, reason = ConnectorStatus.DOCUMENTATION_PENDING, "No interface document is available."
            row = service.create(system.code, system.name, SourceMode.LIVE, state_code=profile.state_code,
                                 initial_status=status)
            row.status_reason = reason[:240]
            created.append(system.code)
        return created


def default_registry() -> StateConnectorRegistry:
    """UP with its mock and file adapters, the four documented templates, and the generic one."""
    from .generic import GENERIC
    from .haryana import HARYANA
    from .odisha import ODISHA
    from .rajasthan import RAJASTHAN
    from .uttar_pradesh import UTTAR_PRADESH
    from .uttarakhand import UTTARAKHAND

    registry = StateConnectorRegistry()
    adapters: dict[tuple[str, SourceMode | str], AdapterFactory] = {}
    for system, cls in MOCK_ADAPTERS.items():
        adapters[(system, SourceMode.MOCK)] = cls
    for system, cls in FILE_ADAPTERS.items():
        adapters[(system, SourceMode.FILE_IMPORT)] = cls
    registry.register_state(UTTAR_PRADESH, adapters)
    for profile in (RAJASTHAN, ODISHA, HARYANA, UTTARAKHAND, GENERIC):
        registry.register_state(profile)
    return registry


__all__ = ["StateConnectorRegistry", "StateRegistryError", "default_registry"]
