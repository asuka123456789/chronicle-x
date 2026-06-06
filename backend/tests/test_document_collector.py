from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest
from chroniclex import cli as cli_module
from chroniclex.collectors import (
    CollectionCancelledError,
    CollectionContext,
    DocumentCollector,
)
from chroniclex.domain.events import EventType


def test_document_collector_defaults_to_metadata_only(tmp_path) -> None:
    document = tmp_path / "journal.md"
    document.write_text(
        "# Private journal\nThe body should not be stored by default.",
        encoding="utf-8",
    )

    result = DocumentCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=1))

    assert result.warnings == ()
    assert len(result.events) == 1
    event = result.events[0]
    assert event.event_type == EventType.DOCUMENT_OBSERVED
    assert event.metadata["path"] == str(document.resolve())
    assert event.metadata["metadata_only"] is True
    assert "content_preview" not in event.metadata
    assert event.metadata["content_preview_redaction_policy"]["name"] == "default"
    assert event.metadata["content_preview_redaction_policy"]["custom_regex_allowed"] is False
    assert event.metadata["parser_provenance"]["parser_kind"] == "plain_text"
    assert event.metadata["parser_provenance"]["strategy"] == "markdown_metadata_only"
    assert event.metadata["parser_provenance"]["external_dependency"] is False
    assert event.source.attributes["warnings_include_preview_body"] is False


def test_document_collector_stores_bounded_plain_text_preview(tmp_path) -> None:
    document = tmp_path / "notes.txt"
    body = "秘密计划: alpha beta gamma delta"
    document.write_text(body, encoding="utf-8")

    result = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=12)
    )

    assert result.warnings == ()
    event = result.events[0]
    preview = str(event.metadata["content_preview"])
    assert len(preview.encode("utf-8")) <= 12
    assert preview != body
    assert event.metadata["content_preview_truncated"] is True
    assert event.metadata["metadata_only"] is False


def test_document_collector_redacts_common_sensitive_preview_fragments(tmp_path) -> None:
    document = tmp_path / "secrets.md"
    document.write_text(
        "Contact alice@example.com and use api_key=SUPERSECRETKEY12345",
        encoding="utf-8",
    )

    result = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=256)
    )

    assert result.warnings == ()
    event = result.events[0]
    preview = str(event.metadata["content_preview"])
    assert "alice@example.com" not in preview
    assert "SUPERSECRETKEY12345" not in preview
    assert "[REDACTED:email]" in preview
    assert "api_key=[REDACTED:secret]" in preview
    assert event.metadata["content_preview_redacted"] is True
    assert event.metadata["content_preview_redaction_count"] == 2
    assert event.metadata["content_preview_redaction_policy"] == {
        "name": "default",
        "rules": [
            "private_key",
            "jwt",
            "bearer_token",
            "secret_assignment",
            "email",
        ],
        "custom_regex_allowed": False,
    }
    assert event.metadata["content_preview_redaction_kinds"] == [
        "email",
        "secret_assignment",
    ]
    assert event.source.attributes["redaction_applied_before_storage"] is True
    assert (
        event.source.attributes["preview_redaction_policy"]
        == event.metadata["content_preview_redaction_policy"]
    )


def test_document_collector_applies_strict_redaction_policy(tmp_path) -> None:
    document = tmp_path / "strict.md"
    query_secret = "abcDEF123456"
    opaque_token = "ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890"
    document.write_text(
        "Fetch https://user:password@example.com/callback"
        f"?token={query_secret}&ok=1 and cache "
        f"{opaque_token}",
        encoding="utf-8",
    )

    result = DocumentCollector().collect(
        CollectionContext(
            roots=(tmp_path,),
            max_depth=1,
            content_preview_bytes=512,
            document_redaction_policy="strict",
        )
    )

    assert result.warnings == ()
    event = result.events[0]
    preview = str(event.metadata["content_preview"])
    assert "user:password" not in preview
    assert query_secret not in preview
    assert opaque_token not in preview
    assert "[REDACTED:credential]" in preview
    assert "[REDACTED:url-secret]" in preview
    assert "[REDACTED:opaque-token]" in preview
    assert event.metadata["content_preview_redaction_policy"]["name"] == "strict"
    assert {
        "url_credential",
        "url_sensitive_query",
        "long_opaque_token",
    }.issubset(set(event.metadata["content_preview_redaction_kinds"]))


def test_document_collector_applies_custom_builtin_redaction_policy(tmp_path) -> None:
    document = tmp_path / "custom.md"
    document.write_text(
        "Contact bob@example.com and Authorization: Bearer TOKENVALUE123456789",
        encoding="utf-8",
    )

    result = DocumentCollector().collect(
        CollectionContext(
            roots=(tmp_path,),
            max_depth=1,
            content_preview_bytes=256,
            document_redaction_policy="custom",
            document_redaction_rules=("email", "bearer_token"),
        )
    )

    event = result.events[0]
    preview = str(event.metadata["content_preview"])
    assert "bob@example.com" not in preview
    assert "Bearer TOKENVALUE123456789" not in preview
    assert event.metadata["content_preview_redaction_policy"] == {
        "name": "custom",
        "rules": ["bearer_token", "email"],
        "custom_regex_allowed": False,
    }
    assert event.metadata["content_preview_redaction_kinds"] == ["bearer_token", "email"]


def test_document_collector_keeps_document_body_out_of_warnings(tmp_path) -> None:
    secret_body = "TOP SECRET BODY THAT MUST NOT APPEAR IN WARNINGS"
    document = tmp_path / "broken.docx"
    document.write_text(secret_body, encoding="utf-8")

    result = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=128)
    )

    assert len(result.events) == 1
    assert "content_preview" not in result.events[0].metadata
    assert result.warnings
    assert secret_body not in "\n".join(result.warnings)


def test_document_collector_extracts_docx_pptx_and_pdf_previews(tmp_path) -> None:
    docx = tmp_path / "brief.docx"
    pptx = tmp_path / "deck.pptx"
    pdf = tmp_path / "paper.pdf"
    _write_docx(docx, text="DOCX preview text", title="Brief title")
    _write_pptx(pptx, text="PPTX slide text")
    _write_pdf(pdf, text="PDF preview text", title="Paper title")

    result = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=256)
    )

    assert result.warnings == ()
    by_name = {str(event.metadata["name"]): event for event in result.events}
    assert "DOCX preview text" in str(by_name["brief.docx"].metadata["content_preview"])
    assert by_name["brief.docx"].metadata["document_title"] == "Brief title"
    assert by_name["brief.docx"].metadata["parser_provenance"]["parser_kind"] == "openxml"
    assert by_name["brief.docx"].metadata["parser_provenance"]["strategy"] == "docx_openxml_text"
    assert "PPTX slide text" in str(by_name["deck.pptx"].metadata["content_preview"])
    assert by_name["deck.pptx"].metadata["parser_provenance"]["parser_kind"] == "openxml"
    assert "PDF preview text" in str(by_name["paper.pdf"].metadata["content_preview"])
    assert by_name["paper.pdf"].metadata["document_title"] == "Paper title"
    assert by_name["paper.pdf"].metadata["pdf_page_count_estimate"] == 1
    assert by_name["paper.pdf"].metadata["parser_provenance"]["parser_kind"] == "pdf_best_effort"
    assert (
        by_name["paper.pdf"].source.attributes["parser_provenance"]
        == by_name["paper.pdf"].metadata["parser_provenance"]
    )


def test_document_collector_honors_hidden_and_max_document_controls(tmp_path) -> None:
    visible = tmp_path / "visible.md"
    hidden = tmp_path / ".hidden.md"
    another = tmp_path / "z-another.md"
    visible.write_text("visible", encoding="utf-8")
    hidden.write_text("hidden", encoding="utf-8")
    another.write_text("another", encoding="utf-8")

    result = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, max_events_per_source=1)
    )

    assert len(result.events) == 1
    assert all(event.metadata["name"] != ".hidden.md" for event in result.events)
    assert any("max_events_per_source=1" in warning for warning in result.warnings)


def test_document_collector_honors_cancellation(tmp_path) -> None:
    (tmp_path / "note.md").write_text("hello", encoding="utf-8")
    context = CollectionContext(roots=(tmp_path,), cancellation_check=lambda: True)

    with pytest.raises(CollectionCancelledError):
        DocumentCollector().collect(context)


def test_scan_documents_cli_outputs_json(tmp_path, monkeypatch, capsys) -> None:
    document = tmp_path / "cli.md"
    document.write_text("CLI preview body", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chroniclex",
            "scan-documents",
            "--root",
            str(tmp_path),
            "--content-preview-bytes",
            "16",
        ],
    )

    cli_module.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["collector"] == "documents"
    assert payload["warnings"] == []
    assert payload["events"][0]["metadata"]["name"] == document.name
    assert payload["events"][0]["metadata"]["content_preview"] == "CLI preview body"
    assert payload["events"][0]["metadata"]["content_preview_redaction_policy"]["name"] == "default"
    assert (
        payload["events"][0]["metadata"]["parser_provenance"]["parser_name"]
        == "chroniclex_builtin"
    )


def _write_docx(path: Path, *, text: str, title: str) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main"><w:body><w:p><w:r>'
                f"<w:t>{text}</w:t>"
                "</w:r></w:p></w:body></w:document>"
            ),
        )
        archive.writestr(
            "docProps/core.xml",
            (
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/'
                'package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/">'
                f"<dc:title>{title}</dc:title>"
                "</cp:coreProperties>"
            ),
        )


def _write_pptx(path: Path, *, text: str) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "ppt/slides/slide1.xml",
            (
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r>"
                f"<a:t>{text}</a:t>"
                "</a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
            ),
        )


def _write_pdf(path: Path, *, text: str, title: str) -> None:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
    path.write_bytes(
        (
            "%PDF-1.4\n"
            f"1 0 obj << /Title ({title}) /Author (Chronicle X) >> endobj\n"
            "2 0 obj << /Type /Catalog /Pages 3 0 R >> endobj\n"
            "3 0 obj << /Type /Pages /Kids [4 0 R] /Count 1 >> endobj\n"
            "4 0 obj << /Type /Page /Parent 3 0 R /Contents 5 0 R >> endobj\n"
            f"5 0 obj << /Length {len(stream.encode('ascii'))} >>\n"
            "stream\n"
            f"{stream}\n"
            "endstream\n"
            "endobj\n"
            "%%EOF\n"
        ).encode("ascii")
    )
