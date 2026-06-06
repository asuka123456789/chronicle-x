"""Plugin-facing collector contracts."""

from __future__ import annotations

import platform
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from chroniclex.core.time import utc_now
from chroniclex.domain.events import LifeEvent


class CollectorCapability(StrEnum):
    """Capabilities declared by collectors for permission and UX messaging."""

    METADATA = "metadata"
    CONTENT_PREVIEW = "content_preview"
    DIRECTORY_STRUCTURE = "directory_structure"
    BROWSER_HISTORY = "browser_history"
    EXIF = "exif"
    DEVELOPMENT_CONTEXT = "development_context"


@dataclass(frozen=True, slots=True)
class CollectorManifest:
    """Metadata needed to install, display, and safely run a collector."""

    name: str
    version: str
    description: str
    supported_platforms: tuple[str, ...]
    capabilities: tuple[CollectorCapability, ...]
    safety_notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("collector manifest name is required")
        if not self.version:
            raise ValueError("collector manifest version is required")
        object.__setattr__(
            self,
            "capabilities",
            tuple(CollectorCapability(capability) for capability in self.capabilities),
        )

    def supports_current_platform(self) -> bool:
        platform = current_platform_label()
        return platform in self.supported_platforms or "all" in self.supported_platforms


@dataclass(frozen=True, slots=True)
class CollectionProgress:
    """Coarse, privacy-aware progress emitted during collector runs."""

    collector_name: str
    stage: str
    visited: int = 0
    events: int = 0
    current_path: str | None = None
    message: str | None = None


ProgressSink = Callable[[CollectionProgress], None]
CancellationCheck = Callable[[], bool]


class CollectionCancelledError(RuntimeError):
    """Raised when a cooperative collector run is cancelled by its owner."""


@dataclass(frozen=True, slots=True)
class CollectionContext:
    """Run configuration passed to collectors."""

    roots: tuple[Path, ...]
    started_at: datetime = field(default_factory=utc_now)
    max_depth: int = 8
    max_events_per_source: int = 1000
    include_hidden: bool = False
    follow_symlinks: bool = False
    content_preview_bytes: int = 0
    document_redaction_policy: str = "default"
    document_redaction_rules: tuple[str, ...] = ()
    include_precise_locations: bool = False
    progress_sink: ProgressSink | None = field(default=None, compare=False, repr=False)
    cancellation_check: CancellationCheck | None = field(
        default=None,
        compare=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if self.max_depth < 0:
            raise ValueError("max_depth must be non-negative")
        if self.max_events_per_source < 1:
            raise ValueError("max_events_per_source must be positive")
        if self.content_preview_bytes < 0:
            raise ValueError("content_preview_bytes must be non-negative")
        normalized_roots = tuple(Path(root).expanduser().resolve() for root in self.roots)
        object.__setattr__(self, "roots", normalized_roots)
        object.__setattr__(
            self,
            "document_redaction_policy",
            str(self.document_redaction_policy),
        )
        object.__setattr__(
            self,
            "document_redaction_rules",
            tuple(str(rule) for rule in self.document_redaction_rules),
        )

    def cancellation_requested(self) -> bool:
        """Return whether the owner requested this collection run to stop."""

        return self.cancellation_check is not None and self.cancellation_check()


@dataclass(frozen=True, slots=True)
class CollectionResult:
    """Collector output with evidence-backed events and non-fatal warnings."""

    collector_name: str
    started_at: datetime
    finished_at: datetime
    events: tuple[LifeEvent, ...]
    warnings: tuple[str, ...] = ()
    stats: dict[str, int | float | str] = field(default_factory=dict)

    @property
    def event_count(self) -> int:
        return len(self.events)


class Collector(Protocol):
    """Protocol implemented by built-in and third-party collectors."""

    @property
    def manifest(self) -> CollectorManifest:
        """Collector metadata used for permission previews and routing."""

    def collect(self, context: CollectionContext) -> CollectionResult:
        """Collect local artifacts and return normalized events."""


@dataclass(frozen=True, slots=True)
class CollectorRegistration:
    """A collector plus the provenance needed for permission previews and audits."""

    collector: Collector
    origin: str = "builtin"
    trusted: bool = True
    enabled: bool = True
    package_name: str | None = None
    package_version: str | None = None
    entry_point_group: str | None = None
    entry_point_name: str | None = None
    entry_point_value: str | None = None


class CollectorRegistry:
    """Registry for built-in and independently installable collectors."""

    def __init__(self) -> None:
        self._registrations: dict[str, CollectorRegistration] = {}

    def register(
        self,
        collector: Collector,
        *,
        origin: str = "builtin",
        trusted: bool = True,
        enabled: bool = True,
        package_name: str | None = None,
        package_version: str | None = None,
        entry_point_group: str | None = None,
        entry_point_name: str | None = None,
        entry_point_value: str | None = None,
    ) -> None:
        name = collector.manifest.name
        if name in self._registrations:
            raise ValueError(f"collector already registered: {name}")
        self._registrations[name] = CollectorRegistration(
            collector=collector,
            origin=origin,
            trusted=trusted,
            enabled=enabled,
            package_name=package_name,
            package_version=package_version,
            entry_point_group=entry_point_group,
            entry_point_name=entry_point_name,
            entry_point_value=entry_point_value,
        )

    def get(self, name: str) -> Collector:
        try:
            return self._registrations[name].collector
        except KeyError as exc:
            raise KeyError(f"collector not registered: {name}") from exc

    def all(self) -> tuple[Collector, ...]:
        return tuple(registration.collector for registration in self._registrations.values())

    def supported(self) -> tuple[Collector, ...]:
        return tuple(
            registration.collector
            for registration in self._registrations.values()
            if registration.collector.manifest.supports_current_platform()
        )

    def registrations(self) -> tuple[CollectorRegistration, ...]:
        return tuple(self._registrations.values())

    def supported_registrations(self) -> tuple[CollectorRegistration, ...]:
        return tuple(
            registration
            for registration in self._registrations.values()
            if registration.collector.manifest.supports_current_platform()
        )


def current_platform_label() -> str:
    system = platform.system().lower()
    if system == "windows":
        return "windows"
    if system == "darwin":
        return "macos"
    if system == "linux":
        return "linux"
    return sys.platform


def standard_user_roots(home: Path | None = None) -> tuple[Path, ...]:
    """Return common local artifact roots that exist on the current machine."""

    base = (home or Path.home()).expanduser()
    candidates: Iterable[Path] = (
        base / "Desktop",
        base / "Documents",
        base / "Downloads",
        base / "Pictures",
        base / "Videos",
    )
    return tuple(path.resolve() for path in candidates if path.exists())
