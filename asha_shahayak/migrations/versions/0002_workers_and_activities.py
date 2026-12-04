"""Worker registry and activity registry

Revision ID: 0002
Revises: 0001
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002"
down_revision: Union[str, None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('workers',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('asha_id', sa.String(length=64), nullable=False),
    sa.Column('full_name', sa.String(length=200), nullable=False),
    sa.Column('state_code', sa.String(length=8), nullable=False),
    sa.Column('district_code', sa.String(length=32), nullable=True),
    sa.Column('block_code', sa.String(length=32), nullable=True),
    sa.Column('phc_code', sa.String(length=64), nullable=True),
    sa.Column('subcentre_code', sa.String(length=64), nullable=True),
    sa.Column('village_code', sa.String(length=64), nullable=True),
    sa.Column('assigned_anm_user_id', sa.Uuid(), nullable=True),
    sa.Column('assigned_bcpm_user_id', sa.Uuid(), nullable=True),
    sa.Column('registration_status', sa.String(length=16), server_default='pending', nullable=False),
    sa.Column('mobile_hash', sa.String(length=64), nullable=True),
    sa.Column('mobile_masked', sa.String(length=20), nullable=True),
    sa.Column('bank_verification_status', sa.String(length=16), server_default='unverified', nullable=False),
    sa.Column('bank_verification_ref', sa.String(length=120), nullable=True),
    sa.Column('bank_account_masked', sa.String(length=40), nullable=True),
    sa.Column('bank_verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.true(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("bank_verification_status IN ('unverified', 'pending', 'verified', 'failed')", name=op.f('ck_workers_bank_status_valid')),
    sa.CheckConstraint("registration_status IN ('pending', 'registered', 'suspended', 'deregistered')", name=op.f('ck_workers_registration_status_valid')),
    sa.ForeignKeyConstraint(['assigned_anm_user_id'], ['users.id'], name=op.f('fk_workers_assigned_anm_user_id_users')),
    sa.ForeignKeyConstraint(['assigned_bcpm_user_id'], ['users.id'], name=op.f('fk_workers_assigned_bcpm_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workers')),
    sa.UniqueConstraint('state_code', 'asha_id', name=op.f('uq_workers_state_code_asha_id'))
    )
    op.create_index(op.f('ix_workers_assigned_anm_user_id'), 'workers', ['assigned_anm_user_id'], unique=False)
    op.create_index(op.f('ix_workers_assigned_bcpm_user_id'), 'workers', ['assigned_bcpm_user_id'], unique=False)
    op.create_index('ix_workers_geography', 'workers', ['state_code', 'district_code', 'block_code'], unique=False)
    op.create_index('ix_workers_mobile_hash', 'workers', ['mobile_hash'], unique=False)
    op.create_table('activities',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('worker_id', sa.Uuid(), nullable=False),
    sa.Column('activity_type', sa.String(length=32), nullable=False),
    sa.Column('activity_date', sa.Date(), nullable=False),
    sa.Column('period_year', sa.Integer(), nullable=False),
    sa.Column('period_month', sa.Integer(), nullable=False),
    sa.Column('beneficiary_ref', sa.String(length=120), nullable=True),
    sa.Column('source_system', sa.String(length=24), nullable=False),
    sa.Column('source_priority', sa.Integer(), server_default='100', nullable=False),
    sa.Column('external_ref', sa.String(length=160), nullable=True),
    sa.Column('dedup_key', sa.String(length=64), nullable=False),
    sa.Column('duplicate_of_id', sa.Uuid(), nullable=True),
    sa.Column('verification_status', sa.String(length=16), server_default='unverified', nullable=False),
    sa.Column('evidence_ref', sa.String(length=255), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("activity_type IN ('maternal_health', 'antenatal_care', 'institutional_delivery', 'postnatal_care', 'child_health', 'immunization', 'family_planning', 'community_health', 'national_programme', 'other_approved')", name=op.f('ck_activities_activity_type_valid')),
    sa.CheckConstraint("source_system IN ('official_api', 'official_csv', 'manual_entry', 'external_connector', 'offline_sync')", name=op.f('ck_activities_source_system_valid')),
    sa.CheckConstraint("verification_status IN ('unverified', 'verified', 'rejected', 'needs_evidence')", name=op.f('ck_activities_verification_valid')),
    sa.CheckConstraint('duplicate_of_id IS NULL OR duplicate_of_id <> id', name=op.f('ck_activities_not_own_duplicate')),
    sa.CheckConstraint('period_month BETWEEN 1 AND 12', name=op.f('ck_activities_period_month_valid')),
    sa.CheckConstraint('period_year BETWEEN 2000 AND 2100', name=op.f('ck_activities_period_year_valid')),
    sa.ForeignKeyConstraint(['duplicate_of_id'], ['activities.id'], name=op.f('fk_activities_duplicate_of_id_activities')),
    sa.ForeignKeyConstraint(['worker_id'], ['workers.id'], name=op.f('fk_activities_worker_id_workers')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_activities')),
    sa.UniqueConstraint('source_system', 'external_ref', name=op.f('uq_activities_source_system_external_ref'))
    )
    op.create_index(op.f('ix_activities_duplicate_of_id'), 'activities', ['duplicate_of_id'], unique=False)
    op.create_index('ix_activities_verification_status', 'activities', ['verification_status'], unique=False)
    op.create_index('ix_activities_worker_period', 'activities', ['worker_id', 'period_year', 'period_month'], unique=False)
    op.create_index('uq_activities_dedup_canonical', 'activities', ['dedup_key'], unique=True, postgresql_where=sa.text('duplicate_of_id IS NULL'), sqlite_where=sa.text('duplicate_of_id IS NULL'))


def downgrade() -> None:
    op.drop_index('uq_activities_dedup_canonical', table_name='activities', postgresql_where=sa.text('duplicate_of_id IS NULL'), sqlite_where=sa.text('duplicate_of_id IS NULL'))
    op.drop_index('ix_activities_worker_period', table_name='activities')
    op.drop_index('ix_activities_verification_status', table_name='activities')
    op.drop_index(op.f('ix_activities_duplicate_of_id'), table_name='activities')
    op.drop_table('activities')
    op.drop_index('ix_workers_mobile_hash', table_name='workers')
    op.drop_index('ix_workers_geography', table_name='workers')
    op.drop_index(op.f('ix_workers_assigned_bcpm_user_id'), table_name='workers')
    op.drop_index(op.f('ix_workers_assigned_anm_user_id'), table_name='workers')
    op.drop_table('workers')
