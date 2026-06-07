"""Signed provenance manifests for collector plugin entry points.

The trust list answers "which installed entry-point names may be considered?". Provenance answers
"is the code behind this entry point the exact code the user approved?". The verifier reads
entry-point metadata, entry-module bytes, a package-file hash manifest, optional local
publisher/distribution statements, and a sidecar JSON manifest without importing the collector
module or package.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from chroniclex.collectors.base import CollectorCapability, CollectorManifest

COLLECTOR_PLUGIN_PROVENANCE_SCHEMA_VERSION = 3
COLLECTOR_PLUGIN_PROVENANCE_SUPPORTED_SCHEMA_VERSIONS = (2, 3)
COLLECTOR_PLUGIN_SIGNATURE_ALGORITHM = "hmac-sha256"
COLLECTOR_PLUGIN_PROVENANCE_SUFFIX = ".chroniclex-plugin.json"
COLLECTOR_PLUGIN_PROVENANCE_SCOPE_PACKAGE = "package_file_sha256"
COLLECTOR_PLUGIN_PROVENANCE_SCOPE_DISTRIBUTION = (
    "package_file_sha256+local_publisher_distribution_statement"
)
COLLECTOR_PUBLISHER_PROVENANCE_TRUST_SCOPE = "local_sidecar_signed_statement"
COLLECTOR_PUBLISHER_PROVENANCE_VERIFICATION_SOURCE = "chroniclex_plugin_sidecar_hmac"
COLLECTOR_PUBLISHER_EXTERNAL_VERIFICATION = "none"
COLLECTOR_DISTRIBUTION_METADATA_SOURCE = "installed_python_distribution_metadata"
COLLECTOR_PLUGIN_PUBLISHER_PROVENANCE_FIELDS = frozenset(
    {
        "publisher_id",
        "publisher_name",
        "distribution_name",
        "distribution_version",
        "distribution_channel",
        "distribution_origin",
        "publisher_trust_scope",
        "publisher_verification_source",
        "provenance_scope",
        "external_verification",
        "distribution_metadata_sha256",
        "distribution_metadata_source",
    }
)


class CollectorPluginProvenanceError(ValueError):
    """Raised when a collector plugin provenance manifest is missing or invalid."""


class EntryPointReference(Protocol):
    """Entry-point metadata needed for provenance checks without requiring importlib objects."""

    @property
    def name(self) -> str:
        """Entry-point name."""

    @property
    def value(self) -> str:
        """Entry-point import target."""

    @property
    def group(self) -> str:
        """Entry-point group."""


@dataclass(frozen=True, slots=True)
class CollectorPublisherProvenance:
    """Signed local publisher and distribution claim for a collector package.

    Chronicle X currently verifies that these fields were covered by the local sidecar HMAC.
    This is intentionally a local statement, not an external CA, transparency-log, or registry
    attestation.
    """

    publisher_id: str
    publisher_name: str
    distribution_name: str
    distribution_version: str
    distribution_channel: str
    distribution_origin: str
    distribution_metadata_sha256: str | None = None
    distribution_metadata_source: str | None = None
    trust_scope: str = COLLECTOR_PUBLISHER_PROVENANCE_TRUST_SCOPE
    verification_source: str = COLLECTOR_PUBLISHER_PROVENANCE_VERIFICATION_SOURCE
    external_verification: str = COLLECTOR_PUBLISHER_EXTERNAL_VERIFICATION

    def to_catalog_dict(self) -> dict[str, Any]:
        return {
            "publisher_provenance_verified": True,
            "publisher_statement_hmac_verified": True,
            "publisher_identity_verified": False,
            "external_registry_verified": False,
            "publisher_id": self.publisher_id,
            "publisher_name": self.publisher_name,
            "distribution_name": self.distribution_name,
            "distribution_version": self.distribution_version,
            "distribution_channel": self.distribution_channel,
            "distribution_origin": self.distribution_origin,
            "distribution_metadata_sha256": self.distribution_metadata_sha256,
            "distribution_metadata_source": self.distribution_metadata_source,
            "distribution_trust_scope": self.trust_scope,
            "distribution_verification_source": self.verification_source,
            "external_verification": self.external_verification,
        }


@dataclass(frozen=True, slots=True)
class CollectorPluginProvenance:
    """Verified signed metadata for an isolated collector plugin."""

    schema_version: int
    entry_point_group: str
    entry_point_name: str
    entry_point_value: str
    module_name: str
    module_path: Path
    module_sha256: str
    package_file_sha256: tuple[tuple[str, str], ...]
    collector_name: str
    collector_version: str
    description: str
    supported_platforms: tuple[str, ...]
    capabilities: tuple[CollectorCapability, ...]
    safety_notes: tuple[str, ...]
    package_name: str | None
    package_version: str | None
    publisher_provenance: CollectorPublisherProvenance | None
    manifest_path: Path
    signature: str

    @property
    def package_root(self) -> Path:
        """Filesystem boundary covered by the verified package-file manifest."""

        package_root, _ = _package_boundary_for_module(self.module_name, self.module_path)
        return package_root

    @property
    def package_manifest_sha256(self) -> str:
        """Stable fingerprint of the verified package-file manifest."""

        payload = {path: digest for path, digest in self.package_file_sha256}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        return hashlib.sha256(encoded).hexdigest()

    @property
    def provenance_scope(self) -> str:
        """Catalog-visible scope covered by the verified sidecar."""

        if self.publisher_provenance is None:
            return COLLECTOR_PLUGIN_PROVENANCE_SCOPE_PACKAGE
        return COLLECTOR_PLUGIN_PROVENANCE_SCOPE_DISTRIBUTION

    def collector_manifest(self) -> CollectorManifest:
        return CollectorManifest(
            name=self.collector_name,
            version=self.collector_version,
            description=self.description,
            supported_platforms=self.supported_platforms,
            capabilities=self.capabilities,
            safety_notes=self.safety_notes,
        )

    def to_catalog_dict(self) -> dict[str, Any]:
        publisher_catalog = _publisher_catalog_dict(self.publisher_provenance)
        return {
            "provenance_schema_version": self.schema_version,
            "provenance_path": str(self.manifest_path),
            "provenance_verified": True,
            "module_name": self.module_name,
            "module_path": str(self.module_path),
            "module_sha256": self.module_sha256,
            "package_file_count": len(self.package_file_sha256),
            "package_manifest_sha256": self.package_manifest_sha256,
            "signature_algorithm": COLLECTOR_PLUGIN_SIGNATURE_ALGORITHM,
            "provenance_scope": self.provenance_scope,
            **publisher_catalog,
        }


def _publisher_catalog_dict(
    publisher_provenance: CollectorPublisherProvenance | None,
) -> dict[str, Any]:
    if publisher_provenance is not None:
        return publisher_provenance.to_catalog_dict()
    return {
        "publisher_provenance_verified": False,
        "publisher_statement_hmac_verified": False,
        "publisher_identity_verified": False,
        "external_registry_verified": False,
        "publisher_id": None,
        "publisher_name": None,
        "distribution_name": None,
        "distribution_version": None,
        "distribution_channel": None,
        "distribution_origin": None,
        "distribution_metadata_sha256": None,
        "distribution_metadata_source": None,
        "distribution_trust_scope": None,
        "distribution_verification_source": None,
        "external_verification": None,
    }


def load_collector_plugin_provenance(
    entry_point: EntryPointReference,
    *,
    signing_key: str | None,
    package_name: str | None,
    package_version: str | None,
    distribution_metadata_sha256: str | None = None,
    manifest_path: Path | None = None,
) -> CollectorPluginProvenance:
    """Load and verify a sidecar collector plugin provenance manifest without importing code."""

    if not signing_key:
        raise CollectorPluginProvenanceError("missing collector plugin provenance key")

    module_name = module_name_from_entry_point_value(entry_point.value)
    module_path = module_path_for_entry_point_value(entry_point.value)
    expected_manifest_path = manifest_path or provenance_path_for_module(module_path)
    if not expected_manifest_path.is_file():
        raise CollectorPluginProvenanceError(
            f"missing collector plugin provenance manifest: {expected_manifest_path}"
        )

    payload = json.loads(expected_manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise CollectorPluginProvenanceError("collector plugin provenance must be a JSON object")
    signature = str(payload.get("signature", ""))
    _verify_signature(payload, signing_key)

    schema_version = _int_field(payload, "schema_version")
    if schema_version not in COLLECTOR_PLUGIN_PROVENANCE_SUPPORTED_SCHEMA_VERSIONS:
        raise CollectorPluginProvenanceError(
            f"unsupported collector plugin provenance schema_version {schema_version}"
        )
    _require_equal(payload, "entry_point_group", entry_point.group)
    _require_equal(payload, "entry_point_name", entry_point.name)
    _require_equal(payload, "entry_point_value", entry_point.value)
    _require_equal(payload, "module_name", module_name)
    if package_name is not None and payload.get("package_name") != package_name:
        raise CollectorPluginProvenanceError("provenance package_name does not match entry point")
    if package_version is not None and payload.get("package_version") != package_version:
        raise CollectorPluginProvenanceError(
            "provenance package_version does not match entry point"
        )

    module_sha256 = str(payload.get("module_sha256", ""))
    actual_sha256 = sha256_file(module_path)
    if not hmac.compare_digest(module_sha256, actual_sha256):
        raise CollectorPluginProvenanceError("collector plugin module hash mismatch")

    package_file_sha256 = _package_file_sha256_for_module(module_name, module_path)
    signed_package_file_sha256 = _package_file_sha256_payload(
        payload.get("package_file_sha256")
    )
    if package_file_sha256 != signed_package_file_sha256:
        raise CollectorPluginProvenanceError(
            "collector plugin package file hash mismatch"
        )

    collector_name = str(payload.get("collector_name", ""))
    if collector_name != entry_point.name:
        raise CollectorPluginProvenanceError(
            "collector_name must match the entry point name"
        )

    publisher_provenance = _publisher_provenance_from_payload(
        payload,
        schema_version=schema_version,
        package_name=package_name,
        package_version=package_version,
        distribution_metadata_sha256=distribution_metadata_sha256,
    )

    return CollectorPluginProvenance(
        schema_version=schema_version,
        entry_point_group=entry_point.group,
        entry_point_name=entry_point.name,
        entry_point_value=entry_point.value,
        module_name=module_name,
        module_path=module_path,
        module_sha256=module_sha256,
        package_file_sha256=tuple(sorted(package_file_sha256.items())),
        collector_name=collector_name,
        collector_version=_required_str(payload, "collector_version"),
        description=_required_str(payload, "description"),
        supported_platforms=_string_tuple(
            payload.get("supported_platforms"),
            "supported_platforms",
        ),
        capabilities=tuple(
            CollectorCapability(capability)
            for capability in _string_tuple(payload.get("capabilities"), "capabilities")
        ),
        safety_notes=_string_tuple(payload.get("safety_notes", ()), "safety_notes"),
        package_name=_optional_str(payload.get("package_name")),
        package_version=_optional_str(payload.get("package_version")),
        publisher_provenance=publisher_provenance,
        manifest_path=expected_manifest_path,
        signature=signature,
    )


def provenance_path_for_module(module_path: Path) -> Path:
    return module_path.with_name(f"{module_path.name}{COLLECTOR_PLUGIN_PROVENANCE_SUFFIX}")


def module_name_from_entry_point_value(value: str) -> str:
    module_name = value.split(":", 1)[0].strip()
    if not module_name:
        raise CollectorPluginProvenanceError("entry point value is missing a module name")
    return module_name


def module_path_for_entry_point_value(value: str) -> Path:
    module_name = module_name_from_entry_point_value(value)
    module_parts = module_name.split(".")
    if not all(part.isidentifier() for part in module_parts):
        raise CollectorPluginProvenanceError(
            f"collector plugin module name is not importable: {module_name}"
        )

    relative_module = Path(*module_parts)
    for path_entry in sys.path:
        search_root = Path(path_entry or ".").resolve()
        if not search_root.is_dir():
            continue
        module_file = search_root / f"{relative_module}.py"
        if module_file.is_file():
            return module_file.resolve()
        package_init = search_root / relative_module / "__init__.py"
        if package_init.is_file():
            return package_init.resolve()

    raise CollectorPluginProvenanceError(
        f"cannot resolve collector plugin module without importing it: {module_name}"
    )


def _package_file_sha256_for_module(module_name: str, module_path: Path) -> dict[str, str]:
    """Return hashes for importable files inside the plugin package boundary."""

    package_root, package_prefix = _package_boundary_for_module(module_name, module_path)
    hashes: dict[str, str] = {}
    if package_root.is_file():
        hashes[package_prefix] = sha256_file(package_root)
        return hashes

    for path in sorted(package_root.rglob("*")):
        if not path.is_file() or _should_skip_package_manifest_file(path):
            continue
        relative_path = path.relative_to(package_root).as_posix()
        hashes[f"{package_prefix}/{relative_path}"] = sha256_file(path)
    return hashes


def _package_boundary_for_module(module_name: str, module_path: Path) -> tuple[Path, str]:
    module_parts = module_name.split(".")
    if len(module_parts) == 1:
        return module_path, module_path.name

    try:
        search_root = module_path.parents[len(module_parts) - 1]
    except IndexError as exc:
        raise CollectorPluginProvenanceError(
            f"cannot determine package root for collector plugin module: {module_name}"
        ) from exc
    package_root = search_root / module_parts[0]
    if not package_root.is_dir():
        raise CollectorPluginProvenanceError(
            f"collector plugin package root is missing: {package_root}"
        )
    return package_root.resolve(), module_parts[0]


def _should_skip_package_manifest_file(path: Path) -> bool:
    parts = set(path.parts)
    if "__pycache__" in parts:
        return True
    if path.suffix in {".pyc", ".pyo"}:
        return True
    return path.name.endswith(COLLECTOR_PLUGIN_PROVENANCE_SUFFIX)


def _package_file_sha256_payload(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        raise CollectorPluginProvenanceError(
            "provenance field package_file_sha256 must be an object"
        )
    hashes: dict[str, str] = {}
    for package_path, digest in value.items():
        if not isinstance(package_path, str) or not isinstance(digest, str):
            raise CollectorPluginProvenanceError(
                "provenance field package_file_sha256 must map strings to strings"
            )
        hashes[package_path] = digest
    return hashes


def distribution_metadata_sha256_for_distribution(distribution: object) -> str | None:
    """Return a stable local fingerprint for installed Python distribution metadata."""

    metadata = getattr(distribution, "metadata", None)
    package_version = getattr(distribution, "version", None)
    metadata_items: tuple[tuple[str, str], ...] = ()
    if metadata is not None:
        metadata_items = tuple(
            sorted((str(key), str(value)) for key, value in metadata.items())
        )
    if not metadata_items and package_version is None:
        return None
    payload = {
        "metadata": metadata_items,
        "source": COLLECTOR_DISTRIBUTION_METADATA_SOURCE,
        "version": str(package_version) if package_version else None,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()








def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sign_collector_plugin_manifest_payload(
    payload: Mapping[str, Any],
    *,
    signing_key: str,
) -> str:
    canonical = _canonical_signature_payload(payload)
    digest = hmac.new(signing_key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    return f"{COLLECTOR_PLUGIN_SIGNATURE_ALGORITHM}:{digest}"


def signed_collector_plugin_manifest_payload(
    *,
    entry_point_group: str,
    entry_point_name: str,
    entry_point_value: str,
    module_path: Path,
    collector_version: str,
    description: str,
    supported_platforms: Iterable[str],
    capabilities: Iterable[str],
    safety_notes: Iterable[str] = (),
    package_name: str | None = None,
    package_version: str | None = None,
    publisher_id: str | None = None,
    publisher_name: str | None = None,
    distribution_name: str | None = None,
    distribution_version: str | None = None,
    distribution_channel: str | None = None,
    distribution_origin: str | None = None,
    distribution_metadata_sha256: str | None = None,
    distribution_metadata_source: str | None = None,
    signing_key: str,
    schema_version: int = 2,
) -> dict[str, Any]:
    """Build a signed local sidecar payload for a collector plugin.

    The helper defaults to schema v2 so package-integrity-only callers do not accidentally
    assert publisher identity. Use schema v3 with explicit publisher fields for local
    publisher/distribution statements.
    """

    if schema_version not in COLLECTOR_PLUGIN_PROVENANCE_SUPPORTED_SCHEMA_VERSIONS:
        raise CollectorPluginProvenanceError(
            f"unsupported collector plugin provenance schema_version {schema_version}"
        )

    publisher_fields_supplied = any(
        value is not None
        for value in (
            publisher_id,
            publisher_name,
            distribution_name,
            distribution_version,
            distribution_channel,
            distribution_origin,
            distribution_metadata_sha256,
            distribution_metadata_source,
        )
    )
    if schema_version < 3 and publisher_fields_supplied:
        raise CollectorPluginProvenanceError(
            "publisher/distribution provenance fields require schema_version >= 3"
        )
    if distribution_metadata_source is not None and distribution_metadata_sha256 is None:
        raise CollectorPluginProvenanceError(
            "distribution_metadata_source requires distribution_metadata_sha256"
        )
    if distribution_metadata_sha256 is not None:
        distribution_metadata_sha256 = _sha256_hex(
            distribution_metadata_sha256,
            "distribution_metadata_sha256",
        )

    module_name = module_name_from_entry_point_value(entry_point_value)
    payload: dict[str, Any] = {
        "schema_version": schema_version,
        "entry_point_group": entry_point_group,
        "entry_point_name": entry_point_name,
        "entry_point_value": entry_point_value,
        "module_name": module_name,
        "module_sha256": sha256_file(module_path),
        "package_file_sha256": _package_file_sha256_for_module(
            module_name,
            module_path,
        ),
        "collector_name": entry_point_name,
        "collector_version": collector_version,
        "description": description,
        "supported_platforms": list(supported_platforms),
        "capabilities": list(capabilities),
        "safety_notes": list(safety_notes),
        "package_name": package_name,
        "package_version": package_version,
    }
    if schema_version >= 3:
        if not publisher_id or not publisher_name:
            raise CollectorPluginProvenanceError(
                "publisher provenance requires explicit publisher_id and publisher_name"
            )
        payload.update(
            {
                "publisher_id": publisher_id,
                "publisher_name": publisher_name,
                "distribution_name": distribution_name or package_name or entry_point_name,
                "distribution_version": (
                    distribution_version or package_version or collector_version
                ),
                "distribution_channel": distribution_channel or "python_entry_point",
                "distribution_origin": distribution_origin
                or "installed_python_distribution",
                "distribution_metadata_sha256": distribution_metadata_sha256,
                "distribution_metadata_source": (
                    distribution_metadata_source
                    or (
                        COLLECTOR_DISTRIBUTION_METADATA_SOURCE
                        if distribution_metadata_sha256 is not None
                        else None
                    )
                ),
                "publisher_trust_scope": COLLECTOR_PUBLISHER_PROVENANCE_TRUST_SCOPE,
                "publisher_verification_source": (
                    COLLECTOR_PUBLISHER_PROVENANCE_VERIFICATION_SOURCE
                ),
                "provenance_scope": COLLECTOR_PLUGIN_PROVENANCE_SCOPE_DISTRIBUTION,
                "external_verification": COLLECTOR_PUBLISHER_EXTERNAL_VERIFICATION,
            }
        )
    payload["signature"] = sign_collector_plugin_manifest_payload(
        payload,
        signing_key=signing_key,
    )
    return payload


def _verify_signature(payload: Mapping[str, Any], signing_key: str) -> None:
    signature = str(payload.get("signature", ""))
    expected = sign_collector_plugin_manifest_payload(payload, signing_key=signing_key)
    if not hmac.compare_digest(signature, expected):
        raise CollectorPluginProvenanceError("collector plugin provenance signature mismatch")


def _canonical_signature_payload(payload: Mapping[str, Any]) -> bytes:
    unsigned = {key: value for key, value in payload.items() if key != "signature"}
    return json.dumps(
        unsigned,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _required_str(payload: Mapping[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise CollectorPluginProvenanceError(f"provenance field {field} is required")
    return value


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CollectorPluginProvenanceError("optional provenance field must be a string")
    return value


def _sha256_hex(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise CollectorPluginProvenanceError(f"provenance field {field} must be a string")
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise CollectorPluginProvenanceError(
            f"provenance field {field} must be a lowercase SHA-256 hex digest"
        )
    return value


def _optional_sha256_hex(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _sha256_hex(value, field)


def _int_field(payload: Mapping[str, Any], field: str) -> int:
    value = payload.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CollectorPluginProvenanceError(f"provenance field {field} must be an integer")
    return value


def _string_tuple(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list | tuple):
        raise CollectorPluginProvenanceError(f"provenance field {field} must be a list")
    result = tuple(str(item) for item in value if str(item))
    if field != "safety_notes" and not result:
        raise CollectorPluginProvenanceError(f"provenance field {field} cannot be empty")
    return result


def _publisher_provenance_from_payload(
    payload: Mapping[str, Any],
    *,
    schema_version: int,
    package_name: str | None,
    package_version: str | None,
    distribution_metadata_sha256: str | None,
) -> CollectorPublisherProvenance | None:
    if schema_version < 3:
        if any(field in payload for field in COLLECTOR_PLUGIN_PUBLISHER_PROVENANCE_FIELDS):
            raise CollectorPluginProvenanceError(
                "publisher/distribution provenance fields require schema_version >= 3"
            )
        return None

    _require_equal(
        payload,
        "publisher_trust_scope",
        COLLECTOR_PUBLISHER_PROVENANCE_TRUST_SCOPE,
    )
    _require_equal(
        payload,
        "publisher_verification_source",
        COLLECTOR_PUBLISHER_PROVENANCE_VERIFICATION_SOURCE,
    )
    _require_equal(
        payload,
        "provenance_scope",
        COLLECTOR_PLUGIN_PROVENANCE_SCOPE_DISTRIBUTION,
    )
    _require_equal(
        payload,
        "external_verification",
        COLLECTOR_PUBLISHER_EXTERNAL_VERIFICATION,
    )
    expected_distribution_metadata_sha256 = _optional_sha256_hex(
        distribution_metadata_sha256,
        "distribution_metadata_sha256",
    )
    signed_distribution_metadata_sha256 = _optional_sha256_hex(
        payload.get("distribution_metadata_sha256"),
        "distribution_metadata_sha256",
    )
    distribution_metadata_source = _optional_str(
        payload.get("distribution_metadata_source")
    )
    if expected_distribution_metadata_sha256 is not None:
        if signed_distribution_metadata_sha256 is None:
            raise CollectorPluginProvenanceError(
                "provenance distribution_metadata_sha256 is required when entry point "
                "distribution metadata is available"
            )
        if signed_distribution_metadata_sha256 != expected_distribution_metadata_sha256:
            raise CollectorPluginProvenanceError(
                "provenance distribution_metadata_sha256 does not match entry point "
                "distribution"
            )
        _require_equal(
            payload,
            "distribution_metadata_source",
            COLLECTOR_DISTRIBUTION_METADATA_SOURCE,
        )
        distribution_metadata_source = COLLECTOR_DISTRIBUTION_METADATA_SOURCE
    elif signed_distribution_metadata_sha256 is not None:
        if distribution_metadata_source is None:
            raise CollectorPluginProvenanceError(
                "distribution_metadata_source requires distribution_metadata_sha256"
            )
    elif distribution_metadata_source is not None:
        raise CollectorPluginProvenanceError(
            "distribution_metadata_source requires distribution_metadata_sha256"
        )
    publisher_provenance = CollectorPublisherProvenance(
        publisher_id=_required_str(payload, "publisher_id"),
        publisher_name=_required_str(payload, "publisher_name"),
        distribution_name=_required_str(payload, "distribution_name"),
        distribution_version=_required_str(payload, "distribution_version"),
        distribution_channel=_required_str(payload, "distribution_channel"),
        distribution_origin=_required_str(payload, "distribution_origin"),
        distribution_metadata_sha256=signed_distribution_metadata_sha256,
        distribution_metadata_source=distribution_metadata_source,
    )
    if (
        package_name is not None
        and publisher_provenance.distribution_name != package_name
    ):
        raise CollectorPluginProvenanceError(
            "provenance distribution_name does not match entry point package"
        )
    if (
        package_version is not None
        and publisher_provenance.distribution_version != package_version
    ):
        raise CollectorPluginProvenanceError(
            "provenance distribution_version does not match entry point package"
        )
    return publisher_provenance


def _require_equal(payload: Mapping[str, Any], field: str, expected: str) -> None:
    actual = payload.get(field)
    if actual != expected:
        raise CollectorPluginProvenanceError(
            f"provenance field {field} does not match entry point"
        )
