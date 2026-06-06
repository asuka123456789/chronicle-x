from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chroniclex.collectors import (
    BrowserHistoryCollector,
    CollectionCancelledError,
    CollectionContext,
    discover_browser_profiles,
    profiles_from_roots,
)
from chroniclex.collectors import browser_history as browser_history_module
from chroniclex.domain.events import EventType


def test_chromium_history_collector_reads_copy_not_live_database(tmp_path, monkeypatch) -> None:
    profile = tmp_path / "Chrome" / "Default"
    history_path = profile / "History"
    visited_at = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    _write_chromium_history(
        history_path,
        url="https://example.com/article",
        title="Example Article",
        visited_at=visited_at,
    )
    opened_databases: list[str] = []
    real_connect = sqlite3.connect

    def recording_connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        opened_databases.append(str(database))
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(browser_history_module.sqlite3, "connect", recording_connect)

    result = BrowserHistoryCollector().collect(
        CollectionContext(roots=(profile,), max_events_per_source=10)
    )

    assert result.warnings == ()
    assert len(result.events) == 1
    event = result.events[0]
    assert event.event_type == EventType.WEBSITE_VISITED
    assert event.occurred_at == visited_at
    assert event.source.source_uri == "https://example.com/article"
    assert event.source.attributes["copied_before_read"] is True
    assert event.metadata["domain"] == "example.com"
    assert event.metadata["title"] == "Example Article"
    assert event.entities[0].key == "website:example.com"
    assert opened_databases
    assert history_path.as_uri() not in opened_databases[0]


def test_firefox_history_collector_reads_places_database(tmp_path) -> None:
    profile = tmp_path / "Firefox" / "Profiles" / "abcd.default-release"
    history_path = profile / "places.sqlite"
    visited_at = datetime(2026, 5, 2, 9, 30, tzinfo=UTC)
    _write_firefox_history(
        history_path,
        url="https://mozilla.example/docs",
        title="Mozilla Docs",
        visited_at=visited_at,
    )

    result = BrowserHistoryCollector().collect(
        CollectionContext(roots=(profile,), max_events_per_source=10)
    )

    assert result.warnings == ()
    assert len(result.events) == 1
    event = result.events[0]
    assert event.event_type == EventType.WEBSITE_VISITED
    assert event.occurred_at == visited_at
    assert event.metadata["browser"] == "Firefox"
    assert event.metadata["domain"] == "mozilla.example"


def test_browser_profile_discovery_finds_standard_windows_profiles(tmp_path) -> None:
    chrome_history = (
        tmp_path
        / "AppData"
        / "Local"
        / "Google"
        / "Chrome"
        / "User Data"
        / "Default"
        / "History"
    )
    firefox_history = (
        tmp_path
        / "AppData"
        / "Roaming"
        / "Mozilla"
        / "Firefox"
        / "Profiles"
        / "abcd.default"
        / "places.sqlite"
    )
    _write_chromium_history(chrome_history)
    _write_firefox_history(firefox_history)

    profiles = discover_browser_profiles(home=tmp_path, platform_label="windows")

    assert {(profile.browser, profile.profile_name) for profile in profiles} == {
        ("Chrome", "Default"),
        ("Firefox", "abcd.default"),
    }


def test_browser_profiles_from_roots_deduplicates_profile_parent_and_file(tmp_path) -> None:
    history_path = tmp_path / "User Data" / "Default" / "History"
    _write_chromium_history(history_path)
    warnings: list[str] = []

    profiles = profiles_from_roots((history_path.parent.parent, history_path), warnings=warnings)

    assert len(profiles) == 1
    assert profiles[0].history_path == history_path.resolve()
    assert warnings == []


def test_browser_history_collector_warns_on_invalid_database(tmp_path) -> None:
    profile = tmp_path / "Default"
    profile.mkdir()
    (profile / "History").write_text("not sqlite", encoding="utf-8")

    result = BrowserHistoryCollector().collect(CollectionContext(roots=(profile,)))

    assert result.events == ()
    assert any("cannot read browser history database" in warning for warning in result.warnings)


def test_browser_history_collector_warns_when_copy_fails(tmp_path, monkeypatch) -> None:
    history_path = tmp_path / "Default" / "History"
    _write_chromium_history(history_path)

    def fail_copy(_source: Path, _target: Path) -> None:
        raise OSError("database is locked by browser")

    monkeypatch.setattr(browser_history_module.shutil, "copy2", fail_copy)

    result = BrowserHistoryCollector().collect(CollectionContext(roots=(history_path.parent,)))

    assert result.events == ()
    assert any("database is locked by browser" in warning for warning in result.warnings)


def test_browser_history_collector_honors_cancellation(tmp_path) -> None:
    history_path = tmp_path / "Default" / "History"
    _write_chromium_history(history_path)
    context = CollectionContext(roots=(history_path.parent,), cancellation_check=lambda: True)

    with pytest.raises(CollectionCancelledError):
        BrowserHistoryCollector().collect(context)


def _write_chromium_history(
    history_path: Path,
    *,
    url: str = "https://example.com",
    title: str = "Example",
    visited_at: datetime = datetime(2026, 1, 1, tzinfo=UTC),
) -> None:
    history_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(history_path)
    try:
        connection.executescript(
            """
            CREATE TABLE urls (
              id INTEGER PRIMARY KEY,
              url LONGVARCHAR,
              title LONGVARCHAR,
              visit_count INTEGER DEFAULT 0,
              last_visit_time INTEGER
            );
            """
        )
        connection.execute(
            """
            INSERT INTO urls (id, url, title, visit_count, last_visit_time)
            VALUES (1, ?, ?, 3, ?)
            """,
            (url, title, _chromium_timestamp(visited_at)),
        )
        connection.commit()
    finally:
        connection.close()


def _write_firefox_history(
    history_path: Path,
    *,
    url: str = "https://firefox.example",
    title: str = "Firefox Example",
    visited_at: datetime = datetime(2026, 1, 1, tzinfo=UTC),
) -> None:
    history_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(history_path)
    try:
        connection.executescript(
            """
            CREATE TABLE moz_places (
              id INTEGER PRIMARY KEY,
              url TEXT,
              title TEXT,
              visit_count INTEGER DEFAULT 0
            );
            CREATE TABLE moz_historyvisits (
              id INTEGER PRIMARY KEY,
              place_id INTEGER,
              visit_date INTEGER
            );
            """
        )
        connection.execute(
            """
            INSERT INTO moz_places (id, url, title, visit_count)
            VALUES (1, ?, ?, 2)
            """,
            (url, title),
        )
        connection.execute(
            """
            INSERT INTO moz_historyvisits (id, place_id, visit_date)
            VALUES (1, 1, ?)
            """,
            (_firefox_timestamp(visited_at),),
        )
        connection.commit()
    finally:
        connection.close()


def _chromium_timestamp(value: datetime) -> int:
    epoch = datetime(1601, 1, 1, tzinfo=UTC)
    return int((value - epoch).total_seconds() * 1_000_000)


def _firefox_timestamp(value: datetime) -> int:
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    return int((value - epoch).total_seconds() * 1_000_000)
