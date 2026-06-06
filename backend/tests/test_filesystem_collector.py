from __future__ import annotations

import pytest
from chroniclex.collectors import CollectionCancelledError, CollectionContext, FileSystemCollector
from chroniclex.collectors.filesystem import categorize_file
from chroniclex.domain.events import EventType


def test_filesystem_collector_extracts_metadata_and_structure(tmp_path) -> None:
    documents = tmp_path / "Documents"
    documents.mkdir()
    report = documents / "report.md"
    report.write_text("# Report\n", encoding="utf-8")
    hidden = documents / ".secret.txt"
    hidden.write_text("private", encoding="utf-8")

    result = FileSystemCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=3))

    file_events = [event for event in result.events if event.event_type == EventType.FILE_OBSERVED]
    directory_events = [
        event for event in result.events if event.event_type == EventType.DIRECTORY_OBSERVED
    ]

    assert result.warnings == ()
    assert directory_events
    assert any(event.metadata["path"] == str(report.resolve()) for event in file_events)
    assert not any(event.metadata["path"] == str(hidden.resolve()) for event in file_events)
    assert file_events[0].relationships


def test_file_categorization_covers_initial_media_types() -> None:
    assert categorize_file("paper.pdf") == "document"
    assert categorize_file("photo.jpg") == "photo"
    assert categorize_file("clip.mp4") == "video"
    assert categorize_file("app.py") == "code"
    assert categorize_file("archive.zip") == "archive"


def test_filesystem_collector_honors_cancellation(tmp_path) -> None:
    (tmp_path / "note.md").write_text("hello", encoding="utf-8")
    context = CollectionContext(roots=(tmp_path,), cancellation_check=lambda: True)

    with pytest.raises(CollectionCancelledError):
        FileSystemCollector().collect(context)
