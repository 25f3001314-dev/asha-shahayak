"""Grievance link to the payment event it is about

Revision ID: 0009
Revises: 0008
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0009"
down_revision: Union[str, None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FK = "fk_grievances_ledger_event_id_payment_event_ledger"
_IX = "ix_grievances_ledger_event_id"


def upgrade() -> None:
    if op.get_context().dialect.name == "sqlite":
        # SQLite adds a nullable column with its foreign key in one statement; it cannot ALTER a
        # constraint in later, and a table rebuild would not work in --sql (offline) mode.
        op.execute(f"ALTER TABLE grievances ADD COLUMN ledger_event_id CHAR(32) "
                   f"CONSTRAINT {_FK} REFERENCES payment_event_ledger (id)")
    else:
        op.add_column("grievances", sa.Column("ledger_event_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(_FK, "grievances", "payment_event_ledger", ["ledger_event_id"], ["id"])
    op.create_index(_IX, "grievances", ["ledger_event_id"], unique=False)


def downgrade() -> None:
    op.drop_index(_IX, table_name="grievances")
    with op.batch_alter_table("grievances") as batch:
        if op.get_context().dialect.name != "sqlite":
            batch.drop_constraint(_FK, type_="foreignkey")
        batch.drop_column("ledger_event_id")  # on SQLite the rebuild drops its foreign key with it
