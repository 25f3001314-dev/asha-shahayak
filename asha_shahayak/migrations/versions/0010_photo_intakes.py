"""Encrypted WhatsApp photo intake metadata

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
    op.create_table(
        "photo_intakes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("external_message_id", sa.String(length=255), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=True),
        sa.Column("mime_type", sa.String(length=80), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("document_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("extraction_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('received', 'processing', 'incomplete', 'review', "
            "'confirmation_pending', 'cancelled', 'claim_created', 'failed')",
            name="ck_photo_intakes_status_valid",
        ),
        sa.CheckConstraint("byte_size > 0", name="ck_photo_intakes_byte_size_positive"),
        sa.ForeignKeyConstraint(
            ["claim_id"], ["claims.id"], name="fk_photo_intakes_claim_id_claims"
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"], ["workers.id"], name="fk_photo_intakes_worker_id_workers"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_photo_intakes"),
        sa.UniqueConstraint("external_message_id", name="uq_photo_intakes_message"),
    )
    op.create_index(
        "ix_photo_intakes_worker_status", "photo_intakes", ["worker_id", "status"], unique=False
    )
    op.create_index("ix_photo_intakes_expires_at", "photo_intakes", ["expires_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_photo_intakes_expires_at", table_name="photo_intakes")
    op.drop_index("ix_photo_intakes_worker_status", table_name="photo_intakes")
    op.drop_table("photo_intakes")
