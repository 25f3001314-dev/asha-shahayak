"""Government integration layer: connectors, identity mappings, payment event ledger

Revision ID: 0007
Revises: 0006
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: Union[str, None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_APPEND_ONLY = ['connector_status_history', 'payment_event_ledger', 'integration_error_logs', 'data_provenance_records']


def _append_only(table: str) -> None:
    """Refuse UPDATE and DELETE on `table` (evidence must not be rewritten)."""
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION asha_forbid_mutation()"
        )
    else:
        for verb in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"
            )


def _drop_append_only(table: str) -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    else:
        for verb in ("update", "delete"):
            op.execute(f"DROP TRIGGER IF EXISTS {table}_no_{verb}")


def upgrade() -> None:
    op.create_table('external_system_references',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('system_name', sa.String(length=80), nullable=False),
    sa.Column('ref_type', sa.String(length=40), nullable=False),
    sa.Column('external_ref', sa.String(length=160), nullable=False),
    sa.Column('entity_type', sa.String(length=24), nullable=False),
    sa.Column('entity_id', sa.Uuid(), nullable=False),
    sa.Column('source_mode', sa.String(length=12), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("entity_type IN ('claim', 'payment_batch', 'payment_transaction', 'worker', 'activity')", name=op.f('ck_external_system_references_entity_type_valid')),
    sa.CheckConstraint("source_mode IN ('mock', 'file_import', 'live')", name=op.f('ck_external_system_references_source_mode_valid')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_external_system_references')),
    sa.UniqueConstraint('state_code', 'system_name', 'ref_type', 'external_ref', name=op.f('uq_external_system_references_state_code_system_name_ref_type_external_ref'))
    )
    op.create_index('ix_external_system_references_entity', 'external_system_references', ['entity_type', 'entity_id'], unique=False)
    op.create_index(op.f('ix_external_system_references_state_code'), 'external_system_references', ['state_code'], unique=False)
    op.create_table('facility_identity_mappings',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('facility_code', sa.String(length=40), nullable=True),
    sa.Column('hfr_id', sa.String(length=40), nullable=True),
    sa.Column('facility_name', sa.String(length=160), nullable=True),
    sa.Column('district_code', sa.String(length=32), nullable=True),
    sa.Column('block_code', sa.String(length=32), nullable=True),
    sa.Column('phc_code', sa.String(length=40), nullable=True),
    sa.Column('subcentre_code', sa.String(length=40), nullable=True),
    sa.Column('source_system', sa.String(length=80), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='proposed', nullable=False),
    sa.Column('valid_from', sa.Date(), nullable=False),
    sa.Column('valid_to', sa.Date(), nullable=True),
    sa.Column('conflict_with_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status <> 'conflicted' OR conflict_with_id IS NOT NULL", name=op.f('ck_facility_identity_mappings_conflict_linked')),
    sa.CheckConstraint("status IN ('proposed', 'active', 'conflicted', 'superseded')", name=op.f('ck_facility_identity_mappings_status_valid')),
    sa.CheckConstraint('valid_to IS NULL OR valid_to >= valid_from', name=op.f('ck_facility_identity_mappings_validity_ordered')),
    sa.ForeignKeyConstraint(['conflict_with_id'], ['facility_identity_mappings.id'], name=op.f('fk_facility_identity_mappings_conflict_with_id_facility_identity_mappings')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_facility_identity_mappings'))
    )
    op.create_index('ix_facility_identity_mappings_code', 'facility_identity_mappings', ['state_code', 'facility_code'], unique=False)
    op.create_index('ix_facility_identity_mappings_hfr', 'facility_identity_mappings', ['state_code', 'hfr_id'], unique=False)
    op.create_index(op.f('ix_facility_identity_mappings_state_code'), 'facility_identity_mappings', ['state_code'], unique=False)
    op.create_table('integration_connectors',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_code', sa.String(length=40), nullable=False),
    sa.Column('system_name', sa.String(length=80), nullable=False),
    sa.Column('mode', sa.String(length=12), nullable=False),
    sa.Column('status', sa.String(length=24), server_default='not_configured', nullable=False),
    sa.Column('status_reason', sa.Text(), nullable=True),
    sa.Column('authorization_reference', sa.String(length=160), nullable=True),
    sa.Column('authorized_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('production_test_passed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('production_test_evidence', sa.String(length=160), nullable=True),
    sa.Column('enabled', sa.Boolean(), server_default=sa.true(), nullable=False),
    sa.Column('last_health_ok', sa.Boolean(), nullable=True),
    sa.Column('last_health_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_health_detail', sa.String(length=240), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("mode IN ('mock', 'file_import', 'live')", name=op.f('ck_integration_connectors_mode_valid')),
    sa.CheckConstraint("status <> 'production_connected' OR (production_test_passed_at IS NOT NULL AND production_test_evidence IS NOT NULL)", name=op.f('ck_integration_connectors_production_needs_passed_test')),
    sa.CheckConstraint("status IN ('not_configured', 'documentation_pending', 'authorization_pending', 'configured', 'sandbox_connected', 'production_connected', 'sync_failed', 'degraded', 'disabled')", name=op.f('ck_integration_connectors_status_valid')),
    sa.CheckConstraint("status NOT IN ('sandbox_connected', 'production_connected') OR (mode = 'live' AND authorization_reference IS NOT NULL AND authorized_by_user_id IS NOT NULL)", name=op.f('ck_integration_connectors_connected_needs_authorization')),
    sa.ForeignKeyConstraint(['authorized_by_user_id'], ['users.id'], name=op.f('fk_integration_connectors_authorized_by_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_integration_connectors')),
    sa.UniqueConstraint('state_code', 'connector_code', name=op.f('uq_integration_connectors_state_code_connector_code'))
    )
    op.create_index(op.f('ix_integration_connectors_state_code'), 'integration_connectors', ['state_code'], unique=False)
    op.create_table('scheme_mappings',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('source_system', sa.String(length=80), nullable=False),
    sa.Column('scheme_code', sa.String(length=60), nullable=False),
    sa.Column('incentive_head_code', sa.String(length=60), nullable=True),
    sa.Column('incentive_head_id', sa.Uuid(), nullable=True),
    sa.Column('external_scheme_code', sa.String(length=60), nullable=False),
    sa.Column('external_head_code', sa.String(length=60), server_default='', nullable=False),
    sa.Column('valid_from', sa.Date(), nullable=False),
    sa.Column('valid_to', sa.Date(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint('valid_to IS NULL OR valid_to >= valid_from', name=op.f('ck_scheme_mappings_validity_ordered')),
    sa.ForeignKeyConstraint(['incentive_head_id'], ['incentive_heads.id'], name=op.f('fk_scheme_mappings_incentive_head_id_incentive_heads')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_scheme_mappings')),
    sa.UniqueConstraint('state_code', 'source_system', 'external_scheme_code', 'external_head_code', 'valid_from', name=op.f('uq_scheme_mappings_state_code_source_system_external_scheme_code_external_head_code_valid_from'))
    )
    op.create_index(op.f('ix_scheme_mappings_state_code'), 'scheme_mappings', ['state_code'], unique=False)
    op.create_table('state_connector_configurations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_code', sa.String(length=40), nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.true(), nullable=False),
    sa.Column('settings', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('workflow_stages', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('updated_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint('version >= 1', name=op.f('ck_state_connector_configurations_version_positive')),
    sa.ForeignKeyConstraint(['updated_by_user_id'], ['users.id'], name=op.f('fk_state_connector_configurations_updated_by_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_state_connector_configurations')),
    sa.UniqueConstraint('state_code', 'connector_code', 'version', name=op.f('uq_state_connector_configurations_state_code_connector_code_version'))
    )
    op.create_index(op.f('ix_state_connector_configurations_state_code'), 'state_connector_configurations', ['state_code'], unique=False)
    op.create_table('connector_credentials_metadata',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('secret_ref', sa.String(length=120), nullable=True),
    sa.Column('encrypted_secret', sa.LargeBinary(), nullable=True),
    sa.Column('fingerprint', sa.String(length=16), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('rotated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("kind IN ('api_key', 'hmac_secret', 'oauth_client', 'certificate')", name=op.f('ck_connector_credentials_metadata_kind_valid')),
    sa.CheckConstraint('encrypted_secret IS NOT NULL OR secret_ref IS NOT NULL', name=op.f('ck_connector_credentials_metadata_has_secret_source')),
    sa.ForeignKeyConstraint(['connector_id'], ['integration_connectors.id'], name=op.f('fk_connector_credentials_metadata_connector_id_integration_connectors')),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_connector_credentials_metadata_created_by_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_connector_credentials_metadata')),
    sa.UniqueConstraint('connector_id', 'name', name=op.f('uq_connector_credentials_metadata_connector_id_name'))
    )
    op.create_index(op.f('ix_connector_credentials_metadata_connector_id'), 'connector_credentials_metadata', ['connector_id'], unique=False)
    op.create_index(op.f('ix_connector_credentials_metadata_state_code'), 'connector_credentials_metadata', ['state_code'], unique=False)
    op.create_table('connector_status_history',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_id', sa.Uuid(), nullable=False),
    sa.Column('previous_status', sa.String(length=24), nullable=True),
    sa.Column('new_status', sa.String(length=24), nullable=False),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('evidence_reference', sa.String(length=160), nullable=True),
    sa.Column('actor_user_id', sa.Uuid(), nullable=True),
    sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("new_status IN ('not_configured', 'documentation_pending', 'authorization_pending', 'configured', 'sandbox_connected', 'production_connected', 'sync_failed', 'degraded', 'disabled')", name=op.f('ck_connector_status_history_new_status_valid')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_connector_status_history_actor_user_id_users')),
    sa.ForeignKeyConstraint(['connector_id'], ['integration_connectors.id'], name=op.f('fk_connector_status_history_connector_id_integration_connectors')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_connector_status_history'))
    )
    op.create_index('ix_connector_status_history_connector', 'connector_status_history', ['connector_id', 'occurred_at'], unique=False)
    op.create_index(op.f('ix_connector_status_history_state_code'), 'connector_status_history', ['state_code'], unique=False)
    op.create_table('connector_sync_cursors',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_id', sa.Uuid(), nullable=False),
    sa.Column('stream', sa.String(length=40), nullable=False),
    sa.Column('cursor_value', sa.String(length=240), nullable=True),
    sa.Column('watermark_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['connector_id'], ['integration_connectors.id'], name=op.f('fk_connector_sync_cursors_connector_id_integration_connectors')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_connector_sync_cursors')),
    sa.UniqueConstraint('connector_id', 'stream', name=op.f('uq_connector_sync_cursors_connector_id_stream'))
    )
    op.create_index(op.f('ix_connector_sync_cursors_state_code'), 'connector_sync_cursors', ['state_code'], unique=False)
    op.create_table('connector_sync_runs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_id', sa.Uuid(), nullable=False),
    sa.Column('integration_log_id', sa.Uuid(), nullable=True),
    sa.Column('operation', sa.String(length=40), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('attempt', sa.Integer(), server_default='1', nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('next_retry_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cursor_before', sa.String(length=240), nullable=True),
    sa.Column('cursor_after', sa.String(length=240), nullable=True),
    sa.Column('records_received', sa.Integer(), server_default='0', nullable=False),
    sa.Column('records_accepted', sa.Integer(), server_default='0', nullable=False),
    sa.Column('records_rejected', sa.Integer(), server_default='0', nullable=False),
    sa.Column('error_code', sa.String(length=60), nullable=True),
    sa.Column('idempotency_key', sa.String(length=120), nullable=True),
    sa.Column('actor_user_id', sa.Uuid(), nullable=True),
    sa.CheckConstraint("status IN ('started', 'success', 'partial', 'failed')", name=op.f('ck_connector_sync_runs_status_valid')),
    sa.CheckConstraint('attempt >= 1', name=op.f('ck_connector_sync_runs_attempt_positive')),
    sa.CheckConstraint('finished_at IS NULL OR finished_at >= started_at', name=op.f('ck_connector_sync_runs_times_ordered')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_connector_sync_runs_actor_user_id_users')),
    sa.ForeignKeyConstraint(['connector_id'], ['integration_connectors.id'], name=op.f('fk_connector_sync_runs_connector_id_integration_connectors')),
    sa.ForeignKeyConstraint(['integration_log_id'], ['integration_logs.id'], name=op.f('fk_connector_sync_runs_integration_log_id_integration_logs')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_connector_sync_runs')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_connector_sync_runs_idempotency_key'))
    )
    op.create_index('ix_connector_sync_runs_connector', 'connector_sync_runs', ['connector_id', 'started_at'], unique=False)
    op.create_index(op.f('ix_connector_sync_runs_state_code'), 'connector_sync_runs', ['state_code'], unique=False)
    op.create_table('worker_identity_mappings',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('internal_worker_id', sa.Uuid(), nullable=True),
    sa.Column('asha_id', sa.String(length=40), nullable=True),
    sa.Column('government_worker_id', sa.String(length=60), nullable=True),
    sa.Column('source_system', sa.String(length=80), nullable=False),
    sa.Column('beneficiary_hash', sa.String(length=64), nullable=True),
    sa.Column('beneficiary_masked', sa.String(length=24), nullable=True),
    sa.Column('pfms_code_hash', sa.String(length=64), nullable=True),
    sa.Column('pfms_code_masked', sa.String(length=24), nullable=True),
    sa.Column('facility_code', sa.String(length=40), nullable=True),
    sa.Column('hfr_id', sa.String(length=40), nullable=True),
    sa.Column('district_code', sa.String(length=32), nullable=True),
    sa.Column('block_code', sa.String(length=32), nullable=True),
    sa.Column('phc_code', sa.String(length=40), nullable=True),
    sa.Column('subcentre_code', sa.String(length=40), nullable=True),
    sa.Column('status', sa.String(length=12), server_default='proposed', nullable=False),
    sa.Column('match_basis', sa.String(length=160), nullable=True),
    sa.Column('valid_from', sa.Date(), nullable=False),
    sa.Column('valid_to', sa.Date(), nullable=True),
    sa.Column('conflict_with_id', sa.Uuid(), nullable=True),
    sa.Column('conflict_reason', sa.String(length=240), nullable=True),
    sa.Column('transferred_from_id', sa.Uuid(), nullable=True),
    sa.Column('verified_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status <> 'active' OR internal_worker_id IS NOT NULL", name=op.f('ck_worker_identity_mappings_active_needs_worker')),
    sa.CheckConstraint("status <> 'conflicted' OR conflict_with_id IS NOT NULL", name=op.f('ck_worker_identity_mappings_conflict_linked')),
    sa.CheckConstraint("status IN ('proposed', 'active', 'conflicted', 'superseded', 'rejected')", name=op.f('ck_worker_identity_mappings_status_valid')),
    sa.CheckConstraint('valid_to IS NULL OR valid_to >= valid_from', name=op.f('ck_worker_identity_mappings_validity_ordered')),
    sa.ForeignKeyConstraint(['conflict_with_id'], ['worker_identity_mappings.id'], name=op.f('fk_worker_identity_mappings_conflict_with_id_worker_identity_mappings')),
    sa.ForeignKeyConstraint(['internal_worker_id'], ['workers.id'], name=op.f('fk_worker_identity_mappings_internal_worker_id_workers')),
    sa.ForeignKeyConstraint(['transferred_from_id'], ['worker_identity_mappings.id'], name=op.f('fk_worker_identity_mappings_transferred_from_id_worker_identity_mappings')),
    sa.ForeignKeyConstraint(['verified_by_user_id'], ['users.id'], name=op.f('fk_worker_identity_mappings_verified_by_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_worker_identity_mappings'))
    )
    op.create_index('ix_worker_identity_mappings_asha', 'worker_identity_mappings', ['state_code', 'asha_id'], unique=False)
    op.create_index('ix_worker_identity_mappings_beneficiary', 'worker_identity_mappings', ['state_code', 'beneficiary_hash'], unique=False)
    op.create_index('ix_worker_identity_mappings_gov', 'worker_identity_mappings', ['state_code', 'government_worker_id'], unique=False)
    op.create_index(op.f('ix_worker_identity_mappings_internal_worker_id'), 'worker_identity_mappings', ['internal_worker_id'], unique=False)
    op.create_index('ix_worker_identity_mappings_pfms', 'worker_identity_mappings', ['state_code', 'pfms_code_hash'], unique=False)
    op.create_index(op.f('ix_worker_identity_mappings_state_code'), 'worker_identity_mappings', ['state_code'], unique=False)
    op.create_table('data_provenance_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('entity_type', sa.String(length=40), nullable=False),
    sa.Column('entity_id', sa.Uuid(), nullable=False),
    sa.Column('field_name', sa.String(length=60), nullable=False),
    sa.Column('source_system', sa.String(length=80), nullable=False),
    sa.Column('source_mode', sa.String(length=12), nullable=False),
    sa.Column('source_field', sa.String(length=120), nullable=True),
    sa.Column('source_record_ref', sa.String(length=160), nullable=True),
    sa.Column('source_payload_hash', sa.String(length=64), nullable=True),
    sa.Column('transformation', sa.String(length=160), nullable=True),
    sa.Column('sync_run_id', sa.Uuid(), nullable=True),
    sa.Column('imported_by', sa.String(length=120), nullable=False),
    sa.Column('imported_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("source_mode IN ('mock', 'file_import', 'live')", name=op.f('ck_data_provenance_records_source_mode_valid')),
    sa.ForeignKeyConstraint(['sync_run_id'], ['connector_sync_runs.id'], name=op.f('fk_data_provenance_records_sync_run_id_connector_sync_runs')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_data_provenance_records'))
    )
    op.create_index('ix_data_provenance_records_entity', 'data_provenance_records', ['entity_type', 'entity_id'], unique=False)
    op.create_index(op.f('ix_data_provenance_records_state_code'), 'data_provenance_records', ['state_code'], unique=False)
    op.create_table('external_activity_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('source_system', sa.String(length=80), nullable=False),
    sa.Column('external_id', sa.String(length=160), nullable=False),
    sa.Column('worker_id', sa.Uuid(), nullable=True),
    sa.Column('activity_id', sa.Uuid(), nullable=True),
    sa.Column('activity_code', sa.String(length=60), nullable=True),
    sa.Column('performed_on', sa.Date(), nullable=True),
    sa.Column('external_status', sa.String(length=80), nullable=True),
    sa.Column('status', sa.String(length=10), server_default='received', nullable=False),
    sa.Column('payload_hash', sa.String(length=64), nullable=False),
    sa.Column('normalized', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('source_mode', sa.String(length=12), nullable=False),
    sa.Column('is_synthetic', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('sync_run_id', sa.Uuid(), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("source_mode <> 'mock' OR is_synthetic", name=op.f('ck_external_activity_records_mock_is_synthetic')),
    sa.CheckConstraint("source_mode IN ('mock', 'file_import', 'live')", name=op.f('ck_external_activity_records_source_mode_valid')),
    sa.CheckConstraint("status IN ('received', 'mapped', 'unmapped', 'rejected')", name=op.f('ck_external_activity_records_status_valid')),
    sa.ForeignKeyConstraint(['activity_id'], ['activities.id'], name=op.f('fk_external_activity_records_activity_id_activities')),
    sa.ForeignKeyConstraint(['sync_run_id'], ['connector_sync_runs.id'], name=op.f('fk_external_activity_records_sync_run_id_connector_sync_runs')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_external_activity_records_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_external_activity_records')),
    sa.UniqueConstraint('state_code', 'source_system', 'external_id', 'payload_hash', name=op.f('uq_external_activity_records_state_code_source_system_external_id_payload_hash'))
    )
    op.create_index(op.f('ix_external_activity_records_state_code'), 'external_activity_records', ['state_code'], unique=False)
    op.create_index(op.f('ix_external_activity_records_worker_id'), 'external_activity_records', ['worker_id'], unique=False)
    op.create_table('external_claim_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('source_system', sa.String(length=80), nullable=False),
    sa.Column('external_claim_ref', sa.String(length=160), nullable=False),
    sa.Column('claim_id', sa.Uuid(), nullable=True),
    sa.Column('worker_id', sa.Uuid(), nullable=True),
    sa.Column('scheme_code', sa.String(length=60), nullable=True),
    sa.Column('incentive_head_code', sa.String(length=60), nullable=True),
    sa.Column('amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('external_status', sa.String(length=80), nullable=True),
    sa.Column('status', sa.String(length=10), server_default='received', nullable=False),
    sa.Column('payload_hash', sa.String(length=64), nullable=False),
    sa.Column('normalized', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('source_mode', sa.String(length=12), nullable=False),
    sa.Column('is_synthetic', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('sync_run_id', sa.Uuid(), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("source_mode <> 'mock' OR is_synthetic", name=op.f('ck_external_claim_records_mock_is_synthetic')),
    sa.CheckConstraint("source_mode IN ('mock', 'file_import', 'live')", name=op.f('ck_external_claim_records_source_mode_valid')),
    sa.CheckConstraint("status IN ('received', 'mapped', 'unmapped', 'rejected')", name=op.f('ck_external_claim_records_status_valid')),
    sa.CheckConstraint('amount_paise IS NULL OR amount_paise >= 0', name=op.f('ck_external_claim_records_amount_non_negative')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_external_claim_records_claim_id_claims')),
    sa.ForeignKeyConstraint(['sync_run_id'], ['connector_sync_runs.id'], name=op.f('fk_external_claim_records_sync_run_id_connector_sync_runs')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_external_claim_records_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_external_claim_records')),
    sa.UniqueConstraint('state_code', 'source_system', 'external_claim_ref', 'payload_hash', name=op.f('uq_external_claim_records_state_code_source_system_external_claim_ref_payload_hash'))
    )
    op.create_index(op.f('ix_external_claim_records_claim_id'), 'external_claim_records', ['claim_id'], unique=False)
    op.create_index(op.f('ix_external_claim_records_state_code'), 'external_claim_records', ['state_code'], unique=False)
    op.create_table('integration_error_logs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_id', sa.Uuid(), nullable=True),
    sa.Column('sync_run_id', sa.Uuid(), nullable=True),
    sa.Column('integration_log_id', sa.Uuid(), nullable=True),
    sa.Column('error_code', sa.String(length=60), nullable=False),
    sa.Column('severity', sa.String(length=10), server_default='error', nullable=False),
    sa.Column('message', sa.Text(), nullable=False),
    sa.Column('retryable', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("severity IN ('info', 'warning', 'error', 'critical')", name=op.f('ck_integration_error_logs_severity_valid')),
    sa.ForeignKeyConstraint(['connector_id'], ['integration_connectors.id'], name=op.f('fk_integration_error_logs_connector_id_integration_connectors')),
    sa.ForeignKeyConstraint(['integration_log_id'], ['integration_logs.id'], name=op.f('fk_integration_error_logs_integration_log_id_integration_logs')),
    sa.ForeignKeyConstraint(['sync_run_id'], ['connector_sync_runs.id'], name=op.f('fk_integration_error_logs_sync_run_id_connector_sync_runs')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_integration_error_logs'))
    )
    op.create_index('ix_integration_error_logs_state', 'integration_error_logs', ['state_code', 'occurred_at'], unique=False)
    op.create_index(op.f('ix_integration_error_logs_state_code'), 'integration_error_logs', ['state_code'], unique=False)
    op.create_table('payment_event_ledger',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('worker_id', sa.Uuid(), nullable=True),
    sa.Column('claim_id', sa.Uuid(), nullable=True),
    sa.Column('payment_batch_id', sa.Uuid(), nullable=True),
    sa.Column('payment_status_event_id', sa.Uuid(), nullable=True),
    sa.Column('external_system', sa.String(length=80), nullable=False),
    sa.Column('external_reference', sa.String(length=160), nullable=True),
    sa.Column('event_type', sa.String(length=24), nullable=False),
    sa.Column('previous_status', sa.String(length=80), nullable=True),
    sa.Column('new_status', sa.String(length=80), nullable=True),
    sa.Column('source_timestamp', sa.DateTime(timezone=True), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('verification_result', sa.String(length=16), server_default='unverified', nullable=False),
    sa.Column('source_payload_hash', sa.String(length=64), nullable=False),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('idempotency_key', sa.String(length=160), nullable=False),
    sa.Column('actor_identity', sa.String(length=120), nullable=False),
    sa.Column('source_mode', sa.String(length=12), nullable=False),
    sa.Column('is_synthetic', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('correction_of_event_id', sa.Uuid(), nullable=True),
    sa.Column('correction_reason', sa.String(length=240), nullable=True),
    sa.Column('sync_run_id', sa.Uuid(), nullable=True),
    sa.CheckConstraint("(event_type = 'correction') = (correction_of_event_id IS NOT NULL)", name=op.f('ck_payment_event_ledger_correction_links_event')),
    sa.CheckConstraint("NOT is_synthetic OR verification_result = 'unverified'", name=op.f('ck_payment_event_ledger_synthetic_never_verified')),
    sa.CheckConstraint("event_type IN ('activity_reported', 'claim_submitted', 'claim_verified', 'claim_approved', 'claim_rejected', 'sent_to_payment_system', 'payment_processing', 'payment_success', 'payment_failed', 'payment_returned', 'payment_reversed', 'reconciled', 'status_observed', 'correction')", name=op.f('ck_payment_event_ledger_event_type_valid')),
    sa.CheckConstraint("source_mode <> 'mock' OR is_synthetic", name=op.f('ck_payment_event_ledger_mock_is_synthetic')),
    sa.CheckConstraint("source_mode IN ('mock', 'file_import', 'live')", name=op.f('ck_payment_event_ledger_source_mode_valid')),
    sa.CheckConstraint("verification_result IN ('unverified', 'schema_valid', 'signature_valid', 'attested', 'rejected')", name=op.f('ck_payment_event_ledger_verification_valid')),
    sa.CheckConstraint('worker_id IS NOT NULL OR claim_id IS NOT NULL OR payment_batch_id IS NOT NULL OR external_reference IS NOT NULL', name=op.f('ck_payment_event_ledger_has_subject')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_payment_event_ledger_claim_id_claims')),
    sa.ForeignKeyConstraint(['correction_of_event_id'], ['payment_event_ledger.id'], name=op.f('fk_payment_event_ledger_correction_of_event_id_payment_event_ledger')),
    sa.ForeignKeyConstraint(['payment_batch_id'], ['payment_batches.id'], name=op.f('fk_payment_event_ledger_payment_batch_id_payment_batches')),
    sa.ForeignKeyConstraint(['payment_status_event_id'], ['payment_status_events.id'], name=op.f('fk_payment_event_ledger_payment_status_event_id_payment_status_events')),
    sa.ForeignKeyConstraint(['sync_run_id'], ['connector_sync_runs.id'], name=op.f('fk_payment_event_ledger_sync_run_id_connector_sync_runs')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_payment_event_ledger_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_payment_event_ledger')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_payment_event_ledger_idempotency_key'))
    )
    op.create_index('ix_payment_event_ledger_claim', 'payment_event_ledger', ['claim_id', 'received_at'], unique=False)
    op.create_index('ix_payment_event_ledger_state', 'payment_event_ledger', ['state_code', 'received_at'], unique=False)
    op.create_index(op.f('ix_payment_event_ledger_state_code'), 'payment_event_ledger', ['state_code'], unique=False)
    op.create_index('ix_payment_event_ledger_worker', 'payment_event_ledger', ['worker_id', 'received_at'], unique=False)
    op.create_table('integration_webhook_events',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_code', sa.String(length=40), nullable=False),
    sa.Column('replay_key', sa.String(length=160), nullable=False),
    sa.Column('signature_valid', sa.Boolean(), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('source_timestamp', sa.DateTime(timezone=True), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('payload_hash', sa.String(length=64), nullable=False),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('ledger_event_id', sa.Uuid(), nullable=True),
    sa.Column('reject_reason', sa.String(length=160), nullable=True),
    sa.CheckConstraint("status <> 'verified' OR signature_valid", name=op.f('ck_integration_webhook_events_verified_needs_signature')),
    sa.CheckConstraint("status IN ('received', 'verified', 'rejected', 'processed')", name=op.f('ck_integration_webhook_events_status_valid')),
    sa.ForeignKeyConstraint(['ledger_event_id'], ['payment_event_ledger.id'], name=op.f('fk_integration_webhook_events_ledger_event_id_payment_event_ledger')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_integration_webhook_events')),
    sa.UniqueConstraint('state_code', 'connector_code', 'replay_key', name=op.f('uq_integration_webhook_events_state_code_connector_code_replay_key'))
    )
    op.create_index(op.f('ix_integration_webhook_events_state_code'), 'integration_webhook_events', ['state_code'], unique=False)
    op.create_table('payment_reconciliation_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('claim_id', sa.Uuid(), nullable=True),
    sa.Column('worker_id', sa.Uuid(), nullable=True),
    sa.Column('external_claim_record_id', sa.Uuid(), nullable=True),
    sa.Column('ledger_event_id', sa.Uuid(), nullable=True),
    sa.Column('reconciliation_record_id', sa.Uuid(), nullable=True),
    sa.Column('expected_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('observed_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('mismatch_note', sa.String(length=240), nullable=True),
    sa.Column('resolved_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status IN ('matched', 'amount_mismatch', 'missing_external', 'missing_internal', 'duplicate', 'unresolved', 'resolved')", name=op.f('ck_payment_reconciliation_records_status_valid')),
    sa.CheckConstraint('expected_amount_paise IS NULL OR expected_amount_paise >= 0', name=op.f('ck_payment_reconciliation_records_expected_non_negative')),
    sa.CheckConstraint('observed_amount_paise IS NULL OR observed_amount_paise >= 0', name=op.f('ck_payment_reconciliation_records_observed_non_negative')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_payment_reconciliation_records_claim_id_claims')),
    sa.ForeignKeyConstraint(['external_claim_record_id'], ['external_claim_records.id'], name=op.f('fk_payment_reconciliation_records_external_claim_record_id_external_claim_records')),
    sa.ForeignKeyConstraint(['ledger_event_id'], ['payment_event_ledger.id'], name=op.f('fk_payment_reconciliation_records_ledger_event_id_payment_event_ledger')),
    sa.ForeignKeyConstraint(['reconciliation_record_id'], ['reconciliation_records.id'], name=op.f('fk_payment_reconciliation_records_reconciliation_record_id_reconciliation_records')),
    sa.ForeignKeyConstraint(['resolved_by_user_id'], ['users.id'], name=op.f('fk_payment_reconciliation_records_resolved_by_user_id_users')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_payment_reconciliation_records_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_payment_reconciliation_records'))
    )
    op.create_index('ix_payment_reconciliation_records_claim', 'payment_reconciliation_records', ['claim_id'], unique=False)
    op.create_index(op.f('ix_payment_reconciliation_records_state_code'), 'payment_reconciliation_records', ['state_code'], unique=False)
    op.create_table('integration_raw_payloads',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('ledger_event_id', sa.Uuid(), nullable=True),
    sa.Column('webhook_event_id', sa.Uuid(), nullable=True),
    sa.Column('encrypted_payload', sa.LargeBinary(), nullable=False),
    sa.Column('payload_hash', sa.String(length=64), nullable=False),
    sa.Column('retain_until', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint('ledger_event_id IS NOT NULL OR webhook_event_id IS NOT NULL', name=op.f('ck_integration_raw_payloads_has_owner')),
    sa.ForeignKeyConstraint(['ledger_event_id'], ['payment_event_ledger.id'], name=op.f('fk_integration_raw_payloads_ledger_event_id_payment_event_ledger')),
    sa.ForeignKeyConstraint(['webhook_event_id'], ['integration_webhook_events.id'], name=op.f('fk_integration_raw_payloads_webhook_event_id_integration_webhook_events')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_integration_raw_payloads'))
    )
    op.create_index(op.f('ix_integration_raw_payloads_ledger_event_id'), 'integration_raw_payloads', ['ledger_event_id'], unique=False)
    op.create_index(op.f('ix_integration_raw_payloads_retain_until'), 'integration_raw_payloads', ['retain_until'], unique=False)
    op.create_index(op.f('ix_integration_raw_payloads_state_code'), 'integration_raw_payloads', ['state_code'], unique=False)
    op.create_index(op.f('ix_integration_raw_payloads_webhook_event_id'), 'integration_raw_payloads', ['webhook_event_id'], unique=False)
    for table in _APPEND_ONLY:
        _append_only(table)


def downgrade() -> None:
    for table in reversed(_APPEND_ONLY):
        _drop_append_only(table)
    op.drop_index(op.f('ix_integration_raw_payloads_webhook_event_id'), table_name='integration_raw_payloads')
    op.drop_index(op.f('ix_integration_raw_payloads_state_code'), table_name='integration_raw_payloads')
    op.drop_index(op.f('ix_integration_raw_payloads_retain_until'), table_name='integration_raw_payloads')
    op.drop_index(op.f('ix_integration_raw_payloads_ledger_event_id'), table_name='integration_raw_payloads')
    op.drop_table('integration_raw_payloads')
    op.drop_index(op.f('ix_payment_reconciliation_records_state_code'), table_name='payment_reconciliation_records')
    op.drop_index('ix_payment_reconciliation_records_claim', table_name='payment_reconciliation_records')
    op.drop_table('payment_reconciliation_records')
    op.drop_index(op.f('ix_integration_webhook_events_state_code'), table_name='integration_webhook_events')
    op.drop_table('integration_webhook_events')
    op.drop_index('ix_payment_event_ledger_worker', table_name='payment_event_ledger')
    op.drop_index(op.f('ix_payment_event_ledger_state_code'), table_name='payment_event_ledger')
    op.drop_index('ix_payment_event_ledger_state', table_name='payment_event_ledger')
    op.drop_index('ix_payment_event_ledger_claim', table_name='payment_event_ledger')
    op.drop_table('payment_event_ledger')
    op.drop_index(op.f('ix_integration_error_logs_state_code'), table_name='integration_error_logs')
    op.drop_index('ix_integration_error_logs_state', table_name='integration_error_logs')
    op.drop_table('integration_error_logs')
    op.drop_index(op.f('ix_external_claim_records_state_code'), table_name='external_claim_records')
    op.drop_index(op.f('ix_external_claim_records_claim_id'), table_name='external_claim_records')
    op.drop_table('external_claim_records')
    op.drop_index(op.f('ix_external_activity_records_worker_id'), table_name='external_activity_records')
    op.drop_index(op.f('ix_external_activity_records_state_code'), table_name='external_activity_records')
    op.drop_table('external_activity_records')
    op.drop_index(op.f('ix_data_provenance_records_state_code'), table_name='data_provenance_records')
    op.drop_index('ix_data_provenance_records_entity', table_name='data_provenance_records')
    op.drop_table('data_provenance_records')
    op.drop_index(op.f('ix_worker_identity_mappings_state_code'), table_name='worker_identity_mappings')
    op.drop_index('ix_worker_identity_mappings_pfms', table_name='worker_identity_mappings')
    op.drop_index(op.f('ix_worker_identity_mappings_internal_worker_id'), table_name='worker_identity_mappings')
    op.drop_index('ix_worker_identity_mappings_gov', table_name='worker_identity_mappings')
    op.drop_index('ix_worker_identity_mappings_beneficiary', table_name='worker_identity_mappings')
    op.drop_index('ix_worker_identity_mappings_asha', table_name='worker_identity_mappings')
    op.drop_table('worker_identity_mappings')
    op.drop_index(op.f('ix_connector_sync_runs_state_code'), table_name='connector_sync_runs')
    op.drop_index('ix_connector_sync_runs_connector', table_name='connector_sync_runs')
    op.drop_table('connector_sync_runs')
    op.drop_index(op.f('ix_connector_sync_cursors_state_code'), table_name='connector_sync_cursors')
    op.drop_table('connector_sync_cursors')
    op.drop_index(op.f('ix_connector_status_history_state_code'), table_name='connector_status_history')
    op.drop_index('ix_connector_status_history_connector', table_name='connector_status_history')
    op.drop_table('connector_status_history')
    op.drop_index(op.f('ix_connector_credentials_metadata_state_code'), table_name='connector_credentials_metadata')
    op.drop_index(op.f('ix_connector_credentials_metadata_connector_id'), table_name='connector_credentials_metadata')
    op.drop_table('connector_credentials_metadata')
    op.drop_index(op.f('ix_state_connector_configurations_state_code'), table_name='state_connector_configurations')
    op.drop_table('state_connector_configurations')
    op.drop_index(op.f('ix_scheme_mappings_state_code'), table_name='scheme_mappings')
    op.drop_table('scheme_mappings')
    op.drop_index(op.f('ix_integration_connectors_state_code'), table_name='integration_connectors')
    op.drop_table('integration_connectors')
    op.drop_index(op.f('ix_facility_identity_mappings_state_code'), table_name='facility_identity_mappings')
    op.drop_index('ix_facility_identity_mappings_hfr', table_name='facility_identity_mappings')
    op.drop_index('ix_facility_identity_mappings_code', table_name='facility_identity_mappings')
    op.drop_table('facility_identity_mappings')
    op.drop_index(op.f('ix_external_system_references_state_code'), table_name='external_system_references')
    op.drop_index('ix_external_system_references_entity', table_name='external_system_references')
    op.drop_table('external_system_references')
