"""Environment-backed backend settings."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from chroniclex.collectors.discovery import (
    DEFAULT_COLLECTOR_ENTRY_POINT_GROUP,
    CollectorPluginConfig,
)
from chroniclex.collectors.sandbox import DEFAULT_COLLECTOR_SANDBOX_BACKEND
from chroniclex.local_api_security import (
    DEFAULT_API_ALLOWED_HOSTS,
    DEFAULT_API_ALLOWED_ORIGINS,
    DEFAULT_API_BIND_HOST,
    normalize_allowed_hosts,
    normalize_allowed_origins,
    normalize_api_bind_host,
)


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings with safe local defaults."""

    database_path: Path
    api_title: str = "Chronicle X Local API"
    api_version: str = "0.1.0"
    api_bind_host: str = DEFAULT_API_BIND_HOST
    api_allowed_hosts: tuple[str, ...] = DEFAULT_API_ALLOWED_HOSTS
    api_allowed_origins: tuple[str, ...] = DEFAULT_API_ALLOWED_ORIGINS
    collector_plugin_entry_point_group: str = DEFAULT_COLLECTOR_ENTRY_POINT_GROUP
    trusted_collector_plugins: tuple[str, ...] = ()
    disabled_collector_plugins: tuple[str, ...] = ()
    collector_plugin_provenance_key: str | None = None
    collector_plugin_timeout_seconds: float = 30.0
    collector_plugin_sandbox_backend: str = DEFAULT_COLLECTOR_SANDBOX_BACKEND
    collector_plugin_require_os_sandbox: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "api_bind_host",
            normalize_api_bind_host(self.api_bind_host),
        )
        object.__setattr__(
            self,
            "api_allowed_hosts",
            normalize_allowed_hosts(self.api_allowed_hosts),
        )
        object.__setattr__(
            self,
            "api_allowed_origins",
            normalize_allowed_origins(self.api_allowed_origins),
        )

    @classmethod
    def from_environment(cls) -> Settings:
        database_path = Path(
            os.environ.get("CHRONICLEX_DB", ".chroniclex/chroniclex.sqlite3")
        )
        return cls(
            database_path=database_path,
            api_bind_host=os.environ.get(
                "CHRONICLEX_API_BIND_HOST",
                DEFAULT_API_BIND_HOST,
            ),
            api_allowed_hosts=_csv_setting(
                "CHRONICLEX_API_ALLOWED_HOSTS",
                DEFAULT_API_ALLOWED_HOSTS,
            ),
            api_allowed_origins=_csv_setting(
                "CHRONICLEX_API_ALLOWED_ORIGINS",
                DEFAULT_API_ALLOWED_ORIGINS,
            ),
            collector_plugin_entry_point_group=os.environ.get(
                "CHRONICLEX_COLLECTOR_ENTRY_POINT_GROUP",
                DEFAULT_COLLECTOR_ENTRY_POINT_GROUP,
            ),
            trusted_collector_plugins=_csv_setting("CHRONICLEX_TRUSTED_COLLECTOR_PLUGINS"),
            disabled_collector_plugins=_csv_setting("CHRONICLEX_DISABLED_COLLECTOR_PLUGINS"),
            collector_plugin_provenance_key=os.environ.get(
                "CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY"
            ),
            collector_plugin_timeout_seconds=float(
                os.environ.get("CHRONICLEX_COLLECTOR_PLUGIN_TIMEOUT_SECONDS", "30")
            ),
            collector_plugin_sandbox_backend=os.environ.get(
                "CHRONICLEX_COLLECTOR_PLUGIN_SANDBOX_BACKEND",
                DEFAULT_COLLECTOR_SANDBOX_BACKEND,
            ),
            collector_plugin_require_os_sandbox=_bool_setting(
                "CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX"
            ),
        )

    def collector_plugin_config(self) -> CollectorPluginConfig:
        return CollectorPluginConfig(
            entry_point_group=self.collector_plugin_entry_point_group,
            trusted_plugins=self.trusted_collector_plugins,
            disabled_plugins=self.disabled_collector_plugins,
            provenance_signing_key=self.collector_plugin_provenance_key,
            isolated_timeout_seconds=self.collector_plugin_timeout_seconds,
            sandbox_backend_name=self.collector_plugin_sandbox_backend,
            require_os_sandbox=self.collector_plugin_require_os_sandbox,
        )


def _csv_setting(name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    raw_value = os.environ.get(name)
    if raw_value is None:
        return default
    return tuple(part.strip() for part in raw_value.split(",") if part.strip())


def _bool_setting(name: str, default: bool = False) -> bool:
    raw_value = os.environ.get(name)
    if raw_value is None or not raw_value.strip():
        return default
    normalized_value = raw_value.strip().lower()
    if normalized_value in {"1", "true", "yes", "on"}:
        return True
    if normalized_value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")
