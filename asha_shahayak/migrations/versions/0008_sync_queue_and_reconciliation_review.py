"""Government integration: event details, sync job queue, dead letters, reconciliation review

Revision ID: 0008
Revises: 0007
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_APPEND_ONLY = ['payment_event_details']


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
    op.create_table('sync_jobs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_id', sa.Uuid(), nullable=False),
    sa.Column('job_type', sa.String(length=24), nullable=False),
    sa.Column('stream', sa.String(length=40), nullable=False),
    sa.Column('status', sa.String(length=10), server_default='queued', nullable=False),
    sa.Column('attempt', sa.Integer(), server_default='0', nullable=False),
    sa.Column('max_attempts', sa.Integer(), server_default='5', nullable=False),
    sa.Column('run_after', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('locked_by', sa.String(length=80), nullable=True),
    sa.Column('locked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('params', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('last_error', sa.String(length=240), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed', 'dead')", name=op.f('ck_sync_jobs_status_valid')),
    sa.CheckConstraint('attempt >= 0 AND max_attempts >= 1', name=op.f('ck_sync_jobs_attempts_valid')),
    sa.ForeignKeyConstraint(['connector_id'], ['integration_connectors.id'], name=op.f('fk_sync_jobs_connector_id_integration_connectors')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sync_jobs'))
    )
    op.create_index('ix_sync_jobs_due', 'sync_jobs', ['status', 'run_after'], unique=False)
    op.create_index(op.f('ix_sync_jobs_state_code'), 'sync_jobs', ['state_code'], unique=False)
    op.create_table('dead_letter_items',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('connector_id', sa.Uuid(), nullable=False),
    sa.Column('sync_job_id', sa.Uuid(), nullable=True),
    sa.Column('sync_run_id', sa.Uuid(), nullable=True),
    sa.Column('item_key', sa.String(length=160), nullable=False),
    sa.Column('reason_code', sa.String(length=60), nullable=False),
    sa.Column('reason', sa.String(length=240), nullable=False),
    sa.Column('encrypted_payload', sa.LargeBinary(), nullable=True),
    sa.Column('payload_hash', sa.String(length=64), nullable=True),
    sa.Column('status', sa.String(length=10), server_default='open', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('resolved_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('resolution_reason', sa.String(length=240), nullable=True),
    sa.CheckConstraint("status = 'open' OR (resolved_by_user_id IS NOT NULL AND resolution_reason IS NOT NULL)", name=op.f('ck_dead_letter_items_resolution_recorded')),
    sa.CheckConstraint("status IN ('open', 'replayed', 'discarded')", name=op.f('ck_dead_letter_items_status_valid')),
    sa.ForeignKeyConstraint(['connector_id'], ['integration_connectors.id'], name=op.f('fk_dead_letter_items_connector_id_integration_connectors')),
    sa.ForeignKeyConstraint(['resolved_by_user_id'], ['users.id'], name=op.f('fk_dead_letter_items_resolved_by_user_id_users')),
    sa.ForeignKeyConstraint(['sync_job_id'], ['sync_jobs.id'], name=op.f('fk_dead_letter_items_sync_job_id_sync_jobs')),
    sa.ForeignKeyConstraint(['sync_run_id'], ['connector_sync_runs.id'], name=op.f('fk_dead_letter_items_sync_run_id_connector_sync_runs')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_dead_letter_items'))
    )
    op.create_index('ix_dead_letter_items_state', 'dead_letter_items', ['state_code', 'status'], unique=False)
    op.create_index(op.f('ix_dead_letter_items_state_code'), 'dead_letter_items', ['state_code'], unique=False)
    op.create_table('payment_event_details',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('ledger_event_id', sa.Uuid(), nullable=False),
    sa.Column('amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('asha_id', sa.String(length=40), nullable=True),
    sa.Column('external_claim_ref', sa.String(length=160), nullable=True),
    sa.Column('external_transaction_id', sa.String(length=160), nullable=True),
    sa.Column('pfms_reference', sa.String(length=160), nullable=True),
    sa.Column('batch_reference', sa.String(length=160), nullable=True),
    sa.Column('period_year', sa.Integer(), nullable=True),
    sa.Column('period_month', sa.Integer(), nullable=True),
    sa.Column('transaction_date', sa.Date(), nullable=True),
    sa.CheckConstraint('amount_paise IS NULL OR amount_paise >= 0', name=op.f('ck_payment_event_details_amount_non_negative')),
    sa.ForeignKeyConstraint(['ledger_event_id'], ['payment_event_ledger.id'], name=op.f('fk_payment_event_details_ledger_event_id_payment_event_ledger')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_payment_event_details')),
    sa.UniqueConstraint('ledger_event_id', name=op.f('uq_payment_event_details_ledger_event_id'))
    )
    op.create_index('ix_payment_event_details_claim_ref', 'payment_event_details', ['state_code', 'external_claim_ref'], unique=False)
    op.create_index(op.f('ix_payment_event_details_state_code'), 'payment_event_details', ['state_code'], unique=False)
    op.create_index('ix_payment_event_details_txn', 'payment_event_details', ['state_code', 'external_transaction_id'], unique=False)
    op.create_table('reconciliation_review_items',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('reconciliation_record_id', sa.Uuid(), nullable=False),
    sa.Column('ledger_event_id', sa.Uuid(), nullable=False),
    sa.Column('reason_code', sa.String(length=40), nullable=False),
    sa.Column('candidates', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('status', sa.String(length=10), server_default='open', nullable=False),
    sa.Column('decision', sa.String(length=16), nullable=True),
    sa.Column('decision_reason', sa.String(length=240), nullable=True),
    sa.Column('decided_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status = 'open' OR (decided_by_user_id IS NOT NULL AND decision_reason IS NOT NULL AND decided_at IS NOT NULL)", name=op.f('ck_reconciliation_review_items_decision_recorded')),
    sa.CheckConstraint("status IN ('open', 'resolved', 'dismissed')", name=op.f('ck_reconciliation_review_items_status_valid')),
    sa.ForeignKeyConstraint(['decided_by_user_id'], ['users.id'], name=op.f('fk_reconciliation_review_items_decided_by_user_id_users')),
    sa.ForeignKeyConstraint(['ledger_event_id'], ['payment_event_ledger.id'], name=op.f('fk_reconciliation_review_items_ledger_event_id_payment_event_ledger')),
    sa.ForeignKeyConstraint(['reconciliation_record_id'], ['payment_reconciliation_records.id'], name=op.f('fk_reconciliation_review_items_reconciliation_record_id_payment_reconciliation_records')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_reconciliation_review_items')),
    sa.UniqueConstraint('ledger_event_id', name=op.f('uq_reconciliation_review_items_ledger_event_id'))
    )
    op.create_index('ix_reconciliation_review_items_state', 'reconciliation_review_items', ['state_code', 'status'], unique=False)
    op.create_index(op.f('ix_reconciliation_review_items_state_code'), 'reconciliation_review_items', ['state_code'], unique=False)
    for table in _APPEND_ONLY:
        _append_only(table)


def downgrade() -> None:
    for table in reversed(_APPEND_ONLY):
        _drop_append_only(table)
    op.drop_index(op.f('ix_reconciliation_review_items_state_code'), table_name='reconciliation_review_items')
    op.drop_index('ix_reconciliation_review_items_state', table_name='reconciliation_review_items')
    op.drop_table('reconciliation_review_items')
    op.drop_index('ix_payment_event_details_txn', table_name='payment_event_details')
    op.drop_index(op.f('ix_payment_event_details_state_code'), table_name='payment_event_details')
    op.drop_index('ix_payment_event_details_claim_ref', table_name='payment_event_details')
    op.drop_table('payment_event_details')
    op.drop_index(op.f('ix_dead_letter_items_state_code'), table_name='dead_letter_items')
    op.drop_index('ix_dead_letter_items_state', table_name='dead_letter_items')
    op.drop_table('dead_letter_items')
    op.drop_index(op.f('ix_sync_jobs_state_code'), table_name='sync_jobs')
    op.drop_index('ix_sync_jobs_due', table_name='sync_jobs')
    op.drop_table('sync_jobs')
