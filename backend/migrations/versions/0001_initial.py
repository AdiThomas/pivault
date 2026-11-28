"""Initial schema.

Revision ID: 0001
Revises:
Create Date: 2026-11-16

This migration is idempotent on purpose. Installs that predate Alembic got their tables from
`Base.metadata.create_all()` at startup and have no alembic_version row, so the first
`alembic upgrade head` runs this file against a database that already holds most of the
schema. Every step therefore looks at what exists first:

* a table is created only when it is missing (users, devices, folders, assets,
  refresh_tokens came from create_all; uploads is new and is created on old installs too);
* things added to existing tables since then (the ix_assets_trash index) are added only
  when missing.

On an empty database everything is created; on an old one only the gaps are filled. Either
way the result matches app/models.py and the database is stamped with this revision.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Stored as plain strings (native_enum=False), same as the models.
asset_kind = sa.Enum("photo", "video", "file", name="assetkind", native_enum=False)
asset_status = sa.Enum("processing", "ready", "failed", name="assetstatus", native_enum=False)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = set(inspector.get_table_names())

    if "users" not in existing:
        op.create_table(
            "users",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("email", sa.String(320), nullable=False),
            sa.Column("password_hash", sa.String(255), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_users_email", "users", ["email"], unique=True)

    if "devices" not in existing:
        op.create_table(
            "devices",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "folders" not in existing:
        op.create_table(
            "folders",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column(
                "parent_id",
                sa.Uuid(),
                sa.ForeignKey("folders.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("owner_id", "parent_id", "name"),
        )

    if "assets" not in existing:
        op.create_table(
            "assets",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column(
                "folder_id",
                sa.Uuid(),
                sa.ForeignKey("folders.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "device_id",
                sa.Uuid(),
                sa.ForeignKey("devices.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("device_asset_id", sa.String(255), nullable=True),
            sa.Column("kind", asset_kind, nullable=False),
            sa.Column("status", asset_status, nullable=False),
            sa.Column("original_name", sa.String(255), nullable=False),
            sa.Column("mime", sa.String(127), nullable=False),
            sa.Column("size_bytes", sa.BigInteger(), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("storage_path", sa.String(512), nullable=False),
            sa.Column("taken_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("sort_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("width", sa.Integer(), nullable=True),
            sa.Column("height", sa.Integer(), nullable=True),
            sa.Column("duration_s", sa.Float(), nullable=True),
            sa.Column("lat", sa.Float(), nullable=True),
            sa.Column("lon", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("owner_id", "sha256", name="uq_asset_owner_sha256"),
            sa.UniqueConstraint("device_id", "device_asset_id", name="uq_asset_device_local_id"),
        )
        op.create_index("ix_assets_timeline", "assets", ["owner_id", "sort_at", "id"])
    # New since the create_all days: lets the trash listing and the purge job avoid a scan.
    asset_indexes = (
        {ix["name"] for ix in inspector.get_indexes("assets")} if "assets" in existing else set()
    )
    if "ix_assets_trash" not in asset_indexes:
        op.create_index("ix_assets_trash", "assets", ["owner_id", "deleted_at"])

    if "refresh_tokens" not in existing:
        op.create_table(
            "refresh_tokens",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("token_hash", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_refresh_tokens_token_hash", "refresh_tokens", ["token_hash"], unique=True
        )

    # New table (resumable uploads): missing on fresh and on pre-Alembic databases alike.
    if "uploads" not in existing:
        op.create_table(
            "uploads",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("length", sa.BigInteger(), nullable=False),
            sa.Column("offset", sa.BigInteger(), nullable=False),
            sa.Column("metadata", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_uploads_owner_id", "uploads", ["owner_id"])


def downgrade() -> None:
    op.drop_table("uploads")
    op.drop_table("refresh_tokens")
    op.drop_table("assets")
    op.drop_table("folders")
    op.drop_table("devices")
    op.drop_table("users")
