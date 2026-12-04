"""Incentive heads, approved mappings, versioned rate cards

Revision ID: 0003
Revises: 0002
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003"
down_revision: Union[str, None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FROZEN_COLUMNS = (
    "incentive_head_id", "version_no", "rate_amount_paise", "rate_type",
    "effective_from", "source_type", "source_ref", "approved_by_user_id", "approved_at",
)
_MESSAGE = "rate_card_versions are immutable after activation"


def upgrade() -> None:
    op.create_table('incentive_heads',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('scheme_code', sa.String(length=64), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.true(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_incentive_heads')),
    sa.UniqueConstraint('state_code', 'code', name=op.f('uq_incentive_heads_state_code_code'))
    )
    op.create_table('activity_head_mappings',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('incentive_head_id', sa.Uuid(), nullable=False),
    sa.Column('activity_type', sa.String(length=32), nullable=False),
    sa.Column('authority_ref', sa.String(length=255), nullable=False),
    sa.Column('effective_from', sa.Date(), nullable=False),
    sa.Column('effective_to', sa.Date(), nullable=True),
    sa.Column('status', sa.String(length=12), server_default='draft', nullable=False),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('approved_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("activity_type IN ('maternal_health', 'antenatal_care', 'institutional_delivery', 'postnatal_care', 'child_health', 'immunization', 'family_planning', 'community_health', 'national_programme', 'other_approved')", name=op.f('ck_activity_head_mappings_activity_type_valid')),
    sa.CheckConstraint("status = 'draft' OR (approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)", name=op.f('ck_activity_head_mappings_active_needs_approval')),
    sa.CheckConstraint("status IN ('draft', 'active', 'retired')", name=op.f('ck_activity_head_mappings_status_valid')),
    sa.CheckConstraint('effective_to IS NULL OR effective_to >= effective_from', name=op.f('ck_activity_head_mappings_dates_ordered')),
    sa.ForeignKeyConstraint(['approved_by_user_id'], ['users.id'], name=op.f('fk_activity_head_mappings_approved_by_user_id_users')),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_activity_head_mappings_created_by_user_id_users')),
    sa.ForeignKeyConstraint(['incentive_head_id'], ['incentive_heads.id'], name=op.f('fk_activity_head_mappings_incentive_head_id_incentive_heads')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_activity_head_mappings')),
    sa.UniqueConstraint('incentive_head_id', 'activity_type', 'effective_from', name=op.f('uq_activity_head_mappings_incentive_head_id_activity_type_effective_from'))
    )
    op.create_index(op.f('ix_activity_head_mappings_incentive_head_id'), 'activity_head_mappings', ['incentive_head_id'], unique=False)
    op.create_table('rate_card_versions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('incentive_head_id', sa.Uuid(), nullable=False),
    sa.Column('version_no', sa.Integer(), nullable=False),
    sa.Column('rate_amount_paise', sa.BigInteger(), nullable=False),
    sa.Column('rate_type', sa.String(length=16), nullable=False),
    sa.Column('effective_from', sa.Date(), nullable=False),
    sa.Column('effective_to', sa.Date(), nullable=True),
    sa.Column('source_type', sa.String(length=20), nullable=False),
    sa.Column('source_ref', sa.String(length=255), nullable=True),
    sa.Column('status', sa.String(length=12), server_default='draft', nullable=False),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('approved_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("rate_type IN ('per_unit', 'per_visit', 'flat_monthly')", name=op.f('ck_rate_card_versions_rate_type_valid')),
    sa.CheckConstraint("source_type <> 'official' OR source_ref IS NOT NULL", name=op.f('ck_rate_card_versions_official_needs_source_ref')),
    sa.CheckConstraint("source_type IN ('official', 'sample_only', 'admin_configured')", name=op.f('ck_rate_card_versions_source_type_valid')),
    sa.CheckConstraint("status = 'draft' OR (approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)", name=op.f('ck_rate_card_versions_active_needs_approval')),
    sa.CheckConstraint("status IN ('draft', 'active', 'retired')", name=op.f('ck_rate_card_versions_status_valid')),
    sa.CheckConstraint('effective_to IS NULL OR effective_to >= effective_from', name=op.f('ck_rate_card_versions_dates_ordered')),
    sa.CheckConstraint('rate_amount_paise >= 0', name=op.f('ck_rate_card_versions_rate_amount_paise_non_negative')),
    sa.CheckConstraint('version_no >= 1', name=op.f('ck_rate_card_versions_version_positive')),
    sa.ForeignKeyConstraint(['approved_by_user_id'], ['users.id'], name=op.f('fk_rate_card_versions_approved_by_user_id_users')),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_rate_card_versions_created_by_user_id_users')),
    sa.ForeignKeyConstraint(['incentive_head_id'], ['incentive_heads.id'], name=op.f('fk_rate_card_versions_incentive_head_id_incentive_heads')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rate_card_versions')),
    sa.UniqueConstraint('incentive_head_id', 'version_no', name=op.f('uq_rate_card_versions_incentive_head_id_version_no'))
    )
    op.create_index(op.f('ix_rate_card_versions_incentive_head_id'), 'rate_card_versions', ['incentive_head_id'], unique=False)

    if op.get_bind().dialect.name == "postgresql":
        changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in _FROZEN_COLUMNS)
        op.execute(
            "CREATE FUNCTION asha_rate_card_guard() RETURNS trigger AS $$ BEGIN "
            "IF TG_OP = 'DELETE' THEN "
            f"IF OLD.status <> 'draft' THEN RAISE EXCEPTION '{_MESSAGE}' "
            "USING ERRCODE = 'integrity_constraint_violation'; END IF; RETURN OLD; END IF; "
            f"IF OLD.status <> 'draft' AND (NEW.status = 'draft' OR {changed}) THEN "
            f"RAISE EXCEPTION '{_MESSAGE}' USING ERRCODE = 'integrity_constraint_violation'; "
            "END IF; RETURN NEW; END; $$ LANGUAGE plpgsql"
        )
        op.execute(
            "CREATE TRIGGER rate_card_versions_guard BEFORE UPDATE OR DELETE "
            "ON rate_card_versions FOR EACH ROW EXECUTE FUNCTION asha_rate_card_guard()"
        )
    else:
        changed = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in _FROZEN_COLUMNS)
        op.execute(
            "CREATE TRIGGER rate_card_versions_no_update BEFORE UPDATE ON rate_card_versions "
            f"WHEN OLD.status <> 'draft' AND (NEW.status = 'draft' OR {changed}) "
            f"BEGIN SELECT RAISE(ABORT, '{_MESSAGE}'); END"
        )
        op.execute(
            "CREATE TRIGGER rate_card_versions_no_delete BEFORE DELETE ON rate_card_versions "
            f"WHEN OLD.status <> 'draft' BEGIN SELECT RAISE(ABORT, '{_MESSAGE}'); END"
        )


def downgrade() -> None:

    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS rate_card_versions_guard ON rate_card_versions")
        op.execute("DROP FUNCTION IF EXISTS asha_rate_card_guard()")
    else:
        op.execute("DROP TRIGGER IF EXISTS rate_card_versions_no_update")
        op.execute("DROP TRIGGER IF EXISTS rate_card_versions_no_delete")
    op.drop_index(op.f('ix_rate_card_versions_incentive_head_id'), table_name='rate_card_versions')
    op.drop_table('rate_card_versions')
    op.drop_index(op.f('ix_activity_head_mappings_incentive_head_id'), table_name='activity_head_mappings')
    op.drop_table('activity_head_mappings')
    op.drop_table('incentive_heads')
