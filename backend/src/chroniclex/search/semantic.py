"""Local semantic search with explicit preview-safety gates.

This module deliberately keeps three concerns separate:

* embedding provider abstraction, so a future local model can replace the built-in hashing
  provider without changing API/UI contracts;
* document-preview eligibility checks, so previews are never embedded unless redaction and parser
  provenance are recorded; and
* result DTO generation, so every search hit remains tied to source event IDs and evidence.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from typing import Any, Protocol

from chroniclex.core.time import ensure_utc, utc_now
from chroniclex.domain.events import EventType, LifeEvent

SEMANTIC_SEARCH_NAME = "chroniclex_semantic_search"
SEMANTIC_SEARCH_VERSION = "0.1.0"
HASHING_EMBEDDING_PROVIDER_NAME = "chroniclex_hashing_embedding"
HASHING_EMBEDDING_PROVIDER_VERSION = "0.1.0"

_TOKEN_RE = re.compile(r"[\w][\w.+#-]*", re.UNICODE)
_INFERRED_EVENT_TYPES = {
    EventType.LIFE_CHAPTER_DETECTED,
    EventType.PROJECT_DORMANCY_DETECTED,
    EventType.NARRATIVE_GENERATED,
}
_DEFAULT_DOCUMENT_PREVIEW_POLICIES = ("default", "strict")
_SAFE_METADATA_TEXT_KEYS = (
    "browser",
    "category",
    "document_author",
    "document_creator",
    "document_description",
    "document_kind",
    "document_keywords",
    "document_subject",
    "document_title",
    "domain",
    "extension",
    "name",
    "photo_format",
    "project_name",
    "state",
    "technology",
)


class EmbeddingProvider(Protocol):
    """Minimal provider contract for local semantic indexing."""

    @property
    def name(self) -> str:
        """Stable provider identifier recorded in search responses."""

    @property
    def version(self) -> str:
        """Provider version recorded with results for reproducibility."""

    @property
    def dimensions(self) -> int:
        """Embedding vector dimensionality."""

    def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """Return one normalized vector per input text."""


@dataclass(frozen=True, slots=True)
class HashingEmbeddingProvider:
    """No-dependency local embedding provider based on signed feature hashing.

    It is intentionally simple but useful as a deterministic local baseline. The abstraction is the
    important long-term boundary: replacing this with a local ONNX, llama.cpp, or other embedding
    model should only require implementing ``EmbeddingProvider``.
    """

    dimensions: int = 256

    @property
    def name(self) -> str:
        return HASHING_EMBEDDING_PROVIDER_NAME

    @property
    def version(self) -> str:
        return HASHING_EMBEDDING_PROVIDER_VERSION

    def __post_init__(self) -> None:
        if self.dimensions < 32:
            raise ValueError("dimensions must be at least 32")

    def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        return tuple(_embedding_for_text(text, self.dimensions) for text in texts)


@dataclass(frozen=True, slots=True)
class DocumentPreviewGateConfig:
    """Safety contract for deciding whether a stored document preview can be embedded."""

    allowed_redaction_policies: tuple[str, ...] = _DEFAULT_DOCUMENT_PREVIEW_POLICIES
    require_redaction_applied_before_storage: bool = True
    require_parser_provenance: bool = True

    def __post_init__(self) -> None:
        normalized = tuple(
            _normalize_policy_name(policy)
            for policy in self.allowed_redaction_policies
        )
        if not normalized:
            raise ValueError("allowed_redaction_policies must not be empty")
        object.__setattr__(self, "allowed_redaction_policies", normalized)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed_redaction_policies": list(self.allowed_redaction_policies),
            "require_redaction_applied_before_storage": (
                self.require_redaction_applied_before_storage
            ),
            "require_parser_provenance": self.require_parser_provenance,
        }


@dataclass(frozen=True, slots=True)
class DocumentPreviewGateDecision:
    """Decision record for document-preview embedding eligibility."""

    eligible: bool
    reason: str
    policy_name: str | None = None
    parser_name: str | None = None
    parser_version: str | None = None
    parser_kind: str | None = None
    preview_returned_bytes: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "eligible": self.eligible,
            "reason": self.reason,
            "policy_name": self.policy_name,
            "parser_name": self.parser_name,
            "parser_version": self.parser_version,
            "parser_kind": self.parser_kind,
            "preview_returned_bytes": self.preview_returned_bytes,
        }


@dataclass(frozen=True, slots=True)
class SemanticSearchConfig:
    """Controls for bounded semantic search over persisted events."""

    limit: int = 10
    min_score: float = 0.05
    include_inferred: bool = False
    include_document_previews: bool = True
    document_preview_gate: DocumentPreviewGateConfig = field(
        default_factory=DocumentPreviewGateConfig
    )

    def __post_init__(self) -> None:
        if self.limit < 1:
            raise ValueError("limit must be positive")
        if not 0.0 <= self.min_score <= 1.0:
            raise ValueError("min_score must be between 0.0 and 1.0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
            "min_score": self.min_score,
            "include_inferred": self.include_inferred,
            "include_document_previews": self.include_document_previews,
            "document_preview_gate": self.document_preview_gate.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class SemanticSearchHit:
    """One semantic search result tied back to a single persisted event."""

    event: LifeEvent
    score: float
    indexed_fields: tuple[str, ...]
    document_preview_gate: DocumentPreviewGateDecision | None
    document_preview_embedded: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event.id,
            "event_type": self.event.event_type.value,
            "occurred_at": self.event.occurred_at.isoformat(),
            "title": self.event.title,
            "summary": self.event.summary,
            "source": {
                "source_uri": self.event.source.source_uri,
                "collector": self.event.source.collector,
                "confidence": self.event.source.confidence,
            },
            "event_confidence": self.event.confidence,
            "score": self.score,
            "source_event_ids": [self.event.id],
            "indexed_fields": list(self.indexed_fields),
            "safety": {
                "document_preview_embedded": self.document_preview_embedded,
                "document_preview_gate": (
                    self.document_preview_gate.to_dict()
                    if self.document_preview_gate is not None
                    else None
                ),
            },
        }


@dataclass(frozen=True, slots=True)
class SemanticSearchResult:
    """Search response payload with provider/config diagnostics."""

    query: str
    generated_at: datetime
    provider: EmbeddingProvider
    hits: tuple[SemanticSearchHit, ...]
    warnings: tuple[str, ...]
    stats: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "search": SEMANTIC_SEARCH_NAME,
            "search_version": SEMANTIC_SEARCH_VERSION,
            "generated_at": self.generated_at.isoformat(),
            "query": self.query,
            "embedding_provider": {
                "name": self.provider.name,
                "version": self.provider.version,
                "dimensions": self.provider.dimensions,
                "local": True,
            },
            "results": [hit.to_dict() for hit in self.hits],
            "warnings": list(self.warnings),
            "stats": dict(self.stats),
        }


@dataclass(frozen=True, slots=True)
class SemanticIndexDocument:
    """Searchable text and safety metadata derived from one canonical event.

    The ``text`` field is intentionally transient. Persisted vector indexes may hash and embed it,
    but should store only hashes, vectors, indexed field names, and safety diagnostics.
    """

    event: LifeEvent
    text: str
    indexed_fields: tuple[str, ...]
    document_preview_gate: DocumentPreviewGateDecision | None
    document_preview_embedded: bool


class SemanticSearchService:
    """Build a bounded in-memory semantic index from persisted events and search it."""

    def __init__(
        self,
        config: SemanticSearchConfig | None = None,
        provider: EmbeddingProvider | None = None,
    ) -> None:
        self.config = config or SemanticSearchConfig()
        self.provider = provider or HashingEmbeddingProvider()

    def search(
        self,
        query: str,
        events: Iterable[LifeEvent],
        *,
        generated_at: datetime | None = None,
    ) -> SemanticSearchResult:
        normalized_query = normalize_semantic_query(query)
        if not normalized_query:
            raise ValueError("query must contain searchable text")

        generated = ensure_utc(generated_at) if generated_at else utc_now()
        considered_events = tuple(sorted(events, key=lambda event: (event.occurred_at, event.id)))
        warnings: list[str] = []
        documents: list[SemanticIndexDocument] = []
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
            documents.append(document)
            if document.document_preview_embedded:
                preview_embedded += 1
            elif (
                document.document_preview_gate is not None
                and not document.document_preview_gate.eligible
            ):
                preview_rejections[document.document_preview_gate.reason] += 1

        if not documents:
            warnings.append("semantic search skipped: no indexable events available")

        vector_inputs = [
            normalized_query,
            *(document.text for document in documents),
        ]
        vectors = self.provider.embed(vector_inputs)
        query_vector = vectors[0]
        hits: list[SemanticSearchHit] = []
        for document, vector in zip(documents, vectors[1:], strict=True):
            score = round(cosine_similarity(query_vector, vector), 4)
            if score < self.config.min_score:
                continue
            hits.append(
                SemanticSearchHit(
                    event=document.event,
                    score=score,
                    indexed_fields=document.indexed_fields,
                    document_preview_gate=document.document_preview_gate,
                    document_preview_embedded=document.document_preview_embedded,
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
                "source_events_considered": len(considered_events),
                "source_events_indexed": len(documents),
                "inferred_events_excluded": skipped_inferred,
                "document_previews_embedded": preview_embedded,
                "document_previews_rejected": sum(preview_rejections.values()),
                "document_preview_rejection_reasons": dict(sorted(preview_rejections.items())),
                "results_returned": len(ranked_hits),
                "config": self.config.to_dict(),
            },
        )


def evaluate_document_preview_gate(
    event: LifeEvent,
    config: DocumentPreviewGateConfig | None = None,
) -> DocumentPreviewGateDecision:
    """Return whether ``event`` has a preview safe enough for embedding."""

    gate_config = config or DocumentPreviewGateConfig()
    if event.event_type != EventType.DOCUMENT_OBSERVED:
        return DocumentPreviewGateDecision(eligible=False, reason="not_document_event")

    metadata = event.metadata
    preview_text = metadata.get("content_preview")
    returned_bytes = _optional_int(metadata.get("content_preview_returned_bytes"))
    effective_bytes = _optional_int(metadata.get("content_preview_effective_bytes"))

    if metadata.get("content_preview_available") is not True or not isinstance(preview_text, str):
        return DocumentPreviewGateDecision(eligible=False, reason="preview_unavailable")
    if not preview_text.strip() or returned_bytes is None or returned_bytes <= 0:
        return DocumentPreviewGateDecision(eligible=False, reason="preview_empty")
    if effective_bytes is not None and returned_bytes > effective_bytes:
        return DocumentPreviewGateDecision(eligible=False, reason="preview_byte_bounds_invalid")
    if (
        gate_config.require_redaction_applied_before_storage
        and not _redaction_applied_before_storage(event)
    ):
        return DocumentPreviewGateDecision(
            eligible=False,
            reason="redaction_not_applied_before_storage",
            preview_returned_bytes=returned_bytes,
        )

    policy = _mapping_value(metadata.get("content_preview_redaction_policy")) or _mapping_value(
        event.source.attributes.get("preview_redaction_policy")
    )
    if policy is None:
        return DocumentPreviewGateDecision(
            eligible=False,
            reason="missing_redaction_policy",
            preview_returned_bytes=returned_bytes,
        )
    policy_name_value = policy.get("name")
    if not isinstance(policy_name_value, str) or not policy_name_value.strip():
        return DocumentPreviewGateDecision(
            eligible=False,
            reason="missing_redaction_policy",
            preview_returned_bytes=returned_bytes,
        )
    policy_name = _normalize_policy_name(policy_name_value)
    if policy.get("custom_regex_allowed") is not False:
        return DocumentPreviewGateDecision(
            eligible=False,
            reason="custom_regex_policy_not_allowed",
            policy_name=policy_name,
            preview_returned_bytes=returned_bytes,
        )
    rules = policy.get("rules")
    if not isinstance(rules, list) or not all(isinstance(rule, str) for rule in rules):
        return DocumentPreviewGateDecision(
            eligible=False,
            reason="redaction_policy_rules_missing",
            policy_name=policy_name,
            preview_returned_bytes=returned_bytes,
        )
    if policy_name not in gate_config.allowed_redaction_policies:
        return DocumentPreviewGateDecision(
            eligible=False,
            reason="redaction_policy_not_allowed",
            policy_name=policy_name,
            preview_returned_bytes=returned_bytes,
        )

    provenance = _mapping_value(metadata.get("parser_provenance")) or _mapping_value(
        event.source.attributes.get("parser_provenance")
    )
    if gate_config.require_parser_provenance and provenance is None:
        return DocumentPreviewGateDecision(
            eligible=False,
            reason="missing_parser_provenance",
            policy_name=policy_name,
            preview_returned_bytes=returned_bytes,
        )
    if provenance is None:
        return DocumentPreviewGateDecision(
            eligible=True,
            reason="eligible",
            policy_name=policy_name,
            preview_returned_bytes=returned_bytes,
        )

    parser_name = provenance.get("parser_name")
    parser_version = provenance.get("parser_version")
    parser_kind = provenance.get("parser_kind")
    parser_strategy = provenance.get("strategy")
    parser_read_limits = provenance.get("read_limits")
    parser_external_dependency = provenance.get("external_dependency")
    if not (
        isinstance(parser_name, str)
        and parser_name.strip()
        and isinstance(parser_version, str)
        and parser_version.strip()
        and isinstance(parser_kind, str)
        and parser_kind.strip()
        and isinstance(parser_strategy, str)
        and parser_strategy.strip()
        and isinstance(parser_read_limits, Mapping)
        and isinstance(parser_external_dependency, bool)
    ):
        return DocumentPreviewGateDecision(
            eligible=False,
            reason="incomplete_parser_provenance",
            policy_name=policy_name,
            preview_returned_bytes=returned_bytes,
        )

    return DocumentPreviewGateDecision(
        eligible=True,
        reason="eligible",
        policy_name=policy_name,
        parser_name=parser_name,
        parser_version=parser_version,
        parser_kind=parser_kind,
        preview_returned_bytes=returned_bytes,
    )


def semantic_index_document_for_event(
    event: LifeEvent,
    config: SemanticSearchConfig,
) -> SemanticIndexDocument | None:
    """Return the transient searchable document for ``event`` under ``config``."""

    text_parts: list[str] = []
    fields: list[str] = []

    _append_text(text_parts, fields, "event_type", event.event_type.value)
    _append_text(text_parts, fields, "title", event.title)
    _append_text(text_parts, fields, "summary", event.summary)
    _append_text(text_parts, fields, "collector", event.source.collector)

    for entity in event.entities:
        _append_text(text_parts, fields, f"entity:{entity.kind.value}", entity.label)

    for key in _SAFE_METADATA_TEXT_KEYS:
        value = event.metadata.get(key)
        _append_metadata_value(text_parts, fields, f"metadata:{key}", value)

    project = _mapping_value(event.metadata.get("project"))
    if project is not None:
        _append_metadata_value(text_parts, fields, "metadata:project", project.get("label"))
        _append_metadata_value(text_parts, fields, "metadata:project", project.get("key"))

    document_preview_gate: DocumentPreviewGateDecision | None = None
    preview_embedded = False
    if event.event_type == EventType.DOCUMENT_OBSERVED and config.include_document_previews:
        document_preview_gate = evaluate_document_preview_gate(event, config.document_preview_gate)
        if document_preview_gate.eligible:
            preview_text = event.metadata.get("content_preview")
            if isinstance(preview_text, str):
                _append_text(text_parts, fields, "document_preview", preview_text)
                preview_embedded = True

    text = "\n".join(part for part in text_parts if part.strip())
    if not text.strip():
        return None
    return SemanticIndexDocument(
        event=event,
        text=text,
        indexed_fields=tuple(dict.fromkeys(fields)),
        document_preview_gate=document_preview_gate,
        document_preview_embedded=preview_embedded,
    )


def _append_metadata_value(
    text_parts: list[str],
    fields: list[str],
    field: str,
    value: object,
) -> None:
    if isinstance(value, str):
        _append_text(text_parts, fields, field, value)
        return
    if isinstance(value, int | float | bool):
        _append_text(text_parts, fields, field, str(value))
        return
    if isinstance(value, list):
        for item in value:
            _append_metadata_value(text_parts, fields, field, item)


def _append_text(text_parts: list[str], fields: list[str], field: str, text: str) -> None:
    stripped = text.strip()
    if not stripped:
        return
    text_parts.append(stripped)
    fields.append(field)


def _embedding_for_text(text: str, dimensions: int) -> tuple[float, ...]:
    vector = [0.0] * dimensions
    tokens = _tokens(text)
    for feature in (*tokens, *_token_bigrams(tokens)):
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        bucket_hash = int.from_bytes(digest, "big")
        bucket = bucket_hash % dimensions
        sign = 1.0 if bucket_hash & 1 else -1.0
        vector[bucket] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return tuple(vector)
    return tuple(value / norm for value in vector)


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(match.group(0).casefold() for match in _TOKEN_RE.finditer(text))


def _token_bigrams(tokens: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f"{left} {right}" for left, right in pairwise(tokens))


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Return a non-negative cosine score for already-normalized vectors."""

    return max(0.0, sum(a * b for a, b in zip(left, right, strict=True)))


def normalize_semantic_query(query: str) -> str:
    """Normalize user query text before embedding."""

    return " ".join(query.strip().split())


def _normalize_policy_name(policy: str) -> str:
    normalized = policy.strip().lower()
    if not normalized:
        raise ValueError("document preview redaction policy names must not be blank")
    return normalized


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _mapping_value(value: object) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        return value
    return None


def _redaction_applied_before_storage(event: LifeEvent) -> bool:
    return (
        event.metadata.get("redaction_applied_before_storage") is True
        or event.source.attributes.get("redaction_applied_before_storage") is True
    )
