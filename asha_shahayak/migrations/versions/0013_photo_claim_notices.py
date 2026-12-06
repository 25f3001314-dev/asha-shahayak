"""Ordered WhatsApp status-notice outbox for photo claims.

Revision ID: 0013
Revises: 0012
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0013"
down_revision: Union[str, None] = "0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "photo_claim_notices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("intake_id", sa.Uuid(), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("sequence > 0", name="ck_photo_claim_notices_sequence_positive"),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.id"], name="fk_photo_claim_notices_claim_id_claims"),
        sa.ForeignKeyConstraint(["intake_id"], ["photo_intakes.id"], name="fk_photo_claim_notices_intake_id_photo_intakes"),
        sa.ForeignKeyConstraint(["worker_id"], ["workers.id"], name="fk_photo_claim_notices_worker_id_workers"),
        sa.PrimaryKeyConstraint("id", name="pk_photo_claim_notices"),
        sa.UniqueConstraint("worker_id", "sequence", name="uq_photo_claim_notice_sequence"),
    )
    op.create_index(
        "ix_photo_claim_notices_delivery",
        "photo_claim_notices",
        ["worker_id", "delivered_at", "sequence"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_photo_claim_notices_delivery", table_name="photo_claim_notices")
    op.drop_table("photo_claim_notices")
