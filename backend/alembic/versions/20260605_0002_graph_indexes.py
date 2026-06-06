"""Add normalized graph index tables.

Revision ID: 20260605_0002
Revises: 20260605_0001
Create Date: 2026-06-05 07:35:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20260605_0002"
down_revision = "20260605_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "entities",
        sa.Column("key", sa.String(length=2048), nullable=False),
        sa.Column("kind", sa.String(length=80), nullable=False),
        sa.Column("label", sa.String(length=1024), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index("ix_entities_kind", "entities", ["kind"])
    op.create_index("ix_entities_kind_label", "entities", ["kind", "label"])

    op.create_table(
        "event_entities",
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("entity_key", sa.String(length=2048), nullable=False),
        sa.Column("entity_kind", sa.String(length=80), nullable=False),
        sa.Column("entity_label", sa.String(length=1024), nullable=False),
        sa.ForeignKeyConstraint(["entity_key"], ["entities.key"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("event_id", "entity_key"),
    )
    op.create_index("ix_event_entities_entity_key", "event_entities", ["entity_key"])
    op.create_index("ix_event_entities_entity_kind", "event_entities", ["entity_kind"])

    op.create_table(
        "event_relationships",
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("source_key", sa.String(length=2048), nullable=False),
        sa.Column("source_kind", sa.String(length=80), nullable=False),
        sa.Column("source_label", sa.String(length=1024), nullable=False),
        sa.Column("target_key", sa.String(length=2048), nullable=False),
        sa.Column("target_kind", sa.String(length=80), nullable=False),
        sa.Column("target_label", sa.String(length=1024), nullable=False),
        sa.Column("relationship_type", sa.String(length=120), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_key"], ["entities.key"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_key"], ["entities.key"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("event_id", "position"),
    )
    op.create_index(
        "ix_event_relationships_source",
        "event_relationships",
        ["source_key", "relationship_type"],
    )
    op.create_index(
        "ix_event_relationships_target",
        "event_relationships",
        ["target_key", "relationship_type"],
    )
    op.create_index(
        "ix_event_relationships_type",
        "event_relationships",
        ["relationship_type"],
    )

    op.create_table(
        "event_graph_indexes",
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entity_count", sa.Integer(), nullable=False),
        sa.Column("relationship_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("event_id"),
    )


def downgrade() -> None:
    op.drop_table("event_graph_indexes")
    op.drop_index("ix_event_relationships_type", table_name="event_relationships")
    op.drop_index("ix_event_relationships_target", table_name="event_relationships")
    op.drop_index("ix_event_relationships_source", table_name="event_relationships")
    op.drop_table("event_relationships")
    op.drop_index("ix_event_entities_entity_kind", table_name="event_entities")
    op.drop_index("ix_event_entities_entity_key", table_name="event_entities")
    op.drop_table("event_entities")
    op.drop_index("ix_entities_kind_label", table_name="entities")
    op.drop_index("ix_entities_kind", table_name="entities")
    op.drop_table("entities")
