"""Grievances and their append-only event history

Revision ID: 0006
Revises: 0005
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006"
down_revision: Union[str, None] = '0005'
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
    op.create_table('grievances',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('grievance_number', sa.String(length=40), nullable=False),
    sa.Column('worker_id', sa.Uuid(), nullable=False),
    sa.Column('claim_id', sa.Uuid(), nullable=True),
    sa.Column('payment_transaction_id', sa.Uuid(), nullable=True),
    sa.Column('category', sa.String(length=24), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='open', nullable=False),
    sa.Column('channel', sa.String(length=16), nullable=False),
    sa.Column('language', sa.String(length=16), nullable=True),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('legacy_complaint_id', sa.String(length=120), nullable=True),
    sa.Column('legacy_receipt_id', sa.String(length=120), nullable=True),
    sa.Column('assigned_to_user_id', sa.Uuid(), nullable=True),
    sa.Column('assigned_role', sa.String(length=32), nullable=True),
    sa.Column('priority', sa.String(length=8), server_default='normal', nullable=False),
    sa.Column('due_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('escalation_level', sa.Integer(), server_default='0', nullable=False),
    sa.Column('resolution_summary', sa.Text(), nullable=True),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('feedback_rating', sa.SmallInteger(), nullable=True),
    sa.Column('feedback_comment', sa.Text(), nullable=True),
    sa.Column('idempotency_key', sa.String(length=120), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("assigned_role IN ('asha', 'anm', 'bcpm', 'moic', 'bam', 'district_officer', 'state_officer', 'admin')", name=op.f('ck_grievances_assigned_role_valid')),
    sa.CheckConstraint("category IN ('missing_payment', 'partial_payment', 'rejected_claim', 'incorrect_worker_info', 'bank_validation', 'delayed_approval', 'other')", name=op.f('ck_grievances_category_valid')),
    sa.CheckConstraint("channel IN ('whatsapp_voice', 'whatsapp_text', 'web', 'officer_entry', 'import')", name=op.f('ck_grievances_channel_valid')),
    sa.CheckConstraint("priority IN ('low', 'normal', 'high')", name=op.f('ck_grievances_priority_valid')),
    sa.CheckConstraint("status <> 'resolved' OR (resolved_at IS NOT NULL AND resolution_summary IS NOT NULL)", name=op.f('ck_grievances_resolved_needs_summary')),
    sa.CheckConstraint("status IN ('draft', 'open', 'assigned', 'in_review', 'escalated', 'resolved', 'closed', 'reopened')", name=op.f('ck_grievances_status_valid')),
    sa.CheckConstraint('escalation_level >= 0', name=op.f('ck_grievances_escalation_non_negative')),
    sa.CheckConstraint('feedback_rating IS NULL OR feedback_rating BETWEEN 1 AND 5', name=op.f('ck_grievances_feedback_rating_valid')),
    sa.ForeignKeyConstraint(['assigned_to_user_id'], ['users.id'], name=op.f('fk_grievances_assigned_to_user_id_users')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_grievances_claim_id_claims')),
    sa.ForeignKeyConstraint(['payment_transaction_id'], ['payment_transactions.id'], name=op.f('fk_grievances_payment_transaction_id_payment_transactions')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_grievances_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_grievances')),
    sa.UniqueConstraint('grievance_number', name=op.f('uq_grievances_grievance_number')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_grievances_idempotency_key')),
    sa.UniqueConstraint('legacy_complaint_id', name=op.f('uq_grievances_legacy_complaint_id'))
    )
    op.create_index(op.f('ix_grievances_assigned_to_user_id'), 'grievances', ['assigned_to_user_id'], unique=False)
    op.create_index(op.f('ix_grievances_claim_id'), 'grievances', ['claim_id'], unique=False)
    op.create_index(op.f('ix_grievances_legacy_receipt_id'), 'grievances', ['legacy_receipt_id'], unique=False)
    op.create_index('ix_grievances_status_due', 'grievances', ['status', 'due_at'], unique=False)
    op.create_index('ix_grievances_worker_created', 'grievances', ['worker_id', 'created_at'], unique=False)
    op.create_table('grievance_events',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('grievance_id', sa.Uuid(), nullable=False),
    sa.Column('event_type', sa.String(length=16), nullable=False),
    sa.Column('actor_user_id', sa.Uuid(), nullable=True),
    sa.Column('actor_role', sa.String(length=32), nullable=True),
    sa.Column('from_status', sa.String(length=12), nullable=True),
    sa.Column('to_status', sa.String(length=12), nullable=True),
    sa.Column('comment', sa.Text(), nullable=True),
    sa.Column('audit_event_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("actor_role IN ('asha', 'anm', 'bcpm', 'moic', 'bam', 'district_officer', 'state_officer', 'admin')", name=op.f('ck_grievance_events_actor_role_valid')),
    sa.CheckConstraint("event_type <> 'comment' OR comment IS NOT NULL", name=op.f('ck_grievance_events_comment_has_text')),
    sa.CheckConstraint("event_type IN ('created', 'assigned', 'comment', 'status_change', 'escalated', 'resolved', 'closed', 'reopened', 'feedback')", name=op.f('ck_grievance_events_event_type_valid')),
    sa.CheckConstraint("from_status IN ('draft', 'open', 'assigned', 'in_review', 'escalated', 'resolved', 'closed', 'reopened')", name=op.f('ck_grievance_events_from_status_valid')),
    sa.CheckConstraint("to_status IN ('draft', 'open', 'assigned', 'in_review', 'escalated', 'resolved', 'closed', 'reopened')", name=op.f('ck_grievance_events_to_status_valid')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_grievance_events_actor_user_id_users')),
    sa.ForeignKeyConstraint(['audit_event_id'], ['audit_events.id'], name=op.f('fk_grievance_events_audit_event_id_audit_events')),
    sa.ForeignKeyConstraint(['grievance_id'], ['grievances.id'], name=op.f('fk_grievance_events_grievance_id_grievances')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_grievance_events'))
    )
    op.create_index('ix_grievance_events_grievance_created', 'grievance_events', ['grievance_id', 'created_at'], unique=False)

    _append_only("grievance_events")


def downgrade() -> None:

    _drop_append_only("grievance_events")
    op.drop_index('ix_grievance_events_grievance_created', table_name='grievance_events')
    op.drop_table('grievance_events')
    op.drop_index('ix_grievances_worker_created', table_name='grievances')
    op.drop_index('ix_grievances_status_due', table_name='grievances')
    op.drop_index(op.f('ix_grievances_legacy_receipt_id'), table_name='grievances')
    op.drop_index(op.f('ix_grievances_claim_id'), table_name='grievances')
    op.drop_index(op.f('ix_grievances_assigned_to_user_id'), table_name='grievances')
    op.drop_table('grievances')
