"""Collector registry construction and trusted package entry-point discovery.

Third-party collectors are ordinary Python packages that advertise an entry point in the
``chroniclex.collectors`` group. Discovery intentionally separates metadata preview, signed
provenance verification, and execution:

1. enumerate entry-point metadata without importing third-party code;
2. verify trusted, enabled plugin sidecar provenance and package-file hashes without importing the
   collector module or parent package;
3. register an isolated subprocess proxy rather than importing plugin code in the main process.

This is not an OS sandbox. It is a provenance, process-isolation, and Python runtime-guard
boundary that keeps untrusted installed packages visible for audits while preventing accidental
main-process code execution and constraining common plugin file/network/subprocess APIs during
collection.
"""

from __future__ import annotations

import importlib.metadata as importlib_metadata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from chroniclex.collectors.base import (
    Collector,
    CollectorManifest,
    CollectorRegistration,
    CollectorRegistry,
)
from chroniclex.collectors.browser_history import BrowserHistoryCollector
from chroniclex.collectors.development import DevelopmentSourceCollector
from chroniclex.collectors.documents import DocumentCollector
from chroniclex.collectors.filesystem import FileSystemCollector
from chroniclex.collectors.isolated import IsolatedCollectorProxy
from chroniclex.collectors.photo_exif import PhotoExifCollector
from chroniclex.collectors.provenance import (
    distribution_metadata_sha256_for_distribution,
    load_collector_plugin_provenance,
)
from chroniclex.collectors.runtime_policy import (
    BUILTIN_COLLECTOR_RUNTIME_POLICY,
    CollectorRuntimePolicy,
)
from chroniclex.collectors.sandbox import (
    DEFAULT_COLLECTOR_SANDBOX_BACKEND,
    CollectorSandboxBackend,
    collector_sandbox_backend_for_name,
)

DEFAULT_COLLECTOR_ENTRY_POINT_GROUP = "chroniclex.collectors"
PLUGIN_PROVENANCE_SCOPE = "package_file_sha256"


@dataclass(frozen=True, slots=True)
class CollectorPluginConfig:
    """Settings that decide which installed collector packages may execute."""

    entry_point_group: str = DEFAULT_COLLECTOR_ENTRY_POINT_GROUP
    trusted_plugins: tuple[str, ...] = ()
    disabled_plugins: tuple[str, ...] = ()
    provenance_signing_key: str | None = None
    isolated_timeout_seconds: float = 30.0
    sandbox_backend_name: str = DEFAULT_COLLECTOR_SANDBOX_BACKEND
    require_os_sandbox: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "trusted_plugins",
            _normalize_plugin_names(self.trusted_plugins),
        )
        object.__setattr__(
            self,
            "disabled_plugins",
            _normalize_plugin_names(self.disabled_plugins),
        )
        object.__setattr__(
            self,
            "sandbox_backend_name",
            collector_sandbox_backend_for_name(self.sandbox_backend_name).name,
        )

    @property
    def sandbox_backend(self) -> CollectorSandboxBackend:
        return collector_sandbox_backend_for_name(self.sandbox_backend_name)


@dataclass(frozen=True, slots=True)
class CollectorCatalogEntry:
    """User-facing collector metadata, including unloaded plugin candidates."""

    name: str
    version: str
    description: str
    supported_platforms: tuple[str, ...]
    capabilities: tuple[str, ...]
    safety_notes: tuple[str, ...]
    origin: str
    trusted: bool
    enabled: bool
    loaded: bool
    package_name: str | None = None
    package_version: str | None = None
    entry_point_group: str | None = None
    entry_point_name: str | None = None
    entry_point_value: str | None = None
    load_error: str | None = None
    provenance_verified: bool = False
    provenance_schema_version: int | None = None
    provenance_path: str | None = None
    module_name: str | None = None
    module_path: str | None = None
    module_sha256: str | None = None
    package_file_count: int | None = None
    package_manifest_sha256: str | None = None
    signature_algorithm: str | None = None
    execution_model: str = "in_process"
    sandbox_backend: str = "not_applicable_builtin_in_process"
    sandbox_backend_available: bool = True
    sandbox_backend_os_enforced: bool = False
    sandbox_backend_availability_evidence: tuple[str, ...] = ()
    sandbox_required: bool = False
    sandbox_failure_reason: str | None = None
    sandboxed: bool = BUILTIN_COLLECTOR_RUNTIME_POLICY.sandboxed
    isolation_boundary: str = BUILTIN_COLLECTOR_RUNTIME_POLICY.isolation_boundary
    host_access: str = BUILTIN_COLLECTOR_RUNTIME_POLICY.host_access
    runtime_policy: str = BUILTIN_COLLECTOR_RUNTIME_POLICY.name
    allowed_path_scopes: tuple[str, ...] = BUILTIN_COLLECTOR_RUNTIME_POLICY.allowed_path_scopes
    denied_operations: tuple[str, ...] = BUILTIN_COLLECTOR_RUNTIME_POLICY.denied_operations
    filesystem_read_boundary: str = (
        BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.filesystem_read_boundary
    )
    network_boundary: str = BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.network_boundary
    subprocess_boundary: str = (
        BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.subprocess_boundary
    )
    import_boundary: str = BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.import_boundary
    integrity_boundary: str = (
        BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.integrity_boundary
    )
    identity_boundary: str = BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.identity_boundary
    environment_boundary: str = (
        BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.environment_boundary
    )
    bypass_resistance: str = BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.bypass_resistance
    residual_risks: tuple[str, ...] = (
        BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.residual_risks
    )
    sandbox_upgrade_requirements: tuple[str, ...] = (
        BUILTIN_COLLECTOR_RUNTIME_POLICY.capability_profile.sandbox_upgrade_requirements
    )
    provenance_scope: str | None = None
    publisher_provenance_verified: bool = False
    publisher_statement_hmac_verified: bool = False
    publisher_identity_verified: bool = False
    external_registry_verified: bool = False
    publisher_id: str | None = None
    publisher_name: str | None = None
    distribution_name: str | None = None
    distribution_version: str | None = None
    distribution_channel: str | None = None
    distribution_origin: str | None = None
    distribution_metadata_sha256: str | None = None
    distribution_metadata_source: str | None = None
    distribution_trust_scope: str | None = None
    distribution_verification_source: str | None = None
    external_verification: str | None = None

    @property
    def supports_current_platform(self) -> bool:
        if not self.loaded:
            return False
        return "all" in self.supported_platforms or _manifest_platform_supported(
            self.supported_platforms
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "supported_platforms": list(self.supported_platforms),
            "capabilities": list(self.capabilities),
            "safety_notes": list(self.safety_notes),
            "origin": self.origin,
            "trusted": self.trusted,
            "enabled": self.enabled,
            "loaded": self.loaded,
            "package_name": self.package_name,
            "package_version": self.package_version,
            "entry_point_group": self.entry_point_group,
            "entry_point_name": self.entry_point_name,
            "entry_point_value": self.entry_point_value,
            "load_error": self.load_error,
            "provenance_verified": self.provenance_verified,
            "provenance_schema_version": self.provenance_schema_version,
            "provenance_path": self.provenance_path,
            "module_name": self.module_name,
            "module_path": self.module_path,
            "module_sha256": self.module_sha256,
            "package_file_count": self.package_file_count,
            "package_manifest_sha256": self.package_manifest_sha256,
            "signature_algorithm": self.signature_algorithm,
            "execution_model": self.execution_model,
            "sandbox_backend": self.sandbox_backend,
            "sandbox_backend_available": self.sandbox_backend_available,
            "sandbox_backend_os_enforced": self.sandbox_backend_os_enforced,
            "sandbox_backend_availability_evidence": list(
                self.sandbox_backend_availability_evidence
            ),
            "sandbox_required": self.sandbox_required,
            "sandbox_failure_reason": self.sandbox_failure_reason,
            "sandboxed": self.sandboxed,
            "isolation_boundary": self.isolation_boundary,
            "host_access": self.host_access,
            "runtime_policy": self.runtime_policy,
            "allowed_path_scopes": list(self.allowed_path_scopes),
            "denied_operations": list(self.denied_operations),
            "filesystem_read_boundary": self.filesystem_read_boundary,
            "network_boundary": self.network_boundary,
            "subprocess_boundary": self.subprocess_boundary,
            "import_boundary": self.import_boundary,
            "integrity_boundary": self.integrity_boundary,
            "identity_boundary": self.identity_boundary,
            "environment_boundary": self.environment_boundary,
            "bypass_resistance": self.bypass_resistance,
            "residual_risks": list(self.residual_risks),
            "sandbox_upgrade_requirements": list(self.sandbox_upgrade_requirements),
            "provenance_scope": self.provenance_scope,
            "publisher_provenance_verified": self.publisher_provenance_verified,
            "publisher_statement_hmac_verified": self.publisher_statement_hmac_verified,
            "publisher_identity_verified": self.publisher_identity_verified,
            "external_registry_verified": self.external_registry_verified,
            "publisher_id": self.publisher_id,
            "publisher_name": self.publisher_name,
            "distribution_name": self.distribution_name,
            "distribution_version": self.distribution_version,
            "distribution_channel": self.distribution_channel,
            "distribution_origin": self.distribution_origin,
            "distribution_metadata_sha256": self.distribution_metadata_sha256,
            "distribution_metadata_source": self.distribution_metadata_source,
            "distribution_trust_scope": self.distribution_trust_scope,
            "distribution_verification_source": self.distribution_verification_source,
            "external_verification": self.external_verification,
            "supports_current_platform": self.supports_current_platform,
        }


@dataclass(frozen=True, slots=True)
class CollectorRegistryBuild:
    """A constructed registry plus catalog rows for unloaded plugin entries."""

    registry: CollectorRegistry
    catalog: tuple[CollectorCatalogEntry, ...]


def build_collector_registry(
    plugin_config: CollectorPluginConfig | None = None,
    *,
    entry_points: Iterable[importlib_metadata.EntryPoint] | None = None,
) -> CollectorRegistryBuild:
    """Build the runtime collector registry and auditable collector catalog."""

    config = plugin_config or CollectorPluginConfig()
    registry = CollectorRegistry()
    catalog: list[CollectorCatalogEntry] = []

    for collector in _builtin_collectors():
        registry.register(collector)
        catalog.append(_catalog_entry_from_registration(registry.registrations()[-1]))

    for entry_point in _collector_entry_points(config.entry_point_group, entry_points):
        plugin_result = _catalog_entry_for_plugin(entry_point, config)
        catalog.append(plugin_result.catalog_entry)
        if plugin_result.collector is None:
            continue
        try:
            registry.register(
                plugin_result.collector,
                origin="plugin",
                trusted=True,
                enabled=True,
                package_name=plugin_result.catalog_entry.package_name,
                package_version=plugin_result.catalog_entry.package_version,
                entry_point_group=config.entry_point_group,
                entry_point_name=entry_point.name,
                entry_point_value=entry_point.value,
            )
        except ValueError as exc:
            catalog[-1] = replace(
                plugin_result.catalog_entry,
                loaded=False,
                load_error=str(exc),
            )

    return CollectorRegistryBuild(registry=registry, catalog=tuple(catalog))


def collector_catalog_from_registry(
    registry: CollectorRegistry,
) -> tuple[CollectorCatalogEntry, ...]:
    """Return catalog rows for already-registered collectors."""

    return tuple(
        _catalog_entry_from_registration(registration)
        for registration in registry.registrations()
    )


@dataclass(frozen=True, slots=True)
class _PluginLoadResult:
    catalog_entry: CollectorCatalogEntry
    collector: Collector | None = None


def _optional_catalog_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _runtime_policy_catalog_entry_fields(
    policy: CollectorRuntimePolicy,
) -> dict[str, Any]:
    """Return dataclass-ready catalog fields for a runtime policy contract."""

    profile = policy.capability_profile
    return {
        "runtime_policy": policy.name,
        "isolation_boundary": policy.isolation_boundary,
        "host_access": policy.host_access,
        "sandboxed": policy.sandboxed,
        "allowed_path_scopes": policy.allowed_path_scopes,
        "denied_operations": policy.denied_operations,
        "filesystem_read_boundary": profile.filesystem_read_boundary,
        "network_boundary": profile.network_boundary,
        "subprocess_boundary": profile.subprocess_boundary,
        "import_boundary": profile.import_boundary,
        "integrity_boundary": profile.integrity_boundary,
        "identity_boundary": profile.identity_boundary,
        "environment_boundary": profile.environment_boundary,
        "bypass_resistance": profile.bypass_resistance,
        "residual_risks": profile.residual_risks,
        "sandbox_upgrade_requirements": profile.sandbox_upgrade_requirements,
    }


def _sandbox_backend_catalog_entry_fields(
    backend: CollectorSandboxBackend,
    *,
    require_os_sandbox: bool,
) -> dict[str, Any]:
    """Return dataclass-ready catalog fields for a selected sandbox backend."""

    return backend.to_catalog_fields(require_os_sandbox=require_os_sandbox)


def _builtin_collectors() -> tuple[Collector, ...]:
    return (
        FileSystemCollector(),
        DevelopmentSourceCollector(),
        BrowserHistoryCollector(),
        DocumentCollector(),
        PhotoExifCollector(),
    )


def _collector_entry_points(
    group: str,
    entry_points: Iterable[importlib_metadata.EntryPoint] | None,
) -> tuple[importlib_metadata.EntryPoint, ...]:
    if entry_points is None:
        selected = tuple(importlib_metadata.entry_points().select(group=group))
    else:
        selected = tuple(entry_point for entry_point in entry_points if entry_point.group == group)
    return tuple(sorted(selected, key=lambda entry: (entry.name, entry.value)))


def _catalog_entry_for_plugin(
    entry_point: importlib_metadata.EntryPoint,
    config: CollectorPluginConfig,
) -> _PluginLoadResult:
    sandbox_backend = config.sandbox_backend
    sandbox_failure_reason = sandbox_backend.validate_requirements(
        require_os_sandbox=config.require_os_sandbox
    )
    package_name, package_version = _entry_point_distribution(entry_point)
    distribution_metadata_sha256 = _entry_point_distribution_metadata_sha256(entry_point)
    trust_keys = _entry_point_trust_keys(entry_point, package_name)
    trusted = _matches_plugin_name(config.trusted_plugins, trust_keys)
    enabled = not _matches_plugin_name(config.disabled_plugins, trust_keys)
    base_entry = CollectorCatalogEntry(
        name=entry_point.name,
        version=package_version or "unknown",
        description=(
            "Installed collector entry point is disabled."
            if not enabled
            else "Installed collector entry point is not trusted; manifest was not loaded."
        ),
        supported_platforms=(),
        capabilities=(),
        safety_notes=(),
        origin="plugin",
        trusted=trusted,
        enabled=enabled,
        loaded=False,
        package_name=package_name,
        package_version=package_version,
        entry_point_group=config.entry_point_group,
        entry_point_name=entry_point.name,
        entry_point_value=entry_point.value,
        load_error=None if not enabled else ("not trusted" if not trusted else None),
        execution_model=sandbox_backend.execution_model,
        **_sandbox_backend_catalog_entry_fields(
            sandbox_backend,
            require_os_sandbox=config.require_os_sandbox,
        ),
        **_runtime_policy_catalog_entry_fields(sandbox_backend.runtime_policy),
        provenance_scope=PLUGIN_PROVENANCE_SCOPE,
    )
    if not enabled or not trusted:
        return _PluginLoadResult(catalog_entry=base_entry)
    if sandbox_failure_reason is not None:
        return _PluginLoadResult(
            catalog_entry=replace(
                base_entry,
                description="Trusted collector entry point failed sandbox requirements.",
                load_error=sandbox_failure_reason,
            )
        )

    try:
        provenance = load_collector_plugin_provenance(
            entry_point,
            signing_key=config.provenance_signing_key,
            package_name=package_name,
            package_version=package_version,
            distribution_metadata_sha256=distribution_metadata_sha256,
        )
        manifest = provenance.collector_manifest()
        _validate_plugin_manifest(entry_point, manifest)
    except Exception as exc:
        return _PluginLoadResult(
            catalog_entry=replace(
                base_entry,
                description="Trusted collector entry point failed provenance verification.",
                load_error=f"{type(exc).__name__}: {exc}",
            )
        )

    collector = IsolatedCollectorProxy(
        provenance=provenance,
        signing_key=config.provenance_signing_key or "",
        timeout_seconds=config.isolated_timeout_seconds,
        sandbox_backend=sandbox_backend,
    )
    provenance_catalog = provenance.to_catalog_dict()
    return _PluginLoadResult(
        collector=collector,
        catalog_entry=_catalog_entry_from_collector(
            collector,
            origin="plugin",
            trusted=True,
            enabled=True,
            loaded=True,
            package_name=package_name,
            package_version=package_version,
            entry_point_group=config.entry_point_group,
            entry_point_name=entry_point.name,
            entry_point_value=entry_point.value,
            provenance_verified=True,
            provenance_schema_version=int(
                provenance_catalog["provenance_schema_version"]
            ),
            provenance_path=str(provenance_catalog["provenance_path"]),
            module_name=str(provenance_catalog["module_name"]),
            module_path=str(provenance_catalog["module_path"]),
            module_sha256=str(provenance_catalog["module_sha256"]),
            package_file_count=int(provenance_catalog["package_file_count"]),
            package_manifest_sha256=str(
                provenance_catalog["package_manifest_sha256"]
            ),
            signature_algorithm=str(provenance_catalog["signature_algorithm"]),
            execution_model=sandbox_backend.execution_model,
            runtime_policy_contract=sandbox_backend.runtime_policy,
            sandbox_backend_contract=sandbox_backend,
            sandbox_required=config.require_os_sandbox,
            provenance_scope=str(provenance_catalog["provenance_scope"]),
            publisher_provenance_verified=bool(
                provenance_catalog["publisher_provenance_verified"]
            ),
            publisher_statement_hmac_verified=bool(
                provenance_catalog["publisher_statement_hmac_verified"]
            ),
            publisher_identity_verified=bool(
                provenance_catalog["publisher_identity_verified"]
            ),
            external_registry_verified=bool(
                provenance_catalog["external_registry_verified"]
            ),
            publisher_id=_optional_catalog_str(provenance_catalog["publisher_id"]),
            publisher_name=_optional_catalog_str(provenance_catalog["publisher_name"]),
            distribution_name=_optional_catalog_str(
                provenance_catalog["distribution_name"]
            ),
            distribution_version=_optional_catalog_str(
                provenance_catalog["distribution_version"]
            ),
            distribution_channel=_optional_catalog_str(
                provenance_catalog["distribution_channel"]
            ),
            distribution_origin=_optional_catalog_str(
                provenance_catalog["distribution_origin"]
            ),
            distribution_metadata_sha256=_optional_catalog_str(
                provenance_catalog["distribution_metadata_sha256"]
            ),
            distribution_metadata_source=_optional_catalog_str(
                provenance_catalog["distribution_metadata_source"]
            ),
            distribution_trust_scope=_optional_catalog_str(
                provenance_catalog["distribution_trust_scope"]
            ),
            distribution_verification_source=_optional_catalog_str(
                provenance_catalog["distribution_verification_source"]
            ),
            external_verification=_optional_catalog_str(
                provenance_catalog["external_verification"]
            ),
        ),
    )








def _validate_plugin_manifest(
    entry_point: importlib_metadata.EntryPoint,
    manifest: CollectorManifest,
) -> None:
    if manifest.name != entry_point.name:
        raise ValueError(
            "collector manifest name must match the entry point name "
            f"({manifest.name!r} != {entry_point.name!r})"
        )


def _catalog_entry_from_registration(
    registration: CollectorRegistration,
) -> CollectorCatalogEntry:
    return _catalog_entry_from_collector(
        registration.collector,
        origin=registration.origin,
        trusted=registration.trusted,
        enabled=registration.enabled,
        loaded=True,
        package_name=registration.package_name,
        package_version=registration.package_version,
        entry_point_group=registration.entry_point_group,
        entry_point_name=registration.entry_point_name,
        entry_point_value=registration.entry_point_value,
    )


def _catalog_entry_from_collector(
    collector: Collector,
    *,
    origin: str,
    trusted: bool,
    enabled: bool,
    loaded: bool,
    package_name: str | None,
    package_version: str | None,
    entry_point_group: str | None,
    entry_point_name: str | None,
    entry_point_value: str | None,
    provenance_verified: bool = False,
    provenance_schema_version: int | None = None,
    provenance_path: str | None = None,
    module_name: str | None = None,
    module_path: str | None = None,
    module_sha256: str | None = None,
    package_file_count: int | None = None,
    package_manifest_sha256: str | None = None,
    signature_algorithm: str | None = None,
    execution_model: str = "in_process",
    runtime_policy_contract: CollectorRuntimePolicy = BUILTIN_COLLECTOR_RUNTIME_POLICY,
    sandbox_backend_contract: CollectorSandboxBackend | None = None,
    sandbox_required: bool = False,
    provenance_scope: str | None = None,
    publisher_provenance_verified: bool = False,
    publisher_statement_hmac_verified: bool = False,
    publisher_identity_verified: bool = False,
    external_registry_verified: bool = False,
    publisher_id: str | None = None,
    publisher_name: str | None = None,
    distribution_name: str | None = None,
    distribution_version: str | None = None,
    distribution_channel: str | None = None,
    distribution_origin: str | None = None,
    distribution_metadata_sha256: str | None = None,
    distribution_metadata_source: str | None = None,
    distribution_trust_scope: str | None = None,
    distribution_verification_source: str | None = None,
    external_verification: str | None = None,
) -> CollectorCatalogEntry:
    manifest = collector.manifest
    return CollectorCatalogEntry(
        name=manifest.name,
        version=manifest.version,
        description=manifest.description,
        supported_platforms=tuple(manifest.supported_platforms),
        capabilities=tuple(capability.value for capability in manifest.capabilities),
        safety_notes=tuple(manifest.safety_notes),
        origin=origin,
        trusted=trusted,
        enabled=enabled,
        loaded=loaded,
        package_name=package_name,
        package_version=package_version,
        entry_point_group=entry_point_group,
        entry_point_name=entry_point_name,
        entry_point_value=entry_point_value,
        provenance_verified=provenance_verified,
        provenance_schema_version=provenance_schema_version,
        provenance_path=provenance_path,
        module_name=module_name,
        module_path=module_path,
        module_sha256=module_sha256,
        package_file_count=package_file_count,
        package_manifest_sha256=package_manifest_sha256,
        signature_algorithm=signature_algorithm,
        execution_model=execution_model,
        **(
            _sandbox_backend_catalog_entry_fields(
                sandbox_backend_contract,
                require_os_sandbox=sandbox_required,
            )
            if sandbox_backend_contract is not None
            else {}
        ),
        **_runtime_policy_catalog_entry_fields(runtime_policy_contract),
        provenance_scope=provenance_scope,
        publisher_provenance_verified=publisher_provenance_verified,
        publisher_statement_hmac_verified=publisher_statement_hmac_verified,
        publisher_identity_verified=publisher_identity_verified,
        external_registry_verified=external_registry_verified,
        publisher_id=publisher_id,
        publisher_name=publisher_name,
        distribution_name=distribution_name,
        distribution_version=distribution_version,
        distribution_channel=distribution_channel,
        distribution_origin=distribution_origin,
        distribution_metadata_sha256=distribution_metadata_sha256,
        distribution_metadata_source=distribution_metadata_source,
        distribution_trust_scope=distribution_trust_scope,
        distribution_verification_source=distribution_verification_source,
        external_verification=external_verification,
    )


def _entry_point_distribution(
    entry_point: importlib_metadata.EntryPoint,
) -> tuple[str | None, str | None]:
    distribution = getattr(entry_point, "dist", None)
    if distribution is None:
        return None, None
    metadata = getattr(distribution, "metadata", None)
    package_name = metadata.get("Name") if metadata is not None else None
    package_version = getattr(distribution, "version", None)
    return (
        str(package_name) if package_name else None,
        str(package_version) if package_version else None,
    )


def _entry_point_distribution_metadata_sha256(
    entry_point: importlib_metadata.EntryPoint,
) -> str | None:
    """Return the local fingerprint for an entry point's installed distribution metadata."""

    distribution = getattr(entry_point, "dist", None)
    if distribution is None:
        return None
    return distribution_metadata_sha256_for_distribution(distribution)


def _entry_point_trust_keys(
    entry_point: importlib_metadata.EntryPoint,
    package_name: str | None,
) -> tuple[str, ...]:
    keys = [entry_point.name]
    if package_name:
        keys.append(f"{package_name}:{entry_point.name}")
    return tuple(_normalize_plugin_name(key) for key in keys)


def _matches_plugin_name(configured: tuple[str, ...], trust_keys: tuple[str, ...]) -> bool:
    return any(name in trust_keys for name in configured)


def _normalize_plugin_names(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            normalized
            for value in values
            if (normalized := _normalize_plugin_name(value))
        )
    )


def _normalize_plugin_name(value: str) -> str:
    return value.strip().lower()


def _manifest_platform_supported(platforms: tuple[str, ...]) -> bool:
    return CollectorManifest(
        name="platform-check",
        version="0",
        description="platform check",
        supported_platforms=platforms,
        capabilities=(),
    ).supports_current_platform()
