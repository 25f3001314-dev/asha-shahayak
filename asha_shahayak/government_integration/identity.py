"""Worker identity mapping.

Systems do not share worker identifiers, so nothing here assumes they do. A mapping is a
recorded claim: "in this system, this identifier belongs to this worker, from this date".

* Duplicate: the same claim again returns the existing row.
* Conflict: a different worker already holds an identifier. Both rows are flagged
  CONFLICTED and neither resolves until a person decides. Code never merges them.
* Transfer: the old mapping ends (valid_to) and a new one starts and points back to it.
* History: rows are never deleted. A date-aware lookup returns what was true on that day.
"""

import uuid
from dataclasses import dataclass
from datetime import date, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..db.enums import IdentityMappingStatus as MS
from ..db.models import Worker, WorkerIdentityMapping
from .access import StateScope
from .core.crypto import SecretBox, mask_identifier


class IdentityError(Exception):
    pass


@dataclass(frozen=True)
class MappingResult:
    mapping: WorkerIdentityMapping
    created: bool  # False when an identical mapping already existed
    conflict_with: WorkerIdentityMapping | None = None


@dataclass(frozen=True)
class Resolution:
    outcome: str  # "resolved" | "unmapped" | "ambiguous"
    worker_id: uuid.UUID | None = None
    mapping_id: uuid.UUID | None = None


def _overlaps(a: WorkerIdentityMapping, valid_from: date, valid_to: date | None) -> bool:
    return (a.valid_to is None or a.valid_to >= valid_from) and (
        valid_to is None or valid_to >= a.valid_from
    )


class IdentityMappingService:
    def __init__(self, db: Session, scope: StateScope, box: SecretBox):
        self.db, self.scope, self.box = db, scope, box

    # --- identifier columns ----------------------------------------------------------
    def _hashes(self, beneficiary_id: str | None, pfms_code: str | None) -> dict:
        out: dict = {}
        if beneficiary_id:
            out["beneficiary_hash"] = self.box.keyed_hash(beneficiary_id, "beneficiary")
            out["beneficiary_masked"] = mask_identifier(beneficiary_id)
        if pfms_code:
            out["pfms_code_hash"] = self.box.keyed_hash(pfms_code, "pfms")
            out["pfms_code_masked"] = mask_identifier(pfms_code)
        return out

    def _holders(self, state: str, source_system: str, keys: dict) -> list[WorkerIdentityMapping]:
        """Mappings that hold any of the identifiers in `keys` and could still be in force."""
        clauses = []
        if keys.get("government_worker_id"):
            clauses.append(
                sa.and_(
                    WorkerIdentityMapping.source_system == source_system,
                    WorkerIdentityMapping.government_worker_id == keys["government_worker_id"],
                )
            )
        if keys.get("beneficiary_hash"):
            clauses.append(
                sa.and_(
                    WorkerIdentityMapping.source_system == source_system,
                    WorkerIdentityMapping.beneficiary_hash == keys["beneficiary_hash"],
                )
            )
        if keys.get("pfms_code_hash"):
            clauses.append(WorkerIdentityMapping.pfms_code_hash == keys["pfms_code_hash"])
        if not clauses:
            return []
        return list(
            self.db.scalars(
                sa.select(WorkerIdentityMapping).where(
                    WorkerIdentityMapping.state_code == state,
                    WorkerIdentityMapping.status.in_([MS.ACTIVE.value, MS.PROPOSED.value, MS.CONFLICTED.value]),
                    sa.or_(*clauses),
                )
            )
        )

    # --- create ----------------------------------------------------------------------
    def propose(
        self,
        *,
        source_system: str,
        valid_from: date,
        internal_worker_id: uuid.UUID | None = None,
        asha_id: str | None = None,
        government_worker_id: str | None = None,
        external_beneficiary_id: str | None = None,
        pfms_beneficiary_code: str | None = None,
        facility_code: str | None = None,
        hfr_id: str | None = None,
        district_code: str | None = None,
        block_code: str | None = None,
        phc_code: str | None = None,
        subcentre_code: str | None = None,
        match_basis: str | None = None,
        valid_to: date | None = None,
        state_code: str | None = None,
        verified_by_user_id: uuid.UUID | None = None,
    ) -> MappingResult:
        state = self.scope.write_state(state_code)
        if not any([asha_id, government_worker_id, external_beneficiary_id, pfms_beneficiary_code]):
            raise IdentityError("a mapping needs at least one identifier")
        if internal_worker_id is not None:
            worker = self.db.get(Worker, internal_worker_id)
            if worker is None or worker.state_code != state:
                raise IdentityError("that worker is not in this state")
        hashes = self._hashes(external_beneficiary_id, pfms_beneficiary_code)
        keys = {"government_worker_id": government_worker_id, **hashes}
        holders = [h for h in self._holders(state, source_system, keys) if _overlaps(h, valid_from, valid_to)]
        # Duplicate: a holder with the same worker and the same identifiers.
        for held in holders:
            if (
                held.internal_worker_id == internal_worker_id
                and held.government_worker_id == government_worker_id
                and held.beneficiary_hash == hashes.get("beneficiary_hash")
                and held.pfms_code_hash == hashes.get("pfms_code_hash")
                and held.source_system == source_system
                and held.status != MS.CONFLICTED.value
            ):
                return MappingResult(held, created=False)
        clash = next(
            (
                h for h in holders
                if h.internal_worker_id != internal_worker_id
                or (internal_worker_id is None and h.asha_id != asha_id)
            ),
            None,
        )
        row = WorkerIdentityMapping(
            state_code=state, internal_worker_id=internal_worker_id, asha_id=asha_id,
            government_worker_id=government_worker_id, source_system=source_system,
            facility_code=facility_code, hfr_id=hfr_id, district_code=district_code,
            block_code=block_code, phc_code=phc_code, subcentre_code=subcentre_code,
            match_basis=match_basis, valid_from=valid_from, valid_to=valid_to,
            verified_by_user_id=verified_by_user_id, **hashes,
        )
        if clash is not None:
            row.status = MS.CONFLICTED.value
            row.conflict_with_id = clash.id
            row.conflict_reason = "identifier already mapped to a different worker"
            self.db.add(row)
            self.db.flush()
            clash.status = MS.CONFLICTED.value
            clash.conflict_with_id = row.id
            clash.conflict_reason = "identifier also claimed by a later mapping"
            self.db.flush()
            return MappingResult(row, created=True, conflict_with=clash)
        row.status = MS.ACTIVE.value if internal_worker_id and match_basis else MS.PROPOSED.value
        self.db.add(row)
        self.db.flush()
        return MappingResult(row, created=True)

    # --- lookup ----------------------------------------------------------------------
    def resolve(
        self,
        *,
        source_system: str | None = None,
        government_worker_id: str | None = None,
        external_beneficiary_id: str | None = None,
        pfms_beneficiary_code: str | None = None,
        asha_id: str | None = None,
        on: date,
    ) -> Resolution:
        """The worker an identifier belonged to on `on`. Ambiguity is reported, not guessed."""
        conditions = []
        if government_worker_id:
            conditions.append(WorkerIdentityMapping.government_worker_id == government_worker_id)
        if external_beneficiary_id:
            conditions.append(
                WorkerIdentityMapping.beneficiary_hash
                == self.box.keyed_hash(external_beneficiary_id, "beneficiary")
            )
        if pfms_beneficiary_code:
            conditions.append(
                WorkerIdentityMapping.pfms_code_hash == self.box.keyed_hash(pfms_beneficiary_code, "pfms")
            )
        if asha_id:
            conditions.append(WorkerIdentityMapping.asha_id == asha_id)
        if not conditions:
            return Resolution("unmapped")
        statement = sa.select(WorkerIdentityMapping).where(
            sa.and_(*conditions),
            WorkerIdentityMapping.status.in_([MS.ACTIVE.value, MS.CONFLICTED.value, MS.SUPERSEDED.value]),
            WorkerIdentityMapping.valid_from <= on,
            sa.or_(WorkerIdentityMapping.valid_to.is_(None), WorkerIdentityMapping.valid_to >= on),
        )
        if source_system and (government_worker_id or external_beneficiary_id):
            statement = statement.where(WorkerIdentityMapping.source_system == source_system)
        rows = list(self.db.scalars(self.scope.apply(statement, WorkerIdentityMapping)))
        if not rows:
            return Resolution("unmapped")
        if any(r.status == MS.CONFLICTED.value for r in rows) or len({r.internal_worker_id for r in rows}) > 1:
            return Resolution("ambiguous")
        return Resolution("resolved", rows[0].internal_worker_id, rows[0].id)

    def conflicts(self) -> list[WorkerIdentityMapping]:
        return list(
            self.db.scalars(
                self.scope.apply(
                    sa.select(WorkerIdentityMapping).where(WorkerIdentityMapping.status == MS.CONFLICTED.value),
                    WorkerIdentityMapping,
                )
            )
        )

    def history(self, internal_worker_id: uuid.UUID) -> list[WorkerIdentityMapping]:
        return list(
            self.db.scalars(
                self.scope.apply(
                    sa.select(WorkerIdentityMapping).where(
                        WorkerIdentityMapping.internal_worker_id == internal_worker_id
                    ),
                    WorkerIdentityMapping,
                ).order_by(WorkerIdentityMapping.valid_from, WorkerIdentityMapping.created_at)
            )
        )

    # --- changes ---------------------------------------------------------------------
    def transfer(
        self,
        mapping: WorkerIdentityMapping,
        *,
        effective_on: date,
        district_code: str | None = None,
        block_code: str | None = None,
        facility_code: str | None = None,
        hfr_id: str | None = None,
        phc_code: str | None = None,
        subcentre_code: str | None = None,
        verified_by_user_id: uuid.UUID | None = None,
    ) -> WorkerIdentityMapping:
        """End `mapping` the day before `effective_on` and start a new one that points back."""
        self.scope.require(mapping.state_code)
        if mapping.status != MS.ACTIVE.value or mapping.valid_to is not None:
            raise IdentityError("only a current, active mapping can be transferred")
        if effective_on <= mapping.valid_from:
            raise IdentityError("transfer must take effect after the mapping started")
        mapping.valid_to = effective_on - timedelta(days=1)
        mapping.status = MS.SUPERSEDED.value
        new = WorkerIdentityMapping(
            state_code=mapping.state_code, internal_worker_id=mapping.internal_worker_id,
            asha_id=mapping.asha_id, government_worker_id=mapping.government_worker_id,
            source_system=mapping.source_system, beneficiary_hash=mapping.beneficiary_hash,
            beneficiary_masked=mapping.beneficiary_masked, pfms_code_hash=mapping.pfms_code_hash,
            pfms_code_masked=mapping.pfms_code_masked,
            facility_code=facility_code or mapping.facility_code, hfr_id=hfr_id or mapping.hfr_id,
            district_code=district_code or mapping.district_code,
            block_code=block_code or mapping.block_code, phc_code=phc_code or mapping.phc_code,
            subcentre_code=subcentre_code or mapping.subcentre_code, status=MS.ACTIVE.value,
            match_basis="transfer", valid_from=effective_on, transferred_from_id=mapping.id,
            verified_by_user_id=verified_by_user_id,
        )
        self.db.add(new)
        self.db.flush()
        return new

    def resolve_conflict(
        self,
        keep: WorkerIdentityMapping,
        reject: WorkerIdentityMapping,
        *,
        user_id: uuid.UUID,
        reason: str,
    ) -> None:
        """A person decides which of two conflicting mappings is right."""
        self.scope.require(keep.state_code)
        self.scope.require(reject.state_code)
        if MS.CONFLICTED.value not in (keep.status, reject.status):
            raise IdentityError("neither mapping is in conflict")
        if not reason.strip():
            raise IdentityError("a reason is required")
        if keep.internal_worker_id is None:
            raise IdentityError("the mapping to keep must name a worker")
        keep.status, keep.conflict_with_id, keep.conflict_reason = MS.ACTIVE.value, None, None
        keep.verified_by_user_id = user_id
        reject.status, reject.conflict_reason = MS.REJECTED.value, f"rejected: {reason.strip()}"[:240]
        reject.verified_by_user_id = user_id
        self.db.flush()
