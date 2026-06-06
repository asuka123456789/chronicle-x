"""Browser history collector with copy-before-read profile safety."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlparse

from chroniclex.collectors.base import (
    CollectionCancelledError,
    CollectionContext,
    CollectionProgress,
    CollectionResult,
    CollectorCapability,
    CollectorManifest,
    current_platform_label,
)
from chroniclex.core.ids import stable_event_id
from chroniclex.core.time import utc_now
from chroniclex.domain.events import EntityRef, EntityType, EventType, Evidence, LifeEvent


class BrowserHistoryKind(StrEnum):
    """SQLite history schema family."""

    CHROMIUM = "chromium"
    FIREFOX = "firefox"


@dataclass(frozen=True, slots=True)
class BrowserProfile:
    """A detected browser profile history database."""

    browser: str
    profile_name: str
    profile_path: Path
    history_path: Path
    history_kind: BrowserHistoryKind


@dataclass(frozen=True, slots=True)
class BrowserHistoryEntry:
    """One normalized browser history row."""

    url: str
    title: str
    visit_count: int
    occurred_at: datetime


_CHROMIUM_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)
_FIREFOX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SQLITE_READ_TIMEOUT_SECONDS = 2.0


class BrowserHistoryCollector:
    """Collect URL visit metadata from explicit browser profile roots.

    The collector never queries the live browser SQLite database. It first copies the
    history store to a temporary file and reads the copy in read-only mode. This avoids
    taking locks on active browser profiles and makes lock/copy failures visible as
    warnings instead of risking profile corruption.
    """

    manifest = CollectorManifest(
        name="browser_history",
        version="0.1.0",
        description=(
            "Reads Chrome, Edge, Brave, and Firefox history SQLite stores from explicit "
            "profile roots using copy-before-read safety."
        ),
        supported_platforms=("windows", "macos", "linux"),
        capabilities=(CollectorCapability.BROWSER_HISTORY, CollectorCapability.METADATA),
        safety_notes=(
            "Requires explicit browser profile roots or history database paths.",
            "Copies SQLite history databases to a temporary file before reading.",
            "Does not read page bodies, cookies, passwords, sessions, or cache contents.",
        ),
    )

    def collect(self, context: CollectionContext) -> CollectionResult:
        started = utc_now()
        events: list[LifeEvent] = []
        warnings: list[str] = []
        self._emit_progress(context, stage="started")

        profiles = profiles_from_roots(context.roots, warnings=warnings)
        if not profiles:
            warnings.append("no supported browser history databases found in explicit roots")

        with tempfile.TemporaryDirectory(prefix="chroniclex-browser-history-") as temp_root_name:
            temp_root = Path(temp_root_name)
            for index, profile in enumerate(profiles, start=1):
                self._raise_if_cancelled(context)
                self._emit_progress(
                    context,
                    stage="copying",
                    visited=index - 1,
                    events=len(events),
                    current_path=str(profile.history_path),
                )
                copied_database = _copy_history_database(profile.history_path, temp_root, warnings)
                if copied_database is None:
                    continue

                self._emit_progress(
                    context,
                    stage="reading",
                    visited=index - 1,
                    events=len(events),
                    current_path=str(profile.history_path),
                )
                entries = _read_history_entries(
                    profile=profile,
                    copied_database=copied_database,
                    limit=context.max_events_per_source,
                    warnings=warnings,
                )
                for entry in entries:
                    self._raise_if_cancelled(context)
                    events.append(_event_for_entry(profile, entry, context.started_at))

                self._emit_progress(
                    context,
                    stage="reading",
                    visited=index,
                    events=len(events),
                    current_path=str(profile.history_path),
                )

        finished = utc_now()
        self._emit_progress(
            context,
            stage="completed",
            visited=len(profiles),
            events=len(events),
        )
        return CollectionResult(
            collector_name=self.manifest.name,
            started_at=started,
            finished_at=finished,
            events=tuple(events),
            warnings=tuple(warnings),
            stats={
                "profiles": len(profiles),
                "events": len(events),
                "max_events_per_profile": context.max_events_per_source,
            },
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
            raise CollectionCancelledError("browser history collection cancelled")


def discover_browser_profiles(
    *,
    home: Path | None = None,
    platform_label: str | None = None,
) -> tuple[BrowserProfile, ...]:
    """Discover common local browser profile paths without collecting them."""

    base_home = (home or Path.home()).expanduser()
    platform = platform_label or current_platform_label()
    profile_roots = _standard_profile_roots(base_home, platform)
    profiles: list[BrowserProfile] = []
    for browser, history_kind, root in profile_roots:
        profiles.extend(_profiles_in_directory(root, browser, history_kind))
    return tuple(sorted(profiles, key=_profile_sort_key))


def profiles_from_roots(
    roots: Iterable[Path],
    *,
    warnings: list[str] | None = None,
) -> tuple[BrowserProfile, ...]:
    """Find supported browser profiles under explicit roots or database files."""

    profiles: dict[tuple[BrowserHistoryKind, str], BrowserProfile] = {}
    for root in roots:
        try:
            resolved = root.expanduser().resolve()
        except OSError as exc:
            if warnings is not None:
                warnings.append(f"cannot resolve browser history root {root}: {exc}")
            continue

        candidates = _profiles_for_explicit_root(resolved)
        if not candidates and warnings is not None:
            warnings.append(f"no supported browser history database under {resolved}")
        for profile in candidates:
            profiles[(profile.history_kind, str(profile.history_path))] = profile
    return tuple(sorted(profiles.values(), key=_profile_sort_key))


def _standard_profile_roots(
    home: Path,
    platform_label: str,
) -> tuple[tuple[str, BrowserHistoryKind, Path], ...]:
    if platform_label == "windows":
        local = home / "AppData" / "Local"
        roaming = home / "AppData" / "Roaming"
        return (
            ("Chrome", BrowserHistoryKind.CHROMIUM, local / "Google" / "Chrome" / "User Data"),
            ("Edge", BrowserHistoryKind.CHROMIUM, local / "Microsoft" / "Edge" / "User Data"),
            (
                "Brave",
                BrowserHistoryKind.CHROMIUM,
                local / "BraveSoftware" / "Brave-Browser" / "User Data",
            ),
            ("Firefox", BrowserHistoryKind.FIREFOX, roaming / "Mozilla" / "Firefox" / "Profiles"),
        )
    if platform_label == "macos":
        application_support = home / "Library" / "Application Support"
        return (
            ("Chrome", BrowserHistoryKind.CHROMIUM, application_support / "Google" / "Chrome"),
            ("Edge", BrowserHistoryKind.CHROMIUM, application_support / "Microsoft Edge"),
            (
                "Brave",
                BrowserHistoryKind.CHROMIUM,
                application_support / "BraveSoftware" / "Brave-Browser",
            ),
            ("Firefox", BrowserHistoryKind.FIREFOX, application_support / "Firefox" / "Profiles"),
        )
    return (
        ("Chrome", BrowserHistoryKind.CHROMIUM, home / ".config" / "google-chrome"),
        ("Edge", BrowserHistoryKind.CHROMIUM, home / ".config" / "microsoft-edge"),
        (
            "Brave",
            BrowserHistoryKind.CHROMIUM,
            home / ".config" / "BraveSoftware" / "Brave-Browser",
        ),
        ("Firefox", BrowserHistoryKind.FIREFOX, home / ".mozilla" / "firefox"),
    )


def _profiles_for_explicit_root(root: Path) -> tuple[BrowserProfile, ...]:
    if root.is_file():
        profile = _profile_from_history_file(root, browser_hint=_infer_browser_name(root))
        return (profile,) if profile is not None else ()

    if not root.is_dir():
        return ()

    profiles = list(
        _profiles_in_directory(root, _infer_browser_name(root), BrowserHistoryKind.CHROMIUM)
    )
    profiles.extend(_profiles_in_directory(root, "Firefox", BrowserHistoryKind.FIREFOX))

    direct_history = _profile_from_history_file(
        root / "History",
        browser_hint=_infer_browser_name(root),
    )
    if direct_history is not None:
        profiles.append(direct_history)
    direct_places = _profile_from_history_file(root / "places.sqlite", browser_hint="Firefox")
    if direct_places is not None:
        profiles.append(direct_places)

    by_key = {
        (profile.history_kind, str(profile.history_path)): profile
        for profile in profiles
    }
    return tuple(sorted(by_key.values(), key=_profile_sort_key))


def _profiles_in_directory(
    root: Path,
    browser: str,
    history_kind: BrowserHistoryKind,
) -> tuple[BrowserProfile, ...]:
    if not root.exists() or not root.is_dir():
        return ()

    profiles: list[BrowserProfile] = []
    direct_database = root / (
        "History" if history_kind == BrowserHistoryKind.CHROMIUM else "places.sqlite"
    )
    direct_profile = _profile_from_history_file(direct_database, browser_hint=browser)
    if direct_profile is not None:
        profiles.append(direct_profile)

    try:
        children = sorted(root.iterdir(), key=lambda path: path.name.lower())
    except OSError:
        return tuple(profiles)

    for child in children:
        if not child.is_dir():
            continue
        database = child / (
            "History" if history_kind == BrowserHistoryKind.CHROMIUM else "places.sqlite"
        )
        profile = _profile_from_history_file(database, browser_hint=browser)
        if profile is not None:
            profiles.append(profile)
    return tuple(profiles)


def _profile_from_history_file(
    history_path: Path,
    *,
    browser_hint: str,
) -> BrowserProfile | None:
    if not history_path.exists() or not history_path.is_file():
        return None
    if history_path.name == "History":
        history_kind = BrowserHistoryKind.CHROMIUM
    elif history_path.name == "places.sqlite":
        history_kind = BrowserHistoryKind.FIREFOX
    else:
        return None
    browser = "Firefox" if history_kind == BrowserHistoryKind.FIREFOX else browser_hint
    return BrowserProfile(
        browser=browser,
        profile_name=history_path.parent.name,
        profile_path=history_path.parent,
        history_path=history_path,
        history_kind=history_kind,
    )


def _copy_history_database(
    history_path: Path,
    temp_root: Path,
    warnings: list[str],
) -> Path | None:
    target = temp_root / f"{stable_event_id('history-copy', str(history_path))}.sqlite"
    try:
        shutil.copy2(history_path, target)
    except OSError as exc:
        warnings.append(f"cannot copy browser history database {history_path}: {exc}")
        return None
    return target


def _read_history_entries(
    *,
    profile: BrowserProfile,
    copied_database: Path,
    limit: int,
    warnings: list[str],
) -> tuple[BrowserHistoryEntry, ...]:
    try:
        connection = sqlite3.connect(
            _sqlite_readonly_uri(copied_database),
            timeout=_SQLITE_READ_TIMEOUT_SECONDS,
            uri=True,
        )
    except sqlite3.Error as exc:
        warnings.append(
            f"cannot open copied browser history database {profile.history_path}: {exc}"
        )
        return ()

    try:
        if profile.history_kind == BrowserHistoryKind.CHROMIUM:
            return _read_chromium_entries(connection, limit)
        return _read_firefox_entries(connection, limit)
    except sqlite3.Error as exc:
        warnings.append(f"cannot read browser history database {profile.history_path}: {exc}")
        return ()
    finally:
        connection.close()


def _read_chromium_entries(
    connection: sqlite3.Connection,
    limit: int,
) -> tuple[BrowserHistoryEntry, ...]:
    rows = connection.execute(
        """
        SELECT url, COALESCE(title, ''), COALESCE(visit_count, 0), last_visit_time
        FROM urls
        WHERE url IS NOT NULL AND url != '' AND last_visit_time > 0
        ORDER BY last_visit_time DESC, id ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return tuple(
        BrowserHistoryEntry(
            url=str(row[0]),
            title=str(row[1]),
            visit_count=int(row[2] or 0),
            occurred_at=_chromium_timestamp_to_datetime(int(row[3])),
        )
        for row in rows
    )


def _read_firefox_entries(
    connection: sqlite3.Connection,
    limit: int,
) -> tuple[BrowserHistoryEntry, ...]:
    rows = connection.execute(
        """
        SELECT
          moz_places.url,
          COALESCE(moz_places.title, ''),
          COALESCE(moz_places.visit_count, 0),
          MAX(moz_historyvisits.visit_date) AS last_visit_time
        FROM moz_places
        JOIN moz_historyvisits ON moz_historyvisits.place_id = moz_places.id
        WHERE moz_places.url IS NOT NULL
          AND moz_places.url != ''
          AND moz_historyvisits.visit_date > 0
        GROUP BY moz_places.id
        ORDER BY last_visit_time DESC, moz_places.id ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return tuple(
        BrowserHistoryEntry(
            url=str(row[0]),
            title=str(row[1]),
            visit_count=int(row[2] or 0),
            occurred_at=_firefox_timestamp_to_datetime(int(row[3])),
        )
        for row in rows
    )


def _event_for_entry(
    profile: BrowserProfile,
    entry: BrowserHistoryEntry,
    observed_at: datetime,
) -> LifeEvent:
    domain = _domain_for_url(entry.url)
    website_label = domain or entry.url
    website = EntityRef(
        kind=EntityType.WEBSITE,
        key=f"website:{website_label.lower()}",
        label=website_label,
    )
    title = entry.title or website_label
    return LifeEvent.create(
        event_id=stable_event_id(
            "browser-history",
            profile.browser,
            str(profile.profile_path),
            entry.url,
            entry.occurred_at.isoformat(),
        ),
        event_type=EventType.WEBSITE_VISITED,
        occurred_at=entry.occurred_at,
        title=f"Website visited: {title}",
        summary=f"Browser history recorded a visit to {entry.url}.",
        source=Evidence(
            source_uri=entry.url,
            collector=BrowserHistoryCollector.manifest.name,
            observed_at=observed_at,
            confidence=0.92,
            attributes={
                "browser": profile.browser,
                "profile_name": profile.profile_name,
                "history_database": str(profile.history_path),
                "history_kind": profile.history_kind.value,
                "copied_before_read": True,
                "metadata_only": True,
            },
        ),
        metadata={
            "url": entry.url,
            "title": entry.title,
            "domain": domain,
            "browser": profile.browser,
            "profile_name": profile.profile_name,
            "profile_path": str(profile.profile_path),
            "history_database": str(profile.history_path),
            "visit_count": entry.visit_count,
            "last_visit_at": entry.occurred_at.isoformat(),
        },
        entities=(website,),
        confidence=0.92,
    )


def _chromium_timestamp_to_datetime(microseconds: int) -> datetime:
    return _CHROMIUM_EPOCH + timedelta(microseconds=microseconds)


def _firefox_timestamp_to_datetime(microseconds: int) -> datetime:
    return _FIREFOX_EPOCH + timedelta(microseconds=microseconds)


def _sqlite_readonly_uri(path: Path) -> str:
    return f"{path.resolve().as_uri()}?mode=ro"


def _domain_for_url(url: str) -> str | None:
    parsed = urlparse(url)
    return parsed.netloc.lower() or None


def _infer_browser_name(path: Path) -> str:
    normalized_parts = tuple(part.lower() for part in path.parts)
    if "firefox" in normalized_parts or "mozilla" in normalized_parts:
        return "Firefox"
    if "edge" in normalized_parts or "microsoft edge" in normalized_parts:
        return "Edge"
    if "brave-browser" in normalized_parts or "bravesoftware" in normalized_parts:
        return "Brave"
    if "chrome" in normalized_parts or "google-chrome" in normalized_parts:
        return "Chrome"
    return "Chromium"


def _profile_sort_key(profile: BrowserProfile) -> tuple[str, str, str]:
    return (
        profile.browser.lower(),
        profile.profile_name.lower(),
        str(profile.history_path).lower(),
    )
