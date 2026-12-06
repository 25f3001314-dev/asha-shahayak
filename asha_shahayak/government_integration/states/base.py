"""The shape of a state's integration profile.

A profile is data. The common engine (ledger, tracking, reconciliation, sync) never reads a
state name; it reads the profile. Every entry says whether it was verified from a source, so
a template can never be mistaken for fact.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any

#: Allowed values of `ProfileEntry.verification`.
VERIFIED = "verified"
NOT_VERIFIED = "not_verified"
SAMPLE = "sample"


class ProfileError(ValueError):
    pass


@dataclass(frozen=True)
class SystemEntry:
    """One government system the state uses, as far as is known."""

    code: str  # connector code, e.g. "pfms"
    name: str
    role: str  # what it does in the payment chain
    connector_type: str  # file_import | rest | sftp | webhook | none_known
    verification: str = NOT_VERIFIED
    source: str = ""


@dataclass(frozen=True)
class IncentiveHeadEntry:
    code: str
    name: str
    verification: str = SAMPLE
    scheme_code: str | None = None
    external_scheme_code: str | None = None
    external_head_code: str = ""
    source_system: str = ""
    valid_from: date | None = None


@dataclass(frozen=True)
class StateProfile:
    state_code: str
    state_name: str
    verified: bool  # True only when the profile as a whole is read from official sources
    notice: str  # shown wherever the profile is shown
    government_systems: tuple[SystemEntry, ...] = ()
    payment_application: str = ""
    approval_hierarchy: tuple[str, ...] = ()
    incentive_heads: tuple[IncentiveHeadEntry, ...] = ()
    data_formats: tuple[str, ...] = ()
    external_connector_types: tuple[str, ...] = ()
    authentication_method: str = "unknown"
    payment_status_mappings: dict[str, str] = field(default_factory=dict)
    regional_languages: tuple[str, ...] = ()
    reporting_rules: dict[str, Any] = field(default_factory=dict)
    retention_policy: dict[str, Any] = field(default_factory=dict)
    fact_sources: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.state_code or not self.state_code.isalpha() or not self.state_code.isupper() \
                or len(self.state_code) > 8:
            raise ProfileError("state_code must be upper-case letters")
        if self.verified and not self.fact_sources:
            raise ProfileError("a profile marked verified must name its sources")

    @property
    def system_codes(self) -> tuple[str, ...]:
        return tuple(s.code for s in self.government_systems)

    def settings(self) -> dict[str, Any]:
        """The non-secret JSON stored in state_connector_configurations. Holds no URL: a
        base URL is entered by an administrator from an approved interface document."""
        return {
            "profile_version": 1, "state_name": self.state_name, "verified": self.verified,
            "notice": self.notice, "payment_application": self.payment_application,
            "approval_hierarchy": list(self.approval_hierarchy),
            "government_systems": [vars(s) for s in self.government_systems],
            "incentive_heads": [
                {"code": h.code, "name": h.name, "verification": h.verification} for h in self.incentive_heads],
            "data_formats": list(self.data_formats),
            "external_connector_types": list(self.external_connector_types),
            "authentication_method": self.authentication_method,
            "payment_status_mappings": dict(self.payment_status_mappings),
            "regional_languages": list(self.regional_languages),
            "reporting_rules": dict(self.reporting_rules), "retention_policy": dict(self.retention_policy),
            "fact_sources": list(self.fact_sources),
        }

    def validate(self) -> list[str]:
        problems: list[str] = []
        for system in self.government_systems:
            if system.verification not in (VERIFIED, NOT_VERIFIED, SAMPLE):
                problems.append(f"system {system.code}: bad verification value")
            if system.verification == VERIFIED and not system.source:
                problems.append(f"system {system.code}: verified without a source")
        for head in self.incentive_heads:
            if head.verification == VERIFIED and not (head.scheme_code and head.external_scheme_code and head.valid_from and head.source_system):
                problems.append(f"head {head.code}: verified heads need scheme codes and a start date")
            if head.verification != VERIFIED and (head.external_scheme_code or head.scheme_code):
                problems.append(f"head {head.code}: only verified heads may carry scheme identifiers")
        if not self.verified and not self.notice:
            problems.append("an unverified profile needs a notice")
        return problems
