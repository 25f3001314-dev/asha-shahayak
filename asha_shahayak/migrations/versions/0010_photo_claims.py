"""Photo claims: stored form photos and the form activity alias table

Revision ID: 0010
Revises: 0009
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0010"
down_revision: Union[str, None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('form_activity_aliases',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('alias', sa.String(length=120), nullable=False),
    sa.Column('serial', sa.String(length=8), nullable=False),
    sa.Column('source_type', sa.String(length=20), server_default='admin_configured', nullable=False),
    sa.Column('status', sa.String(length=12), server_default='draft', nullable=False),
    sa.Column('approved_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("source_type IN ('admin_configured')", name=op.f('ck_form_activity_aliases_source_type_valid')),
    sa.CheckConstraint("status = 'draft' OR (approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)", name=op.f('ck_form_activity_aliases_active_needs_approval')),
    sa.CheckConstraint("status IN ('draft', 'active', 'retired')", name=op.f('ck_form_activity_aliases_status_valid')),
    sa.ForeignKeyConstraint(['approved_by_user_id'], ['users.id'], name=op.f('fk_form_activity_aliases_approved_by_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_form_activity_aliases')),
    sa.UniqueConstraint('alias', 'serial', name=op.f('uq_form_activity_aliases_alias_serial'))
    )
    op.create_index(op.f('ix_form_activity_aliases_alias'), 'form_activity_aliases', ['alias'], unique=False)
    op.create_table('photo_claim_submissions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('channel', sa.String(length=16), nullable=False),
    sa.Column('message_id', sa.String(length=128), nullable=False),
    sa.Column('confirm_message_id', sa.String(length=128), nullable=True),
    sa.Column('worker_id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.String(length=24), server_default='received', nullable=False),
    sa.Column('verdict', sa.String(length=12), nullable=True),
    sa.Column('period_year', sa.Integer(), nullable=True),
    sa.Column('period_month', sa.Integer(), nullable=True),
    sa.Column('reader', sa.String(length=16), nullable=True),
    sa.Column('rate_basis', sa.String(length=16), nullable=True),
    sa.Column('media_type', sa.String(length=32), nullable=False),
    sa.Column('photo_sha256', sa.String(length=64), nullable=False),
    sa.Column('encrypted_photo', sa.LargeBinary(), nullable=True),
    sa.Column('encrypted_result', sa.LargeBinary(), nullable=True),
    sa.Column('claim_id', sa.Uuid(), nullable=True),
    sa.Column('retain_until', sa.DateTime(timezone=True), nullable=False),
    sa.Column('purged_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("channel IN ('whatsapp', 'demo-bot')", name=op.f('ck_photo_claim_submissions_channel_valid')),
    sa.CheckConstraint("status IN ('received', 'awaiting_confirmation', 'incomplete', 'read_failed', 'declined', 'confirmed', 'failed', 'superseded', 'expired')", name=op.f('ck_photo_claim_submissions_status_valid')),
    sa.CheckConstraint("verdict IS NULL OR verdict IN ('ok', 'review', 'incomplete')", name=op.f('ck_photo_claim_submissions_verdict_valid')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_photo_claim_submissions_claim_id_claims')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_photo_claim_submissions_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_photo_claim_submissions')),
    sa.UniqueConstraint('channel', 'message_id', name=op.f('uq_photo_claim_submissions_channel_message_id'))
    )
    op.create_index(op.f('ix_photo_claim_submissions_claim_id'), 'photo_claim_submissions', ['claim_id'], unique=False)
    op.create_index(op.f('ix_photo_claim_submissions_retain_until'), 'photo_claim_submissions', ['retain_until'], unique=False)
    op.create_index(op.f('ix_photo_claim_submissions_worker_id'), 'photo_claim_submissions', ['worker_id'], unique=False)
    op.create_index('ix_photo_claim_submissions_worker_status', 'photo_claim_submissions', ['worker_id', 'status'], unique=False)


def downgrade() -> None:
    op.drop_table('photo_claim_submissions')
    op.drop_table('form_activity_aliases')
