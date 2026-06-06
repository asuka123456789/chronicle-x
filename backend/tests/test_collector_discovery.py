from __future__ import annotations

import importlib.metadata as importlib_metadata
import json
import sys
import textwrap
from pathlib import Path

import pytest
from chroniclex import cli as cli_module
from chroniclex.api.main import create_app
from chroniclex.collectors.discovery import (
    CollectorPluginConfig,
    build_collector_registry,
)
from chroniclex.collectors.isolated import IsolatedCollectorError
from chroniclex.collectors.provenance import (
    provenance_path_for_module,
    signed_collector_plugin_manifest_payload,
)
from chroniclex.settings import Settings
from fastapi.testclient import TestClient

PROVENANCE_KEY = "test-provenance-key"


class FakeEntryPoints(tuple[importlib_metadata.EntryPoint, ...]):
    def select(self, *, group: str) -> tuple[importlib_metadata.EntryPoint, ...]:
        return tuple(entry_point for entry_point in self if entry_point.group == group)


def test_collector_discovery_lists_untrusted_plugins_without_importing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="untrusted_journal_plugin")
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )

    registry_build = build_collector_registry(entry_points=(entry_point,))

    plugin_entry = _catalog_entry(registry_build.catalog, "journal_plugin")
    assert plugin_entry.loaded is False
    assert plugin_entry.trusted is False
    assert plugin_entry.load_error == "not trusted"
    assert module_path.stem not in sys.modules
    with pytest.raises(KeyError):
        registry_build.registry.get("journal_plugin")


def test_collector_discovery_loads_only_trusted_enabled_plugins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="trusted_journal_plugin")
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )

    trusted_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )
    disabled_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            disabled_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    trusted_entry = _catalog_entry(trusted_build.catalog, "journal_plugin")
    disabled_entry = _catalog_entry(disabled_build.catalog, "journal_plugin")
    collector = trusted_build.registry.get("journal_plugin")
    result = collector.collect(_plugin_context(tmp_path))

    assert trusted_entry.loaded is True
    assert trusted_entry.trusted is True
    assert trusted_entry.enabled is True
    assert trusted_entry.capabilities == ("metadata",)
    assert trusted_entry.provenance_verified is True
    assert trusted_entry.execution_model == "isolated_subprocess"
    assert trusted_entry.sandboxed is False
    assert trusted_entry.isolation_boundary == "separate_python_process_with_runtime_policy_guards"
    assert trusted_entry.host_access == "same_user_same_os_privileges_python_runtime_guards"
    assert trusted_entry.runtime_policy == (
        "explicit_roots_and_signed_package_files_no_network_no_subprocess"
    )
    assert trusted_entry.provenance_scope == "package_file_sha256"
    assert trusted_entry.package_file_count == 1
    _assert_sha256_hex(trusted_entry.package_manifest_sha256)
    assert result.event_count == 1
    assert result.events[0].source.collector == "journal_plugin"
    assert disabled_entry.loaded is False
    assert disabled_entry.enabled is False
    with pytest.raises(KeyError):
        disabled_build.registry.get("journal_plugin")


def test_api_catalog_previews_and_runs_trusted_plugin_collectors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="api_journal_plugin")
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    monkeypatch.setattr(
        "chroniclex.collectors.discovery.importlib_metadata.entry_points",
        lambda: FakeEntryPoints((entry_point,)),
    )
    app = create_app(
        Settings(
            database_path=tmp_path / "api.sqlite3",
            trusted_collector_plugins=("journal_plugin",),
            collector_plugin_provenance_key=PROVENANCE_KEY,
        )
    )

    with TestClient(app) as client:
        catalog = client.get("/collectors")
        collected = client.post(
            "/collectors/journal_plugin/collect",
            json={"roots": [str(tmp_path)], "max_events_per_source": 5},
        )
        events = client.get("/events")

    assert catalog.status_code == 200
    plugin_entry = next(entry for entry in catalog.json() if entry["name"] == "journal_plugin")
    assert plugin_entry["origin"] == "plugin"
    assert plugin_entry["trusted"] is True
    assert plugin_entry["loaded"] is True
    assert plugin_entry["isolation_boundary"] == (
        "separate_python_process_with_runtime_policy_guards"
    )
    assert plugin_entry["host_access"] == "same_user_same_os_privileges_python_runtime_guards"
    assert plugin_entry["runtime_policy"] == (
        "explicit_roots_and_signed_package_files_no_network_no_subprocess"
    )
    assert plugin_entry["provenance_scope"] == "package_file_sha256"
    assert plugin_entry["package_file_count"] == 1
    _assert_sha256_hex(plugin_entry["package_manifest_sha256"])
    assert collected.status_code == 200
    assert collected.json()["events_collected"] == 1
    assert events.json()[0]["source"]["collector"] == "journal_plugin"


def test_cli_lists_and_runs_trusted_plugin_collectors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="cli_journal_plugin")
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    monkeypatch.setattr(
        "chroniclex.collectors.discovery.importlib_metadata.entry_points",
        lambda: FakeEntryPoints((entry_point,)),
    )
    monkeypatch.setenv("CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY", PROVENANCE_KEY)

    monkeypatch.setattr(
        sys,
        "argv",
        ["chroniclex", "collectors", "--trust", "journal_plugin"],
    )
    cli_module.main()
    listed = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chroniclex",
            "scan-collector",
            "journal_plugin",
            "--root",
            str(tmp_path),
            "--trust",
            "journal_plugin",
        ],
    )
    cli_module.main()
    collected = json.loads(capsys.readouterr().out)

    listed_plugin = next(
        entry for entry in listed["collectors"] if entry["name"] == "journal_plugin"
    )
    assert listed_plugin["loaded"] is True
    assert listed_plugin["trusted"] is True
    assert listed_plugin["runtime_policy"] == (
        "explicit_roots_and_signed_package_files_no_network_no_subprocess"
    )
    assert listed_plugin["provenance_scope"] == "package_file_sha256"
    assert listed_plugin["package_file_count"] == 1
    _assert_sha256_hex(listed_plugin["package_manifest_sha256"])
    assert collected["collector"] == "journal_plugin"
    assert collected["events"][0]["source"]["collector"] == "journal_plugin"


def test_trusted_dotted_plugin_build_does_not_import_parent_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_dir = tmp_path / "journal_pkg"
    package_dir.mkdir()
    marker_path = tmp_path / "parent_imported.txt"
    (package_dir / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(marker_path)!r}).write_text('imported')\n",
        encoding="utf-8",
    )
    module_path = package_dir / "plugin.py"
    module_path.write_text(_plugin_module_source(), encoding="utf-8")
    entry_point_value = "journal_pkg.plugin:make_collector"
    _write_plugin_provenance(module_path, entry_point_value=entry_point_value)
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=entry_point_value,
        group="chroniclex.collectors",
    )

    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    plugin_entry = _catalog_entry(registry_build.catalog, "journal_plugin")
    assert plugin_entry.loaded is True
    assert marker_path.exists() is False
    assert "journal_pkg" not in sys.modules
    assert "journal_pkg.plugin" not in sys.modules


def test_isolated_collector_policy_allows_explicit_root_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed_root = tmp_path / "allowed-root"
    allowed_root.mkdir()
    (allowed_root / "note.txt").write_text("allowed", encoding="utf-8")
    module_path = _write_plugin_module(
        tmp_path,
        module_name="policy_allowed_plugin",
        source=_policy_probe_plugin_source(
            "context.roots[0].joinpath('note.txt').read_text(encoding='utf-8')"
        ),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    result = registry_build.registry.get("journal_plugin").collect(
        _plugin_context(allowed_root)
    )

    assert result.event_count == 1


def test_isolated_collector_policy_rejects_out_of_root_filesystem_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed_root = tmp_path / "allowed-root"
    allowed_root.mkdir()
    outside_path = tmp_path / "outside-secret.txt"
    outside_path.write_text("secret", encoding="utf-8")
    module_path = _write_plugin_module(
        tmp_path,
        module_name="policy_filesystem_plugin",
        source=_policy_probe_plugin_source(
            f"open({str(outside_path)!r}, encoding='utf-8').read()"
        ),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    with pytest.raises(IsolatedCollectorError, match="denies filesystem access"):
        registry_build.registry.get("journal_plugin").collect(_plugin_context(allowed_root))


def test_isolated_collector_policy_rejects_network_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(
        tmp_path,
        module_name="policy_network_plugin",
        source=_policy_probe_plugin_source(
            "__import__('socket').create_connection(('127.0.0.1', 9), timeout=0.01)"
        ),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    with pytest.raises(IsolatedCollectorError, match="denies network access"):
        registry_build.registry.get("journal_plugin").collect(_plugin_context(tmp_path))


def test_isolated_collector_policy_rejects_subprocess_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(
        tmp_path,
        module_name="policy_subprocess_plugin",
        source=_policy_probe_plugin_source(
            "__import__('subprocess').run(['python', '-c', 'print(1)'], check=False)"
        ),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    with pytest.raises(IsolatedCollectorError, match="denies subprocess access"):
        registry_build.registry.get("journal_plugin").collect(_plugin_context(tmp_path))


def test_isolated_collector_revalidates_package_helper_before_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_dir = tmp_path / "helper_pkg"
    package_dir.mkdir()
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    helper_path = package_dir / "helper.py"
    helper_path.write_text("HELPER_VALUE = 'signed'\n", encoding="utf-8")
    module_path = package_dir / "plugin.py"
    module_path.write_text(_plugin_module_source(), encoding="utf-8")
    entry_point_value = "helper_pkg.plugin:make_collector"
    _write_plugin_provenance(module_path, entry_point_value=entry_point_value)
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=entry_point_value,
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )
    collector = registry_build.registry.get("journal_plugin")
    helper_path.write_text("HELPER_VALUE = 'tampered'\n", encoding="utf-8")

    with pytest.raises(IsolatedCollectorError, match="package file hash mismatch"):
        collector.collect(_plugin_context(tmp_path))


def test_isolated_collector_revalidates_parent_package_init_before_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_dir = tmp_path / "tampered_pkg"
    package_dir.mkdir()
    marker_path = tmp_path / "parent_imported_after_tamper.txt"
    init_path = package_dir / "__init__.py"
    init_path.write_text("", encoding="utf-8")
    module_path = package_dir / "plugin.py"
    module_path.write_text(_plugin_module_source(), encoding="utf-8")
    entry_point_value = "tampered_pkg.plugin:make_collector"
    _write_plugin_provenance(module_path, entry_point_value=entry_point_value)
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=entry_point_value,
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )
    collector = registry_build.registry.get("journal_plugin")
    init_path.write_text(
        f"from pathlib import Path\nPath({str(marker_path)!r}).write_text('imported')\n",
        encoding="utf-8",
    )

    with pytest.raises(IsolatedCollectorError, match="package file hash mismatch"):
        collector.collect(_plugin_context(tmp_path))
    assert marker_path.exists() is False


def test_isolated_collector_revalidates_module_hash_before_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="tampered_journal_plugin")
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )
    collector = registry_build.registry.get("journal_plugin")
    module_path.write_text(
        _plugin_module_source() + "\n# tampered after registry build\n",
        encoding="utf-8",
    )

    with pytest.raises(IsolatedCollectorError, match="module hash mismatch"):
        collector.collect(_plugin_context(tmp_path))


def test_isolated_collector_revalidates_provenance_manifest_before_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="manifest_tampered_plugin")
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )
    collector = registry_build.registry.get("journal_plugin")
    provenance_path = provenance_path_for_module(module_path)
    payload = json.loads(provenance_path.read_text(encoding="utf-8"))
    payload["description"] = "tampered after registry build"
    provenance_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(IsolatedCollectorError, match="signature mismatch"):
        collector.collect(_plugin_context(tmp_path))


def test_isolated_collector_rejects_runtime_manifest_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(
        tmp_path,
        module_name="manifest_mismatch_plugin",
        runtime_version="9.9.9",
        signed_version="1.0.0",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = importlib_metadata.EntryPoint(
        name="journal_plugin",
        value=f"{module_path.stem}:make_collector",
        group="chroniclex.collectors",
    )
    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )
    collector = registry_build.registry.get("journal_plugin")

    with pytest.raises(IsolatedCollectorError, match="runtime manifest does not match"):
        collector.collect(_plugin_context(tmp_path))


def _catalog_entry(catalog: object, name: str) -> object:
    for entry in catalog:
        if entry.name == name:
            return entry
    raise AssertionError(f"missing catalog entry: {name}")


def _assert_sha256_hex(value: object) -> None:
    assert isinstance(value, str)
    assert len(value) == 64
    assert all(char in "0123456789abcdef" for char in value)


def _plugin_context(tmp_path: Path) -> object:
    from chroniclex.collectors import CollectionContext

    return CollectionContext(roots=(tmp_path,))


def _plugin_module_source(*, runtime_version: str = "1.0.0") -> str:
    return """
from datetime import UTC, datetime

from chroniclex.collectors import (
    CollectionResult,
    CollectorCapability,
    CollectorManifest,
)
from chroniclex.core.time import utc_now
from chroniclex.domain.events import EventType, Evidence, LifeEvent


class JournalCollector:
    manifest = CollectorManifest(
        name="journal_plugin",
        version="1.0.0",
        description="Trusted local journal metadata collector.",
        supported_platforms=("all",),
        capabilities=(CollectorCapability.METADATA,),
        safety_notes=("Reads only explicitly supplied roots.",),
    )

    def collect(self, context):
        event = LifeEvent.create(
            event_type=EventType.FILE_OBSERVED,
            occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
            title="Journal plugin observed a root",
            summary="A trusted plugin collector emitted one metadata event.",
            source=Evidence(
                source_uri=context.roots[0].as_uri(),
                collector=self.manifest.name,
                observed_at=utc_now(),
            ),
            metadata={"root": str(context.roots[0])},
        )
        return CollectionResult(
            collector_name=self.manifest.name,
            started_at=context.started_at,
            finished_at=utc_now(),
            events=(event,),
            stats={"roots": len(context.roots)},
        )


def make_collector():
    return JournalCollector()
""".lstrip().replace('version="1.0.0"', f'version="{runtime_version}"')


def _policy_probe_plugin_source(collect_prelude: str) -> str:
    marker = "    def collect(self, context):\n        event = LifeEvent.create("
    injected = (
        "    def collect(self, context):\n"
        + textwrap.indent(textwrap.dedent(collect_prelude).strip(), "        ")
        + "\n        event = LifeEvent.create("
    )
    return _plugin_module_source().replace(marker, injected)

def _write_plugin_module(
    tmp_path: Path,
    *,
    module_name: str,
    runtime_version: str = "1.0.0",
    signed_version: str = "1.0.0",
    package_name: str | None = None,
    package_version: str | None = None,
    source: str | None = None,
) -> Path:
    module_path = tmp_path / f"{module_name}.py"
    module_path.write_text(
        source or _plugin_module_source(runtime_version=runtime_version),
        encoding="utf-8",
    )
    _write_plugin_provenance(
        module_path,
        signed_version=signed_version,
        package_name=package_name,
        package_version=package_version,
    )
    return module_path


def _write_plugin_provenance(
    module_path: Path,
    *,
    signed_version: str = "1.0.0",
    entry_point_group: str = "chroniclex.collectors",
    entry_point_name: str = "journal_plugin",
    entry_point_value: str | None = None,
    package_name: str | None = None,
    package_version: str | None = None,
) -> None:
    provenance_payload = signed_collector_plugin_manifest_payload(
        entry_point_group=entry_point_group,
        entry_point_name=entry_point_name,
        entry_point_value=entry_point_value or f"{module_path.stem}:make_collector",
        module_path=module_path,
        collector_version=signed_version,
        description="Trusted local journal metadata collector.",
        supported_platforms=("all",),
        capabilities=("metadata",),
        safety_notes=("Reads only explicitly supplied roots.",),
        package_name=package_name,
        package_version=package_version,
        signing_key=PROVENANCE_KEY,
    )
    provenance_path_for_module(module_path).write_text(
        json.dumps(provenance_payload),
        encoding="utf-8",
    )
