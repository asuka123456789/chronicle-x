"""Document metadata and bounded content-preview collector.

The collector intentionally separates document scanning from the metadata-only filesystem
collector. Reading document bodies is a stronger privacy boundary than observing filenames, so
callers must opt in by running this collector and by setting ``content_preview_bytes`` above zero.
Even then, previews are capped, sanitized, and never included in warnings.
"""

from __future__ import annotations

import os
import re
import stat
import zipfile
import zlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from chroniclex.collectors.base import (
    CollectionCancelledError,
    CollectionContext,
    CollectionProgress,
    CollectionResult,
    CollectorCapability,
    CollectorManifest,
)
from chroniclex.core.ids import stable_event_id
from chroniclex.core.time import utc_from_timestamp, utc_now
from chroniclex.domain.events import (
    EntityRef,
    EntityType,
    EventType,
    Evidence,
    LifeEvent,
    Relationship,
    RelationshipType,
)


class DocumentKind(StrEnum):
    """Supported document format families."""

    TEXT = "text"
    MARKDOWN = "markdown"
    PDF = "pdf"
    DOCX = "docx"
    PPTX = "pptx"


class DocumentRedactionPolicyName(StrEnum):
    """Named redaction policy presets for bounded document previews."""

    DEFAULT = "default"
    STRICT = "strict"
    CUSTOM = "custom"


class DocumentRedactionRule(StrEnum):
    """Built-in redaction rules allowed for document preview text."""

    PRIVATE_KEY = "private_key"
    JWT = "jwt"
    BEARER_TOKEN = "bearer_token"
    SECRET_ASSIGNMENT = "secret_assignment"
    EMAIL = "email"
    URL_CREDENTIAL = "url_credential"
    URL_SENSITIVE_QUERY = "url_sensitive_query"
    LONG_OPAQUE_TOKEN = "long_opaque_token"


@dataclass(frozen=True, slots=True)
class DocumentRedactionPolicy:
    """Resolved redaction policy applied before preview text can be stored."""

    name: DocumentRedactionPolicyName
    rules: tuple[DocumentRedactionRule, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name.value,
            "rules": [rule.value for rule in self.rules],
            "custom_regex_allowed": False,
        }


@dataclass(frozen=True, slots=True)
class DocumentParserProvenance:
    """Structured parser provenance for document metadata and content previews."""

    parser_name: str
    parser_version: str
    parser_kind: str
    strategy: str
    read_limits: tuple[tuple[str, int], ...]
    external_dependency: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "parser_name": self.parser_name,
            "parser_version": self.parser_version,
            "parser_kind": self.parser_kind,
            "strategy": self.strategy,
            "read_limits": dict(self.read_limits),
            "external_dependency": self.external_dependency,
        }


@dataclass(frozen=True, slots=True)
class DocumentExtraction:
    """Metadata and optional bounded preview extracted from one document."""

    preview_text: str | None
    requested_preview_bytes: int
    effective_preview_bytes: int
    returned_preview_bytes: int
    preview_truncated: bool
    preview_strategy: str
    parser_provenance: DocumentParserProvenance
    preview_redacted: bool = False
    redaction_count: int = 0
    redaction_kinds: tuple[str, ...] = ()
    properties: dict[str, Any] = field(default_factory=dict)

    @property
    def preview_available(self) -> bool:
        return self.preview_text is not None and self.returned_preview_bytes > 0


@dataclass(frozen=True, slots=True)
class FinalizedPreview:
    """Preview text after normalization, redaction, and byte truncation."""

    text: str
    returned_bytes: int
    truncated: bool
    redacted: bool
    redaction_count: int
    redaction_kinds: tuple[str, ...]


_DOCUMENT_EXTENSIONS: dict[str, DocumentKind] = {
    ".txt": DocumentKind.TEXT,
    ".text": DocumentKind.TEXT,
    ".md": DocumentKind.MARKDOWN,
    ".markdown": DocumentKind.MARKDOWN,
    ".pdf": DocumentKind.PDF,
    ".docx": DocumentKind.DOCX,
    ".pptx": DocumentKind.PPTX,
}
_DOCUMENT_COLLECTOR_VERSION = "0.2.0"
_DOCUMENT_PARSER_NAME = "chroniclex_builtin"
_MAX_CONTENT_PREVIEW_BYTES = 8_192
_MAX_OPENXML_PART_BYTES = 2_000_000
_MAX_OPENXML_MEMBERS = 500
_MAX_PDF_BYTES_TO_SCAN = 3_000_000
_MAX_PDF_STREAM_BYTES = 1_000_000
_REDACTION_LOOKAHEAD_BYTES = 512
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page\b")
_PDF_STREAM_RE = re.compile(
    rb"<<(?P<dictionary>.*?)>>\s*stream\r?\n(?P<body>.*?)\r?\nendstream",
    re.DOTALL,
)
_PDF_HEX_STRING_RE = re.compile(rb"(?<!<)<([0-9A-Fa-f\s]+)>(?!>)")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"[ \t\f\v]+")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_BEARER_TOKEN_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/\-]+=*", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_SECRET_ASSIGNMENT_RE = re.compile(
    r"\b(api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password|passwd|pwd|token)"
    r"\b\s*[:=]\s*[\"']?([A-Za-z0-9._~+/\-=$]{8,})[\"']?",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_URL_CREDENTIAL_RE = re.compile(
    r"\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^@\s/]+)@",
    re.IGNORECASE,
)
_URL_SENSITIVE_QUERY_RE = re.compile(
    r"([?&](?:access[_-]?token|api[_-]?key|auth|code|key|password|secret|sig|"
    r"signature|token)=)([^&#\s]{4,})",
    re.IGNORECASE,
)
_LONG_OPAQUE_TOKEN_RE = re.compile(
    r"(?<![\w-])(?=[A-Za-z0-9_-]{32,}\b)(?=[A-Za-z0-9_-]*[A-Za-z])"
    r"(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{32,}(?![\w-])"
)
_REDACTION_RULE_ORDER = (
    DocumentRedactionRule.PRIVATE_KEY,
    DocumentRedactionRule.JWT,
    DocumentRedactionRule.BEARER_TOKEN,
    DocumentRedactionRule.URL_CREDENTIAL,
    DocumentRedactionRule.URL_SENSITIVE_QUERY,
    DocumentRedactionRule.SECRET_ASSIGNMENT,
    DocumentRedactionRule.EMAIL,
    DocumentRedactionRule.LONG_OPAQUE_TOKEN,
)
_DEFAULT_REDACTION_RULES = (
    DocumentRedactionRule.PRIVATE_KEY,
    DocumentRedactionRule.JWT,
    DocumentRedactionRule.BEARER_TOKEN,
    DocumentRedactionRule.SECRET_ASSIGNMENT,
    DocumentRedactionRule.EMAIL,
)
_STRICT_REDACTION_RULES = (
    *_DEFAULT_REDACTION_RULES,
    DocumentRedactionRule.URL_CREDENTIAL,
    DocumentRedactionRule.URL_SENSITIVE_QUERY,
    DocumentRedactionRule.LONG_OPAQUE_TOKEN,
)
_OPENXML_CORE_PROPERTY_TAGS = {
    "{http://purl.org/dc/elements/1.1/}title": "document_title",
    "{http://purl.org/dc/elements/1.1/}creator": "document_creator",
    "{http://purl.org/dc/elements/1.1/}subject": "document_subject",
    "{http://purl.org/dc/elements/1.1/}description": "document_description",
    "{http://purl.org/dc/terms/}created": "document_created_at",
    "{http://purl.org/dc/terms/}modified": "document_modified_at",
    "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}keywords": (
        "document_keywords"
    ),
    "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}lastModifiedBy": (
        "document_last_modified_by"
    ),
}


class DocumentCollector:
    """Collect document metadata and explicitly bounded content previews."""

    manifest = CollectorManifest(
        name="documents",
        version=_DOCUMENT_COLLECTOR_VERSION,
        description=(
            "Scans explicit roots for PDF, DOCX, PPTX, TXT, and Markdown document "
            "metadata with opt-in bounded content previews."
        ),
        supported_platforms=("windows", "macos", "linux"),
        capabilities=(CollectorCapability.METADATA, CollectorCapability.CONTENT_PREVIEW),
        safety_notes=(
            "Scans only caller-provided roots.",
            "Content previews are disabled unless content_preview_bytes is greater than zero.",
            f"Previews are capped at {_MAX_CONTENT_PREVIEW_BYTES} bytes per document.",
            "Configured built-in redaction rules run before previews are stored.",
            "The default policy redacts common secrets and email addresses; strict adds "
            "URL credentials, sensitive URL query values, and long opaque tokens.",
            "Custom policies can select built-in rules but cannot provide arbitrary regexes.",
            "Parser provenance is recorded with each document event.",
            "Warnings and progress events never include document body text.",
            "PDF text extraction is best-effort and does not require external parsers.",
        ),
    )

    def collect(self, context: CollectionContext) -> CollectionResult:
        started = utc_now()
        events: list[LifeEvent] = []
        warnings: list[str] = []
        visited_paths: set[Path] = set()
        effective_preview_bytes = _effective_preview_bytes(context, warnings)
        redaction_policy = document_redaction_policy_from_config(
            context.document_redaction_policy,
            context.document_redaction_rules,
        )
        self._emit_progress(context, stage="started")

        for path, path_stat in self._iter_documents(context, warnings):
            self._raise_if_cancelled(context)
            resolved = _safe_resolve(path)
            if resolved in visited_paths:
                continue
            visited_paths.add(resolved)

            if len(events) >= context.max_events_per_source:
                warnings.append(
                    "document collection stopped after reaching "
                    f"max_events_per_source={context.max_events_per_source}"
                )
                break

            event = self._event_for_document(
                path=path,
                path_stat=path_stat,
                context=context,
                effective_preview_bytes=effective_preview_bytes,
                redaction_policy=redaction_policy,
                warnings=warnings,
            )
            if event is not None:
                events.append(event)
            self._emit_progress(
                context,
                stage="walking",
                visited=len(visited_paths),
                events=len(events),
                current_path=str(resolved),
            )

        finished = utc_now()
        self._emit_progress(
            context,
            stage="completed",
            visited=len(visited_paths),
            events=len(events),
        )
        return CollectionResult(
            collector_name=self.manifest.name,
            started_at=started,
            finished_at=finished,
            events=tuple(events),
            warnings=tuple(warnings),
            stats={
                "roots": len(context.roots),
                "visited_documents": len(visited_paths),
                "events": len(events),
                "content_preview_bytes_requested": context.content_preview_bytes,
                "content_preview_bytes_effective": effective_preview_bytes,
                "content_preview_redaction_policy": redaction_policy.name.value,
                "content_preview_redaction_rules": ",".join(
                    rule.value for rule in redaction_policy.rules
                ),
            },
        )

    def _iter_documents(
        self,
        context: CollectionContext,
        warnings: list[str],
    ) -> Iterator[tuple[Path, os.stat_result]]:
        stack: list[tuple[Path, int]] = [(root, 0) for root in context.roots]

        while stack:
            self._raise_if_cancelled(context)
            path, depth = stack.pop()
            try:
                path_stat = path.stat() if context.follow_symlinks else path.lstat()
            except OSError as exc:
                warnings.append(f"cannot stat document path {path}: {exc}")
                continue

            if not context.include_hidden and _is_hidden(path, path_stat):
                continue

            if _is_supported_document(path) and _is_regular_file(path_stat):
                yield path, path_stat
                continue

            if not _is_directory(path, path_stat, context.follow_symlinks):
                continue
            if depth >= context.max_depth:
                continue

            try:
                children = sorted(path.iterdir(), key=lambda child: child.name.lower())
            except OSError as exc:
                warnings.append(f"cannot list document directory {path}: {exc}")
                continue

            for child in reversed(children):
                if child.is_symlink() and not context.follow_symlinks:
                    continue
                stack.append((child, depth + 1))

    def _event_for_document(
        self,
        *,
        path: Path,
        path_stat: os.stat_result,
        context: CollectionContext,
        effective_preview_bytes: int,
        redaction_policy: DocumentRedactionPolicy,
        warnings: list[str],
    ) -> LifeEvent | None:
        kind = _document_kind(path)
        if kind is None:
            return None

        resolved = _safe_resolve(path)
        source_uri = _path_uri(resolved)
        modified_at = utc_from_timestamp(path_stat.st_mtime)
        created_at = utc_from_timestamp(getattr(path_stat, "st_ctime", path_stat.st_mtime))
        accessed_at = utc_from_timestamp(getattr(path_stat, "st_atime", path_stat.st_mtime))
        extraction = _extract_document(
            path=path,
            kind=kind,
            requested_preview_bytes=context.content_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            redaction_policy=redaction_policy,
            warnings=warnings,
        )
        parser_provenance = extraction.parser_provenance.to_dict()
        redaction_policy_metadata = redaction_policy.to_dict()

        document_entity = EntityRef(
            kind=EntityType.DOCUMENT,
            key=f"document:{resolved}",
            label=path.name,
        )
        directory_entity = EntityRef(
            kind=EntityType.DIRECTORY,
            key=f"directory:{resolved.parent}",
            label=resolved.parent.name or str(resolved.parent),
        )
        metadata: dict[str, Any] = {
            "path": str(resolved),
            "directory": str(resolved.parent),
            "name": path.name,
            "extension": path.suffix.lower(),
            "document_kind": kind.value,
            "size_bytes": path_stat.st_size,
            "created_at": created_at.isoformat(),
            "modified_at": modified_at.isoformat(),
            "accessed_at": accessed_at.isoformat(),
            "is_hidden": _is_hidden(path, path_stat),
            "metadata_only": not extraction.preview_available,
            "content_preview_requested_bytes": extraction.requested_preview_bytes,
            "content_preview_effective_bytes": extraction.effective_preview_bytes,
            "content_preview_returned_bytes": extraction.returned_preview_bytes,
            "content_preview_truncated": extraction.preview_truncated,
            "content_preview_available": extraction.preview_available,
            "content_preview_redacted": extraction.preview_redacted,
            "content_preview_redaction_count": extraction.redaction_count,
            "content_preview_redaction_kinds": list(extraction.redaction_kinds),
            "content_preview_redaction_policy": redaction_policy_metadata,
            "redaction_applied_before_storage": True,
            "content_preview_strategy": extraction.preview_strategy,
            "content_preview_parser": parser_provenance,
            "parser_provenance": parser_provenance,
            **extraction.properties,
        }
        if extraction.preview_available and extraction.preview_text is not None:
            metadata["content_preview"] = extraction.preview_text

        return LifeEvent.create(
            event_id=stable_event_id(
                "document",
                str(resolved),
                path_stat.st_mtime_ns,
                path_stat.st_size,
                context.content_preview_bytes,
                redaction_policy.name.value,
                tuple(rule.value for rule in redaction_policy.rules),
            ),
            event_type=EventType.DOCUMENT_OBSERVED,
            occurred_at=modified_at,
            title=f"Document observed: {path.name}",
            summary=_document_summary(path.name, kind, extraction.preview_available),
            source=Evidence(
                source_uri=source_uri,
                collector=self.manifest.name,
                observed_at=context.started_at,
                confidence=0.96,
                attributes={
                    "kind": "document",
                    "document_kind": kind.value,
                    "metadata_only": not extraction.preview_available,
                    "content_preview_requested_bytes": extraction.requested_preview_bytes,
                    "content_preview_effective_bytes": extraction.effective_preview_bytes,
                    "content_preview_returned_bytes": extraction.returned_preview_bytes,
                    "preview_truncated": extraction.preview_truncated,
                    "preview_redacted": extraction.preview_redacted,
                    "preview_redaction_count": extraction.redaction_count,
                    "preview_redaction_kinds": list(extraction.redaction_kinds),
                    "preview_redaction_policy": redaction_policy_metadata,
                    "redaction_applied_before_storage": True,
                    "preview_strategy": extraction.preview_strategy,
                    "preview_parser": parser_provenance,
                    "parser_provenance": parser_provenance,
                    "preview_stored": extraction.preview_available,
                    "warnings_include_preview_body": False,
                },
            ),
            metadata=metadata,
            entities=(document_entity, directory_entity),
            relationships=(
                Relationship(
                    source=document_entity,
                    target=directory_entity,
                    relationship_type=RelationshipType.LOCATED_IN,
                    confidence=1.0,
                ),
            ),
            confidence=0.96,
        )

    def _emit_progress(
        self,
        context: CollectionContext,
        *,
        stage: str,
        visited: int = 0,
        events: int = 0,
        current_path: str | None = None,
    ) -> None:
        if context.progress_sink is None:
            return
        context.progress_sink(
            CollectionProgress(
                collector_name=self.manifest.name,
                stage=stage,
                visited=visited,
                events=events,
                current_path=current_path,
            )
        )

    @staticmethod
    def _raise_if_cancelled(context: CollectionContext) -> None:
        if context.cancellation_requested():
            raise CollectionCancelledError("document collection cancelled")


def supported_document_extensions() -> tuple[str, ...]:
    """Return extensions handled by the document collector."""

    return tuple(sorted(_DOCUMENT_EXTENSIONS))


def supported_document_redaction_rules() -> tuple[str, ...]:
    """Return built-in document preview redaction rule names."""

    return tuple(rule.value for rule in _REDACTION_RULE_ORDER)


def document_redaction_policy_from_config(
    policy_name: str,
    rules: tuple[str, ...] = (),
) -> DocumentRedactionPolicy:
    """Resolve user-facing redaction settings into an immutable policy."""

    try:
        resolved_name = DocumentRedactionPolicyName(policy_name)
    except ValueError as exc:
        raise ValueError(f"unsupported document redaction policy: {policy_name}") from exc

    if resolved_name == DocumentRedactionPolicyName.DEFAULT:
        if rules:
            raise ValueError("redaction_rules can only be used with redaction_policy=custom")
        return DocumentRedactionPolicy(name=resolved_name, rules=_DEFAULT_REDACTION_RULES)

    if resolved_name == DocumentRedactionPolicyName.STRICT:
        if rules:
            raise ValueError("redaction_rules can only be used with redaction_policy=custom")
        return DocumentRedactionPolicy(name=resolved_name, rules=_STRICT_REDACTION_RULES)

    if not rules:
        raise ValueError("redaction_policy=custom requires at least one built-in redaction rule")

    unsupported_rules: list[str] = []
    requested_rules: set[DocumentRedactionRule] = set()
    for rule in rules:
        try:
            requested_rules.add(DocumentRedactionRule(rule))
        except ValueError:
            unsupported_rules.append(rule)
    if unsupported_rules:
        valid_rules = ", ".join(rule.value for rule in _REDACTION_RULE_ORDER)
        raise ValueError(
            "unsupported document redaction rule(s): "
            f"{', '.join(sorted(unsupported_rules))}; valid rules: {valid_rules}"
        )

    ordered_rules = tuple(rule for rule in _REDACTION_RULE_ORDER if rule in requested_rules)
    return DocumentRedactionPolicy(name=resolved_name, rules=ordered_rules)


def _extract_document(
    *,
    path: Path,
    kind: DocumentKind,
    requested_preview_bytes: int,
    effective_preview_bytes: int,
    redaction_policy: DocumentRedactionPolicy,
    warnings: list[str],
) -> DocumentExtraction:
    if kind in {DocumentKind.TEXT, DocumentKind.MARKDOWN}:
        return _extract_plain_text_document(
            path=path,
            kind=kind,
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            redaction_policy=redaction_policy,
            warnings=warnings,
        )
    if kind == DocumentKind.DOCX:
        return _extract_docx_document(
            path=path,
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            redaction_policy=redaction_policy,
            warnings=warnings,
        )
    if kind == DocumentKind.PPTX:
        return _extract_pptx_document(
            path=path,
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            redaction_policy=redaction_policy,
            warnings=warnings,
        )
    return _extract_pdf_document(
        path=path,
        requested_preview_bytes=requested_preview_bytes,
        effective_preview_bytes=effective_preview_bytes,
        redaction_policy=redaction_policy,
        warnings=warnings,
    )


def _extract_plain_text_document(
    *,
    path: Path,
    kind: DocumentKind,
    requested_preview_bytes: int,
    effective_preview_bytes: int,
    redaction_policy: DocumentRedactionPolicy,
    warnings: list[str],
) -> DocumentExtraction:
    if effective_preview_bytes == 0:
        return _metadata_only_extraction(
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            strategy=f"{kind.value}_metadata_only",
            parser_kind="plain_text",
            read_limits=_plain_text_read_limits(effective_preview_bytes),
        )

    try:
        raw = path.read_bytes()[: effective_preview_bytes + _REDACTION_LOOKAHEAD_BYTES + 1]
    except OSError as exc:
        warnings.append(f"cannot read document preview {path}: {exc}")
        return _metadata_only_extraction(
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            strategy=f"{kind.value}_preview_unavailable",
            parser_kind="plain_text",
            read_limits=_plain_text_read_limits(effective_preview_bytes),
        )

    decoded = raw.decode("utf-8-sig", errors="replace")
    strategy = f"{kind.value}_bounded_bytes"
    preview = _finalize_preview(decoded, effective_preview_bytes, redaction_policy)
    return DocumentExtraction(
        preview_text=preview.text if preview.returned_bytes else None,
        requested_preview_bytes=requested_preview_bytes,
        effective_preview_bytes=effective_preview_bytes,
        returned_preview_bytes=preview.returned_bytes,
        preview_truncated=len(raw) > effective_preview_bytes or preview.truncated,
        preview_strategy=strategy,
        parser_provenance=_parser_provenance(
            parser_kind="plain_text",
            strategy=strategy,
            read_limits=_plain_text_read_limits(effective_preview_bytes),
        ),
        preview_redacted=preview.redacted,
        redaction_count=preview.redaction_count,
        redaction_kinds=preview.redaction_kinds,
    )


def _extract_docx_document(
    *,
    path: Path,
    requested_preview_bytes: int,
    effective_preview_bytes: int,
    redaction_policy: DocumentRedactionPolicy,
    warnings: list[str],
) -> DocumentExtraction:
    return _extract_openxml_document(
        path=path,
        requested_preview_bytes=requested_preview_bytes,
        effective_preview_bytes=effective_preview_bytes,
        redaction_policy=redaction_policy,
        text_part_names=("word/document.xml",),
        strategy="docx_openxml_text",
        warnings=warnings,
    )


def _extract_pptx_document(
    *,
    path: Path,
    requested_preview_bytes: int,
    effective_preview_bytes: int,
    redaction_policy: DocumentRedactionPolicy,
    warnings: list[str],
) -> DocumentExtraction:
    try:
        with zipfile.ZipFile(path) as archive:
            names = tuple(_bounded_openxml_names(archive, path, warnings))
            slide_names = tuple(
                sorted(
                    (
                        name
                        for name in names
                        if name.startswith("ppt/slides/slide") and name.endswith(".xml")
                    ),
                    key=_slide_sort_key,
                )
            )
            return _extract_openxml_from_archive(
                archive=archive,
                path=path,
                requested_preview_bytes=requested_preview_bytes,
                effective_preview_bytes=effective_preview_bytes,
                redaction_policy=redaction_policy,
                text_part_names=slide_names,
                strategy="pptx_openxml_text",
                warnings=warnings,
            )
    except (OSError, zipfile.BadZipFile) as exc:
        warnings.append(f"cannot open PPTX document {path}: {exc}")
        return _metadata_only_extraction(
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            strategy="pptx_preview_unavailable",
            parser_kind="openxml",
            read_limits=_openxml_read_limits(effective_preview_bytes),
        )


def _extract_openxml_document(
    *,
    path: Path,
    requested_preview_bytes: int,
    effective_preview_bytes: int,
    redaction_policy: DocumentRedactionPolicy,
    text_part_names: tuple[str, ...],
    strategy: str,
    warnings: list[str],
) -> DocumentExtraction:
    try:
        with zipfile.ZipFile(path) as archive:
            _bounded_openxml_names(archive, path, warnings)
            return _extract_openxml_from_archive(
                archive=archive,
                path=path,
                requested_preview_bytes=requested_preview_bytes,
                effective_preview_bytes=effective_preview_bytes,
                redaction_policy=redaction_policy,
                text_part_names=text_part_names,
                strategy=strategy,
                warnings=warnings,
            )
    except (OSError, zipfile.BadZipFile) as exc:
        warnings.append(f"cannot open OpenXML document {path}: {exc}")
        return _metadata_only_extraction(
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            strategy=f"{strategy}_unavailable",
            parser_kind="openxml",
            read_limits=_openxml_read_limits(effective_preview_bytes),
        )


def _extract_openxml_from_archive(
    *,
    archive: zipfile.ZipFile,
    path: Path,
    requested_preview_bytes: int,
    effective_preview_bytes: int,
    redaction_policy: DocumentRedactionPolicy,
    text_part_names: tuple[str, ...],
    strategy: str,
    warnings: list[str],
) -> DocumentExtraction:
    properties = _read_openxml_core_properties(archive, path, warnings)
    if effective_preview_bytes == 0:
        return _metadata_only_extraction(
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            strategy=f"{strategy}_metadata_only",
            parser_kind="openxml",
            read_limits=_openxml_read_limits(effective_preview_bytes),
            properties=properties,
        )

    text_fragments: list[str] = []
    truncated_by_part_size = False
    for part_name in text_part_names:
        part = _read_openxml_part(archive, path, part_name, warnings)
        if part is None:
            continue
        if len(part) >= _MAX_OPENXML_PART_BYTES:
            truncated_by_part_size = True
        text = _openxml_text(part, path, part_name, warnings)
        if text:
            text_fragments.append(text)

    preview = _finalize_preview(
        "\n".join(text_fragments),
        effective_preview_bytes,
        redaction_policy,
    )
    if preview.returned_bytes == 0:
        warnings.append(f"content preview unavailable for OpenXML document {path}: no text found")
    return DocumentExtraction(
        preview_text=preview.text if preview.returned_bytes else None,
        requested_preview_bytes=requested_preview_bytes,
        effective_preview_bytes=effective_preview_bytes,
        returned_preview_bytes=preview.returned_bytes,
        preview_truncated=truncated_by_part_size or preview.truncated,
        preview_strategy=strategy,
        parser_provenance=_parser_provenance(
            parser_kind="openxml",
            strategy=strategy,
            read_limits=_openxml_read_limits(effective_preview_bytes),
        ),
        preview_redacted=preview.redacted,
        redaction_count=preview.redaction_count,
        redaction_kinds=preview.redaction_kinds,
        properties=properties,
    )


def _extract_pdf_document(
    *,
    path: Path,
    requested_preview_bytes: int,
    effective_preview_bytes: int,
    redaction_policy: DocumentRedactionPolicy,
    warnings: list[str],
) -> DocumentExtraction:
    try:
        with path.open("rb") as handle:
            pdf_bytes = handle.read(_MAX_PDF_BYTES_TO_SCAN + 1)
    except OSError as exc:
        warnings.append(f"cannot read PDF document metadata {path}: {exc}")
        return _metadata_only_extraction(
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            strategy="pdf_preview_unavailable",
            parser_kind="pdf_best_effort",
            read_limits=_pdf_read_limits(effective_preview_bytes),
        )

    scanned_bytes = pdf_bytes[:_MAX_PDF_BYTES_TO_SCAN]
    properties: dict[str, Any] = {
        "pdf_scan_bytes": len(scanned_bytes),
        "pdf_scan_truncated": len(pdf_bytes) > _MAX_PDF_BYTES_TO_SCAN,
        "pdf_page_count_estimate": len(_PDF_PAGE_RE.findall(scanned_bytes)),
        "pdf_encrypted": b"/Encrypt" in scanned_bytes,
    }
    title = _pdf_info_string(scanned_bytes, "Title")
    author = _pdf_info_string(scanned_bytes, "Author")
    if title:
        properties["document_title"] = title
    if author:
        properties["document_author"] = author

    if effective_preview_bytes == 0:
        return _metadata_only_extraction(
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            strategy="pdf_metadata_only",
            parser_kind="pdf_best_effort",
            read_limits=_pdf_read_limits(effective_preview_bytes),
            properties=properties,
        )
    if properties["pdf_encrypted"]:
        warnings.append(f"content preview unavailable for encrypted PDF document {path}")
        return _metadata_only_extraction(
            requested_preview_bytes=requested_preview_bytes,
            effective_preview_bytes=effective_preview_bytes,
            strategy="pdf_encrypted_metadata_only",
            parser_kind="pdf_best_effort",
            read_limits=_pdf_read_limits(effective_preview_bytes),
            properties=properties,
        )

    fragments = _pdf_text_fragments(scanned_bytes)
    strategy = "pdf_best_effort_text"
    preview = _finalize_preview(" ".join(fragments), effective_preview_bytes, redaction_policy)
    if preview.returned_bytes == 0:
        warnings.append(
            f"content preview unavailable for PDF document {path}: "
            "no extractable text found by built-in parser"
        )
    return DocumentExtraction(
        preview_text=preview.text if preview.returned_bytes else None,
        requested_preview_bytes=requested_preview_bytes,
        effective_preview_bytes=effective_preview_bytes,
        returned_preview_bytes=preview.returned_bytes,
        preview_truncated=len(pdf_bytes) > _MAX_PDF_BYTES_TO_SCAN or preview.truncated,
        preview_strategy=strategy,
        parser_provenance=_parser_provenance(
            parser_kind="pdf_best_effort",
            strategy=strategy,
            read_limits=_pdf_read_limits(effective_preview_bytes),
        ),
        preview_redacted=preview.redacted,
        redaction_count=preview.redaction_count,
        redaction_kinds=preview.redaction_kinds,
        properties=properties,
    )


def _metadata_only_extraction(
    *,
    requested_preview_bytes: int,
    effective_preview_bytes: int,
    strategy: str,
    parser_kind: str,
    read_limits: Mapping[str, int],
    properties: dict[str, Any] | None = None,
) -> DocumentExtraction:
    return DocumentExtraction(
        preview_text=None,
        requested_preview_bytes=requested_preview_bytes,
        effective_preview_bytes=effective_preview_bytes,
        returned_preview_bytes=0,
        preview_truncated=False,
        preview_strategy=strategy,
        parser_provenance=_parser_provenance(
            parser_kind=parser_kind,
            strategy=strategy,
            read_limits=read_limits,
        ),
        properties=properties or {},
    )


def _parser_provenance(
    *,
    parser_kind: str,
    strategy: str,
    read_limits: Mapping[str, int],
) -> DocumentParserProvenance:
    return DocumentParserProvenance(
        parser_name=_DOCUMENT_PARSER_NAME,
        parser_version=_DOCUMENT_COLLECTOR_VERSION,
        parser_kind=parser_kind,
        strategy=strategy,
        read_limits=tuple(sorted((key, int(value)) for key, value in read_limits.items())),
        external_dependency=False,
    )


def _common_preview_read_limits(effective_preview_bytes: int) -> dict[str, int]:
    return {
        "max_content_preview_bytes": _MAX_CONTENT_PREVIEW_BYTES,
        "effective_preview_bytes": effective_preview_bytes,
    }


def _plain_text_read_limits(effective_preview_bytes: int) -> dict[str, int]:
    return {
        **_common_preview_read_limits(effective_preview_bytes),
        "redaction_lookahead_bytes": _REDACTION_LOOKAHEAD_BYTES,
    }


def _openxml_read_limits(effective_preview_bytes: int) -> dict[str, int]:
    return {
        **_common_preview_read_limits(effective_preview_bytes),
        "max_openxml_members": _MAX_OPENXML_MEMBERS,
        "max_openxml_part_bytes": _MAX_OPENXML_PART_BYTES,
    }


def _pdf_read_limits(effective_preview_bytes: int) -> dict[str, int]:
    return {
        **_common_preview_read_limits(effective_preview_bytes),
        "max_pdf_bytes_to_scan": _MAX_PDF_BYTES_TO_SCAN,
        "max_pdf_stream_bytes": _MAX_PDF_STREAM_BYTES,
    }


def _read_openxml_core_properties(
    archive: zipfile.ZipFile,
    path: Path,
    warnings: list[str],
) -> dict[str, Any]:
    part = _read_openxml_part(archive, path, "docProps/core.xml", warnings, warn_missing=False)
    if part is None:
        return {}
    try:
        root = ElementTree.fromstring(part)
    except ElementTree.ParseError as exc:
        warnings.append(f"cannot parse OpenXML core properties {path}: {exc}")
        return {}

    properties: dict[str, Any] = {}
    for element in root.iter():
        property_name = _OPENXML_CORE_PROPERTY_TAGS.get(element.tag)
        if property_name is not None and element.text:
            properties[property_name] = _normalize_preview_text(element.text)
    return properties


def _bounded_openxml_names(
    archive: zipfile.ZipFile,
    path: Path,
    warnings: list[str],
) -> tuple[str, ...]:
    infos = archive.infolist()
    if len(infos) > _MAX_OPENXML_MEMBERS:
        warnings.append(
            f"OpenXML document {path} has {len(infos)} archive members; "
            f"only the first {_MAX_OPENXML_MEMBERS} are inspected"
        )
    return tuple(info.filename for info in infos[:_MAX_OPENXML_MEMBERS])


def _read_openxml_part(
    archive: zipfile.ZipFile,
    path: Path,
    part_name: str,
    warnings: list[str],
    *,
    warn_missing: bool = True,
) -> bytes | None:
    try:
        info = archive.getinfo(part_name)
    except KeyError:
        if warn_missing:
            warnings.append(f"OpenXML part {part_name} is missing in {path}")
        return None
    if info.file_size > _MAX_OPENXML_PART_BYTES:
        warnings.append(
            f"OpenXML part {part_name} in {path} is too large for preview; "
            f"inspecting first {_MAX_OPENXML_PART_BYTES} bytes"
        )
    try:
        with archive.open(info) as handle:
            return handle.read(_MAX_OPENXML_PART_BYTES)
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        warnings.append(f"cannot read OpenXML part {part_name} in {path}: {exc}")
        return None


def _openxml_text(
    part: bytes,
    path: Path,
    part_name: str,
    warnings: list[str],
) -> str:
    try:
        root = ElementTree.fromstring(part)
    except ElementTree.ParseError as exc:
        warnings.append(f"cannot parse OpenXML text part {part_name} in {path}: {exc}")
        return ""

    fragments: list[str] = []
    for element in root.iter():
        local_name = _xml_local_name(element.tag)
        if local_name == "t" and element.text:
            fragments.append(element.text)
        elif local_name in {"tab"}:
            fragments.append("\t")
        elif local_name in {"br", "p"}:
            fragments.append("\n")
    return "".join(fragments)


def _pdf_text_fragments(pdf_bytes: bytes) -> tuple[str, ...]:
    fragments: list[str] = []
    for match in _PDF_STREAM_RE.finditer(pdf_bytes):
        stream_dictionary = match.group("dictionary")
        stream_body = match.group("body")
        stream_bytes = _decode_pdf_stream(stream_dictionary, stream_body)
        if not _looks_like_pdf_text_stream(stream_bytes):
            continue
        fragments.extend(
            _decode_pdf_literal(raw) for raw in _iter_pdf_literal_strings(stream_bytes)
        )
        fragments.extend(_decode_pdf_hex(raw) for raw in _iter_pdf_hex_strings(stream_bytes))
    return tuple(fragment for fragment in fragments if fragment.strip())


def _decode_pdf_stream(stream_dictionary: bytes, stream_body: bytes) -> bytes:
    body = stream_body[:_MAX_PDF_STREAM_BYTES]
    if b"FlateDecode" not in stream_dictionary:
        return body
    try:
        decompressor = zlib.decompressobj()
        return decompressor.decompress(body, _MAX_PDF_STREAM_BYTES)
    except zlib.error:
        return b""


def _looks_like_pdf_text_stream(stream_bytes: bytes) -> bool:
    return any(operator in stream_bytes for operator in (b"Tj", b"TJ", b" ET", b"Td", b"Tm"))


def _iter_pdf_literal_strings(stream_bytes: bytes) -> Iterator[bytes]:
    index = 0
    length = len(stream_bytes)
    while index < length:
        if stream_bytes[index] != 0x28:
            index += 1
            continue

        index += 1
        depth = 1
        escaped = False
        value = bytearray()
        while index < length and depth > 0:
            current = stream_bytes[index]
            index += 1
            if escaped:
                value.append(current)
                escaped = False
                continue
            if current == 0x5C:
                value.append(current)
                escaped = True
                continue
            if current == 0x28:
                depth += 1
                value.append(current)
                continue
            if current == 0x29:
                depth -= 1
                if depth > 0:
                    value.append(current)
                continue
            value.append(current)
        if value:
            yield bytes(value)


def _iter_pdf_hex_strings(stream_bytes: bytes) -> Iterator[bytes]:
    for match in _PDF_HEX_STRING_RE.finditer(stream_bytes):
        hex_text = re.sub(rb"\s+", b"", match.group(1))
        if not hex_text:
            continue
        if len(hex_text) % 2:
            hex_text += b"0"
        try:
            yield bytes.fromhex(hex_text.decode("ascii"))
        except ValueError:
            continue


def _decode_pdf_literal(raw: bytes) -> str:
    output = bytearray()
    index = 0
    while index < len(raw):
        current = raw[index]
        index += 1
        if current != 0x5C:
            output.append(current)
            continue
        if index >= len(raw):
            break
        escaped = raw[index]
        index += 1
        if escaped in b"nrtbf":
            escaped_control_chars = {
                ord("n"): 10,
                ord("r"): 13,
                ord("t"): 9,
                ord("b"): 8,
                ord("f"): 12,
            }
            output.append(escaped_control_chars[escaped])
            continue
        if escaped in b"()\\":
            output.append(escaped)
            continue
        if 48 <= escaped <= 55:
            octal = bytes([escaped])
            for _ in range(2):
                if index < len(raw) and 48 <= raw[index] <= 55:
                    octal += bytes([raw[index]])
                    index += 1
            output.append(int(octal, 8))
            continue
        output.append(escaped)
    return _decode_pdf_bytes(bytes(output))


def _decode_pdf_hex(raw: bytes) -> str:
    return _decode_pdf_bytes(raw)


def _decode_pdf_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _pdf_info_string(pdf_bytes: bytes, key: str) -> str | None:
    key_bytes = re.escape(f"/{key}".encode("ascii"))
    match = re.search(
        key_bytes + rb"\s*(\((?P<literal>(?:\\.|[^\\)])*)\)|<(?P<hex>[0-9A-Fa-f\s]+)>)",
        pdf_bytes,
        re.DOTALL,
    )
    if match is None:
        return None
    literal = match.group("literal")
    if literal is not None:
        value = _decode_pdf_literal(literal)
    else:
        hex_value = match.group("hex")
        if hex_value is None:
            return None
        value = _decode_pdf_hex(bytes.fromhex(re.sub(rb"\s+", b"", hex_value).decode("ascii")))
    normalized = _normalize_preview_text(value)
    return normalized or None


def _finalize_preview(
    text: str,
    limit: int,
    redaction_policy: DocumentRedactionPolicy,
) -> FinalizedPreview:
    normalized = _normalize_preview_text(text)
    redacted_text, redaction_count, redaction_kinds = _redact_preview_text(
        normalized,
        redaction_policy,
    )
    preview_text, truncated = _truncate_to_utf8_bytes(redacted_text, limit)
    return FinalizedPreview(
        text=preview_text,
        returned_bytes=len(preview_text.encode("utf-8")),
        truncated=truncated,
        redacted=redaction_count > 0,
        redaction_count=redaction_count,
        redaction_kinds=redaction_kinds,
    )


def _redact_preview_text(
    text: str,
    redaction_policy: DocumentRedactionPolicy,
) -> tuple[str, int, tuple[str, ...]]:
    redacted = text
    redaction_counts: dict[str, int] = {}

    for rule in _REDACTION_RULE_ORDER:
        if rule not in redaction_policy.rules:
            continue
        redacted, count = _apply_redaction_rule(rule, redacted)
        _record_redaction(redaction_counts, rule.value, count)

    return redacted, sum(redaction_counts.values()), tuple(sorted(redaction_counts))


def _apply_redaction_rule(rule: DocumentRedactionRule, text: str) -> tuple[str, int]:
    if rule == DocumentRedactionRule.PRIVATE_KEY:
        return _PRIVATE_KEY_RE.subn("[REDACTED:private-key]", text)
    if rule == DocumentRedactionRule.JWT:
        return _JWT_RE.subn("[REDACTED:jwt]", text)
    if rule == DocumentRedactionRule.BEARER_TOKEN:
        return _BEARER_TOKEN_RE.subn("Bearer [REDACTED:token]", text)
    if rule == DocumentRedactionRule.SECRET_ASSIGNMENT:
        return _SECRET_ASSIGNMENT_RE.subn(_redact_secret_assignment, text)
    if rule == DocumentRedactionRule.EMAIL:
        return _EMAIL_RE.subn("[REDACTED:email]", text)
    if rule == DocumentRedactionRule.URL_CREDENTIAL:
        return _URL_CREDENTIAL_RE.subn(_redact_url_credential, text)
    if rule == DocumentRedactionRule.URL_SENSITIVE_QUERY:
        return _URL_SENSITIVE_QUERY_RE.subn(_redact_url_sensitive_query, text)
    if rule == DocumentRedactionRule.LONG_OPAQUE_TOKEN:
        return _LONG_OPAQUE_TOKEN_RE.subn("[REDACTED:opaque-token]", text)
    raise ValueError(f"unsupported document redaction rule: {rule}")


def _record_redaction(redaction_counts: dict[str, int], kind: str, count: int) -> None:
    if count > 0:
        redaction_counts[kind] = redaction_counts.get(kind, 0) + count


def _redact_secret_assignment(match: re.Match[str]) -> str:
    return f"{match.group(1)}=[REDACTED:secret]"


def _redact_url_credential(match: re.Match[str]) -> str:
    return f"{match.group(1)}[REDACTED:credential]@"


def _redact_url_sensitive_query(match: re.Match[str]) -> str:
    return f"{match.group(1)}[REDACTED:url-secret]"


def _normalize_preview_text(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _CONTROL_CHARS_RE.sub(" ", normalized)
    normalized = "\n".join(_WHITESPACE_RE.sub(" ", line).strip() for line in normalized.split("\n"))
    return normalized.strip()


def _truncate_to_utf8_bytes(text: str, limit: int) -> tuple[str, bool]:
    if limit <= 0:
        return "", bool(text)
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, False
    truncated = encoded[:limit]
    while truncated:
        try:
            return truncated.decode("utf-8"), True
        except UnicodeDecodeError:
            truncated = truncated[:-1]
    return "", True


def _effective_preview_bytes(context: CollectionContext, warnings: list[str]) -> int:
    if context.content_preview_bytes <= _MAX_CONTENT_PREVIEW_BYTES:
        return context.content_preview_bytes
    warnings.append(
        "content preview byte request capped at "
        f"{_MAX_CONTENT_PREVIEW_BYTES} bytes per document"
    )
    return _MAX_CONTENT_PREVIEW_BYTES


def _document_summary(name: str, kind: DocumentKind, preview_available: bool) -> str:
    if preview_available:
        return (
            f"A {kind.value} document named {name} was observed with an explicitly "
            "bounded content preview."
        )
    return f"A {kind.value} document named {name} was observed with metadata only."


def _document_kind(path: Path) -> DocumentKind | None:
    return _DOCUMENT_EXTENSIONS.get(path.suffix.lower())


def _is_supported_document(path: Path) -> bool:
    return _document_kind(path) is not None


def _safe_resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def _path_uri(path: Path) -> str:
    try:
        return path.as_uri()
    except ValueError:
        return f"file://{path}"


def _is_regular_file(path_stat: os.stat_result) -> bool:
    return stat.S_ISREG(path_stat.st_mode)


def _is_directory(path: Path, path_stat: os.stat_result, follow_symlinks: bool) -> bool:
    if follow_symlinks:
        try:
            return path.is_dir()
        except OSError:
            return False
    return stat.S_ISDIR(path_stat.st_mode)


def _is_hidden(path: Path, path_stat: os.stat_result) -> bool:
    if path.name.startswith("."):
        return True
    windows_hidden_attribute = 0x2
    return bool(getattr(path_stat, "st_file_attributes", 0) & windows_hidden_attribute)


def _slide_sort_key(name: str) -> tuple[int, str]:
    match = re.search(r"slide(\d+)\.xml$", name)
    if match is None:
        return (0, name)
    return (int(match.group(1)), name)


def _xml_local_name(tag: str) -> str:
    if "}" not in tag:
        return tag
    return tag.rsplit("}", 1)[1]
