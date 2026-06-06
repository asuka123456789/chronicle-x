"""Evidence-cited local report generation for Chronicle X.

Report generation is deterministic and local. It summarizes already persisted ``LifeEvent``
records, assigns explicit citation keys, and never uses document preview bodies unless the same
redaction/provenance gates used by semantic search pass and snippet inclusion is explicitly enabled.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from chroniclex.core.ids import stable_event_id
from chroniclex.core.time import ensure_utc, utc_now
from chroniclex.domain.events import EntityRef, EntityType, EventType, Evidence, LifeEvent
from chroniclex.search import DocumentPreviewGateDecision, evaluate_document_preview_gate

REPORT_GENERATOR_NAME = "chroniclex_report_generator"
REPORT_GENERATOR_VERSION = "0.1.0"
REPORT_GENERATOR_COLLECTOR = "report_generator"
DEFAULT_REPORT_TITLE = "Chronicle X local evidence report"

_INFERRED_EVENT_TYPES = {
    EventType.LIFE_CHAPTER_DETECTED,
    EventType.PROJECT_DORMANCY_DETECTED,
    EventType.NARRATIVE_GENERATED,
}
_SIGNAL_ENTITY_TYPES = {
    EntityType.PROJECT,
    EntityType.TECHNOLOGY,
    EntityType.TOPIC,
    EntityType.WEBSITE,
    EntityType.DOCUMENT,
}


@dataclass(frozen=True, slots=True)
class ReportGenerationConfig:
    """Controls for deterministic evidence-cited report generation."""

    max_citations: int = 40
    max_timeline_events: int = 8
    include_inferred: bool = False
    include_document_preview_snippets: bool = False
    preview_excerpt_chars: int = 240

    def __post_init__(self) -> None:
        if self.max_citations < 1:
            raise ValueError("max_citations must be positive")
        if self.max_timeline_events < 1:
            raise ValueError("max_timeline_events must be positive")
        if self.preview_excerpt_chars < 32:
            raise ValueError("preview_excerpt_chars must be at least 32")
        if self.preview_excerpt_chars > 1000:
            raise ValueError("preview_excerpt_chars must not exceed 1000")

    def to_dict(self) -> dict[str, int | bool]:
        return {
            "max_citations": self.max_citations,
            "max_timeline_events": self.max_timeline_events,
            "include_inferred": self.include_inferred,
            "include_document_preview_snippets": self.include_document_preview_snippets,
            "preview_excerpt_chars": self.preview_excerpt_chars,
        }


@dataclass(frozen=True, slots=True)
class ReportCitation:
    """One event citation used by generated report prose."""

    key: str
    event: LifeEvent
    referenced_fields: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "event_id": self.event.id,
            "source_event_ids": _source_event_ids_for_event(self.event),
            "event_type": self.event.event_type.value,
            "occurred_at": self.event.occurred_at.isoformat(),
            "title": self.event.title,
            "summary": self.event.summary,
            "collector": self.event.source.collector,
            "source_uri": self.event.source.source_uri,
            "source_confidence": self.event.source.confidence,
            "event_confidence": self.event.confidence,
            "referenced_fields": list(self.referenced_fields),
        }


@dataclass(frozen=True, slots=True)
class ReportSection:
    """A report section and the citation keys it depends on."""

    title: str
    markdown: str
    citation_keys: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "markdown": self.markdown,
            "citation_keys": list(self.citation_keys),
        }


@dataclass(frozen=True, slots=True)
class ReportOmission:
    """A privacy or boundedness omission made while generating the report."""

    kind: str
    reason: str
    event_id: str | None = None
    details: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "reason": self.reason,
            "event_id": self.event_id,
            "details": dict(self.details or {}),
        }


@dataclass(frozen=True, slots=True)
class GeneratedReport:
    """A deterministic report with source citations and privacy omissions."""

    title: str
    generated_at: datetime
    markdown: str
    sections: tuple[ReportSection, ...]
    citations: tuple[ReportCitation, ...]
    omissions: tuple[ReportOmission, ...]
    source_event_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "generated_at": self.generated_at.isoformat(),
            "markdown": self.markdown,
            "sections": [section.to_dict() for section in self.sections],
            "citations": [citation.to_dict() for citation in self.citations],
            "omissions": [omission.to_dict() for omission in self.omissions],
            "source_event_ids": list(self.source_event_ids),
        }


@dataclass(frozen=True, slots=True)
class ReportGenerationResult:
    """Generated report, optional narrative event, and diagnostics."""

    report: GeneratedReport
    narrative_event: LifeEvent
    warnings: tuple[str, ...]
    stats: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_generator": REPORT_GENERATOR_NAME,
            "report_generator_version": REPORT_GENERATOR_VERSION,
            "generated_at": self.report.generated_at.isoformat(),
            "report": self.report.to_dict(),
            "narrative_event": self.narrative_event.to_dict(),
            "warnings": list(self.warnings),
            "stats": dict(self.stats),
        }


@dataclass(frozen=True, slots=True)
class _PreviewDecision:
    event: LifeEvent
    gate: DocumentPreviewGateDecision
    include_snippet: bool


class ReportGenerator:
    """Generate a local evidence report from persisted events."""

    def __init__(self, config: ReportGenerationConfig | None = None) -> None:
        self.config = config or ReportGenerationConfig()

    def generate(
        self,
        events: Iterable[LifeEvent],
        *,
        generated_at: datetime | None = None,
        title: str | None = None,
    ) -> ReportGenerationResult:
        generated = ensure_utc(generated_at) if generated_at else utc_now()
        report_title = _normalize_title(title)
        considered_events = tuple(sorted(events, key=lambda event: (event.occurred_at, event.id)))
        source_events = tuple(
            event
            for event in considered_events
            if self.config.include_inferred or event.event_type not in _INFERRED_EVENT_TYPES
        )
        warnings: list[str] = []
        if not source_events:
            warnings.append("report generation skipped: no source events available")

        preview_decisions, preview_omissions = _preview_decisions(source_events, self.config)
        citations = _citations_for_events(source_events, self.config, preview_decisions)
        citation_by_event_id = {citation.event.id: citation for citation in citations}
        if len(source_events) > len(citations):
            warnings.append(
                "report citations truncated after reaching "
                f"max_citations={self.config.max_citations}"
            )

        sections = _report_sections(
            title=report_title,
            generated_at=generated,
            source_events=source_events,
            citations=citations,
            citation_by_event_id=citation_by_event_id,
            preview_decisions=preview_decisions,
            preview_omissions=preview_omissions,
            config=self.config,
        )
        markdown = _render_markdown(
            title=report_title,
            generated_at=generated,
            sections=sections,
            citations=citations,
        )
        omissions = (*preview_omissions, *_boundedness_omissions(source_events, citations))
        report = GeneratedReport(
            title=report_title,
            generated_at=generated,
            markdown=markdown,
            sections=sections,
            citations=citations,
            omissions=omissions,
            source_event_ids=tuple(event.id for event in source_events),
        )
        narrative_event = _narrative_event(report, self.config)
        stats = _stats(
            considered_events=considered_events,
            source_events=source_events,
            citations=citations,
            preview_decisions=preview_decisions,
            omissions=omissions,
            config=self.config,
        )
        return ReportGenerationResult(
            report=report,
            narrative_event=narrative_event,
            warnings=tuple(warnings),
            stats=stats,
        )


def _preview_decisions(
    events: tuple[LifeEvent, ...],
    config: ReportGenerationConfig,
) -> tuple[tuple[_PreviewDecision, ...], tuple[ReportOmission, ...]]:
    decisions: list[_PreviewDecision] = []
    omissions: list[ReportOmission] = []
    for event in events:
        if event.event_type != EventType.DOCUMENT_OBSERVED:
            continue
        if event.metadata.get("content_preview_available") is not True:
            continue
        gate = evaluate_document_preview_gate(event)
        include_snippet = config.include_document_preview_snippets and gate.eligible
        decisions.append(_PreviewDecision(event=event, gate=gate, include_snippet=include_snippet))
        if include_snippet:
            continue
        reason = (
            "document_preview_snippets_disabled"
            if gate.eligible
            else f"document_preview_gate:{gate.reason}"
        )
        omissions.append(
            ReportOmission(
                kind="document_preview",
                reason=reason,
                event_id=event.id,
                details={
                    "gate": gate.to_dict(),
                    "preview_body_included": False,
                },
            )
        )
    return tuple(decisions), tuple(omissions)


def _citations_for_events(
    events: tuple[LifeEvent, ...],
    config: ReportGenerationConfig,
    preview_decisions: tuple[_PreviewDecision, ...],
) -> tuple[ReportCitation, ...]:
    selected: dict[str, LifeEvent] = {}
    for event in _representative_events(events, config.max_timeline_events):
        selected[event.id] = event
    for event in _events_for_top_entities(events, limit=10):
        selected.setdefault(event.id, event)
    if config.include_document_preview_snippets:
        for decision in preview_decisions:
            if decision.include_snippet:
                selected.setdefault(decision.event.id, decision.event)
    for event in sorted(events, key=lambda item: (-item.confidence, item.occurred_at, item.id)):
        selected.setdefault(event.id, event)
        if len(selected) >= config.max_citations:
            break

    ordered_events = tuple(
        sorted(selected.values(), key=lambda event: (event.occurred_at, event.id))
    )[: config.max_citations]
    return tuple(
        ReportCitation(
            key=f"E{index}",
            event=event,
            referenced_fields=_referenced_fields(event),
        )
        for index, event in enumerate(ordered_events, start=1)
    )


def _report_sections(
    *,
    title: str,
    generated_at: datetime,
    source_events: tuple[LifeEvent, ...],
    citations: tuple[ReportCitation, ...],
    citation_by_event_id: Mapping[str, ReportCitation],
    preview_decisions: tuple[_PreviewDecision, ...],
    preview_omissions: tuple[ReportOmission, ...],
    config: ReportGenerationConfig,
) -> tuple[ReportSection, ...]:
    if not source_events:
        return (
            ReportSection(
                title="Overview",
                markdown="No persisted source events were available for report generation.",
                citation_keys=(),
            ),
        )

    sections = [
        _overview_section(source_events, citations),
        _timeline_section(source_events, citation_by_event_id, config),
        _signals_section(source_events, citation_by_event_id),
        _preview_section(preview_decisions, citation_by_event_id, config),
        _privacy_section(source_events, preview_omissions, config),
    ]
    sections.append(
        ReportSection(
            title="Report controls",
            markdown=(
                f"Generated {generated_at.isoformat()} as '{title}' with "
                f"{len(citations)} explicit citation keys. Inferred events were "
                f"{'included' if config.include_inferred else 'excluded'} by configuration."
            ),
            citation_keys=(),
        )
    )
    return tuple(section for section in sections if section.markdown.strip())


def _overview_section(
    source_events: tuple[LifeEvent, ...],
    citations: tuple[ReportCitation, ...],
) -> ReportSection:
    first_at = source_events[0].occurred_at.astimezone(UTC).date().isoformat()
    last_at = source_events[-1].occurred_at.astimezone(UTC).date().isoformat()
    collector_counts = Counter(event.source.collector for event in source_events)
    event_type_counts = Counter(event.event_type.value for event in source_events)
    collector_text = _counter_phrase(collector_counts, limit=3)
    type_text = _counter_phrase(event_type_counts, limit=3)
    citation_keys = tuple(citation.key for citation in citations[:3])
    citation_suffix = _citation_suffix(citation_keys)
    return ReportSection(
        title="Overview",
        markdown=(
            f"This local report summarizes {len(source_events)} persisted source events from "
            f"{first_at} to {last_at}. The strongest collector signals are {collector_text}; "
            f"the most common event types are {type_text}.{citation_suffix}"
        ),
        citation_keys=citation_keys,
    )


def _timeline_section(
    source_events: tuple[LifeEvent, ...],
    citation_by_event_id: Mapping[str, ReportCitation],
    config: ReportGenerationConfig,
) -> ReportSection:
    bullets: list[str] = []
    keys: list[str] = []
    for event in _representative_events(source_events, config.max_timeline_events):
        citation = citation_by_event_id.get(event.id)
        if citation is None:
            continue
        keys.append(citation.key)
        occurred = event.occurred_at.astimezone(UTC).date().isoformat()
        bullets.append(f"- {occurred}: {event.title} ({event.event_type.value}) [{citation.key}]")
    if not bullets:
        return ReportSection(
            title="Timeline highlights",
            markdown="No timeline highlights were cited within the configured citation limit.",
            citation_keys=(),
        )
    return ReportSection(
        title="Timeline highlights",
        markdown="\n".join(bullets),
        citation_keys=tuple(dict.fromkeys(keys)),
    )


def _signals_section(
    source_events: tuple[LifeEvent, ...],
    citation_by_event_id: Mapping[str, ReportCitation],
) -> ReportSection:
    signal_rows = _top_entity_rows(source_events, limit=8)
    if not signal_rows:
        return ReportSection(
            title="Projects and recurring signals",
            markdown="No project, technology, topic, website, or document entities were cited.",
            citation_keys=(),
        )
    bullets: list[str] = []
    keys: list[str] = []
    for entity, count, supporting_event in signal_rows:
        citation = citation_by_event_id.get(supporting_event.id)
        if citation is None:
            continue
        keys.append(citation.key)
        bullets.append(
            f"- {entity.label} ({entity.kind.value}) appears in {count} source "
            f"event{'s' if count != 1 else ''} [{citation.key}]."
        )
    if not bullets:
        return ReportSection(
            title="Projects and recurring signals",
            markdown="Recurring signals existed but were outside the configured citation limit.",
            citation_keys=(),
        )
    return ReportSection(
        title="Projects and recurring signals",
        markdown="\n".join(bullets),
        citation_keys=tuple(dict.fromkeys(keys)),
    )


def _preview_section(
    preview_decisions: tuple[_PreviewDecision, ...],
    citation_by_event_id: Mapping[str, ReportCitation],
    config: ReportGenerationConfig,
) -> ReportSection:
    if not config.include_document_preview_snippets:
        return ReportSection(
            title="Document preview excerpts",
            markdown=(
                "Document preview snippets were disabled. The report may cite document events, "
                "but it does not quote stored preview bodies."
            ),
            citation_keys=(),
        )

    bullets: list[str] = []
    keys: list[str] = []
    for decision in preview_decisions:
        if not decision.include_snippet:
            continue
        citation = citation_by_event_id.get(decision.event.id)
        preview = decision.event.metadata.get("content_preview")
        if citation is None or not isinstance(preview, str):
            continue
        keys.append(citation.key)
        bullets.append(
            f"- {decision.event.title} [{citation.key}]: "
            f"{_excerpt(preview, config.preview_excerpt_chars)}"
        )
    if not bullets:
        return ReportSection(
            title="Document preview excerpts",
            markdown="No document previews passed the safety gate within the citation limit.",
            citation_keys=(),
        )
    return ReportSection(
        title="Document preview excerpts",
        markdown="\n".join(bullets),
        citation_keys=tuple(dict.fromkeys(keys)),
    )


def _privacy_section(
    source_events: tuple[LifeEvent, ...],
    preview_omissions: tuple[ReportOmission, ...],
    config: ReportGenerationConfig,
) -> ReportSection:
    inferred_policy = "included" if config.include_inferred else "excluded"
    preview_policy = (
        "eligible previews may be quoted"
        if config.include_document_preview_snippets
        else "preview bodies are not quoted"
    )
    rejection_reasons = Counter(omission.reason for omission in preview_omissions)
    reason_text = _counter_phrase(rejection_reasons, limit=5) if rejection_reasons else "none"
    return ReportSection(
        title="Privacy boundaries and omissions",
        markdown=(
            f"The generator read {len(source_events)} persisted event payloads and no new local "
            f"artifacts. Inferred events were {inferred_policy}. "
            f"Document policy: {preview_policy}. "
            f"Preview omissions by reason: {reason_text}."
        ),
        citation_keys=(),
    )


def _render_markdown(
    *,
    title: str,
    generated_at: datetime,
    sections: tuple[ReportSection, ...],
    citations: tuple[ReportCitation, ...],
) -> str:
    chunks = [f"# {title}", "", f"Generated: {generated_at.isoformat()}"]
    for section in sections:
        chunks.extend(("", f"## {section.title}", "", section.markdown))
    chunks.extend(("", "## Citation appendix", ""))
    if citations:
        for citation in citations:
            event = citation.event
            chunks.append(
                f"[{citation.key}] {event.title} — {event.event_type.value}; "
                f"collector={event.source.collector}; source={event.source.source_uri}; "
                f"confidence={event.confidence:.2f}; event_id={event.id}"
            )
    else:
        chunks.append("No citations were generated.")
    return "\n".join(chunks).strip() + "\n"


def _narrative_event(report: GeneratedReport, config: ReportGenerationConfig) -> LifeEvent:
    event_id = stable_event_id(
        "narrative-report",
        report.title,
        tuple(report.source_event_ids),
        config.to_dict(),
        REPORT_GENERATOR_VERSION,
    )
    confidence = _report_confidence(report)
    return LifeEvent.create(
        event_id=event_id,
        event_type=EventType.NARRATIVE_GENERATED,
        occurred_at=report.generated_at,
        title=f"Narrative report generated: {report.title}",
        summary=(
            f"Generated a cited local evidence report from {len(report.source_event_ids)} "
            f"source events and {len(report.citations)} citations."
        ),
        source=Evidence(
            source_uri=f"chroniclex://narrative/reports/{event_id}",
            collector=REPORT_GENERATOR_COLLECTOR,
            observed_at=report.generated_at,
            confidence=confidence,
            attributes={
                "kind": "narrative_report",
                "source_event_ids": list(report.source_event_ids),
                "source_event_count": len(report.source_event_ids),
                "citation_count": len(report.citations),
                "generator": REPORT_GENERATOR_NAME,
                "generator_version": REPORT_GENERATOR_VERSION,
                "config": config.to_dict(),
            },
        ),
        metadata={
            "kind": "narrative_report",
            "report": report.to_dict(),
            "source_event_ids": list(report.source_event_ids),
            "citation_count": len(report.citations),
            "omission_count": len(report.omissions),
            "generator": {
                "name": REPORT_GENERATOR_NAME,
                "version": REPORT_GENERATOR_VERSION,
                "strategy": "deterministic_event_summary_with_citations",
                "config": config.to_dict(),
            },
        },
        confidence=confidence,
    )


def _stats(
    *,
    considered_events: tuple[LifeEvent, ...],
    source_events: tuple[LifeEvent, ...],
    citations: tuple[ReportCitation, ...],
    preview_decisions: tuple[_PreviewDecision, ...],
    omissions: tuple[ReportOmission, ...],
    config: ReportGenerationConfig,
) -> dict[str, Any]:
    preview_rejections = Counter(
        decision.gate.reason for decision in preview_decisions if not decision.gate.eligible
    )
    return {
        "report_generator": REPORT_GENERATOR_NAME,
        "report_generator_version": REPORT_GENERATOR_VERSION,
        "source_events_considered": len(considered_events),
        "source_events_used": len(source_events),
        "inferred_events_excluded": len(considered_events) - len(source_events),
        "citations_returned": len(citations),
        "document_previews_evaluated": len(preview_decisions),
        "document_preview_snippets_included": sum(
            1 for decision in preview_decisions if decision.include_snippet
        ),
        "document_previews_rejected": sum(preview_rejections.values()),
        "document_preview_rejection_reasons": dict(sorted(preview_rejections.items())),
        "omissions_recorded": len(omissions),
        "config": config.to_dict(),
    }


def _representative_events(
    events: tuple[LifeEvent, ...],
    limit: int,
) -> tuple[LifeEvent, ...]:
    if len(events) <= limit:
        return events
    if limit == 1:
        return (events[0],)
    last_index = len(events) - 1
    indexes = {
        round(position * last_index / (limit - 1)) for position in range(limit)
    }
    return tuple(events[index] for index in sorted(indexes))


def _events_for_top_entities(events: tuple[LifeEvent, ...], *, limit: int) -> tuple[LifeEvent, ...]:
    return tuple(row[2] for row in _top_entity_rows(events, limit=limit))


def _top_entity_rows(
    events: tuple[LifeEvent, ...],
    *,
    limit: int,
) -> tuple[tuple[EntityRef, int, LifeEvent], ...]:
    counts: Counter[EntityRef] = Counter()
    first_event: dict[EntityRef, LifeEvent] = {}
    for event in events:
        for entity in event.entities:
            if entity.kind not in _SIGNAL_ENTITY_TYPES:
                continue
            counts[entity] += 1
            first_event.setdefault(entity, event)
    return tuple(
        (entity, count, first_event[entity])
        for entity, count in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0].kind.value, item[0].label.lower(), item[0].key),
        )[:limit]
    )


def _boundedness_omissions(
    source_events: tuple[LifeEvent, ...],
    citations: tuple[ReportCitation, ...],
) -> tuple[ReportOmission, ...]:
    cited_ids = {citation.event.id for citation in citations}
    omitted_count = len([event for event in source_events if event.id not in cited_ids])
    if omitted_count == 0:
        return ()
    return (
        ReportOmission(
            kind="citation_limit",
            reason="source_events_outside_max_citations",
            details={"omitted_source_event_count": omitted_count},
        ),
    )


def _source_event_ids_for_event(event: LifeEvent) -> list[str]:
    """Return direct and upstream source IDs for a cited event without duplicates."""

    source_ids = [event.id]
    upstream_ids = event.metadata.get("source_event_ids")
    if isinstance(upstream_ids, list):
        source_ids.extend(item for item in upstream_ids if isinstance(item, str) and item)
    return list(dict.fromkeys(source_ids))


def _referenced_fields(event: LifeEvent) -> tuple[str, ...]:
    fields = ["title", "summary", "event_type", "occurred_at", "source"]
    if event.entities:
        fields.append("entities")
    if event.metadata:
        fields.append("metadata")
    return tuple(fields)


def _counter_phrase(counter: Counter[str], *, limit: int) -> str:
    if not counter:
        return "none"
    return ", ".join(
        f"{value} ({count})"
        for value, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:limit]
    )


def _citation_suffix(citation_keys: tuple[str, ...]) -> str:
    if not citation_keys:
        return ""
    return " " + " ".join(f"[{key}]" for key in citation_keys)


def _excerpt(text: str, max_chars: int) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= max_chars:
        return normalized
    return normalized[: max_chars - 1].rstrip() + "…"


def _report_confidence(report: GeneratedReport) -> float:
    if not report.source_event_ids:
        return 0.0
    if not report.citations:
        return 0.35
    average = sum(citation.event.confidence for citation in report.citations) / len(
        report.citations
    )
    citation_ratio = len(report.citations) / max(1, len(report.source_event_ids))
    confidence = (average + min(1.0, 0.55 + citation_ratio * 0.35)) / 2
    if report.omissions:
        confidence -= min(0.12, len(report.omissions) * 0.01)
    return min(0.95, max(0.0, round(confidence, 4)))


def _normalize_title(title: str | None) -> str:
    normalized = " ".join((title or DEFAULT_REPORT_TITLE).strip().split())
    return normalized or DEFAULT_REPORT_TITLE
