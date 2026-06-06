"""Photo metadata collector with opt-in precise geolocation.

EXIF and container metadata are useful timeline evidence, but GPS tags can reveal exact home,
school, workplace, or travel coordinates. This collector therefore parses GPS presence by default
while withholding coordinate values unless ``CollectionContext.include_precise_locations`` is
explicitly true.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, BinaryIO, Literal, Protocol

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


class PhotoFormat(StrEnum):
    """Supported photo container/encoding families."""

    JPEG = "jpeg"
    PNG = "png"
    TIFF = "tiff"
    HEIC = "heic"


@dataclass(frozen=True, slots=True)
class GpsCoordinates:
    """Parsed precise GPS coordinates from EXIF."""

    latitude: float
    longitude: float
    altitude_meters: float | None = None
    datum: str | None = None


@dataclass(frozen=True, slots=True)
class ExifPhotoMetadata:
    """Normalized EXIF facts that are safe to reason over."""

    exif_present: bool
    camera_make: str | None = None
    camera_model: str | None = None
    lens_model: str | None = None
    orientation: int | None = None
    image_width: int | None = None
    image_height: int | None = None
    captured_at_utc: datetime | None = None
    captured_at_local: str | None = None
    captured_at_timezone_offset: str | None = None
    gps_metadata_present: bool = False
    gps_coordinates: GpsCoordinates | None = None


@dataclass(frozen=True, slots=True)
class PhotoParserProvenance:
    """Structured provenance for photo metadata parsing."""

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
class PhotoMetadataScan:
    """Bounded metadata read from a photo file without intentionally reading image bodies."""

    photo_format: PhotoFormat
    exif_tiff_payload: bytes | None
    tiff_path: Path | None
    width: int | None
    height: int | None
    parser_provenance: PhotoParserProvenance


class ExifParseError(ValueError):
    """Raised for malformed EXIF/TIFF structures."""


_PHOTO_COLLECTOR_VERSION = "0.2.0"
_PHOTO_PARSER_NAME = "chroniclex_builtin"
_PHOTO_EXTENSIONS: dict[str, PhotoFormat] = {
    ".jpg": PhotoFormat.JPEG,
    ".jpeg": PhotoFormat.JPEG,
    ".jpe": PhotoFormat.JPEG,
    ".png": PhotoFormat.PNG,
    ".tif": PhotoFormat.TIFF,
    ".tiff": PhotoFormat.TIFF,
    ".heic": PhotoFormat.HEIC,
    ".heif": PhotoFormat.HEIC,
}
_JPEG_SOF_MARKERS = {
    0xC0,
    0xC1,
    0xC2,
    0xC3,
    0xC5,
    0xC6,
    0xC7,
    0xC9,
    0xCA,
    0xCB,
    0xCD,
    0xCE,
    0xCF,
}
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1"}
_TIFF_TYPE_SIZES = {
    1: 1,  # BYTE
    2: 1,  # ASCII
    3: 2,  # SHORT
    4: 4,  # LONG
    5: 8,  # RATIONAL
    7: 1,  # UNDEFINED
    9: 4,  # SLONG
    10: 8,  # SRATIONAL
}
_MAX_IFD_ENTRIES = 512
_MAX_TIFF_VALUE_BYTES = 64_000
_MAX_TIFF_METADATA_OFFSET = 4_000_000
_MAX_PNG_CHUNKS = 256
_MAX_PNG_CHUNK_BYTES = 2_000_000
_MAX_HEIF_METADATA_BYTES_TO_SCAN = 4_000_000
_MAX_BMFF_BOXES = 1024
_BMFF_CONTAINER_BOXES = {
    b"moov",
    b"trak",
    b"mdia",
    b"minf",
    b"stbl",
    b"edts",
    b"dinf",
    b"meta",
    b"iprp",
    b"ipco",
    b"iinf",
    b"iref",
}
_BMFF_FULLBOX_CONTAINERS = {b"meta", b"iinf", b"iref"}
_TIFF_METADATA_TAGS = {
    0x0100,  # ImageWidth
    0x0101,  # ImageLength
    0x010F,  # Make
    0x0110,  # Model
    0x0112,  # Orientation
    0x0132,  # DateTime
    0x8769,  # ExifIFDPointer
    0x8825,  # GPSInfoIFDPointer
    0x9003,  # DateTimeOriginal
    0x9004,  # DateTimeDigitized
    0x9010,  # OffsetTime
    0x9011,  # OffsetTimeOriginal
    0x9012,  # OffsetTimeDigitized
    0xA002,  # PixelXDimension
    0xA003,  # PixelYDimension
    0xA434,  # LensModel
    0x0001,  # GPSLatitudeRef
    0x0002,  # GPSLatitude
    0x0003,  # GPSLongitudeRef
    0x0004,  # GPSLongitude
    0x0005,  # GPSAltitudeRef
    0x0006,  # GPSAltitude
    0x0012,  # GPSMapDatum
}


class PhotoExifCollector:
    """Collect photo EXIF/container metadata while redacting GPS by default."""

    manifest = CollectorManifest(
        name="photo_exif",
        version=_PHOTO_COLLECTOR_VERSION,
        description=(
            "Scans explicit roots for JPEG, PNG, TIFF, and HEIC/HEIF photo metadata "
            "with precise geolocation disabled unless explicitly opted in."
        ),
        supported_platforms=("windows", "macos", "linux"),
        capabilities=(CollectorCapability.METADATA, CollectorCapability.EXIF),
        safety_notes=(
            "Scans only caller-provided roots.",
            "Reads JPEG metadata before image scan data, PNG chunks before IDAT, HEIC/HEIF "
            "metadata boxes before mdat, and TIFF IFD metadata tags without reading "
            "strip/tile bodies.",
            "Precise GPS coordinates are omitted unless include_precise_locations is true.",
            "When GPS is present but not opted in, only presence/redaction flags are stored.",
            "Parser provenance and read limits are recorded with each photo event.",
        ),
    )

    def collect(self, context: CollectionContext) -> CollectionResult:
        started = utc_now()
        events: list[LifeEvent] = []
        warnings: list[str] = []
        visited: set[Path] = set()
        self._emit_progress(context, stage="started")

        for path, path_stat in self._iter_photo_files(context, warnings):
            self._raise_if_cancelled(context)
            resolved = _safe_resolve(path)
            if resolved in visited:
                continue
            visited.add(resolved)

            if len(events) >= context.max_events_per_source:
                warnings.append(
                    "photo metadata collection stopped after reaching "
                    f"max_events_per_source={context.max_events_per_source}"
                )
                break

            event = self._event_for_photo(path, path_stat, context, warnings)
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
            stats={
                "roots": len(context.roots),
                "visited_photos": len(visited),
                "events": len(events),
                "precise_locations_included": int(context.include_precise_locations),
            },
        )

    def _iter_photo_files(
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
                warnings.append(f"cannot stat photo path {path}: {exc}")
                continue

            if not context.include_hidden and _is_hidden(path, path_stat):
                continue

            if _is_supported_photo(path) and stat.S_ISREG(path_stat.st_mode):
                yield path, path_stat
                continue

            if not _is_directory(path, path_stat, context.follow_symlinks):
                continue
            if depth >= context.max_depth:
                continue

            try:
                children = sorted(path.iterdir(), key=lambda child: child.name.lower())
            except OSError as exc:
                warnings.append(f"cannot list photo directory {path}: {exc}")
                continue

            for child in reversed(children):
                if child.is_symlink() and not context.follow_symlinks:
                    continue
                stack.append((child, depth + 1))

    def _event_for_photo(
        self,
        path: Path,
        path_stat: os.stat_result,
        context: CollectionContext,
        warnings: list[str],
    ) -> LifeEvent | None:
        resolved = _safe_resolve(path)
        photo_scan = _read_photo_scan(path, warnings)
        if photo_scan is None:
            return None

        exif = _extract_exif_photo_metadata(photo_scan, warnings, path)
        parser_provenance = photo_scan.parser_provenance.to_dict()
        metadata = _event_metadata(
            path=path,
            resolved=resolved,
            path_stat=path_stat,
            photo_scan=photo_scan,
            exif=exif,
            include_precise_locations=context.include_precise_locations,
        )
        entities, relationships = _event_graph_links(
            resolved=resolved,
            name=path.name,
            exif=exif,
            include_precise_locations=context.include_precise_locations,
        )
        modified_at = utc_from_timestamp(path_stat.st_mtime)
        occurred_at = exif.captured_at_utc or modified_at
        time_basis = "exif_datetime_original" if exif.captured_at_utc else "filesystem_mtime"
        confidence = 0.96 if exif.captured_at_utc else 0.72 if exif.exif_present else 0.6

        return LifeEvent.create(
            event_id=stable_event_id(
                "photo-exif",
                str(resolved),
                photo_scan.photo_format.value,
                path_stat.st_mtime_ns,
                path_stat.st_size,
            ),
            event_type=EventType.PHOTO_CAPTURED,
            occurred_at=occurred_at,
            title=f"Photo captured: {path.name}",
            summary=_photo_summary(path.name, photo_scan.photo_format, exif, time_basis),
            source=Evidence(
                source_uri=_path_uri(resolved),
                collector=self.manifest.name,
                observed_at=context.started_at,
                confidence=confidence,
                attributes={
                    "kind": "photo",
                    "format": photo_scan.photo_format.value,
                    "exif_present": exif.exif_present,
                    "image_body_read": False,
                    "photo_parser": parser_provenance,
                    "parser_provenance": parser_provenance,
                    "time_basis": time_basis,
                    "gps_metadata_present": exif.gps_metadata_present,
                    "geolocation_included": _geolocation_included(
                        exif,
                        context.include_precise_locations,
                    ),
                    "geolocation_redacted": _geolocation_redacted(
                        exif,
                        context.include_precise_locations,
                    ),
                    "precise_location_opt_in": context.include_precise_locations,
                },
            ),
            metadata=metadata,
            entities=entities,
            relationships=relationships,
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
            raise CollectionCancelledError("photo metadata collection cancelled")


def supported_photo_extensions() -> tuple[str, ...]:
    """Return photo extensions currently supported by the photo metadata collector."""

    return tuple(sorted(_PHOTO_EXTENSIONS))


def _photo_format(path: Path) -> PhotoFormat | None:
    return _PHOTO_EXTENSIONS.get(path.suffix.lower())


def _is_supported_photo(path: Path) -> bool:
    return _photo_format(path) is not None


def _photo_parser_provenance(
    *,
    parser_kind: str,
    strategy: str,
    read_limits: tuple[tuple[str, int], ...],
) -> PhotoParserProvenance:
    return PhotoParserProvenance(
        parser_name=_PHOTO_PARSER_NAME,
        parser_version=_PHOTO_COLLECTOR_VERSION,
        parser_kind=parser_kind,
        strategy=strategy,
        read_limits=read_limits,
        external_dependency=False,
    )


def _jpeg_read_limits() -> tuple[tuple[str, int], ...]:
    return (
        ("stops_before_sos", 1),
        ("max_segment_payload_bytes", 65_533),
        ("image_body_bytes_read", 0),
    )


def _png_read_limits() -> tuple[tuple[str, int], ...]:
    return (
        ("stops_before_idat", 1),
        ("max_chunks", _MAX_PNG_CHUNKS),
        ("max_chunk_bytes", _MAX_PNG_CHUNK_BYTES),
        ("image_body_bytes_read", 0),
    )


def _tiff_read_limits() -> tuple[tuple[str, int], ...]:
    return (
        ("max_ifd_entries", _MAX_IFD_ENTRIES),
        ("max_value_bytes", _MAX_TIFF_VALUE_BYTES),
        ("max_metadata_offset_bytes", _MAX_TIFF_METADATA_OFFSET),
        ("strip_tile_body_tags_read", 0),
    )


def _heif_read_limits() -> tuple[tuple[str, int], ...]:
    return (
        ("stops_before_mdat", 1),
        ("max_metadata_bytes_to_scan", _MAX_HEIF_METADATA_BYTES_TO_SCAN),
        ("max_boxes", _MAX_BMFF_BOXES),
        ("image_body_bytes_read", 0),
    )


def _looks_like_tiff_header(header: bytes) -> bool:
    if len(header) < 8:
        return False
    byte_order_marker = header[:2]
    if byte_order_marker == b"II":
        byte_order: Literal["little", "big"] = "little"
    elif byte_order_marker == b"MM":
        byte_order = "big"
    else:
        return False
    magic = int.from_bytes(header[2:4], byteorder=byte_order)
    first_ifd_offset = int.from_bytes(header[4:8], byteorder=byte_order)
    return magic == 42 and 0 < first_ifd_offset <= _MAX_TIFF_METADATA_OFFSET


def _read_heif_metadata_boxes(path: Path, warnings: list[str]) -> bytes | None:
    metadata = bytearray()
    boxes_read = 0
    with path.open("rb") as handle:
        while boxes_read < _MAX_BMFF_BOXES:
            box_start = handle.tell()
            header = handle.read(8)
            if not header:
                break
            if len(header) != 8:
                warnings.append(f"truncated HEIC/HEIF box header in {path}")
                return None

            size32 = int.from_bytes(header[:4], byteorder="big")
            box_type = header[4:8]
            header_bytes = header
            header_length = 8
            if size32 == 1:
                extended_size = handle.read(8)
                if len(extended_size) != 8:
                    warnings.append(f"truncated HEIC/HEIF extended box size in {path}")
                    return None
                header_bytes += extended_size
                header_length = 16
                box_size = int.from_bytes(extended_size, byteorder="big")
            elif size32 == 0:
                if box_type == b"mdat":
                    break
                warnings.append(
                    f"HEIC/HEIF metadata scan stopped at open-ended box before mdat in {path}"
                )
                break
            else:
                box_size = size32

            boxes_read += 1
            if box_type == b"mdat":
                # Header was read only to identify the media data boundary; never read its payload.
                break
            if box_size < header_length:
                warnings.append(f"invalid HEIC/HEIF box size in {path}")
                return None
            if box_size > _MAX_HEIF_METADATA_BYTES_TO_SCAN - len(metadata):
                warnings.append(
                    "HEIC/HEIF metadata scan stopped before an oversized pre-mdat box "
                    f"in {path}"
                )
                break

            payload_length = box_size - header_length
            payload = handle.read(payload_length)
            if len(payload) != payload_length:
                warnings.append(f"truncated HEIC/HEIF metadata box in {path}")
                return None
            metadata.extend(header_bytes)
            metadata.extend(payload)

            if handle.tell() <= box_start:
                warnings.append(f"HEIC/HEIF metadata scan made no progress in {path}")
                return None
        else:
            warnings.append(
                f"HEIC/HEIF metadata scan stopped after {_MAX_BMFF_BOXES} boxes in {path}"
            )

    if not metadata:
        warnings.append(f"unsupported or invalid HEIC/HEIF photo {path}: no metadata boxes")
        return None
    return bytes(metadata)


def _has_supported_heif_brand(metadata: bytes) -> bool:
    for box_type, content_start, box_end in _iter_bmff_boxes(metadata):
        if box_type != b"ftyp":
            continue
        content = metadata[content_start:box_end]
        if len(content) < 8:
            return False
        brands = [content[:4]]
        brands.extend(
            content[index : index + 4]
            for index in range(8, len(content), 4)
            if len(content[index : index + 4]) == 4
        )
        return any(brand in _HEIF_BRANDS for brand in brands)
    return False


def _heif_dimensions(metadata: bytes) -> tuple[int | None, int | None]:
    for box_type, content_start, box_end in _walk_bmff_boxes(metadata):
        if box_type != b"ispe" or content_start + 12 > box_end:
            continue
        width = int.from_bytes(metadata[content_start + 4 : content_start + 8], byteorder="big")
        height = int.from_bytes(
            metadata[content_start + 8 : content_start + 12],
            byteorder="big",
        )
        if width > 0 and height > 0:
            return width, height
    return None, None


def _heif_exif_tiff_payload(metadata: bytes) -> bytes | None:
    for box_type, content_start, box_end in _walk_bmff_boxes(metadata):
        if box_type != b"Exif":
            continue
        payload = _tiff_payload_from_exif_content(metadata[content_start:box_end])
        if payload is not None:
            return payload

    exif_marker_offset = metadata.find(b"Exif\x00\x00")
    if exif_marker_offset >= 0:
        candidate = metadata[exif_marker_offset + 6 :]
        if _looks_like_tiff_header(candidate[:8]):
            return candidate

    for marker in (b"MM\x00*", b"II*\x00"):
        marker_offset = metadata.find(marker)
        if marker_offset >= 0:
            candidate = metadata[marker_offset:]
            if _looks_like_tiff_header(candidate[:8]):
                return candidate
    return None


def _tiff_payload_from_exif_content(content: bytes) -> bytes | None:
    if content.startswith(b"Exif\x00\x00") and _looks_like_tiff_header(content[6:14]):
        return content[6:]
    if _looks_like_tiff_header(content[:8]):
        return content
    if len(content) >= 4:
        tiff_offset = int.from_bytes(content[:4], byteorder="big")
        for candidate_start in (tiff_offset, 4 + tiff_offset):
            if 0 <= candidate_start < len(content):
                candidate = content[candidate_start:]
                if _looks_like_tiff_header(candidate[:8]):
                    return candidate
    return None


def _iter_bmff_boxes(
    data: bytes,
    start: int = 0,
    end: int | None = None,
) -> Iterator[tuple[bytes, int, int]]:
    resolved_end = len(data) if end is None else min(end, len(data))
    offset = start
    boxes_seen = 0
    while offset + 8 <= resolved_end and boxes_seen < _MAX_BMFF_BOXES:
        size32 = int.from_bytes(data[offset : offset + 4], byteorder="big")
        box_type = data[offset + 4 : offset + 8]
        header_length = 8
        if size32 == 1:
            if offset + 16 > resolved_end:
                break
            box_size = int.from_bytes(data[offset + 8 : offset + 16], byteorder="big")
            header_length = 16
        elif size32 == 0:
            box_size = resolved_end - offset
        else:
            box_size = size32
        if box_size < header_length or offset + box_size > resolved_end:
            break
        content_start = offset + header_length
        box_end = offset + box_size
        boxes_seen += 1
        yield box_type, content_start, box_end
        offset = box_end


def _walk_bmff_boxes(
    data: bytes,
    start: int = 0,
    end: int | None = None,
    *,
    depth: int = 0,
    remaining: list[int] | None = None,
) -> Iterator[tuple[bytes, int, int]]:
    if depth > 8:
        return
    if remaining is None:
        remaining = [_MAX_BMFF_BOXES]
    resolved_end = len(data) if end is None else min(end, len(data))
    offset = start
    while offset + 8 <= resolved_end and remaining[0] > 0:
        size32 = int.from_bytes(data[offset : offset + 4], byteorder="big")
        box_type = data[offset + 4 : offset + 8]
        header_length = 8
        if size32 == 1:
            if offset + 16 > resolved_end:
                break
            box_size = int.from_bytes(data[offset + 8 : offset + 16], byteorder="big")
            header_length = 16
        elif size32 == 0:
            box_size = resolved_end - offset
        else:
            box_size = size32
        if box_size < header_length or offset + box_size > resolved_end:
            break

        content_start = offset + header_length
        box_end = offset + box_size
        remaining[0] -= 1
        yield box_type, content_start, box_end

        if box_type in _BMFF_CONTAINER_BOXES:
            child_start = content_start
            if box_type in _BMFF_FULLBOX_CONTAINERS:
                child_start += 4
            if child_start + 8 <= box_end:
                yield from _walk_bmff_boxes(
                    data,
                    child_start,
                    box_end,
                    depth=depth + 1,
                    remaining=remaining,
                )
        offset = box_end


def _event_metadata(
    *,
    path: Path,
    resolved: Path,
    path_stat: os.stat_result,
    photo_scan: PhotoMetadataScan,
    exif: ExifPhotoMetadata,
    include_precise_locations: bool,
) -> dict[str, Any]:
    created_at = utc_from_timestamp(getattr(path_stat, "st_ctime", path_stat.st_mtime))
    modified_at = utc_from_timestamp(path_stat.st_mtime)
    accessed_at = utc_from_timestamp(getattr(path_stat, "st_atime", path_stat.st_mtime))
    metadata: dict[str, Any] = {
        "path": str(resolved),
        "directory": str(resolved.parent),
        "name": path.name,
        "extension": path.suffix.lower(),
        "photo_format": photo_scan.photo_format.value,
        "size_bytes": path_stat.st_size,
        "created_at": created_at.isoformat(),
        "modified_at": modified_at.isoformat(),
        "accessed_at": accessed_at.isoformat(),
        "is_hidden": _is_hidden(path, path_stat),
        "exif_present": exif.exif_present,
        "image_body_read": False,
        "photo_parser": photo_scan.parser_provenance.to_dict(),
        "parser_provenance": photo_scan.parser_provenance.to_dict(),
        "gps_metadata_present": exif.gps_metadata_present,
        "geolocation_included": _geolocation_included(exif, include_precise_locations),
        "geolocation_redacted": _geolocation_redacted(exif, include_precise_locations),
        "precise_location_opt_in": include_precise_locations,
        "time_basis": "exif_datetime_original"
        if exif.captured_at_utc
        else "filesystem_mtime",
    }
    optional_values: dict[str, Any | None] = {
        "camera_make": exif.camera_make,
        "camera_model": exif.camera_model,
        "lens_model": exif.lens_model,
        "orientation": exif.orientation,
        "image_width": exif.image_width,
        "image_height": exif.image_height,
        "captured_at": exif.captured_at_utc.isoformat() if exif.captured_at_utc else None,
        "captured_at_local": exif.captured_at_local,
        "captured_at_timezone_offset": exif.captured_at_timezone_offset,
    }
    metadata.update({key: value for key, value in optional_values.items() if value is not None})

    if include_precise_locations and exif.gps_coordinates is not None:
        location: dict[str, Any] = {
            "latitude": exif.gps_coordinates.latitude,
            "longitude": exif.gps_coordinates.longitude,
            "precision": "gps_exif",
        }
        if exif.gps_coordinates.altitude_meters is not None:
            location["altitude_meters"] = exif.gps_coordinates.altitude_meters
        if exif.gps_coordinates.datum:
            location["datum"] = exif.gps_coordinates.datum
        metadata["location"] = location
    return metadata


def _event_graph_links(
    *,
    resolved: Path,
    name: str,
    exif: ExifPhotoMetadata,
    include_precise_locations: bool,
) -> tuple[tuple[EntityRef, ...], tuple[Relationship, ...]]:
    photo_entity = EntityRef(kind=EntityType.PHOTO, key=f"photo:{resolved}", label=name)
    directory_entity = EntityRef(
        kind=EntityType.DIRECTORY,
        key=f"directory:{resolved.parent}",
        label=resolved.parent.name or str(resolved.parent),
    )
    entities: list[EntityRef] = [photo_entity, directory_entity]
    relationships: list[Relationship] = [
        Relationship(
            source=photo_entity,
            target=directory_entity,
            relationship_type=RelationshipType.LOCATED_IN,
            confidence=1.0,
        )
    ]

    if include_precise_locations and exif.gps_coordinates is not None:
        location_entity = EntityRef(
            kind=EntityType.LOCATION,
            key=(
                "location:gps:"
                f"{exif.gps_coordinates.latitude:.6f},{exif.gps_coordinates.longitude:.6f}"
            ),
            label="GPS location",
        )
        entities.append(location_entity)
        relationships.append(
            Relationship(
                source=photo_entity,
                target=location_entity,
                relationship_type=RelationshipType.RELATED_TO,
                confidence=0.95,
            )
        )

    return tuple(entities), tuple(relationships)


def _photo_summary(
    name: str,
    photo_format: PhotoFormat,
    exif: ExifPhotoMetadata,
    time_basis: str,
) -> str:
    format_label = photo_format.value.upper()
    if exif.exif_present and time_basis == "exif_datetime_original":
        return f"{format_label} EXIF metadata indicates that {name} was captured by a camera."
    if exif.exif_present:
        return (
            f"{format_label} metadata was found for {name}, but capture time lacks a "
            "timezone-qualified timestamp."
        )
    return f"A {format_label} photo file named {name} was observed without EXIF capture metadata."


def _read_photo_scan(path: Path, warnings: list[str]) -> PhotoMetadataScan | None:
    photo_format = _photo_format(path)
    if photo_format == PhotoFormat.JPEG:
        return _read_jpeg_scan(path, warnings)
    if photo_format == PhotoFormat.PNG:
        return _read_png_scan(path, warnings)
    if photo_format == PhotoFormat.TIFF:
        return _read_tiff_scan(path, warnings)
    if photo_format == PhotoFormat.HEIC:
        return _read_heif_scan(path, warnings)
    warnings.append(f"unsupported photo extension {path.suffix.lower()} for {path}")
    return None


def _read_jpeg_scan(path: Path, warnings: list[str]) -> PhotoMetadataScan | None:
    strategy = "jpeg_segments_before_sos"
    try:
        with path.open("rb") as handle:
            if handle.read(2) != b"\xff\xd8":
                warnings.append(f"unsupported or invalid JPEG photo {path}: missing SOI marker")
                return None

            exif_tiff_payload: bytes | None = None
            width: int | None = None
            height: int | None = None
            while True:
                marker_prefix = handle.read(1)
                if not marker_prefix:
                    break
                if marker_prefix != b"\xff":
                    continue
                marker_byte = handle.read(1)
                while marker_byte == b"\xff":
                    marker_byte = handle.read(1)
                if not marker_byte:
                    break
                marker = marker_byte[0]
                if marker in {0xD9, 0xDA}:  # EOI or SOS; stop before image scan data.
                    break
                if marker == 0x00 or 0xD0 <= marker <= 0xD7:
                    continue

                length_bytes = handle.read(2)
                if len(length_bytes) != 2:
                    warnings.append(f"truncated JPEG segment length in {path}")
                    return None
                segment_length = int.from_bytes(length_bytes, byteorder="big")
                if segment_length < 2:
                    warnings.append(f"invalid JPEG segment length in {path}")
                    return None
                payload_length = segment_length - 2

                if marker == 0xE1 or marker in _JPEG_SOF_MARKERS:
                    payload = handle.read(payload_length)
                    if len(payload) != payload_length:
                        warnings.append(f"truncated JPEG metadata segment in {path}")
                        return None
                    if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
                        exif_tiff_payload = payload[6:]
                    if marker in _JPEG_SOF_MARKERS and len(payload) >= 5:
                        height = int.from_bytes(payload[1:3], byteorder="big")
                        width = int.from_bytes(payload[3:5], byteorder="big")
                else:
                    handle.seek(payload_length, os.SEEK_CUR)
            return PhotoMetadataScan(
                photo_format=PhotoFormat.JPEG,
                exif_tiff_payload=exif_tiff_payload,
                tiff_path=None,
                width=width,
                height=height,
                parser_provenance=_photo_parser_provenance(
                    parser_kind=PhotoFormat.JPEG.value,
                    strategy=strategy,
                    read_limits=_jpeg_read_limits(),
                ),
            )
    except OSError as exc:
        warnings.append(f"cannot read photo metadata {path}: {exc}")
        return None


def _read_png_scan(path: Path, warnings: list[str]) -> PhotoMetadataScan | None:
    strategy = "png_chunks_before_idat"
    try:
        with path.open("rb") as handle:
            if handle.read(len(_PNG_SIGNATURE)) != _PNG_SIGNATURE:
                warnings.append(f"unsupported or invalid PNG photo {path}: missing PNG signature")
                return None

            exif_tiff_payload: bytes | None = None
            width: int | None = None
            height: int | None = None
            for _ in range(_MAX_PNG_CHUNKS):
                length_bytes = handle.read(4)
                chunk_type = handle.read(4)
                if len(length_bytes) != 4 or len(chunk_type) != 4:
                    warnings.append(f"truncated PNG chunk header in {path}")
                    return None
                chunk_length = int.from_bytes(length_bytes, byteorder="big")
                if chunk_type == b"IDAT":
                    break
                if chunk_length > _MAX_PNG_CHUNK_BYTES:
                    warnings.append(
                        f"PNG chunk {chunk_type.decode('ascii', errors='replace')} in {path} "
                        "is too large for metadata inspection"
                    )
                    handle.seek(chunk_length + 4, os.SEEK_CUR)
                    continue
                payload = handle.read(chunk_length)
                crc = handle.read(4)
                if len(payload) != chunk_length or len(crc) != 4:
                    warnings.append(f"truncated PNG metadata chunk in {path}")
                    return None
                if chunk_type == b"IHDR" and len(payload) >= 8:
                    width = int.from_bytes(payload[0:4], byteorder="big")
                    height = int.from_bytes(payload[4:8], byteorder="big")
                elif chunk_type == b"eXIf":
                    exif_tiff_payload = payload
                elif chunk_type == b"IEND":
                    break
            else:
                warnings.append(
                    f"PNG metadata scan stopped after {_MAX_PNG_CHUNKS} chunks in {path}"
                )

            return PhotoMetadataScan(
                photo_format=PhotoFormat.PNG,
                exif_tiff_payload=exif_tiff_payload,
                tiff_path=None,
                width=width,
                height=height,
                parser_provenance=_photo_parser_provenance(
                    parser_kind=PhotoFormat.PNG.value,
                    strategy=strategy,
                    read_limits=_png_read_limits(),
                ),
            )
    except OSError as exc:
        warnings.append(f"cannot read PNG photo metadata {path}: {exc}")
        return None


def _read_tiff_scan(path: Path, warnings: list[str]) -> PhotoMetadataScan | None:
    strategy = "tiff_ifd_metadata_tags"
    try:
        with path.open("rb") as handle:
            header = handle.read(8)
    except OSError as exc:
        warnings.append(f"cannot read TIFF photo metadata {path}: {exc}")
        return None
    if not _looks_like_tiff_header(header):
        warnings.append(f"unsupported or invalid TIFF photo {path}: invalid TIFF header")
        return None
    return PhotoMetadataScan(
        photo_format=PhotoFormat.TIFF,
        exif_tiff_payload=None,
        tiff_path=path,
        width=None,
        height=None,
        parser_provenance=_photo_parser_provenance(
            parser_kind=PhotoFormat.TIFF.value,
            strategy=strategy,
            read_limits=_tiff_read_limits(),
        ),
    )


def _read_heif_scan(path: Path, warnings: list[str]) -> PhotoMetadataScan | None:
    strategy = "heif_boxes_before_mdat"
    try:
        metadata_bytes = _read_heif_metadata_boxes(path, warnings)
    except OSError as exc:
        warnings.append(f"cannot read HEIC/HEIF photo metadata {path}: {exc}")
        return None
    if metadata_bytes is None:
        return None
    if not _has_supported_heif_brand(metadata_bytes):
        warnings.append(f"unsupported or invalid HEIC/HEIF photo {path}: missing HEIF brand")
        return None
    width, height = _heif_dimensions(metadata_bytes)
    exif_tiff_payload = _heif_exif_tiff_payload(metadata_bytes)
    return PhotoMetadataScan(
        photo_format=PhotoFormat.HEIC,
        exif_tiff_payload=exif_tiff_payload,
        tiff_path=None,
        width=width,
        height=height,
        parser_provenance=_photo_parser_provenance(
            parser_kind=PhotoFormat.HEIC.value,
            strategy=strategy,
            read_limits=_heif_read_limits(),
        ),
    )


def _extract_exif_photo_metadata(
    photo_scan: PhotoMetadataScan,
    warnings: list[str],
    path: Path,
) -> ExifPhotoMetadata:
    if photo_scan.exif_tiff_payload is None and photo_scan.tiff_path is None:
        return ExifPhotoMetadata(
            exif_present=False,
            image_width=photo_scan.width,
            image_height=photo_scan.height,
        )
    try:
        if photo_scan.tiff_path is not None:
            with photo_scan.tiff_path.open("rb") as handle:
                file_reader = TiffFileReader(
                    handle,
                    file_size=photo_scan.tiff_path.stat().st_size,
                )
                return _metadata_from_tiff_reader(file_reader, photo_scan)
        if photo_scan.exif_tiff_payload is None:
            raise ExifParseError("missing TIFF payload")
        memory_reader = TiffReader(photo_scan.exif_tiff_payload)
        return _metadata_from_tiff_reader(memory_reader, photo_scan)
    except (ExifParseError, OSError) as exc:
        warnings.append(
            f"cannot parse {photo_scan.photo_format.value.upper()} metadata in {path}: {exc}"
        )
        return ExifPhotoMetadata(
            exif_present=True,
            image_width=photo_scan.width,
            image_height=photo_scan.height,
        )


class TiffReadProtocol(Protocol):
    """Shared interface for in-memory and file-backed TIFF metadata readers."""

    first_ifd_offset: int

    def read_ifd(self, offset: int) -> dict[int, object]:
        ...


def _metadata_from_tiff_reader(
    reader: TiffReadProtocol,
    photo_scan: PhotoMetadataScan,
) -> ExifPhotoMetadata:
    ifd0 = reader.read_ifd(reader.first_ifd_offset)
    exif_ifd = _read_child_ifd(reader, ifd0, 0x8769)
    gps_ifd = _read_child_ifd(reader, ifd0, 0x8825)
    gps_coordinates = _gps_coordinates(gps_ifd)
    captured_at_local, captured_at_utc, captured_at_offset = _captured_datetime(ifd0, exif_ifd)
    return ExifPhotoMetadata(
        exif_present=True,
        camera_make=_string_value(ifd0.get(0x010F)),
        camera_model=_string_value(ifd0.get(0x0110)),
        lens_model=_string_value(exif_ifd.get(0xA434)),
        orientation=_int_value(ifd0.get(0x0112)),
        image_width=_first_present_int(
            exif_ifd.get(0xA002),
            ifd0.get(0x0100),
            photo_scan.width,
        ),
        image_height=_first_present_int(
            exif_ifd.get(0xA003),
            ifd0.get(0x0101),
            photo_scan.height,
        ),
        captured_at_utc=captured_at_utc,
        captured_at_local=captured_at_local,
        captured_at_timezone_offset=captured_at_offset,
        gps_metadata_present=bool(gps_ifd),
        gps_coordinates=gps_coordinates,
    )


class TiffReader:
    """Minimal TIFF reader for JPEG EXIF IFDs."""

    byte_order: Literal["little", "big"]

    def __init__(self, data: bytes) -> None:
        if len(data) < 8:
            raise ExifParseError("TIFF header is too short")
        byte_order = data[:2]
        if byte_order == b"II":
            self.byte_order = "little"
        elif byte_order == b"MM":
            self.byte_order = "big"
        else:
            raise ExifParseError("unsupported TIFF byte order")
        self.data = data
        if self.u16(2) != 42:
            raise ExifParseError("invalid TIFF magic")
        self.first_ifd_offset = self.u32(4)

    def u16(self, offset: int) -> int:
        return int.from_bytes(self._slice(offset, 2), byteorder=self.byte_order)

    def u32(self, offset: int) -> int:
        return int.from_bytes(self._slice(offset, 4), byteorder=self.byte_order)

    def i32(self, offset: int) -> int:
        return int.from_bytes(self._slice(offset, 4), byteorder=self.byte_order, signed=True)

    def read_ifd(self, offset: int) -> dict[int, object]:
        if offset <= 0 or offset > _MAX_TIFF_METADATA_OFFSET or offset + 2 > len(self.data):
            raise ExifParseError(f"IFD offset out of bounds: {offset}")
        entry_count = self.u16(offset)
        if entry_count > _MAX_IFD_ENTRIES:
            raise ExifParseError(f"IFD has too many entries: {entry_count}")
        entries: dict[int, object] = {}
        entries_start = offset + 2
        for index in range(entry_count):
            entry_offset = entries_start + (index * 12)
            if entry_offset + 12 > len(self.data):
                raise ExifParseError("IFD entry exceeds EXIF payload")
            tag = self.u16(entry_offset)
            if tag not in _TIFF_METADATA_TAGS:
                continue
            value_type = self.u16(entry_offset + 2)
            count = self.u32(entry_offset + 4)
            value = self._entry_value(entry_offset, value_type, count)
            if value is not None:
                entries[tag] = value
        return entries

    def _entry_value(self, entry_offset: int, value_type: int, count: int) -> object | None:
        type_size = _TIFF_TYPE_SIZES.get(value_type)
        if type_size is None:
            return None
        byte_count = type_size * count
        if byte_count > _MAX_TIFF_VALUE_BYTES:
            raise ExifParseError("IFD value byte count exceeds metadata limit")
        if byte_count > len(self.data):
            raise ExifParseError("IFD value byte count exceeds EXIF payload")
        value_offset = entry_offset + 8 if byte_count <= 4 else self.u32(entry_offset + 8)
        if value_offset > _MAX_TIFF_METADATA_OFFSET:
            raise ExifParseError("IFD value offset exceeds metadata limit")
        raw = self._slice(value_offset, byte_count)
        return _parse_tiff_value(value_type, count, raw, self.byte_order)

    def _slice(self, offset: int, length: int) -> bytes:
        if (
            offset < 0
            or length < 0
            or offset + length > len(self.data)
            or offset + length > _MAX_TIFF_METADATA_OFFSET
        ):
            raise ExifParseError("EXIF value offset out of bounds")
        return self.data[offset : offset + length]


class TiffFileReader:
    """Minimal file-backed TIFF reader constrained to metadata offsets and safe tags."""

    byte_order: Literal["little", "big"]

    def __init__(self, handle: BinaryIO, *, file_size: int) -> None:
        self.handle = handle
        self.file_size = file_size
        header = self._slice(0, 8)
        byte_order = header[:2]
        if byte_order == b"II":
            self.byte_order = "little"
        elif byte_order == b"MM":
            self.byte_order = "big"
        else:
            raise ExifParseError("unsupported TIFF byte order")
        if self.u16(2) != 42:
            raise ExifParseError("invalid TIFF magic")
        self.first_ifd_offset = self.u32(4)
        if self.first_ifd_offset <= 0 or self.first_ifd_offset > _MAX_TIFF_METADATA_OFFSET:
            raise ExifParseError("first IFD offset out of metadata range")

    def u16(self, offset: int) -> int:
        return int.from_bytes(self._slice(offset, 2), byteorder=self.byte_order)

    def u32(self, offset: int) -> int:
        return int.from_bytes(self._slice(offset, 4), byteorder=self.byte_order)

    def read_ifd(self, offset: int) -> dict[int, object]:
        if offset <= 0 or offset > _MAX_TIFF_METADATA_OFFSET or offset + 2 > self.file_size:
            raise ExifParseError(f"IFD offset out of bounds: {offset}")
        entry_count = self.u16(offset)
        if entry_count > _MAX_IFD_ENTRIES:
            raise ExifParseError(f"IFD has too many entries: {entry_count}")
        directory_bytes = 2 + (entry_count * 12) + 4
        if offset + directory_bytes > self.file_size:
            raise ExifParseError("IFD entry directory exceeds TIFF file")
        if offset + directory_bytes > _MAX_TIFF_METADATA_OFFSET:
            raise ExifParseError("IFD entry directory exceeds metadata limit")

        entries: dict[int, object] = {}
        entries_start = offset + 2
        for index in range(entry_count):
            entry_offset = entries_start + (index * 12)
            tag = self.u16(entry_offset)
            if tag not in _TIFF_METADATA_TAGS:
                continue
            value_type = self.u16(entry_offset + 2)
            count = self.u32(entry_offset + 4)
            value = self._entry_value(entry_offset, value_type, count)
            if value is not None:
                entries[tag] = value
        return entries

    def _entry_value(self, entry_offset: int, value_type: int, count: int) -> object | None:
        type_size = _TIFF_TYPE_SIZES.get(value_type)
        if type_size is None:
            return None
        byte_count = type_size * count
        if byte_count > _MAX_TIFF_VALUE_BYTES:
            raise ExifParseError("IFD value byte count exceeds metadata limit")
        if byte_count > self.file_size:
            raise ExifParseError("IFD value byte count exceeds TIFF file")

        value_offset = entry_offset + 8 if byte_count <= 4 else self.u32(entry_offset + 8)
        if value_offset > _MAX_TIFF_METADATA_OFFSET:
            raise ExifParseError("IFD value offset exceeds metadata limit")
        raw = self._slice(value_offset, byte_count)
        return _parse_tiff_value(value_type, count, raw, self.byte_order)

    def _slice(self, offset: int, length: int) -> bytes:
        if (
            offset < 0
            or length < 0
            or offset + length > self.file_size
            or offset + length > _MAX_TIFF_METADATA_OFFSET
        ):
            raise ExifParseError("TIFF metadata offset out of bounds")
        self.handle.seek(offset)
        data = self.handle.read(length)
        if len(data) != length:
            raise ExifParseError("truncated TIFF metadata value")
        return data


def _parse_tiff_value(
    value_type: int,
    count: int,
    raw: bytes,
    byte_order: Literal["little", "big"],
) -> object:
    if value_type == 2:
        return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
    if value_type in {1, 7}:
        values = tuple(raw)
        return values[0] if count == 1 and values else values
    if value_type == 3:
        values = tuple(
            int.from_bytes(raw[index : index + 2], byteorder=byte_order)
            for index in range(0, len(raw), 2)
        )
        return values[0] if count == 1 and values else values
    if value_type == 4:
        values = tuple(
            int.from_bytes(raw[index : index + 4], byteorder=byte_order)
            for index in range(0, len(raw), 4)
        )
        return values[0] if count == 1 and values else values
    if value_type == 5:
        return tuple(
            (
                int.from_bytes(raw[index : index + 4], byteorder=byte_order),
                int.from_bytes(raw[index + 4 : index + 8], byteorder=byte_order),
            )
            for index in range(0, len(raw), 8)
        )
    if value_type == 9:
        values = tuple(
            int.from_bytes(raw[index : index + 4], byteorder=byte_order, signed=True)
            for index in range(0, len(raw), 4)
        )
        return values[0] if count == 1 and values else values
    if value_type == 10:
        return tuple(
            (
                int.from_bytes(raw[index : index + 4], byteorder=byte_order, signed=True),
                int.from_bytes(raw[index + 4 : index + 8], byteorder=byte_order, signed=True),
            )
            for index in range(0, len(raw), 8)
        )
    return None


def _read_child_ifd(
    reader: TiffReadProtocol,
    parent_ifd: dict[int, object],
    tag: int,
) -> dict[int, object]:
    offset = _int_value(parent_ifd.get(tag))
    if offset is None:
        return {}
    return reader.read_ifd(offset)


def _captured_datetime(
    ifd0: dict[int, object],
    exif_ifd: dict[int, object],
) -> tuple[str | None, datetime | None, str | None]:
    raw_datetime = _string_value(exif_ifd.get(0x9003)) or _string_value(exif_ifd.get(0x9004))
    raw_datetime = raw_datetime or _string_value(ifd0.get(0x0132))
    if raw_datetime is None:
        return None, None, None
    offset = _string_value(exif_ifd.get(0x9011)) or _string_value(exif_ifd.get(0x9012))
    offset = offset or _string_value(exif_ifd.get(0x9010))
    try:
        naive = datetime.strptime(raw_datetime, "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return raw_datetime, None, offset
    if offset is None:
        return raw_datetime, None, None
    parsed_offset = _timezone_from_exif_offset(offset)
    if parsed_offset is None:
        return raw_datetime, None, offset
    return raw_datetime, naive.replace(tzinfo=parsed_offset).astimezone(UTC), offset


def _timezone_from_exif_offset(value: str) -> timezone | None:
    if len(value) != 6 or value[0] not in {"+", "-"} or value[3] != ":":
        return None
    try:
        hours = int(value[1:3])
        minutes = int(value[4:6])
    except ValueError:
        return None
    delta = timedelta(hours=hours, minutes=minutes)
    if value[0] == "-":
        delta = -delta
    return timezone(delta)


def _gps_coordinates(gps_ifd: dict[int, object]) -> GpsCoordinates | None:
    latitude = _gps_decimal(
        values=gps_ifd.get(0x0002),
        reference=_string_value(gps_ifd.get(0x0001)),
        negative_ref="S",
    )
    longitude = _gps_decimal(
        values=gps_ifd.get(0x0004),
        reference=_string_value(gps_ifd.get(0x0003)),
        negative_ref="W",
    )
    if latitude is None or longitude is None:
        return None
    altitude = _first_rational(gps_ifd.get(0x0006))
    altitude_ref = _int_value(gps_ifd.get(0x0005))
    if altitude is not None and altitude_ref == 1:
        altitude = -altitude
    return GpsCoordinates(
        latitude=latitude,
        longitude=longitude,
        altitude_meters=altitude,
        datum=_string_value(gps_ifd.get(0x0012)),
    )


def _gps_decimal(
    *,
    values: object | None,
    reference: str | None,
    negative_ref: str,
) -> float | None:
    rationals = _rational_tuple(values)
    if len(rationals) != 3:
        return None
    degrees = _rational_to_float(rationals[0])
    minutes = _rational_to_float(rationals[1])
    seconds = _rational_to_float(rationals[2])
    if degrees is None or minutes is None or seconds is None:
        return None
    value = degrees + (minutes / 60.0) + (seconds / 3600.0)
    if reference == negative_ref:
        return -value
    return value


def _rational_tuple(values: object | None) -> tuple[tuple[int, int], ...]:
    if not isinstance(values, tuple):
        return ()
    rationals: list[tuple[int, int]] = []
    for item in values:
        if (
            isinstance(item, tuple)
            and len(item) == 2
            and isinstance(item[0], int)
            and isinstance(item[1], int)
        ):
            rationals.append((item[0], item[1]))
    return tuple(rationals)


def _first_rational(values: object | None) -> float | None:
    rationals = _rational_tuple(values)
    if not rationals:
        return None
    return _rational_to_float(rationals[0])


def _rational_to_float(value: tuple[int, int]) -> float | None:
    numerator, denominator = value
    if denominator == 0:
        return None
    return numerator / denominator


def _first_present_int(*values: object | None) -> int | None:
    for value in values:
        int_value = _int_value(value)
        if int_value is not None:
            return int_value
    return None


def _int_value(value: object | None) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, tuple) and value and isinstance(value[0], int):
        return value[0]
    return None


def _string_value(value: object | None) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _geolocation_included(exif: ExifPhotoMetadata, include_precise_locations: bool) -> bool:
    return include_precise_locations and exif.gps_coordinates is not None


def _geolocation_redacted(exif: ExifPhotoMetadata, include_precise_locations: bool) -> bool:
    return exif.gps_metadata_present and not include_precise_locations


def _is_supported_jpeg(path: Path) -> bool:
    return _photo_format(path) == PhotoFormat.JPEG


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
