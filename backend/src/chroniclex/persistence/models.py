"""SQLAlchemy ORM models."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from chroniclex.persistence.database import Base


class EventRecord(Base):
    """Persisted canonical event payload."""

    __tablename__ = "events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
    )
    source_uri: Mapped[str] = mapped_column(String(2048), nullable=False)
    collector: Mapped[str] = mapped_column(String(160), index=True, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class EntityRecord(Base):
    """Normalized graph entity index.

    The canonical event payload remains the source of truth. This table is an index that makes
    entity lookup and future graph analytics possible without scanning every JSON payload.
    """

    __tablename__ = "entities"
    __table_args__ = (Index("ix_entities_kind_label", "kind", "label"),)

    key: Mapped[str] = mapped_column(String(2048), primary_key=True)
    kind: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(1024), nullable=False)


class EventEntityRecord(Base):
    """Association between a canonical event and an entity it directly mentions."""

    __tablename__ = "event_entities"
    __table_args__ = (
        Index("ix_event_entities_entity_key", "entity_key"),
        Index("ix_event_entities_entity_kind", "entity_kind"),
    )

    event_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )
    entity_key: Mapped[str] = mapped_column(
        String(2048),
        ForeignKey("entities.key", ondelete="CASCADE"),
        primary_key=True,
    )
    entity_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_label: Mapped[str] = mapped_column(String(1024), nullable=False)


class EventRelationshipRecord(Base):
    """Normalized graph relationship index for event-backed edges."""

    __tablename__ = "event_relationships"
    __table_args__ = (
        Index("ix_event_relationships_source", "source_key", "relationship_type"),
        Index("ix_event_relationships_target", "target_key", "relationship_type"),
        Index("ix_event_relationships_type", "relationship_type"),
    )

    event_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_key: Mapped[str] = mapped_column(
        String(2048),
        ForeignKey("entities.key", ondelete="CASCADE"),
        nullable=False,
    )
    source_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    source_label: Mapped[str] = mapped_column(String(1024), nullable=False)
    target_key: Mapped[str] = mapped_column(
        String(2048),
        ForeignKey("entities.key", ondelete="CASCADE"),
        nullable=False,
    )
    target_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    target_label: Mapped[str] = mapped_column(String(1024), nullable=False)
    relationship_type: Mapped[str] = mapped_column(String(120), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)


class EventGraphIndexRecord(Base):
    """Tracks which canonical events have normalized graph index rows."""

    __tablename__ = "event_graph_indexes"

    event_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )
    indexed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    entity_count: Mapped[int] = mapped_column(Integer, nullable=False)
    relationship_count: Mapped[int] = mapped_column(Integer, nullable=False)


class SemanticVectorIndexRecord(Base):
    """Persisted semantic-search vector index derived from canonical events.

    Event payload JSON remains the source of truth. This table intentionally stores vectors,
    hashes, indexed field names, and preview-gate diagnostics only; it must not store raw indexed
    text or document preview bodies.
    """

    __tablename__ = "semantic_vector_indexes"
    __table_args__ = (
        Index("ix_semantic_vector_indexes_index_key", "index_key"),
        Index("ix_semantic_vector_indexes_event_id", "event_id"),
        Index(
            "ix_semantic_vector_indexes_provider",
            "provider_name",
            "provider_version",
            "provider_dimensions",
        ),
    )

    event_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )
    index_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    search_name: Mapped[str] = mapped_column(String(120), nullable=False)
    search_version: Mapped[str] = mapped_column(String(80), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(160), nullable=False)
    provider_version: Mapped[str] = mapped_column(String(80), nullable=False)
    provider_dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    config_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    text_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    indexed_fields: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    document_preview_embedded: Mapped[bool] = mapped_column(Boolean, nullable=False)
    document_preview_gate: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    vector: Mapped[list[float]] = mapped_column(JSON, nullable=False)
    indexed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
