"""Claims, claim items, verification records, approval history

Revision ID: 0004
Revises: 0003
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: Union[str, None] = '0003'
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
    op.create_table('claims',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('claim_number', sa.String(length=40), nullable=False),
    sa.Column('worker_id', sa.Uuid(), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('period_year', sa.Integer(), nullable=False),
    sa.Column('period_month', sa.Integer(), nullable=False),
    sa.Column('claim_source', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=32), server_default='claim_created', nullable=False),
    sa.Column('status_changed_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('calculated_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('submitted_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('eligible_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('verified_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('approved_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('paid_amount_paise', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('idempotency_key', sa.String(length=120), nullable=True),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("claim_source IN ('asha_submitted', 'voucher_csv', 'connector', 'system_generated')", name=op.f('ck_claims_claim_source_valid')),
    sa.CheckConstraint("status IN ('claim_created', 'submitted', 'anm_verification_pending', 'anm_verified', 'bcpm_entry_pending', 'bcpm_verified', 'moic_approval_pending', 'moic_approved', 'returned_for_correction', 'rejected', 'bam_processing_pending', 'payment_batch_created', 'sent_to_fams', 'fams_accepted', 'sent_to_pfms', 'pfms_accepted', 'payment_processing', 'bank_success', 'bank_failure', 'payment_returned', 'reconciliation_pending', 'reconciled', 'closed')", name=op.f('ck_claims_status_valid')),
    sa.CheckConstraint('approved_amount_paise >= 0', name=op.f('ck_claims_approved_amount_paise_non_negative')),
    sa.CheckConstraint('calculated_amount_paise >= 0', name=op.f('ck_claims_calculated_amount_paise_non_negative')),
    sa.CheckConstraint('eligible_amount_paise >= 0', name=op.f('ck_claims_eligible_amount_paise_non_negative')),
    sa.CheckConstraint('paid_amount_paise >= 0', name=op.f('ck_claims_paid_amount_paise_non_negative')),
    sa.CheckConstraint('period_month BETWEEN 1 AND 12', name=op.f('ck_claims_period_month_valid')),
    sa.CheckConstraint('period_year BETWEEN 2000 AND 2100', name=op.f('ck_claims_period_year_valid')),
    sa.CheckConstraint('submitted_amount_paise >= 0', name=op.f('ck_claims_submitted_amount_paise_non_negative')),
    sa.CheckConstraint('verified_amount_paise >= 0', name=op.f('ck_claims_verified_amount_paise_non_negative')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_claims_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_claims')),
    sa.UniqueConstraint('claim_number', name=op.f('uq_claims_claim_number')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_claims_idempotency_key'))
    )
    op.create_index('ix_claims_state_status', 'claims', ['state_code', 'status'], unique=False)
    op.create_index('ix_claims_worker_period', 'claims', ['worker_id', 'period_year', 'period_month'], unique=False)
    op.create_table('approval_history',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('claim_id', sa.Uuid(), nullable=False),
    sa.Column('workflow_stage', sa.String(length=40), nullable=False),
    sa.Column('approver_user_id', sa.Uuid(), nullable=False),
    sa.Column('approver_role', sa.String(length=32), nullable=False),
    sa.Column('decision', sa.String(length=24), nullable=False),
    sa.Column('previous_status', sa.String(length=32), nullable=False),
    sa.Column('new_status', sa.String(length=32), nullable=False),
    sa.Column('reason', sa.String(length=255), nullable=True),
    sa.Column('remarks', sa.Text(), nullable=True),
    sa.Column('evidence_ref', sa.String(length=255), nullable=True),
    sa.Column('audit_event_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("approver_role IN ('asha', 'anm', 'bcpm', 'moic', 'bam', 'district_officer', 'state_officer', 'admin')", name=op.f('ck_approval_history_approver_role_valid')),
    sa.CheckConstraint("decision IN ('approve', 'reject', 'return_for_correction', 'request_evidence', 'resubmit', 'escalate', 'reopen')", name=op.f('ck_approval_history_decision_valid')),
    sa.CheckConstraint("decision NOT IN ('reject', 'return_for_correction') OR reason IS NOT NULL", name=op.f('ck_approval_history_negative_decision_needs_reason')),
    sa.CheckConstraint("new_status IN ('claim_created', 'submitted', 'anm_verification_pending', 'anm_verified', 'bcpm_entry_pending', 'bcpm_verified', 'moic_approval_pending', 'moic_approved', 'returned_for_correction', 'rejected', 'bam_processing_pending', 'payment_batch_created', 'sent_to_fams', 'fams_accepted', 'sent_to_pfms', 'pfms_accepted', 'payment_processing', 'bank_success', 'bank_failure', 'payment_returned', 'reconciliation_pending', 'reconciled', 'closed')", name=op.f('ck_approval_history_new_status_valid')),
    sa.CheckConstraint("previous_status IN ('claim_created', 'submitted', 'anm_verification_pending', 'anm_verified', 'bcpm_entry_pending', 'bcpm_verified', 'moic_approval_pending', 'moic_approved', 'returned_for_correction', 'rejected', 'bam_processing_pending', 'payment_batch_created', 'sent_to_fams', 'fams_accepted', 'sent_to_pfms', 'pfms_accepted', 'payment_processing', 'bank_success', 'bank_failure', 'payment_returned', 'reconciliation_pending', 'reconciled', 'closed')", name=op.f('ck_approval_history_previous_status_valid')),
    sa.ForeignKeyConstraint(['approver_user_id'], ['users.id'], name=op.f('fk_approval_history_approver_user_id_users')),
    sa.ForeignKeyConstraint(['audit_event_id'], ['audit_events.id'], name=op.f('fk_approval_history_audit_event_id_audit_events')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_approval_history_claim_id_claims')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approval_history'))
    )
    op.create_index('ix_approval_history_claim_created', 'approval_history', ['claim_id', 'created_at'], unique=False)
    op.create_table('claim_items',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('claim_id', sa.Uuid(), nullable=False),
    sa.Column('activity_id', sa.Uuid(), nullable=True),
    sa.Column('incentive_head_id', sa.Uuid(), nullable=False),
    sa.Column('rate_card_version_id', sa.Uuid(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('unit_rate_paise', sa.BigInteger(), nullable=False),
    sa.Column('calculated_amount_paise', sa.BigInteger(), nullable=False),
    sa.Column('eligible_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('verified_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('approved_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('is_official_rate', sa.Boolean(), nullable=False),
    sa.Column('calculation_evidence', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='active', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("CAST(calculation_evidence AS TEXT) NOT IN ('{}', '[]', 'null', '')", name=op.f('ck_claim_items_evidence_not_empty')),
    sa.CheckConstraint("status IN ('active', 'cancelled')", name=op.f('ck_claim_items_status_valid')),
    sa.CheckConstraint('approved_amount_paise >= 0', name=op.f('ck_claim_items_approved_amount_paise_non_negative')),
    sa.CheckConstraint('calculated_amount_paise >= 0', name=op.f('ck_claim_items_calculated_amount_paise_non_negative')),
    sa.CheckConstraint('eligible_amount_paise >= 0', name=op.f('ck_claim_items_eligible_amount_paise_non_negative')),
    sa.CheckConstraint('quantity >= 1', name=op.f('ck_claim_items_quantity_positive')),
    sa.CheckConstraint('unit_rate_paise >= 0', name=op.f('ck_claim_items_unit_rate_paise_non_negative')),
    sa.CheckConstraint('verified_amount_paise >= 0', name=op.f('ck_claim_items_verified_amount_paise_non_negative')),
    sa.ForeignKeyConstraint(['activity_id'], ['activities.id'], name=op.f('fk_claim_items_activity_id_activities')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_claim_items_claim_id_claims')),
    sa.ForeignKeyConstraint(['incentive_head_id'], ['incentive_heads.id'], name=op.f('fk_claim_items_incentive_head_id_incentive_heads')),
    sa.ForeignKeyConstraint(['rate_card_version_id'], ['rate_card_versions.id'], name=op.f('fk_claim_items_rate_card_version_id_rate_card_versions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_claim_items'))
    )
    op.create_index(op.f('ix_claim_items_activity_id'), 'claim_items', ['activity_id'], unique=False)
    op.create_index(op.f('ix_claim_items_claim_id'), 'claim_items', ['claim_id'], unique=False)
    op.create_index('uq_claim_items_active_activity_head', 'claim_items', ['activity_id', 'incentive_head_id'], unique=True, postgresql_where=sa.text("status = 'active' AND activity_id IS NOT NULL"), sqlite_where=sa.text("status = 'active' AND activity_id IS NOT NULL"))
    op.create_table('verification_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('claim_id', sa.Uuid(), nullable=True),
    sa.Column('claim_item_id', sa.Uuid(), nullable=True),
    sa.Column('activity_id', sa.Uuid(), nullable=True),
    sa.Column('verifier_user_id', sa.Uuid(), nullable=False),
    sa.Column('verifier_role', sa.String(length=32), nullable=False),
    sa.Column('verification_type', sa.String(length=24), nullable=False),
    sa.Column('decision', sa.String(length=24), nullable=False),
    sa.Column('verified_amount_paise', sa.BigInteger(), nullable=True),
    sa.Column('evidence_ref', sa.String(length=255), nullable=True),
    sa.Column('remarks', sa.Text(), nullable=True),
    sa.Column('audit_event_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("decision IN ('verified', 'rejected', 'returned', 'evidence_requested')", name=op.f('ck_verification_records_decision_valid')),
    sa.CheckConstraint("verification_type IN ('activity_evidence', 'voucher', 'bank_details', 'amount')", name=op.f('ck_verification_records_verification_type_valid')),
    sa.CheckConstraint("verifier_role IN ('asha', 'anm', 'bcpm', 'moic', 'bam', 'district_officer', 'state_officer', 'admin')", name=op.f('ck_verification_records_verifier_role_valid')),
    sa.CheckConstraint('claim_id IS NOT NULL OR claim_item_id IS NOT NULL OR activity_id IS NOT NULL', name=op.f('ck_verification_records_has_subject')),
    sa.CheckConstraint('verified_amount_paise >= 0', name=op.f('ck_verification_records_verified_amount_paise_non_negative')),
    sa.ForeignKeyConstraint(['activity_id'], ['activities.id'], name=op.f('fk_verification_records_activity_id_activities')),
    sa.ForeignKeyConstraint(['audit_event_id'], ['audit_events.id'], name=op.f('fk_verification_records_audit_event_id_audit_events')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_verification_records_claim_id_claims')),
    sa.ForeignKeyConstraint(['claim_item_id'], ['claim_items.id'], name=op.f('fk_verification_records_claim_item_id_claim_items')),
    sa.ForeignKeyConstraint(['verifier_user_id'], ['users.id'], name=op.f('fk_verification_records_verifier_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_verification_records'))
    )
    op.create_index(op.f('ix_verification_records_activity_id'), 'verification_records', ['activity_id'], unique=False)
    op.create_index(op.f('ix_verification_records_claim_id'), 'verification_records', ['claim_id'], unique=False)
    op.create_index(op.f('ix_verification_records_claim_item_id'), 'verification_records', ['claim_item_id'], unique=False)

    _append_only("verification_records")
    _append_only("approval_history")


def downgrade() -> None:

    _drop_append_only("approval_history")
    _drop_append_only("verification_records")
    op.drop_index(op.f('ix_verification_records_claim_item_id'), table_name='verification_records')
    op.drop_index(op.f('ix_verification_records_claim_id'), table_name='verification_records')
    op.drop_index(op.f('ix_verification_records_activity_id'), table_name='verification_records')
    op.drop_table('verification_records')
    op.drop_index('uq_claim_items_active_activity_head', table_name='claim_items', postgresql_where=sa.text("status = 'active' AND activity_id IS NOT NULL"), sqlite_where=sa.text("status = 'active' AND activity_id IS NOT NULL"))
    op.drop_index(op.f('ix_claim_items_claim_id'), table_name='claim_items')
    op.drop_index(op.f('ix_claim_items_activity_id'), table_name='claim_items')
    op.drop_table('claim_items')
    op.drop_index('ix_approval_history_claim_created', table_name='approval_history')
    op.drop_table('approval_history')
    op.drop_index('ix_claims_worker_period', table_name='claims')
    op.drop_index('ix_claims_state_status', table_name='claims')
    op.drop_table('claims')
