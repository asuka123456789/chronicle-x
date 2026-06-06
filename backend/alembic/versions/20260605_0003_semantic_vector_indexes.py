"""Add persisted semantic vector index table.

Revision ID: 20260605_0003
Revises: 20260605_0002
Create Date: 2026-06-05 17:05:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20260605_0003"
down_revision = "20260605_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "semantic_vector_indexes",
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("index_key", sa.String(length=64), nullable=False),
        sa.Column("search_name", sa.String(length=120), nullable=False),
        sa.Column("search_version", sa.String(length=80), nullable=False),
        sa.Column("provider_name", sa.String(length=160), nullable=False),
        sa.Column("provider_version", sa.String(length=80), nullable=False),
        sa.Column("provider_dimensions", sa.Integer(), nullable=False),
        sa.Column("config_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("text_hash", sa.String(length=64), nullable=False),
        sa.Column("indexed_fields", sa.JSON(), nullable=False),
        sa.Column("document_preview_embedded", sa.Boolean(), nullable=False),
        sa.Column("document_preview_gate", sa.JSON(), nullable=True),
        sa.Column("vector", sa.JSON(), nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("event_id", "index_key"),
    )
    op.create_index(
        "ix_semantic_vector_indexes_index_key",
        "semantic_vector_indexes",
        ["index_key"],
    )
    op.create_index(
        "ix_semantic_vector_indexes_event_id",
        "semantic_vector_indexes",
        ["event_id"],
    )
    op.create_index(
        "ix_semantic_vector_indexes_provider",
        "semantic_vector_indexes",
        ["provider_name", "provider_version", "provider_dimensions"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_semantic_vector_indexes_provider",
        table_name="semantic_vector_indexes",
    )
    op.drop_index(
        "ix_semantic_vector_indexes_event_id",
        table_name="semantic_vector_indexes",
    )
    op.drop_index(
        "ix_semantic_vector_indexes_index_key",
        table_name="semantic_vector_indexes",
    )
    op.drop_table("semantic_vector_indexes")
