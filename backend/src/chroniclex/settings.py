"""Environment-backed backend settings."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from chroniclex.collectors.discovery import (
    DEFAULT_COLLECTOR_ENTRY_POINT_GROUP,
    CollectorPluginConfig,
)


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings with safe local defaults."""

    database_path: Path
    api_title: str = "Chronicle X Local API"
    api_version: str = "0.1.0"
    collector_plugin_entry_point_group: str = DEFAULT_COLLECTOR_ENTRY_POINT_GROUP
    trusted_collector_plugins: tuple[str, ...] = ()
    disabled_collector_plugins: tuple[str, ...] = ()
    collector_plugin_provenance_key: str | None = None
    collector_plugin_timeout_seconds: float = 30.0

    @classmethod
    def from_environment(cls) -> Settings:
        database_path = Path(
            os.environ.get("CHRONICLEX_DB", ".chroniclex/chroniclex.sqlite3")
        )
        return cls(
            database_path=database_path,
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
        )

    def collector_plugin_config(self) -> CollectorPluginConfig:
        return CollectorPluginConfig(
            entry_point_group=self.collector_plugin_entry_point_group,
            trusted_plugins=self.trusted_collector_plugins,
            disabled_plugins=self.disabled_collector_plugins,
            provenance_signing_key=self.collector_plugin_provenance_key,
            isolated_timeout_seconds=self.collector_plugin_timeout_seconds,
        )


def _csv_setting(name: str) -> tuple[str, ...]:
    raw_value = os.environ.get(name, "")
    return tuple(part.strip() for part in raw_value.split(",") if part.strip())
