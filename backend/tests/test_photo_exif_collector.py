from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import pytest
from chroniclex import cli as cli_module
from chroniclex.collectors import (
    CollectionCancelledError,
    CollectionContext,
    PhotoExifCollector,
    supported_photo_extensions,
)
from chroniclex.domain.events import EntityType, EventType


class IfdEntry(NamedTuple):
    tag: int
    value_type: int
    count: int
    value: bytes


def test_photo_exif_collector_redacts_gps_by_default(tmp_path) -> None:
    photo = tmp_path / "capture.jpg"
    captured_at = datetime(2026, 5, 1, 4, 0, tzinfo=UTC)
    _write_exif_jpeg(photo)

    result = PhotoExifCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=1))

    assert result.warnings == ()
    assert len(result.events) == 1
    event = result.events[0]
    assert event.event_type == EventType.PHOTO_CAPTURED
    assert event.occurred_at == captured_at
    assert event.metadata["camera_make"] == "ChronicleCam"
    assert event.metadata["camera_model"] == "CX-1"
    assert event.metadata["image_width"] == 4032
    assert event.metadata["image_height"] == 3024
    assert event.metadata["gps_metadata_present"] is True
    assert event.metadata["geolocation_redacted"] is True
    assert event.metadata["geolocation_included"] is False
    assert "location" not in event.metadata
    assert event.source.attributes["image_body_read"] is False
    assert event.source.attributes["precise_location_opt_in"] is False
    assert not any(entity.kind == EntityType.LOCATION for entity in event.entities)


def test_photo_exif_collector_includes_gps_only_when_opted_in(tmp_path) -> None:
    photo = tmp_path / "capture.jpg"
    _write_exif_jpeg(photo)

    result = PhotoExifCollector().collect(
        CollectionContext(
            roots=(tmp_path,),
            max_depth=1,
            include_precise_locations=True,
        )
    )

    event = result.events[0]
    location = event.metadata["location"]
    assert location["latitude"] == pytest.approx(22.3)
    assert location["longitude"] == pytest.approx(114.1666666667)
    assert location["altitude_meters"] == pytest.approx(42.0)
    assert event.metadata["geolocation_redacted"] is False
    assert event.metadata["geolocation_included"] is True
    assert event.source.attributes["precise_location_opt_in"] is True
    assert any(entity.kind == EntityType.LOCATION for entity in event.entities)


def test_photo_exif_collector_warns_on_invalid_jpeg_without_crashing(tmp_path) -> None:
    (tmp_path / "broken.jpg").write_bytes(b"not a jpeg")

    result = PhotoExifCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=1))

    assert result.events == ()
    assert any("missing SOI marker" in warning for warning in result.warnings)
    assert "not a jpeg" not in "\n".join(result.warnings)


def test_photo_exif_collector_parses_png_exif_and_redacts_gps(tmp_path) -> None:
    photo = tmp_path / "capture.png"
    _write_exif_png(photo)

    result = PhotoExifCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=1))

    assert result.warnings == ()
    assert len(result.events) == 1
    event = result.events[0]
    assert event.metadata["photo_format"] == "png"
    assert event.metadata["camera_make"] == "ChronicleCam"
    assert event.metadata["image_width"] == 4032
    assert event.metadata["image_height"] == 3024
    assert event.metadata["gps_metadata_present"] is True
    assert event.metadata["geolocation_redacted"] is True
    assert "location" not in event.metadata
    assert event.source.attributes["image_body_read"] is False
    assert event.source.attributes["parser_provenance"]["parser_kind"] == "png"
    assert event.source.attributes["parser_provenance"]["external_dependency"] is False


def test_photo_exif_collector_parses_tiff_with_opt_in_gps_boundary(tmp_path) -> None:
    photo = tmp_path / "capture.tiff"
    _write_tiff(photo)

    redacted = PhotoExifCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=1))
    included = PhotoExifCollector().collect(
        CollectionContext(
            roots=(tmp_path,),
            max_depth=1,
            include_precise_locations=True,
        )
    )

    assert redacted.warnings == ()
    redacted_event = redacted.events[0]
    assert redacted_event.metadata["photo_format"] == "tiff"
    assert redacted_event.metadata["gps_metadata_present"] is True
    assert redacted_event.metadata["geolocation_redacted"] is True
    assert redacted_event.source.attributes["parser_provenance"]["parser_kind"] == "tiff"
    assert "location" not in redacted_event.metadata

    included_event = included.events[0]
    assert included_event.metadata["geolocation_redacted"] is False
    assert included_event.metadata["location"]["latitude"] == pytest.approx(22.3)
    assert included_event.metadata["location"]["longitude"] == pytest.approx(114.1666666667)


def test_photo_exif_collector_reads_synthetic_heic_metadata_before_mdat(tmp_path) -> None:
    photo = tmp_path / "capture.heic"
    _write_synthetic_heif(photo, image_body=b"SECRET_IMAGE_BYTES")

    result = PhotoExifCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=1))

    assert result.warnings == ()
    assert len(result.events) == 1
    event = result.events[0]
    assert event.metadata["photo_format"] == "heic"
    assert event.metadata["exif_present"] is False
    assert event.metadata["image_width"] == 1280
    assert event.metadata["image_height"] == 720
    assert event.metadata["image_body_read"] is False
    assert event.source.attributes["parser_provenance"]["parser_kind"] == "heic"
    assert "SECRET_IMAGE_BYTES" not in json.dumps(event.to_dict(), ensure_ascii=False)


def test_photo_exif_collector_invalid_new_formats_do_not_leak_body_bytes(tmp_path) -> None:
    secret = b"SECRET_BODY_BYTES_SHOULD_NOT_LEAK"
    (tmp_path / "broken.png").write_bytes(secret)
    (tmp_path / "broken.tiff").write_bytes(secret)
    (tmp_path / "broken.heic").write_bytes(secret)

    result = PhotoExifCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=1))

    warnings = "\n".join(result.warnings)
    assert result.events == ()
    assert "SECRET_BODY_BYTES_SHOULD_NOT_LEAK" not in warnings
    assert any("PNG" in warning for warning in result.warnings)
    assert any("TIFF" in warning for warning in result.warnings)
    assert any("HEIC/HEIF" in warning for warning in result.warnings)


def test_supported_photo_extensions_include_container_metadata_formats() -> None:
    assert {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".heif"} <= set(
        supported_photo_extensions()
    )


def test_photo_exif_collector_honors_max_photos_and_cancellation(tmp_path) -> None:
    _write_exif_jpeg(tmp_path / "a.jpg")
    _write_exif_jpeg(tmp_path / "b.jpg")

    limited = PhotoExifCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, max_events_per_source=1)
    )

    assert len(limited.events) == 1
    assert any("max_events_per_source=1" in warning for warning in limited.warnings)

    with pytest.raises(CollectionCancelledError):
        PhotoExifCollector().collect(
            CollectionContext(roots=(tmp_path,), cancellation_check=lambda: True)
        )


def test_scan_photos_cli_outputs_json_without_location_by_default(
    tmp_path,
    monkeypatch,
    capsys,
) -> None:
    photo = tmp_path / "cli.png"
    _write_exif_png(photo)
    monkeypatch.setattr(
        sys,
        "argv",
        ["chroniclex", "scan-photos", "--root", str(tmp_path)],
    )

    cli_module.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["collector"] == "photo_exif"
    assert payload["warnings"] == []
    event = payload["events"][0]
    assert event["metadata"]["name"] == photo.name
    assert event["metadata"]["photo_format"] == "png"
    assert event["source"]["attributes"]["parser_provenance"]["parser_kind"] == "png"
    assert event["metadata"]["geolocation_redacted"] is True
    assert "location" not in event["metadata"]


def _write_exif_jpeg(path: Path) -> None:
    exif_payload = _exif_payload()
    sof_payload = b"\x08" + (3024).to_bytes(2, "big") + (4032).to_bytes(2, "big") + b"\x03"
    path.write_bytes(
        b"\xff\xd8"
        + _jpeg_segment(0xE1, exif_payload)
        + _jpeg_segment(0xC0, sof_payload)
        + b"\xff\xda"
        + b"\xff\xd9"
    )


def _write_exif_png(path: Path) -> None:
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(
            b"IHDR",
            (640).to_bytes(4, "big")
            + (480).to_bytes(4, "big")
            + b"\x08\x02\x00\x00\x00",
        )
        + _png_chunk(b"eXIf", _exif_payload()[6:])
        + _png_chunk(b"IDAT", b"SECRET_IMAGE_BYTES")
        + _png_chunk(b"IEND", b"")
    )


def _write_tiff(path: Path) -> None:
    path.write_bytes(_exif_payload()[6:] + b"SECRET_TIFF_IMAGE_BYTES")


def _write_synthetic_heif(path: Path, *, image_body: bytes) -> None:
    ftyp = _bmff_box(b"ftyp", b"heic" + (0).to_bytes(4, "big") + b"heicmif1")
    ispe = _bmff_box(
        b"ispe",
        b"\x00\x00\x00\x00" + (1280).to_bytes(4, "big") + (720).to_bytes(4, "big"),
    )
    meta = _bmff_box(
        b"meta",
        b"\x00\x00\x00\x00" + _bmff_box(b"iprp", _bmff_box(b"ipco", ispe)),
    )
    path.write_bytes(ftyp + meta + _bmff_box(b"mdat", image_body))


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    return len(payload).to_bytes(4, "big") + chunk_type + payload + (0).to_bytes(4, "big")


def _bmff_box(box_type: bytes, payload: bytes) -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + box_type + payload


def _jpeg_segment(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


def _exif_payload() -> bytes:
    exif_entries = (
        _ascii_entry(0x9003, "2026:05:01 12:00:00"),
        _ascii_entry(0x9011, "+08:00"),
        _long_entry(0xA002, 4032),
        _long_entry(0xA003, 3024),
        _ascii_entry(0xA434, "CX Lens"),
    )
    gps_entries = (
        _ascii_entry(0x0001, "N"),
        _rational_entry(0x0002, ((22, 1), (18, 1), (0, 1))),
        _ascii_entry(0x0003, "E"),
        _rational_entry(0x0004, ((114, 1), (10, 1), (0, 1))),
        _byte_entry(0x0005, 0),
        _rational_entry(0x0006, ((42, 1),)),
        _ascii_entry(0x0012, "WGS-84"),
    )

    placeholder_ifd0 = _ifd_bytes(
        (
            _ascii_entry(0x010F, "ChronicleCam"),
            _ascii_entry(0x0110, "CX-1"),
            _short_entry(0x0112, 1),
            _long_entry(0x8769, 0),
            _long_entry(0x8825, 0),
        ),
        offset=8,
    )
    exif_offset = 8 + len(placeholder_ifd0)
    exif_ifd = _ifd_bytes(exif_entries, offset=exif_offset)
    gps_offset = exif_offset + len(exif_ifd)
    gps_ifd = _ifd_bytes(gps_entries, offset=gps_offset)
    ifd0 = _ifd_bytes(
        (
            _ascii_entry(0x010F, "ChronicleCam"),
            _ascii_entry(0x0110, "CX-1"),
            _short_entry(0x0112, 1),
            _long_entry(0x8769, exif_offset),
            _long_entry(0x8825, gps_offset),
        ),
        offset=8,
    )
    assert len(ifd0) == len(placeholder_ifd0)

    tiff = (
        b"MM"
        + (42).to_bytes(2, "big")
        + (8).to_bytes(4, "big")
        + ifd0
        + exif_ifd
        + gps_ifd
    )
    return b"Exif\x00\x00" + tiff


def _ifd_bytes(entries: tuple[IfdEntry, ...], *, offset: int) -> bytes:
    sorted_entries = tuple(sorted(entries, key=lambda entry: entry.tag))
    data_offset = offset + 2 + (len(sorted_entries) * 12) + 4
    external_data = bytearray()
    body = bytearray()
    for entry in sorted_entries:
        body.extend(entry.tag.to_bytes(2, "big"))
        body.extend(entry.value_type.to_bytes(2, "big"))
        body.extend(entry.count.to_bytes(4, "big"))
        if len(entry.value) <= 4:
            body.extend(entry.value.ljust(4, b"\x00"))
        else:
            value_offset = data_offset + len(external_data)
            body.extend(value_offset.to_bytes(4, "big"))
            external_data.extend(entry.value)
            if len(external_data) % 2:
                external_data.extend(b"\x00")
    return (
        len(sorted_entries).to_bytes(2, "big")
        + bytes(body)
        + (0).to_bytes(4, "big")
        + bytes(external_data)
    )


def _ascii_entry(tag: int, value: str) -> IfdEntry:
    raw = value.encode("ascii") + b"\x00"
    return IfdEntry(tag=tag, value_type=2, count=len(raw), value=raw)


def _byte_entry(tag: int, value: int) -> IfdEntry:
    return IfdEntry(tag=tag, value_type=1, count=1, value=bytes([value]))


def _short_entry(tag: int, value: int) -> IfdEntry:
    return IfdEntry(tag=tag, value_type=3, count=1, value=value.to_bytes(2, "big"))


def _long_entry(tag: int, value: int) -> IfdEntry:
    return IfdEntry(tag=tag, value_type=4, count=1, value=value.to_bytes(4, "big"))


def _rational_entry(tag: int, values: tuple[tuple[int, int], ...]) -> IfdEntry:
    raw = b"".join(
        numerator.to_bytes(4, "big") + denominator.to_bytes(4, "big")
        for numerator, denominator in values
    )
    return IfdEntry(tag=tag, value_type=5, count=len(values), value=raw)
