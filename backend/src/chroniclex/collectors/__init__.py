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

__all__ = [
    "DEFAULT_COLLECTOR_ENTRY_POINT_GROUP",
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
