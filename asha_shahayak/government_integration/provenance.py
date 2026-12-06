"""Data provenance: a record for every field an import sets."""

import uuid
from typing import Mapping

from sqlalchemy.orm import Session

from ..db.enums import SourceMode
from ..db.models import DataProvenanceRecord
from .access import StateScope


def record_provenance(
    db: Session,
    scope: StateScope,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    fields: Mapping[str, str | None],
    source_system: str,
    source_mode: SourceMode,
    imported_by: str,
    source_record_ref: str | None = None,
    source_payload_hash: str | None = None,
    transformation: str | None = None,
    sync_run_id: uuid.UUID | None = None,
    state_code: str | None = None,
) -> list[DataProvenanceRecord]:
    """`fields` maps each of our field names to the source field it came from."""
    state = scope.write_state(state_code)
    rows = [
        DataProvenanceRecord(
            state_code=state, entity_type=entity_type, entity_id=entity_id, field_name=name,
            source_field=source_field, source_system=source_system,
            source_mode=SourceMode(source_mode).value, source_record_ref=source_record_ref,
            source_payload_hash=source_payload_hash, transformation=transformation,
            sync_run_id=sync_run_id, imported_by=imported_by,
        )
        for name, source_field in fields.items()
    ]
    db.add_all(rows)
    db.flush()
    return rows
