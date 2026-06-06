"""Cross-platform filesystem metadata collector."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path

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

_DOCUMENT_EXTENSIONS = {".doc", ".docx", ".md", ".pdf", ".ppt", ".pptx", ".rtf", ".txt"}
_PHOTO_EXTENSIONS = {
    ".arw",
    ".dng",
    ".gif",
    ".heic",
    ".jpeg",
    ".jpg",
    ".png",
    ".raw",
    ".tiff",
    ".webp",
}
_VIDEO_EXTENSIONS = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm", ".wmv"}
_AUDIO_EXTENSIONS = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".wav"}
_ARCHIVE_EXTENSIONS = {".7z", ".gz", ".rar", ".tar", ".zip"}
_CODE_EXTENSIONS = {
    ".c",
    ".cpp",
    ".cs",
    ".css",
    ".go",
    ".html",
    ".java",
    ".js",
    ".json",
    ".kt",
    ".php",
    ".py",
    ".rs",
    ".sql",
    ".swift",
    ".toml",
    ".ts",
    ".tsx",
    ".xml",
    ".yaml",
    ".yml",
}


class FileSystemCollector:
    """Collect file and directory metadata without reading content by default."""

    manifest = CollectorManifest(
        name="filesystem",
        version="0.1.0",
        description=(
            "Scans explicit local roots for file metadata, timestamps, categories, "
            "and structure."
        ),
        supported_platforms=("windows", "macos", "linux"),
        capabilities=(CollectorCapability.METADATA, CollectorCapability.DIRECTORY_STRUCTURE),
        safety_notes=(
            "Scans only caller-provided roots.",
            "Does not read file bodies unless a future content collector is explicitly enabled.",
            "Does not follow symlinks unless the run context opts in.",
        ),
    )

    def collect(self, context: CollectionContext) -> CollectionResult:
        started = utc_now()
        events: list[LifeEvent] = []
        warnings: list[str] = []
        visited: set[Path] = set()
        self._emit_progress(context, stage="started")

        for root in context.roots:
            self._raise_if_cancelled(context)
            if not root.exists():
                warnings.append(f"root does not exist: {root}")
                continue
            for path, depth, path_stat in self._walk(root, context, warnings):
                resolved = self._safe_resolve(path)
                if resolved in visited:
                    continue
                visited.add(resolved)
                if depth > context.max_depth:
                    continue
                self._raise_if_cancelled(context)
                event = self._event_for_path(path, path_stat, context)
                if event is not None:
                    events.append(event)
                self._emit_progress(
                    context,
                    stage="walking",
                    visited=len(visited),
                    events=len(events),
                    current_path=str(resolved),
                )

        finished = utc_now()
        self._emit_progress(
            context,
            stage="completed",
            visited=len(visited),
            events=len(events),
        )
        return CollectionResult(
            collector_name=self.manifest.name,
            started_at=started,
            finished_at=finished,
            events=tuple(events),
            warnings=tuple(warnings),
            stats={"roots": len(context.roots), "visited": len(visited), "events": len(events)},
        )

    def _walk(
        self,
        root: Path,
        context: CollectionContext,
        warnings: list[str],
    ) -> Iterator[tuple[Path, int, os.stat_result]]:
        stack: list[tuple[Path, int]] = [(root, 0)]

        while stack:
            self._raise_if_cancelled(context)
            path, depth = stack.pop()
            try:
                path_stat = path.stat() if context.follow_symlinks else path.lstat()
            except OSError as exc:
                warnings.append(f"cannot stat {path}: {exc}")
                continue

            if not context.include_hidden and _is_hidden(path, path_stat):
                continue

            yield path, depth, path_stat
            is_directory = _is_directory(path, path_stat, context.follow_symlinks)
            if not is_directory or depth >= context.max_depth:
                continue

            try:
                children = sorted(path.iterdir(), key=lambda child: child.name.lower())
            except OSError as exc:
                warnings.append(f"cannot list {path}: {exc}")
                continue

            for child in reversed(children):
                if child.is_symlink() and not context.follow_symlinks:
                    continue
                stack.append((child, depth + 1))

    def _event_for_path(
        self,
        path: Path,
        path_stat: os.stat_result,
        context: CollectionContext,
    ) -> LifeEvent | None:
        resolved = self._safe_resolve(path)
        is_directory = _is_directory(path, path_stat, context.follow_symlinks)
        is_file = stat.S_ISREG(path_stat.st_mode)
        if not is_directory and not is_file:
            return None

        source_uri = _path_uri(resolved)
        observed_at = context.started_at
        modified_at = utc_from_timestamp(path_stat.st_mtime)
        created_at = utc_from_timestamp(getattr(path_stat, "st_ctime", path_stat.st_mtime))
        accessed_at = utc_from_timestamp(getattr(path_stat, "st_atime", path_stat.st_mtime))

        if is_directory:
            directory_entity = EntityRef(
                kind=EntityType.DIRECTORY,
                key=f"directory:{resolved}",
                label=path.name or str(resolved),
            )
            metadata = {
                "path": str(resolved),
                "name": path.name or str(resolved),
                "created_at": created_at.isoformat(),
                "modified_at": modified_at.isoformat(),
                "accessed_at": accessed_at.isoformat(),
                "is_hidden": _is_hidden(path, path_stat),
            }
            return LifeEvent.create(
                event_id=stable_event_id(
                    "filesystem-directory",
                    str(resolved),
                    path_stat.st_mtime_ns,
                ),
                event_type=EventType.DIRECTORY_OBSERVED,
                occurred_at=modified_at,
                title=f"Directory observed: {path.name or resolved}",
                summary=f"Directory structure evidence was observed at {resolved}.",
                source=Evidence(
                    source_uri=source_uri,
                    collector=self.manifest.name,
                    observed_at=observed_at,
                    confidence=1.0,
                    attributes={"kind": "directory"},
                ),
                metadata=metadata,
                entities=(directory_entity,),
            )

        file_entity = EntityRef(kind=EntityType.FILE, key=f"file:{resolved}", label=path.name)
        directory_entity = EntityRef(
            kind=EntityType.DIRECTORY,
            key=f"directory:{resolved.parent}",
            label=resolved.parent.name or str(resolved.parent),
        )
        category = categorize_file(path)
        metadata = {
            "path": str(resolved),
            "directory": str(resolved.parent),
            "name": path.name,
            "extension": path.suffix.lower(),
            "category": category,
            "size_bytes": path_stat.st_size,
            "created_at": created_at.isoformat(),
            "modified_at": modified_at.isoformat(),
            "accessed_at": accessed_at.isoformat(),
            "is_hidden": _is_hidden(path, path_stat),
        }
        return LifeEvent.create(
            event_id=stable_event_id(
                "filesystem-file",
                str(resolved),
                path_stat.st_mtime_ns,
                path_stat.st_size,
            ),
            event_type=EventType.FILE_OBSERVED,
            occurred_at=modified_at,
            title=f"File observed: {path.name}",
            summary=f"A {category} file named {path.name} was observed in {resolved.parent}.",
            source=Evidence(
                source_uri=source_uri,
                collector=self.manifest.name,
                observed_at=observed_at,
                confidence=1.0,
                attributes={"kind": "file", "metadata_only": True},
            ),
            metadata=metadata,
            entities=(file_entity, directory_entity),
            relationships=(
                Relationship(
                    source=file_entity,
                    target=directory_entity,
                    relationship_type=RelationshipType.LOCATED_IN,
                    confidence=1.0,
                ),
            ),
        )

    @staticmethod
    def _safe_resolve(path: Path) -> Path:
        try:
            return path.resolve()
        except OSError:
            return path.absolute()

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
            raise CollectionCancelledError("filesystem collection cancelled")


def categorize_file(path: Path | str) -> str:
    extension = Path(path).suffix.lower()
    if extension in _DOCUMENT_EXTENSIONS:
        return "document"
    if extension in _PHOTO_EXTENSIONS:
        return "photo"
    if extension in _VIDEO_EXTENSIONS:
        return "video"
    if extension in _AUDIO_EXTENSIONS:
        return "audio"
    if extension in _ARCHIVE_EXTENSIONS:
        return "archive"
    if extension in _CODE_EXTENSIONS:
        return "code"
    return "other"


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


def _path_uri(path: Path) -> str:
    try:
        return path.as_uri()
    except ValueError:
        return f"file://{path}"
