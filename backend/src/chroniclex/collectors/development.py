"""Development-source collector for repositories and technology manifests."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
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

MANIFEST_TECHNOLOGIES: dict[str, tuple[str, ...]] = {
    "package.json": ("JavaScript", "TypeScript"),
    "requirements.txt": ("Python",),
    "pyproject.toml": ("Python",),
    "Cargo.toml": ("Rust",),
    "pom.xml": ("Java", "Maven"),
    "build.gradle": ("Java", "Gradle"),
    "go.mod": ("Go",),
    "composer.json": ("PHP",),
    "Gemfile": ("Ruby",),
    "mix.exs": ("Elixir",),
    "pubspec.yaml": ("Dart", "Flutter"),
}


class DevelopmentSourceCollector:
    """Detect projects, repositories, and technology-learning evidence."""

    manifest = CollectorManifest(
        name="development_sources",
        version="0.1.0",
        description=(
            "Detects repositories and common package manifests to infer project "
            "timelines and technologies."
        ),
        supported_platforms=("windows", "macos", "linux"),
        capabilities=(CollectorCapability.METADATA, CollectorCapability.DEVELOPMENT_CONTEXT),
        safety_notes=(
            "Reads only directory entries and manifest filenames in this foundation slice.",
            "Does not inspect source code contents.",
        ),
    )

    def collect(self, context: CollectionContext) -> CollectionResult:
        started = utc_now()
        events: list[LifeEvent] = []
        warnings: list[str] = []
        visited_projects: set[Path] = set()
        visited_directories = 0
        self._emit_progress(context, stage="started")

        for directory in self._iter_directories(context, warnings):
            self._raise_if_cancelled(context)
            visited_directories += 1
            manifests = sorted(
                name for name in MANIFEST_TECHNOLOGIES if (directory / name).exists()
            )
            has_git = (directory / ".git").exists()
            if not manifests and not has_git:
                self._emit_progress(
                    context,
                    stage="walking",
                    visited=visited_directories,
                    events=len(events),
                    current_path=str(_safe_resolve(directory)),
                )
                continue
            resolved = _safe_resolve(directory)
            if resolved in visited_projects:
                self._emit_progress(
                    context,
                    stage="walking",
                    visited=visited_directories,
                    events=len(events),
                    current_path=str(resolved),
                )
                continue
            visited_projects.add(resolved)
            project_events = self._events_for_project(directory, manifests, has_git, context)
            events.extend(project_events)
            self._emit_progress(
                context,
                stage="walking",
                visited=visited_directories,
                events=len(events),
                current_path=str(resolved),
            )

        finished = utc_now()
        self._emit_progress(
            context,
            stage="completed",
            visited=visited_directories,
            events=len(events),
        )
        return CollectionResult(
            collector_name=self.manifest.name,
            started_at=started,
            finished_at=finished,
            events=tuple(events),
            warnings=tuple(warnings),
            stats={"projects": len(visited_projects), "events": len(events)},
        )

    def _iter_directories(
        self,
        context: CollectionContext,
        warnings: list[str],
    ) -> Iterator[Path]:
        stack: list[tuple[Path, int]] = [(root, 0) for root in context.roots]

        while stack:
            self._raise_if_cancelled(context)
            path, depth = stack.pop()
            if not path.exists():
                warnings.append(f"root does not exist: {path}")
                continue
            if not path.is_dir():
                continue
            if not context.include_hidden and path.name.startswith("."):
                continue

            yield path
            if depth >= context.max_depth:
                continue

            try:
                children = sorted(path.iterdir(), key=lambda child: child.name.lower())
            except OSError as exc:
                warnings.append(f"cannot list {path}: {exc}")
                continue

            for child in reversed(children):
                if child.name in {".git", "node_modules", ".venv", "__pycache__"}:
                    continue
                if child.is_symlink() and not context.follow_symlinks:
                    continue
                if child.is_dir():
                    stack.append((child, depth + 1))

    def _events_for_project(
        self,
        directory: Path,
        manifests: list[str],
        has_git: bool,
        context: CollectionContext,
    ) -> list[LifeEvent]:
        resolved = _safe_resolve(directory)
        technologies = sorted(
            {
                technology
                for manifest in manifests
                for technology in MANIFEST_TECHNOLOGIES[manifest]
            }
        )
        occurred_at = _oldest_project_timestamp(directory, manifests)
        source_uri = _path_uri(resolved)
        project_entity = EntityRef(
            kind=EntityType.PROJECT,
            key=f"project:{resolved}",
            label=directory.name or str(resolved),
        )
        directory_entity = EntityRef(
            kind=EntityType.DIRECTORY,
            key=f"directory:{resolved}",
            label=directory.name or str(resolved),
        )
        project_event = LifeEvent.create(
            event_id=stable_event_id("development-project", str(resolved), manifests, has_git),
            event_type=EventType.PROJECT_DETECTED,
            occurred_at=occurred_at,
            title=f"Project detected: {directory.name or resolved}",
            summary=f"Development project evidence was found at {resolved}.",
            source=Evidence(
                source_uri=source_uri,
                collector=self.manifest.name,
                observed_at=context.started_at,
                confidence=0.95 if has_git or manifests else 0.75,
                attributes={"has_git": has_git, "manifest_count": len(manifests)},
            ),
            metadata={
                "path": str(resolved),
                "manifests": manifests,
                "has_git": has_git,
                "technologies": technologies,
            },
            entities=(project_entity, directory_entity),
            relationships=(
                Relationship(
                    source=project_entity,
                    target=directory_entity,
                    relationship_type=RelationshipType.EVIDENCED_BY,
                    confidence=1.0,
                ),
            ),
            confidence=0.95 if has_git or manifests else 0.75,
        )

        technology_events = [
            self._technology_event(
                technology=technology,
                project_entity=project_entity,
                project_path=resolved,
                occurred_at=occurred_at,
                source_uri=source_uri,
                context=context,
                manifests=manifests,
            )
            for technology in technologies
        ]
        return [project_event, *technology_events]

    def _technology_event(
        self,
        *,
        technology: str,
        project_entity: EntityRef,
        project_path: Path,
        occurred_at: datetime,
        source_uri: str,
        context: CollectionContext,
        manifests: list[str],
    ) -> LifeEvent:
        technology_entity = EntityRef(
            kind=EntityType.TECHNOLOGY,
            key=f"technology:{technology.lower()}",
            label=technology,
        )
        confidence = (
            0.82
            if technology in {"JavaScript", "TypeScript"} and "package.json" in manifests
            else 0.9
        )
        return LifeEvent.create(
            event_id=stable_event_id(
                "development-technology",
                str(project_path),
                technology,
                manifests,
            ),
            event_type=EventType.TECHNOLOGY_OBSERVED,
            occurred_at=occurred_at,
            title=f"Technology observed: {technology}",
            summary=f"{technology} evidence was observed in project {project_entity.label}.",
            source=Evidence(
                source_uri=source_uri,
                collector=self.manifest.name,
                observed_at=context.started_at,
                confidence=confidence,
                attributes={"project": str(project_path), "manifests": manifests},
            ),
            metadata={
                "technology": technology,
                "project_path": str(project_path),
                "manifests": manifests,
            },
            entities=(project_entity, technology_entity),
            relationships=(
                Relationship(
                    source=project_entity,
                    target=technology_entity,
                    relationship_type=RelationshipType.HAS_TECHNOLOGY,
                    confidence=confidence,
                ),
            ),
            confidence=confidence,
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
            raise CollectionCancelledError("development source collection cancelled")


def _oldest_project_timestamp(directory: Path, manifests: list[str]) -> datetime:
    timestamps: list[float] = []
    for name in manifests:
        try:
            timestamps.append((directory / name).stat().st_mtime)
        except OSError:
            continue
    if not timestamps:
        try:
            timestamps.append(directory.stat().st_mtime)
        except OSError:
            timestamps.append(0.0)
    return utc_from_timestamp(min(timestamps))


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
