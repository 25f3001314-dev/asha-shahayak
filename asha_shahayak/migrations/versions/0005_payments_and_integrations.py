"""Integration logs, payment batches/transactions/events, reconciliation

Revision ID: 0005
Revises: 0004
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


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
    op.create_table('integration_logs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('connector', sa.String(length=40), nullable=False),
    sa.Column('operation', sa.String(length=40), nullable=False),
    sa.Column('mode', sa.String(length=12), nullable=False),
    sa.Column('direction', sa.String(length=10), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('records_received', sa.Integer(), server_default='0', nullable=False),
    sa.Column('records_accepted', sa.Integer(), server_default='0', nullable=False),
    sa.Column('records_rejected', sa.Integer(), server_default='0', nullable=False),
    sa.Column('error_code', sa.String(length=60), nullable=True),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('request_id', sa.String(length=64), nullable=True),
    sa.Column('idempotency_key', sa.String(length=120), nullable=True),
    sa.Column('source_checksum', sa.String(length=64), nullable=True),
    sa.Column('actor_user_id', sa.Uuid(), nullable=True),
    sa.Column('detail', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.CheckConstraint("direction IN ('inbound', 'outbound')", name=op.f('ck_integration_logs_direction_valid')),
    sa.CheckConstraint("mode IN ('mock', 'file_import', 'live')", name=op.f('ck_integration_logs_mode_valid')),
    sa.CheckConstraint("status IN ('started', 'success', 'partial', 'failed')", name=op.f('ck_integration_logs_status_valid')),
    sa.CheckConstraint('finished_at IS NULL OR finished_at >= started_at', name=op.f('ck_integration_logs_times_ordered')),
    sa.CheckConstraint('records_received >= 0 AND records_accepted >= 0 AND records_rejected >= 0', name=op.f('ck_integration_logs_counts_non_negative')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_integration_logs_actor_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_integration_logs')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_integration_logs_idempotency_key'))
    )
    op.create_index('ix_integration_logs_connector_started', 'integration_logs', ['connector', 'started_at'], unique=False)
    op.create_index(op.f('ix_integration_logs_source_checksum'), 'integration_logs', ['source_checksum'], unique=False)
    op.create_index('ix_integration_logs_status', 'integration_logs', ['status'], unique=False)
    op.create_table('payment_batches',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('batch_number', sa.String(length=40), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('source_mode', sa.String(length=12), nullable=False),
    sa.Column('status', sa.String(length=24), server_default='draft', nullable=False),
    sa.Column('payment_file_date', sa.Date(), nullable=True),
    sa.Column('file_sha256', sa.String(length=64), nullable=True),
    sa.Column('total_amount_paise', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('transaction_count', sa.Integer(), server_default='0', nullable=False),
    sa.Column('fams_reference', sa.String(length=120), nullable=True),
    sa.Column('pfms_reference', sa.String(length=120), nullable=True),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('idempotency_key', sa.String(length=120), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("source_mode IN ('mock', 'file_import', 'live')", name=op.f('ck_payment_batches_source_mode_valid')),
    sa.CheckConstraint("status IN ('draft', 'created', 'sent', 'accepted', 'processing', 'completed', 'partially_completed', 'failed', 'cancelled')", name=op.f('ck_payment_batches_status_valid')),
    sa.CheckConstraint('total_amount_paise >= 0', name=op.f('ck_payment_batches_total_amount_paise_non_negative')),
    sa.CheckConstraint('transaction_count >= 0', name=op.f('ck_payment_batches_count_non_negative')),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_payment_batches_created_by_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_payment_batches')),
    sa.UniqueConstraint('batch_number', name=op.f('uq_payment_batches_batch_number')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_payment_batches_idempotency_key'))
    )
    op.create_index(op.f('ix_payment_batches_state_code'), 'payment_batches', ['state_code'], unique=False)
    op.create_table('payment_transactions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('batch_id', sa.Uuid(), nullable=True),
    sa.Column('claim_id', sa.Uuid(), nullable=False),
    sa.Column('worker_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=12), server_default='payment', nullable=False),
    sa.Column('reverses_transaction_id', sa.Uuid(), nullable=True),
    sa.Column('amount_paise', sa.BigInteger(), nullable=False),
    sa.Column('approved_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('submitted_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('status', sa.String(length=16), server_default='created', nullable=False),
    sa.Column('source_mode', sa.String(length=12), nullable=False),
    sa.Column('confirmation_source', sa.String(length=24), server_default='none', nullable=False),
    sa.Column('confirmed_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('transaction_reference', sa.String(length=120), nullable=True),
    sa.Column('pfms_reference', sa.String(length=120), nullable=True),
    sa.Column('fams_reference', sa.String(length=120), nullable=True),
    sa.Column('payment_file_date', sa.Date(), nullable=True),
    sa.Column('processing_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('response_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('bank_response', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('failure_code', sa.String(length=60), nullable=True),
    sa.Column('failure_reason', sa.Text(), nullable=True),
    sa.Column('reconciliation_status', sa.String(length=12), server_default='pending', nullable=False),
    sa.Column('idempotency_key', sa.String(length=120), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("(kind = 'reversal') = (reverses_transaction_id IS NOT NULL)", name=op.f('ck_payment_transactions_reversal_links_original')),
    sa.CheckConstraint("confirmation_source <> 'attested_file_import' OR confirmed_by_user_id IS NOT NULL", name=op.f('ck_payment_transactions_attestation_names_person')),
    sa.CheckConstraint("confirmation_source <> 'attested_file_import' OR source_mode = 'file_import'", name=op.f('ck_payment_transactions_attestation_needs_file_import')),
    sa.CheckConstraint("confirmation_source = 'none' OR confirmed_at IS NOT NULL", name=op.f('ck_payment_transactions_confirmation_has_time')),
    sa.CheckConstraint("confirmation_source IN ('none', 'bank_response', 'pfms_response', 'attested_file_import', 'reconciliation')", name=op.f('ck_payment_transactions_confirmation_source_valid')),
    sa.CheckConstraint("confirmation_source NOT IN ('bank_response', 'pfms_response') OR source_mode = 'live'", name=op.f('ck_payment_transactions_official_response_needs_live')),
    sa.CheckConstraint("kind IN ('payment', 'reversal')", name=op.f('ck_payment_transactions_kind_valid')),
    sa.CheckConstraint("reconciliation_status IN ('pending', 'matched', 'mismatch', 'resolved')", name=op.f('ck_payment_transactions_reconciliation_status_valid')),
    sa.CheckConstraint("source_mode <> 'mock' OR confirmation_source = 'none'", name=op.f('ck_payment_transactions_mock_never_confirmed')),
    sa.CheckConstraint("source_mode IN ('mock', 'file_import', 'live')", name=op.f('ck_payment_transactions_source_mode_valid')),
    sa.CheckConstraint("status <> 'success' OR confirmation_source <> 'none'", name=op.f('ck_payment_transactions_success_needs_confirmation')),
    sa.CheckConstraint("status IN ('created', 'submitted', 'processing', 'success', 'failed', 'returned', 'reversed')", name=op.f('ck_payment_transactions_status_valid')),
    sa.CheckConstraint('amount_paise > 0', name=op.f('ck_payment_transactions_amount_positive')),
    sa.CheckConstraint('approved_amount_paise >= 0', name=op.f('ck_payment_transactions_approved_amount_paise_non_negative')),
    sa.CheckConstraint('submitted_amount_paise >= 0', name=op.f('ck_payment_transactions_submitted_amount_paise_non_negative')),
    sa.ForeignKeyConstraint(['batch_id'], ['payment_batches.id'], name=op.f('fk_payment_transactions_batch_id_payment_batches')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_payment_transactions_claim_id_claims')),
    sa.ForeignKeyConstraint(['confirmed_by_user_id'], ['users.id'], name=op.f('fk_payment_transactions_confirmed_by_user_id_users')),
    sa.ForeignKeyConstraint(['reverses_transaction_id'], ['payment_transactions.id'], name=op.f('fk_payment_transactions_reverses_transaction_id_payment_transactions')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_payment_transactions_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_payment_transactions')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_payment_transactions_idempotency_key')),
    sa.UniqueConstraint('source_mode', 'transaction_reference', name=op.f('uq_payment_transactions_source_mode_transaction_reference'))
    )
    op.create_index(op.f('ix_payment_transactions_batch_id'), 'payment_transactions', ['batch_id'], unique=False)
    op.create_index('ix_payment_transactions_claim_status', 'payment_transactions', ['claim_id', 'status'], unique=False)
    op.create_index(op.f('ix_payment_transactions_worker_id'), 'payment_transactions', ['worker_id'], unique=False)
    op.create_table('payment_status_events',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('transaction_id', sa.Uuid(), nullable=True),
    sa.Column('batch_id', sa.Uuid(), nullable=True),
    sa.Column('claim_id', sa.Uuid(), nullable=True),
    sa.Column('event_type', sa.String(length=24), nullable=False),
    sa.Column('source', sa.String(length=60), nullable=False),
    sa.Column('source_mode', sa.String(length=12), nullable=False),
    sa.Column('is_authoritative', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('attested_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('external_event_id', sa.String(length=160), nullable=True),
    sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('recorded_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('failure_code', sa.String(length=60), nullable=True),
    sa.Column('failure_reason', sa.Text(), nullable=True),
    sa.Column('payload', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('integration_log_id', sa.Uuid(), nullable=True),
    sa.CheckConstraint("NOT is_authoritative OR source_mode <> 'file_import' OR attested_by_user_id IS NOT NULL", name=op.f('ck_payment_status_events_file_import_needs_attester')),
    sa.CheckConstraint("event_type IN ('batch_created', 'sent_to_fams', 'fams_accepted', 'fams_rejected', 'sent_to_pfms', 'pfms_accepted', 'pfms_rejected', 'payment_processing', 'bank_success', 'bank_failure', 'payment_returned', 'payment_reversed')", name=op.f('ck_payment_status_events_event_type_valid')),
    sa.CheckConstraint("source_mode <> 'mock' OR NOT is_authoritative", name=op.f('ck_payment_status_events_mock_not_authoritative')),
    sa.CheckConstraint("source_mode IN ('mock', 'file_import', 'live')", name=op.f('ck_payment_status_events_source_mode_valid')),
    sa.CheckConstraint('transaction_id IS NOT NULL OR batch_id IS NOT NULL OR claim_id IS NOT NULL', name=op.f('ck_payment_status_events_has_subject')),
    sa.ForeignKeyConstraint(['attested_by_user_id'], ['users.id'], name=op.f('fk_payment_status_events_attested_by_user_id_users')),
    sa.ForeignKeyConstraint(['batch_id'], ['payment_batches.id'], name=op.f('fk_payment_status_events_batch_id_payment_batches')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_payment_status_events_claim_id_claims')),
    sa.ForeignKeyConstraint(['integration_log_id'], ['integration_logs.id'], name=op.f('fk_payment_status_events_integration_log_id_integration_logs')),
    sa.ForeignKeyConstraint(['transaction_id'], ['payment_transactions.id'], name=op.f('fk_payment_status_events_transaction_id_payment_transactions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_payment_status_events')),
    sa.UniqueConstraint('source', 'external_event_id', name=op.f('uq_payment_status_events_source_external_event_id'))
    )
    op.create_index(op.f('ix_payment_status_events_batch_id'), 'payment_status_events', ['batch_id'], unique=False)
    op.create_index(op.f('ix_payment_status_events_claim_id'), 'payment_status_events', ['claim_id'], unique=False)
    op.create_index('ix_payment_status_events_transaction', 'payment_status_events', ['transaction_id', 'recorded_at'], unique=False)
    op.create_table('reconciliation_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('batch_id', sa.Uuid(), nullable=True),
    sa.Column('transaction_id', sa.Uuid(), nullable=True),
    sa.Column('claim_id', sa.Uuid(), nullable=True),
    sa.Column('expected_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('observed_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('difference_paise', sa.BigInteger(), nullable=True),
    sa.Column('status', sa.String(length=20), server_default='pending', nullable=False),
    sa.Column('source', sa.String(length=60), nullable=False),
    sa.Column('source_reference', sa.String(length=255), nullable=True),
    sa.Column('reconciled_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('reconciled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('integration_log_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'matched', 'amount_mismatch', 'missing_in_source', 'missing_internal', 'resolved')", name=op.f('ck_reconciliation_records_status_valid')),
    sa.CheckConstraint('batch_id IS NOT NULL OR transaction_id IS NOT NULL OR claim_id IS NOT NULL', name=op.f('ck_reconciliation_records_has_subject')),
    sa.CheckConstraint('expected_amount_paise >= 0', name=op.f('ck_reconciliation_records_expected_amount_paise_non_negative')),
    sa.CheckConstraint('observed_amount_paise >= 0', name=op.f('ck_reconciliation_records_observed_amount_paise_non_negative')),
    sa.ForeignKeyConstraint(['batch_id'], ['payment_batches.id'], name=op.f('fk_reconciliation_records_batch_id_payment_batches')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_reconciliation_records_claim_id_claims')),
    sa.ForeignKeyConstraint(['integration_log_id'], ['integration_logs.id'], name=op.f('fk_reconciliation_records_integration_log_id_integration_logs')),
    sa.ForeignKeyConstraint(['reconciled_by_user_id'], ['users.id'], name=op.f('fk_reconciliation_records_reconciled_by_user_id_users')),
    sa.ForeignKeyConstraint(['transaction_id'], ['payment_transactions.id'], name=op.f('fk_reconciliation_records_transaction_id_payment_transactions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_reconciliation_records'))
    )
    op.create_index(op.f('ix_reconciliation_records_batch_id'), 'reconciliation_records', ['batch_id'], unique=False)
    op.create_index(op.f('ix_reconciliation_records_claim_id'), 'reconciliation_records', ['claim_id'], unique=False)
    op.create_index('ix_reconciliation_records_status', 'reconciliation_records', ['status'], unique=False)
    op.create_index(op.f('ix_reconciliation_records_transaction_id'), 'reconciliation_records', ['transaction_id'], unique=False)

    _append_only("payment_status_events")


def downgrade() -> None:

    _drop_append_only("payment_status_events")
    op.drop_index(op.f('ix_reconciliation_records_transaction_id'), table_name='reconciliation_records')
    op.drop_index('ix_reconciliation_records_status', table_name='reconciliation_records')
    op.drop_index(op.f('ix_reconciliation_records_claim_id'), table_name='reconciliation_records')
    op.drop_index(op.f('ix_reconciliation_records_batch_id'), table_name='reconciliation_records')
    op.drop_table('reconciliation_records')
    op.drop_index('ix_payment_status_events_transaction', table_name='payment_status_events')
    op.drop_index(op.f('ix_payment_status_events_claim_id'), table_name='payment_status_events')
    op.drop_index(op.f('ix_payment_status_events_batch_id'), table_name='payment_status_events')
    op.drop_table('payment_status_events')
    op.drop_index(op.f('ix_payment_transactions_worker_id'), table_name='payment_transactions')
    op.drop_index('ix_payment_transactions_claim_status', table_name='payment_transactions')
    op.drop_index(op.f('ix_payment_transactions_batch_id'), table_name='payment_transactions')
    op.drop_table('payment_transactions')
    op.drop_index(op.f('ix_payment_batches_state_code'), table_name='payment_batches')
    op.drop_table('payment_batches')
    op.drop_index('ix_integration_logs_status', table_name='integration_logs')
    op.drop_index(op.f('ix_integration_logs_source_checksum'), table_name='integration_logs')
    op.drop_index('ix_integration_logs_connector_started', table_name='integration_logs')
    op.drop_table('integration_logs')
