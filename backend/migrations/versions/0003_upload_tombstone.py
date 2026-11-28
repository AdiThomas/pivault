"""Finished tus uploads remember their asset (tombstone for clients that missed the response).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28

Idempotent like 0001/0002: a database built by create_all may already have the column.
Batch mode so the foreign key can be added on SQLite too (plain ALTER on Postgres).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("uploads")}
    if "asset_id" in columns:
        return
    with op.batch_alter_table("uploads") as batch:
        batch.add_column(sa.Column("asset_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_uploads_asset_id", "assets", ["asset_id"], ["id"], ondelete="CASCADE"
        )


def downgrade() -> None:
    with op.batch_alter_table("uploads") as batch:
        batch.drop_constraint("fk_uploads_asset_id", type_="foreignkey")
        batch.drop_column("asset_id")
