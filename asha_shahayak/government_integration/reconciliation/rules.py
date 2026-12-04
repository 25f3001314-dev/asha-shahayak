"""Matching rules: which fields count, how much, and how sure the engine must be.

Defaults are conservative. A state can change them by saving a configuration for the
connector code `reconciliation` (see integration_config.save_config) with a `match_rules` entry.
Whatever the rules, an automatic match needs a strong identifier (claim or transaction ID), a
single clear winner, an equal amount and a verified or attested source; everything else is
queued for a person."""

from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy.orm import Session

from ..access import StateScope
from ..core.integration_config import load_config

FIELDS = ("claim", "transaction", "batch", "pfms_reference", "worker", "amount", "period", "date")
RULES_CONNECTOR_CODE = "reconciliation"


class RulesError(ValueError):
    pass


@dataclass(frozen=True)
class MatchRules:
    weights: dict[str, int] = field(default_factory=lambda: {
        "claim": 50, "transaction": 40, "batch": 10, "pfms_reference": 10,
        "worker": 10, "amount": 20, "period": 5, "date": 5,
    })
    # Identity score (everything except the amount) the best candidate needs, and the lead it needs
    # over the next one. The amount is judged separately and must always be equal.
    auto_threshold: int = 40
    min_gap: int = 20
    date_window_days: int = 62
    amount_tolerance_paise: int = 0  # 0: amounts must be equal for an automatic match
    delay_days: int = 7  # a response is "delayed" this long after the instruction was processed
    require_verified_source: bool = True
    candidate_limit: int = 5

    @classmethod
    def from_settings(cls, data: dict[str, Any] | None) -> "MatchRules":
        base = cls()
        if not data:
            return base
        weights = dict(base.weights)
        for name, value in (data.get("weights") or {}).items():
            if name not in FIELDS:
                raise RulesError(f"unknown matching field {name}")
            if not isinstance(value, int) or not 0 <= value <= 100:
                raise RulesError(f"weight for {name} must be a whole number from 0 to 100")
            weights[name] = value
        changes: dict[str, Any] = {"weights": weights}
        for name in ("auto_threshold", "min_gap", "date_window_days", "amount_tolerance_paise",
                     "delay_days", "candidate_limit"):
            if name in data:
                if not isinstance(data[name], int) or data[name] < 0:
                    raise RulesError(f"{name} must be a whole number, zero or more")
                changes[name] = data[name]
        if "require_verified_source" in data:
            if data["require_verified_source"] is not True:
                raise RulesError("require_verified_source cannot be turned off")
            changes["require_verified_source"] = True
        return replace(base, **changes)


def load_rules(db: Session, scope: StateScope) -> MatchRules:
    config = load_config(db, scope, RULES_CONNECTOR_CODE)
    return MatchRules.from_settings((config.settings or {}).get("match_rules") if config else None)
