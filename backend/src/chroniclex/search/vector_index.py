"""Persisted local vector indexes for semantic search.

The canonical ``events.payload`` JSON remains the source of truth. This module stores only
rebuildable derived data: provider/config identifiers, canonical payload hashes, indexed text
hashes, field names, safety-gate metadata, and embedding vectors. Raw indexed text and document
preview bodies are never written to the database.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from chroniclex.core.time import ensure_utc, utc_now
from chroniclex.domain.events import EventType, LifeEvent
from chroniclex.persistence.models import SemanticVectorIndexRecord
from chroniclex.search.semantic import (
    SEMANTIC_SEARCH_NAME,
    SEMANTIC_SEARCH_VERSION,
    DocumentPreviewGateDecision,
    EmbeddingProvider,
    HashingEmbeddingProvider,
    SemanticIndexDocument,
    SemanticSearchConfig,
    SemanticSearchHit,
    SemanticSearchResult,
    cosine_similarity,
    normalize_semantic_query,
    semantic_index_document_for_event,
)

_VECTOR_INDEX_FINGERPRINT_VERSION = "0.1.0"
_INFERRED_EVENT_TYPES = {
    EventType.LIFE_CHAPTER_DETECTED,
    EventType.PROJECT_DORMANCY_DETECTED,
    EventType.NARRATIVE_GENERATED,
}


@dataclass(frozen=True, slots=True)
class SemanticVectorIndexIdentity:
    """Stable identity for one persisted semantic vector index shape."""

    index_key: str
    config_fingerprint: str
    search_name: str
    search_version: str
    provider_name: str
    provider_version: str
    provider_dimensions: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "index_key": self.index_key,
            "config_fingerprint": self.config_fingerprint,
            "search_name": self.search_name,
            "search_version": self.search_version,
            "provider": {
                "name": self.provider_name,
                "version": self.provider_version,
                "dimensions": self.provider_dimensions,
                "local": True,
            },
        }


@dataclass(frozen=True, slots=True)
class SemanticVectorIndexHealth:
    """Diagnostics for a persisted semantic vector index over a source-event window."""

    identity: SemanticVectorIndexIdentity
    source_event_count: int
    indexable_event_count: int
    indexed_event_count: int
    missing_event_count: int
    stale_event_count: int
    orphaned_event_count: int
    document_previews_embedded: int
    document_previews_rejected: int
    document_preview_rejection_reasons: Mapping[str, int]

    @property
    def is_current(self) -> bool:
        return (
            self.indexed_event_count == self.indexable_event_count
            and self.missing_event_count == 0
            and self.stale_event_count == 0
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.identity.to_dict(),
            "source_event_count": self.source_event_count,
            "indexable_event_count": self.indexable_event_count,
            "indexed_event_count": self.indexed_event_count,
            "missing_event_count": self.missing_event_count,
            "stale_event_count": self.stale_event_count,
            "orphaned_event_count": self.orphaned_event_count,
            "document_previews_embedded": self.document_previews_embedded,
            "document_previews_rejected": self.document_previews_rejected,
            "document_preview_rejection_reasons": dict(
                sorted(self.document_preview_rejection_reasons.items())
            ),
            "is_current": self.is_current,
        }


@dataclass(frozen=True, slots=True)
class _IndexCandidate:
    document: SemanticIndexDocument
    payload_hash: str
    text_hash: str


@dataclass(frozen=True, slots=True)
class _IndexPlan:
    events: tuple[LifeEvent, ...]
    candidates: tuple[_IndexCandidate, ...]
    skipped_inferred: int
    preview_embedded: int
    preview_rejections: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class _EnsureResult:
    records_by_event_id: Mapping[str, SemanticVectorIndexRecord]
    health: SemanticVectorIndexHealth
    rows_rebuilt: int
    rows_deleted: int


class SemanticVectorIndex:
    """Persistent semantic search backed by rebuildable local vector rows."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        config: SemanticSearchConfig | None = None,
        provider: EmbeddingProvider | None = None,
    ) -> None:
        self._sessions = sessions
        self.config = config or SemanticSearchConfig()
        self.provider = provider or HashingEmbeddingProvider()
        self.identity = semantic_vector_index_identity(self.config, self.provider)

    def search(
        self,
        query: str,
        events: Iterable[LifeEvent],
        *,
        generated_at: datetime | None = None,
    ) -> SemanticSearchResult:
        """Search events using persisted vectors, rebuilding missing/stale rows as needed."""

        normalized_query = normalize_semantic_query(query)
        if not normalized_query:
            raise ValueError("query must contain searchable text")

        generated = ensure_utc(generated_at) if generated_at else utc_now()
        plan = self._plan(events)
        ensure_result = self._ensure_plan_current(plan)
        warnings: list[str] = []
        if not plan.candidates:
            warnings.append("semantic search skipped: no indexable events available")

        query_vector = self.provider.embed((normalized_query,))[0]
        hits: list[SemanticSearchHit] = []
        for candidate in plan.candidates:
            record = ensure_result.records_by_event_id.get(candidate.document.event.id)
            if record is None:
                continue
            vector = _record_vector(record, self.provider.dimensions)
            score = round(cosine_similarity(query_vector, vector), 4)
            if score < self.config.min_score:
                continue
            hits.append(
                SemanticSearchHit(
                    event=candidate.document.event,
                    score=score,
                    indexed_fields=candidate.document.indexed_fields,
                    document_preview_gate=candidate.document.document_preview_gate,
                    document_preview_embedded=candidate.document.document_preview_embedded,
                )
            )

        ranked_hits = tuple(
            sorted(
                hits,
                key=lambda hit: (-hit.score, hit.event.occurred_at, hit.event.id),
            )[: self.config.limit]
        )
        return SemanticSearchResult(
            query=normalized_query,
            generated_at=generated,
            provider=self.provider,
            hits=ranked_hits,
            warnings=tuple(warnings),
            stats={
                "search": SEMANTIC_SEARCH_NAME,
                "search_version": SEMANTIC_SEARCH_VERSION,
                "source_events_considered": len(plan.events),
                "source_events_indexed": len(plan.candidates),
                "inferred_events_excluded": plan.skipped_inferred,
                "document_previews_embedded": plan.preview_embedded,
                "document_previews_rejected": sum(plan.preview_rejections.values()),
                "document_preview_rejection_reasons": dict(
                    sorted(plan.preview_rejections.items())
                ),
                "results_returned": len(ranked_hits),
                "config": self.config.to_dict(),
                "vector_index": {
                    "persistent": True,
                    "rows_rebuilt": ensure_result.rows_rebuilt,
                    "rows_deleted": ensure_result.rows_deleted,
                    "health": ensure_result.health.to_dict(),
                },
            },
        )

    def health(self, events: Iterable[LifeEvent]) -> SemanticVectorIndexHealth:
        """Return current persisted-index health without mutating the database."""

        plan = self._plan(events)
        with self._sessions() as session:
            records = _records_by_event_id(
                session,
                identity=self.identity,
                event_ids=tuple(candidate.document.event.id for candidate in plan.candidates),
            )
            return self._health_for_plan(session, plan, records)

    def ensure_current(self, events: Iterable[LifeEvent]) -> SemanticVectorIndexHealth:
        """Backfill or replace missing/stale vector rows for ``events``."""

        plan = self._plan(events)
        return self._ensure_plan_current(plan).health

    def rebuild(self, events: Iterable[LifeEvent]) -> SemanticVectorIndexHealth:
        """Delete and rebuild this index shape from canonical event payloads."""

        plan = self._plan(events)
        with self._sessions() as session:
            session.execute(
                delete(SemanticVectorIndexRecord).where(
                    SemanticVectorIndexRecord.index_key == self.identity.index_key
                )
            )
            self._write_candidate_rows(session, plan.candidates)
            session.commit()
        return self.health(plan.events)

    def _plan(self, events: Iterable[LifeEvent]) -> _IndexPlan:
        considered_events = tuple(sorted(events, key=lambda event: (event.occurred_at, event.id)))
        candidates: list[_IndexCandidate] = []
        skipped_inferred = 0
        preview_embedded = 0
        preview_rejections: Counter[str] = Counter()

        for event in considered_events:
            if not self.config.include_inferred and event.event_type in _INFERRED_EVENT_TYPES:
                skipped_inferred += 1
                continue
            document = semantic_index_document_for_event(event, self.config)
            if document is None:
                continue
            candidates.append(
                _IndexCandidate(
                    document=document,
                    payload_hash=_canonical_event_hash(event),
                    text_hash=_sha256_text(document.text),
                )
            )
            if document.document_preview_embedded:
                preview_embedded += 1
            elif (
                document.document_preview_gate is not None
                and not document.document_preview_gate.eligible
            ):
                preview_rejections[document.document_preview_gate.reason] += 1

        return _IndexPlan(
            events=considered_events,
            candidates=tuple(candidates),
            skipped_inferred=skipped_inferred,
            preview_embedded=preview_embedded,
            preview_rejections=dict(sorted(preview_rejections.items())),
        )

    def _ensure_plan_current(self, plan: _IndexPlan) -> _EnsureResult:
        candidate_ids = tuple(candidate.document.event.id for candidate in plan.candidates)
        candidate_by_event_id = {
            candidate.document.event.id: candidate for candidate in plan.candidates
        }
        considered_ids = {event.id for event in plan.events}
        indexable_ids = set(candidate_ids)
        non_indexable_considered_ids = considered_ids - indexable_ids
        rows_rebuilt = 0
        rows_deleted = 0

        with self._sessions() as session:
            records = _records_by_event_id(
                session,
                identity=self.identity,
                event_ids=candidate_ids,
            )
            stale_or_missing = [
                candidate
                for candidate in plan.candidates
                if not _record_matches_candidate(
                    records.get(candidate.document.event.id),
                    self.identity,
                    candidate,
                )
            ]
            if non_indexable_considered_ids:
                rows_deleted += _delete_event_rows(
                    session,
                    identity=self.identity,
                    event_ids=tuple(sorted(non_indexable_considered_ids)),
                )
            if stale_or_missing:
                rows_deleted += _delete_event_rows(
                    session,
                    identity=self.identity,
                    event_ids=tuple(
                        candidate.document.event.id for candidate in stale_or_missing
                    ),
                )
                rows_rebuilt = self._write_candidate_rows(session, tuple(stale_or_missing))
            if rows_deleted or rows_rebuilt:
                session.commit()
                records = _records_by_event_id(
                    session,
                    identity=self.identity,
                    event_ids=candidate_ids,
                )
            health = self._health_for_plan(session, plan, records)

        return _EnsureResult(
            records_by_event_id={
                event_id: record
                for event_id, record in records.items()
                if event_id in candidate_by_event_id
                and _record_matches_candidate(
                    record,
                    self.identity,
                    candidate_by_event_id[event_id],
                )
            },
            health=health,
            rows_rebuilt=rows_rebuilt,
            rows_deleted=rows_deleted,
        )

    def _write_candidate_rows(
        self,
        session: Session,
        candidates: tuple[_IndexCandidate, ...],
    ) -> int:
        if not candidates:
            return 0
        vectors = self.provider.embed(
            tuple(candidate.document.text for candidate in candidates)
        )
        indexed_at = utc_now()
        for candidate, vector in zip(candidates, vectors, strict=True):
            session.merge(
                SemanticVectorIndexRecord(
                    event_id=candidate.document.event.id,
                    index_key=self.identity.index_key,
                    search_name=self.identity.search_name,
                    search_version=self.identity.search_version,
                    provider_name=self.identity.provider_name,
                    provider_version=self.identity.provider_version,
                    provider_dimensions=self.identity.provider_dimensions,
                    config_fingerprint=self.identity.config_fingerprint,
                    payload_hash=candidate.payload_hash,
                    text_hash=candidate.text_hash,
                    indexed_fields=list(candidate.document.indexed_fields),
                    document_preview_embedded=(
                        candidate.document.document_preview_embedded
                    ),
                    document_preview_gate=_gate_payload(
                        candidate.document.document_preview_gate
                    ),
                    vector=list(vector),
                    indexed_at=indexed_at,
                )
            )
        return len(candidates)

    def _health_for_plan(
        self,
        session: Session,
        plan: _IndexPlan,
        records: Mapping[str, SemanticVectorIndexRecord],
    ) -> SemanticVectorIndexHealth:
        missing = 0
        stale = 0
        indexed = 0
        for candidate in plan.candidates:
            record = records.get(candidate.document.event.id)
            if record is None:
                missing += 1
                continue
            indexed += 1
            if not _record_matches_candidate(record, self.identity, candidate):
                stale += 1

        return SemanticVectorIndexHealth(
            identity=self.identity,
            source_event_count=len(plan.events),
            indexable_event_count=len(plan.candidates),
            indexed_event_count=indexed,
            missing_event_count=missing,
            stale_event_count=stale,
            orphaned_event_count=_orphaned_row_count(
                session,
                identity=self.identity,
                expected_event_ids=tuple(event.id for event in plan.events),
            ),
            document_previews_embedded=plan.preview_embedded,
            document_previews_rejected=sum(plan.preview_rejections.values()),
            document_preview_rejection_reasons=plan.preview_rejections,
        )


def semantic_vector_index_identity(
    config: SemanticSearchConfig,
    provider: EmbeddingProvider,
) -> SemanticVectorIndexIdentity:
    """Return a stable identity for index-shaping config and provider metadata."""

    config_fingerprint = semantic_vector_index_config_fingerprint(config)
    index_key = _json_sha256(
        {
            "config_fingerprint": config_fingerprint,
            "provider": {
                "name": provider.name,
                "version": provider.version,
                "dimensions": provider.dimensions,
            },
            "search": {
                "name": SEMANTIC_SEARCH_NAME,
                "version": SEMANTIC_SEARCH_VERSION,
            },
        }
    )
    return SemanticVectorIndexIdentity(
        index_key=index_key,
        config_fingerprint=config_fingerprint,
        search_name=SEMANTIC_SEARCH_NAME,
        search_version=SEMANTIC_SEARCH_VERSION,
        provider_name=provider.name,
        provider_version=provider.version,
        provider_dimensions=provider.dimensions,
    )


def semantic_vector_index_config_fingerprint(config: SemanticSearchConfig) -> str:
    """Fingerprint only config values that change persisted index rows."""

    return _json_sha256(
        {
            "fingerprint_version": _VECTOR_INDEX_FINGERPRINT_VERSION,
            "include_inferred": config.include_inferred,
            "include_document_previews": config.include_document_previews,
            "document_preview_gate": config.document_preview_gate.to_dict(),
        }
    )


def _records_by_event_id(
    session: Session,
    *,
    identity: SemanticVectorIndexIdentity,
    event_ids: Sequence[str],
) -> dict[str, SemanticVectorIndexRecord]:
    if not event_ids:
        return {}
    records = (
        session.execute(
            select(SemanticVectorIndexRecord).where(
                SemanticVectorIndexRecord.index_key == identity.index_key,
                SemanticVectorIndexRecord.event_id.in_(event_ids),
            )
        )
        .scalars()
        .all()
    )
    return {record.event_id: record for record in records}


def _delete_event_rows(
    session: Session,
    *,
    identity: SemanticVectorIndexIdentity,
    event_ids: Sequence[str],
) -> int:
    if not event_ids:
        return 0
    conditions = (
        SemanticVectorIndexRecord.index_key == identity.index_key,
        SemanticVectorIndexRecord.event_id.in_(event_ids),
    )
    deleted_count = session.scalar(
        select(func.count()).select_from(SemanticVectorIndexRecord).where(*conditions)
    )
    session.execute(delete(SemanticVectorIndexRecord).where(*conditions))
    return int(deleted_count or 0)


def _orphaned_row_count(
    session: Session,
    *,
    identity: SemanticVectorIndexIdentity,
    expected_event_ids: Sequence[str],
) -> int:
    statement = select(func.count()).select_from(SemanticVectorIndexRecord).where(
        SemanticVectorIndexRecord.index_key == identity.index_key
    )
    if expected_event_ids:
        statement = statement.where(
            SemanticVectorIndexRecord.event_id.not_in(expected_event_ids)
        )
    return int(session.scalar(statement) or 0)


def _record_matches_candidate(
    record: SemanticVectorIndexRecord | None,
    identity: SemanticVectorIndexIdentity,
    candidate: _IndexCandidate,
) -> bool:
    if record is None:
        return False
    return (
        record.index_key == identity.index_key
        and record.search_name == identity.search_name
        and record.search_version == identity.search_version
        and record.provider_name == identity.provider_name
        and record.provider_version == identity.provider_version
        and record.provider_dimensions == identity.provider_dimensions
        and record.config_fingerprint == identity.config_fingerprint
        and record.payload_hash == candidate.payload_hash
        and record.text_hash == candidate.text_hash
        and record.indexed_fields == list(candidate.document.indexed_fields)
        and record.document_preview_embedded
        == candidate.document.document_preview_embedded
        and record.document_preview_gate
        == _gate_payload(candidate.document.document_preview_gate)
        and len(record.vector) == identity.provider_dimensions
    )


def _record_vector(
    record: SemanticVectorIndexRecord,
    dimensions: int,
) -> tuple[float, ...]:
    if len(record.vector) != dimensions:
        raise ValueError(
            f"semantic vector row {record.event_id} has invalid dimensions "
            f"{len(record.vector)}; expected {dimensions}"
        )
    return tuple(float(value) for value in record.vector)


def _gate_payload(
    decision: DocumentPreviewGateDecision | None,
) -> dict[str, Any] | None:
    return decision.to_dict() if decision is not None else None


def _canonical_event_hash(event: LifeEvent) -> str:
    return _json_sha256(event.to_dict())


def _json_sha256(value: Mapping[str, Any]) -> str:
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _sha256_text(serialized)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
