"""Collector contracts and built-in collectors."""

from chroniclex.collectors.base import (
    CollectionCancelledError,
    CollectionContext,
    CollectionProgress,
    CollectionResult,
    CollectorCapability,
    CollectorManifest,
    CollectorRegistration,
    CollectorRegistry,
)
from chroniclex.collectors.browser_history import (
    BrowserHistoryCollector,
    BrowserHistoryKind,
    BrowserProfile,
    discover_browser_profiles,
    profiles_from_roots,
)
from chroniclex.collectors.development import DevelopmentSourceCollector
from chroniclex.collectors.discovery import (
    DEFAULT_COLLECTOR_ENTRY_POINT_GROUP,
    CollectorCatalogEntry,
    CollectorPluginConfig,
    CollectorRegistryBuild,
    build_collector_registry,
    collector_catalog_from_registry,
)
from chroniclex.collectors.documents import (
    DocumentCollector,
    DocumentKind,
    DocumentRedactionPolicy,
    DocumentRedactionPolicyName,
    DocumentRedactionRule,
    document_redaction_policy_from_config,
    supported_document_extensions,
    supported_document_redaction_rules,
)
from chroniclex.collectors.filesystem import FileSystemCollector
from chroniclex.collectors.photo_exif import (
    ExifPhotoMetadata,
    GpsCoordinates,
    PhotoExifCollector,
    PhotoFormat,
    PhotoParserProvenance,
    supported_photo_extensions,
)
from chroniclex.collectors.runtime_policy import (
    BUILTIN_COLLECTOR_RUNTIME_POLICY,
    PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
    CollectorRuntimeCapabilityProfile,
    CollectorRuntimePolicy,
)

__all__ = [
    "BUILTIN_COLLECTOR_RUNTIME_POLICY",
    "DEFAULT_COLLECTOR_ENTRY_POINT_GROUP",
    "PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY",
    "BrowserHistoryCollector",
    "BrowserHistoryKind",
    "BrowserProfile",
    "CollectionCancelledError",
    "CollectionContext",
    "CollectionProgress",
    "CollectionResult",
    "CollectorCapability",
    "CollectorCatalogEntry",
    "CollectorManifest",
    "CollectorPluginConfig",
    "CollectorRegistration",
    "CollectorRegistry",
    "CollectorRegistryBuild",
    "CollectorRuntimeCapabilityProfile",
    "CollectorRuntimePolicy",
    "DevelopmentSourceCollector",
    "DocumentCollector",
    "DocumentKind",
    "DocumentRedactionPolicy",
    "DocumentRedactionPolicyName",
    "DocumentRedactionRule",
    "ExifPhotoMetadata",
    "FileSystemCollector",
    "GpsCoordinates",
    "PhotoExifCollector",
    "PhotoFormat",
    "PhotoParserProvenance",
    "build_collector_registry",
    "collector_catalog_from_registry",
    "discover_browser_profiles",
    "document_redaction_policy_from_config",
    "profiles_from_roots",
    "supported_document_extensions",
    "supported_document_redaction_rules",
    "supported_photo_extensions",
]
