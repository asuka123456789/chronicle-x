from __future__ import annotations

import hashlib
import importlib.metadata as importlib_metadata
import json
import sys
import textwrap
from pathlib import Path
from typing import Any

import chroniclex.collectors.isolated as isolated_module
import pytest
from chroniclex import cli as cli_module
from chroniclex.api.main import create_app
from chroniclex.collectors.discovery import (
    CollectorPluginConfig,
    build_collector_registry,
)
from chroniclex.collectors.isolated import (
    PROVENANCE_KEY_ENV,
    IsolatedCollectorError,
    IsolatedCollectorProxy,
    _subprocess_environment,
    _verified_distribution_metadata_sha256,
    run_isolated_entry_point,
)
from chroniclex.collectors.provenance import (
    COLLECTOR_DISTRIBUTION_METADATA_SOURCE,
    CollectorPluginProvenanceError,
    load_collector_plugin_provenance,
    provenance_path_for_module,
    sign_collector_plugin_manifest_payload,
    signed_collector_plugin_manifest_payload,
)
from chroniclex.collectors.runtime_policy import PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY
from chroniclex.collectors.sandbox import CollectorSandboxPluginLaunchRequest
from chroniclex.settings import Settings
from fastapi.testclient import TestClient

PROVENANCE_KEY = "test-provenance-key"


class FakeEntryPoints(tuple[importlib_metadata.EntryPoint, ...]):
    def select(self, *, group: str) -> tuple[importlib_metadata.EntryPoint, ...]:
        return tuple(entry_point for entry_point in self if entry_point.group == group)


class FakeDistribution:
    def __init__(self, *, name: str, version: str) -> None:
        self.metadata = {"Name": name}
        self.version = version


def _plugin_entry_point(
    module_path: Path,
    *,
    name: str = "journal_plugin",
    value: str | None = None,
    group: str = "chroniclex.collectors",
    distribution_name: str | None = None,
    distribution_version: str | None = None,
) -> importlib_metadata.EntryPoint:
    entry_point = importlib_metadata.EntryPoint(
        name=name,
        value=value or f"{module_path.stem}:make_collector",
        group=group,
    )
    if distribution_name is not None or distribution_version is not None:
        entry_point._for(  # type: ignore[attr-defined]
            FakeDistribution(
                name=distribution_name or "trusted-journal-plugin",
                version=distribution_version or "1.0.0",
            )
        )
    return entry_point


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
    _assert_plugin_runtime_capability_matrix(plugin_entry)
    assert module_path.stem not in sys.modules
    with pytest.raises(KeyError):
        registry_build.registry.get("journal_plugin")


def test_builtin_collector_catalog_exposes_runtime_capability_matrix() -> None:
    registry_build = build_collector_registry()

    filesystem_entry = _catalog_entry(registry_build.catalog, "filesystem")

    _assert_builtin_runtime_capability_matrix(filesystem_entry)
    assert filesystem_entry.supports_current_platform is True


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
    assert isinstance(collector, IsolatedCollectorProxy)
    assert collector.runtime_policy is PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY
    result = collector.collect(_plugin_context(tmp_path))

    assert trusted_entry.loaded is True
    assert trusted_entry.trusted is True
    assert trusted_entry.enabled is True
    assert trusted_entry.capabilities == ("metadata",)
    assert trusted_entry.provenance_verified is True
    assert trusted_entry.provenance_schema_version == 2
    assert trusted_entry.publisher_provenance_verified is False
    assert trusted_entry.publisher_id is None
    assert trusted_entry.distribution_name is None
    assert trusted_entry.execution_model == "isolated_subprocess"
    assert trusted_entry.sandboxed is False
    assert trusted_entry.isolation_boundary == "separate_python_process_with_runtime_policy_guards"
    assert trusted_entry.host_access == "same_user_same_os_privileges_python_runtime_guards"
    assert trusted_entry.runtime_policy == (
        "explicit_roots_and_signed_package_files_no_network_no_subprocess"
    )
    _assert_plugin_runtime_capability_matrix(trusted_entry)
    assert trusted_entry.provenance_scope == "package_file_sha256"
    assert trusted_entry.package_file_count == 1
    _assert_sha256_hex(trusted_entry.package_manifest_sha256)
    assert result.event_count == 1
    assert result.events[0].source.collector == "journal_plugin"
    assert disabled_entry.loaded is False
    assert disabled_entry.enabled is False
    _assert_plugin_runtime_capability_matrix(disabled_entry)
    with pytest.raises(KeyError):
        disabled_build.registry.get("journal_plugin")


def test_isolated_child_rejects_unknown_runtime_policy_before_plugin_import() -> None:
    with pytest.raises(ValueError, match="unsupported collector runtime policy"):
        run_isolated_entry_point(
            entry_point_group="chroniclex.collectors",
            entry_point_name="missing_plugin",
            entry_point_value="missing_module:make_collector",
            signing_key=PROVENANCE_KEY,
            request={},
            runtime_policy_name="future_policy_without_child_enforcement",
        )


def test_isolated_proxy_builds_child_command_from_sandbox_backend_launch_spec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="launch_spec_plugin")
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
    assert isinstance(collector, IsolatedCollectorProxy)

    captured_command: list[str] = []

    def fake_run(command: list[str], **kwargs: object) -> object:
        captured_command.extend(command)
        env = kwargs.get("env")
        assert isinstance(env, dict)
        assert "CHRONICLEX_UNRELATED_SECRET" not in env
        return type(
            "CompletedProcess",
            (),
            {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "collector_name": "journal_plugin",
                        "started_at": "2024-01-01T00:00:00+00:00",
                        "finished_at": "2024-01-01T00:00:00+00:00",
                        "events": [],
                        "warnings": [],
                        "stats": {},
                    }
                ),
                "stderr": "",
            },
        )()

    monkeypatch.setenv("CHRONICLEX_UNRELATED_SECRET", "must-not-cross")
    monkeypatch.setattr(isolated_module.subprocess, "run", fake_run)

    result = collector.collect(_plugin_context(tmp_path))

    assert result.collector_name == "journal_plugin"
    launch_spec = collector.sandbox_backend.child_launch_spec()
    assert launch_spec.child_arguments == (
        "--runtime-policy",
        PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.name,
    )
    assert captured_command == launch_spec.child_command(
        CollectorSandboxPluginLaunchRequest(
            entry_point_group=collector.provenance.entry_point_group,
            entry_point_name=collector.provenance.entry_point_name,
            entry_point_value=collector.provenance.entry_point_value,
            package_name=collector.provenance.package_name,
            package_version=collector.provenance.package_version,
        )
    ).subprocess_args()


def test_collector_discovery_requires_os_sandbox_before_loading_trusted_plugins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="sandbox_required_plugin")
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
            require_os_sandbox=True,
        ),
        entry_points=(entry_point,),
    )

    plugin_entry = _catalog_entry(registry_build.catalog, "journal_plugin")

    assert plugin_entry.trusted is True
    assert plugin_entry.enabled is True
    assert plugin_entry.loaded is False
    assert plugin_entry.provenance_verified is False
    assert plugin_entry.sandbox_backend == "python_runtime_guards"
    assert plugin_entry.sandbox_backend_available is True
    assert plugin_entry.sandbox_backend_os_enforced is False
    assert plugin_entry.sandbox_required is True
    assert plugin_entry.sandbox_failure_reason == plugin_entry.load_error
    assert "requires OS/container sandbox" in (plugin_entry.load_error or "")
    assert module_path.stem not in sys.modules
    with pytest.raises(KeyError):
        registry_build.registry.get("journal_plugin")


def test_collector_discovery_rejects_unknown_sandbox_backend() -> None:
    with pytest.raises(ValueError, match="unsupported collector sandbox backend"):
        CollectorPluginConfig(sandbox_backend_name="future_backend_without_contract")


def test_collector_discovery_exposes_signed_publisher_distribution_provenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    distribution_metadata_sha256 = _distribution_metadata_sha256(
        "trusted-journal-plugin",
        "2.4.0",
    )
    module_path = _write_plugin_module(
        tmp_path,
        module_name="publisher_journal_plugin",
        package_name="trusted-journal-plugin",
        package_version="2.4.0",
        schema_version=3,
        publisher_id="com.example.publisher",
        publisher_name="Example Publisher",
        distribution_metadata_sha256=distribution_metadata_sha256,
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = _plugin_entry_point(
        module_path,
        distribution_name="trusted-journal-plugin",
        distribution_version="2.4.0",
    )

    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    trusted_entry = _catalog_entry(registry_build.catalog, "journal_plugin")
    collector = registry_build.registry.get("journal_plugin")
    result = collector.collect(_plugin_context(tmp_path))

    assert trusted_entry.loaded is True
    assert trusted_entry.provenance_verified is True
    assert trusted_entry.provenance_schema_version == 3
    assert trusted_entry.provenance_scope == (
        "package_file_sha256+local_publisher_distribution_statement"
    )
    assert trusted_entry.publisher_provenance_verified is True
    assert trusted_entry.publisher_id == "com.example.publisher"
    assert trusted_entry.publisher_name == "Example Publisher"
    assert trusted_entry.distribution_name == "trusted-journal-plugin"
    assert trusted_entry.distribution_version == "2.4.0"
    assert trusted_entry.distribution_channel == "python_entry_point"
    assert trusted_entry.distribution_origin == "installed_python_distribution"
    assert trusted_entry.distribution_metadata_sha256 == distribution_metadata_sha256
    assert (
        trusted_entry.distribution_metadata_source
        == "installed_python_distribution_metadata"
    )
    assert trusted_entry.distribution_trust_scope == "local_sidecar_signed_statement"
    assert trusted_entry.publisher_statement_hmac_verified is True
    assert trusted_entry.publisher_identity_verified is False
    assert trusted_entry.external_registry_verified is False
    assert trusted_entry.external_verification == "none"
    _assert_plugin_runtime_capability_matrix(trusted_entry)
    assert (
        trusted_entry.distribution_verification_source
        == "chroniclex_plugin_sidecar_hmac"
    )
    assert trusted_entry.package_name == "trusted-journal-plugin"
    assert trusted_entry.package_version == "2.4.0"
    assert trusted_entry.package_file_count == 1
    _assert_sha256_hex(trusted_entry.package_manifest_sha256)
    assert result.event_count == 1
    assert "publisher_journal_plugin" not in sys.modules


def test_collector_discovery_rejects_signed_distribution_identity_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    distribution_metadata_sha256 = _distribution_metadata_sha256(
        "trusted-journal-plugin",
        "2.4.0",
    )
    module_path = _write_plugin_module(
        tmp_path,
        module_name="distribution_mismatch_plugin",
        package_name="trusted-journal-plugin",
        package_version="2.4.0",
        schema_version=3,
        publisher_id="com.example.publisher",
        publisher_name="Example Publisher",
        distribution_name="signed-other-package",
        distribution_version="2.4.0",
        distribution_metadata_sha256=distribution_metadata_sha256,
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = _plugin_entry_point(
        module_path,
        distribution_name="trusted-journal-plugin",
        distribution_version="2.4.0",
    )

    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    trusted_entry = _catalog_entry(registry_build.catalog, "journal_plugin")
    assert trusted_entry.loaded is False
    assert trusted_entry.trusted is True
    assert trusted_entry.provenance_verified is False
    assert trusted_entry.load_error is not None
    assert trusted_entry.load_error.startswith("CollectorPluginProvenanceError: ")
    assert (
        "provenance distribution_name does not match entry point package"
        in trusted_entry.load_error
    )
    with pytest.raises(KeyError):
        registry_build.registry.get("journal_plugin")


def test_collector_discovery_rejects_distribution_metadata_fingerprint_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(
        tmp_path,
        module_name="distribution_metadata_mismatch_plugin",
        package_name="trusted-journal-plugin",
        package_version="2.4.0",
        schema_version=3,
        publisher_id="com.example.publisher",
        publisher_name="Example Publisher",
        distribution_metadata_sha256=_distribution_metadata_sha256(
            "trusted-journal-plugin",
            "9.9.9",
        ),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = _plugin_entry_point(
        module_path,
        distribution_name="trusted-journal-plugin",
        distribution_version="2.4.0",
    )

    registry_build = build_collector_registry(
        CollectorPluginConfig(
            trusted_plugins=("journal_plugin",),
            provenance_signing_key=PROVENANCE_KEY,
        ),
        entry_points=(entry_point,),
    )

    trusted_entry = _catalog_entry(registry_build.catalog, "journal_plugin")
    assert trusted_entry.loaded is False
    assert trusted_entry.trusted is True
    assert trusted_entry.provenance_verified is False
    assert trusted_entry.load_error is not None
    assert (
        "provenance distribution_metadata_sha256 does not match entry point distribution"
        in trusted_entry.load_error
    )
    with pytest.raises(KeyError):
        registry_build.registry.get("journal_plugin")



def test_isolated_child_recomputes_installed_distribution_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent_observed_sha256 = _distribution_metadata_sha256(
        "trusted-journal-plugin",
        "2.4.0",
    )

    monkeypatch.setattr(
        "chroniclex.collectors.isolated.importlib_metadata.distribution",
        lambda package_name: FakeDistribution(name=package_name, version="2.4.0"),
    )

    assert (
        _verified_distribution_metadata_sha256(
            package_name="trusted-journal-plugin",
            parent_observed_sha256=None,
        )
        == parent_observed_sha256
    )
    assert (
        _verified_distribution_metadata_sha256(
            package_name="trusted-journal-plugin",
            parent_observed_sha256=parent_observed_sha256,
        )
        == parent_observed_sha256
    )


def test_isolated_child_rejects_distribution_metadata_changed_after_registry_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent_observed_sha256 = _distribution_metadata_sha256(
        "trusted-journal-plugin",
        "2.4.0",
    )

    monkeypatch.setattr(
        "chroniclex.collectors.isolated.importlib_metadata.distribution",
        lambda package_name: FakeDistribution(name=package_name, version="9.9.9"),
    )

    with pytest.raises(
        IsolatedCollectorError,
        match="installed distribution metadata fingerprint changed after registry build",
    ):
        _verified_distribution_metadata_sha256(
            package_name="trusted-journal-plugin",
            parent_observed_sha256=parent_observed_sha256,
        )

def test_collector_publisher_provenance_fields_are_signature_protected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    distribution_metadata_sha256 = _distribution_metadata_sha256(
        "trusted-journal-plugin",
        "2.4.0",
    )
    module_path = _write_plugin_module(
        tmp_path,
        module_name="publisher_tampered_plugin",
        package_name="trusted-journal-plugin",
        package_version="2.4.0",
        schema_version=3,
        publisher_id="com.example.publisher",
        publisher_name="Example Publisher",
        distribution_metadata_sha256=distribution_metadata_sha256,
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = _plugin_entry_point(
        module_path,
        distribution_name="trusted-journal-plugin",
        distribution_version="2.4.0",
    )
    provenance_path = provenance_path_for_module(module_path)
    payload = json.loads(provenance_path.read_text(encoding="utf-8"))
    payload["publisher_name"] = "Tampered Publisher"
    provenance_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        CollectorPluginProvenanceError,
        match="collector plugin provenance signature mismatch",
    ):
        load_collector_plugin_provenance(
            entry_point,
            signing_key=PROVENANCE_KEY,
            package_name="trusted-journal-plugin",
            package_version="2.4.0",
            distribution_metadata_sha256=distribution_metadata_sha256,
        )


def test_signed_manifest_payload_requires_v3_for_publisher_fields(
    tmp_path: Path,
) -> None:
    module_path = _write_plugin_module(
        tmp_path,
        module_name="v2_publisher_helper_plugin",
    )

    with pytest.raises(
        CollectorPluginProvenanceError,
        match="publisher/distribution provenance fields require schema_version >= 3",
    ):
        signed_collector_plugin_manifest_payload(
            entry_point_group="chroniclex.collectors",
            entry_point_name="journal_plugin",
            entry_point_value=f"{module_path.stem}:make_collector",
            module_path=module_path,
            collector_version="1.0.0",
            description="Trusted local journal metadata collector.",
            supported_platforms=("all",),
            capabilities=("metadata",),
            publisher_id="com.example.publisher",
            publisher_name="Example Publisher",
            signing_key=PROVENANCE_KEY,
            schema_version=2,
        )


def test_v2_provenance_rejects_publisher_fields_even_when_resigned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_path = _write_plugin_module(
        tmp_path,
        module_name="v2_publisher_confusion_plugin",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = _plugin_entry_point(module_path)
    provenance_path = provenance_path_for_module(module_path)
    payload = json.loads(provenance_path.read_text(encoding="utf-8"))
    payload.update(
        {
            "publisher_id": "com.example.publisher",
            "publisher_name": "Example Publisher",
            "distribution_name": "journal_plugin",
            "distribution_version": "1.0.0",
            "distribution_channel": "python_entry_point",
            "distribution_origin": "installed_python_distribution",
            "distribution_metadata_sha256": _distribution_metadata_sha256(
                "trusted-journal-plugin",
                "1.0.0",
            ),
            "distribution_metadata_source": COLLECTOR_DISTRIBUTION_METADATA_SOURCE,
            "publisher_trust_scope": "local_sidecar_signed_statement",
            "publisher_verification_source": "chroniclex_plugin_sidecar_hmac",
        }
    )
    payload["signature"] = sign_collector_plugin_manifest_payload(
        payload,
        signing_key=PROVENANCE_KEY,
    )
    provenance_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        CollectorPluginProvenanceError,
        match="publisher/distribution provenance fields require schema_version >= 3",
    ):
        load_collector_plugin_provenance(
            entry_point,
            signing_key=PROVENANCE_KEY,
            package_name=None,
            package_version=None,
        )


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
    _assert_plugin_runtime_capability_payload(plugin_entry)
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
    _assert_plugin_runtime_capability_payload(listed_plugin)
    assert listed_plugin["provenance_scope"] == "package_file_sha256"
    assert listed_plugin["package_file_count"] == 1
    _assert_sha256_hex(listed_plugin["package_manifest_sha256"])
    assert collected["collector"] == "journal_plugin"
    assert collected["events"][0]["source"]["collector"] == "journal_plugin"


def test_cli_require_os_sandbox_lists_trusted_plugins_as_unloadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module_path = _write_plugin_module(tmp_path, module_name="cli_sandbox_required_plugin")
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
        [
            "chroniclex",
            "collectors",
            "--trust",
            "journal_plugin",
            "--require-os-sandbox",
        ],
    )

    cli_module.main()

    listed = json.loads(capsys.readouterr().out)
    listed_plugin = next(
        entry for entry in listed["collectors"] if entry["name"] == "journal_plugin"
    )
    assert listed_plugin["trusted"] is True
    assert listed_plugin["loaded"] is False
    assert listed_plugin["sandbox_backend"] == "python_runtime_guards"
    assert listed_plugin["sandbox_backend_os_enforced"] is False
    assert listed_plugin["sandbox_required"] is True
    assert listed_plugin["sandbox_failure_reason"] == listed_plugin["load_error"]
    assert "requires OS/container sandbox" in listed_plugin["load_error"]


def _assert_plugin_runtime_capability_matrix(entry: Any) -> None:
    assert entry.sandbox_backend == "python_runtime_guards"
    assert entry.sandbox_backend_available is True
    assert entry.sandbox_backend_os_enforced is False
    assert "launcher_kind=python_module" in (
        entry.sandbox_backend_availability_evidence
    )
    assert "launcher_kind_supported=true" in (
        entry.sandbox_backend_availability_evidence
    )
    assert "child_module=chroniclex.collectors.isolated" in (
        entry.sandbox_backend_availability_evidence
    )
    assert "child_module_spec_found=true" in (
        entry.sandbox_backend_availability_evidence
    )
    assert entry.sandbox_required is False
    assert entry.sandbox_failure_reason is None
    assert entry.sandboxed is False
    assert entry.isolation_boundary == "separate_python_process_with_runtime_policy_guards"
    assert entry.host_access == "same_user_same_os_privileges_python_runtime_guards"
    assert entry.runtime_policy == (
        "explicit_roots_and_signed_package_files_no_network_no_subprocess"
    )
    assert entry.allowed_path_scopes == (
        "explicit_collection_roots",
        "signed_plugin_package_files",
    )
    assert entry.denied_operations == (
        "out_of_scope_common_filesystem",
        "dir_fd_filesystem_access",
        "socket_creation",
        "subprocess_launch",
    )
    assert entry.filesystem_read_boundary == (
        "common_python_file_apis_limited_to_explicit_roots_and_signed_package_files"
    )
    assert entry.network_boundary == "common_socket_creation_denied_during_collect"
    assert entry.subprocess_boundary == (
        "common_subprocess_launch_apis_denied_during_collect"
    )
    assert entry.import_boundary == (
        "main_process_avoids_plugin_import_child_revalidates_before_import"
    )
    assert entry.integrity_boundary == (
        "signed_sidecar_entry_module_package_files_and_distribution_metadata_when_available"
    )
    assert entry.identity_boundary == (
        "local_hmac_sidecar_statement_not_external_publisher_or_registry_trust"
    )
    assert entry.environment_boundary == (
        "allowlisted_child_environment_provenance_key_removed_before_plugin_import"
    )
    assert entry.bypass_resistance == (
        "python_runtime_guards_only_not_os_or_native_code_confinement"
    )
    assert "same_os_user_privileges" in entry.residual_risks
    assert "native_extension_or_lower_level_os_api_bypass" in entry.residual_risks
    assert (
        "spawn_with_os_or_container_filesystem_capabilities_limited_to_explicit_roots_and_signed_package_files"
        in entry.sandbox_upgrade_requirements
    )
    assert (
        "add_external_publisher_or_registry_trust_before_claiming_publisher_identity_verification"
        in entry.sandbox_upgrade_requirements
    )


def _assert_plugin_runtime_capability_payload(payload: dict[str, Any]) -> None:
    assert payload["sandbox_backend"] == "python_runtime_guards"
    assert payload["sandbox_backend_available"] is True
    assert payload["sandbox_backend_os_enforced"] is False
    assert "launcher_kind=python_module" in payload[
        "sandbox_backend_availability_evidence"
    ]
    assert "launcher_kind_supported=true" in payload[
        "sandbox_backend_availability_evidence"
    ]
    assert "child_module=chroniclex.collectors.isolated" in payload[
        "sandbox_backend_availability_evidence"
    ]
    assert "child_module_spec_found=true" in payload[
        "sandbox_backend_availability_evidence"
    ]
    assert payload["sandbox_required"] is False
    assert payload["sandbox_failure_reason"] is None
    assert payload["sandboxed"] is False
    assert payload["isolation_boundary"] == (
        "separate_python_process_with_runtime_policy_guards"
    )
    assert payload["host_access"] == "same_user_same_os_privileges_python_runtime_guards"
    assert payload["runtime_policy"] == (
        "explicit_roots_and_signed_package_files_no_network_no_subprocess"
    )
    assert payload["allowed_path_scopes"] == [
        "explicit_collection_roots",
        "signed_plugin_package_files",
    ]
    assert payload["denied_operations"] == [
        "out_of_scope_common_filesystem",
        "dir_fd_filesystem_access",
        "socket_creation",
        "subprocess_launch",
    ]
    assert payload["filesystem_read_boundary"] == (
        "common_python_file_apis_limited_to_explicit_roots_and_signed_package_files"
    )
    assert payload["network_boundary"] == "common_socket_creation_denied_during_collect"
    assert payload["subprocess_boundary"] == (
        "common_subprocess_launch_apis_denied_during_collect"
    )
    assert payload["identity_boundary"] == (
        "local_hmac_sidecar_statement_not_external_publisher_or_registry_trust"
    )
    assert payload["environment_boundary"] == (
        "allowlisted_child_environment_provenance_key_removed_before_plugin_import"
    )
    assert payload["bypass_resistance"] == (
        "python_runtime_guards_only_not_os_or_native_code_confinement"
    )
    assert "same_os_user_privileges" in payload["residual_risks"]
    assert "native_extension_or_lower_level_os_api_bypass" in payload["residual_risks"]
    assert (
        "spawn_with_os_or_container_filesystem_capabilities_limited_to_explicit_roots_and_signed_package_files"
        in payload["sandbox_upgrade_requirements"]
    )


def _assert_builtin_runtime_capability_matrix(entry: Any) -> None:
    assert entry.origin == "builtin"
    assert entry.sandbox_backend == "not_applicable_builtin_in_process"
    assert entry.sandbox_backend_available is True
    assert entry.sandbox_backend_os_enforced is False
    assert entry.sandbox_backend_availability_evidence == ()
    assert entry.sandbox_required is False
    assert entry.sandbox_failure_reason is None
    assert entry.sandboxed is False
    assert entry.runtime_policy == "collector_contract_only"
    assert entry.isolation_boundary == "same_python_process"
    assert entry.host_access == "same_user_same_filesystem_same_network"
    assert entry.allowed_path_scopes == ()
    assert entry.denied_operations == ()
    assert entry.filesystem_read_boundary == "collector_contract_metadata_only_by_default"
    assert entry.network_boundary == "same_process_network_available_if_collector_uses_it"
    assert entry.subprocess_boundary == (
        "same_process_subprocess_available_if_collector_uses_it"
    )
    assert entry.import_boundary == "built_in_code_imported_with_backend"
    assert entry.environment_boundary == "same_process_environment_available_to_builtin_collectors"
    assert entry.bypass_resistance == "none_beyond_application_contracts"
    assert "built_in_collectors_share_backend_process_privileges" in entry.residual_risks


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


def test_isolated_collector_revalidates_distribution_metadata_before_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    distribution_metadata_sha256 = _distribution_metadata_sha256(
        "trusted-journal-plugin",
        "2.4.0",
    )
    module_path = _write_plugin_module(
        tmp_path,
        module_name="distribution_metadata_tampered_plugin",
        package_name="trusted-journal-plugin",
        package_version="2.4.0",
        schema_version=3,
        publisher_id="com.example.publisher",
        publisher_name="Example Publisher",
        distribution_metadata_sha256=distribution_metadata_sha256,
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry_point = _plugin_entry_point(
        module_path,
        distribution_name="trusted-journal-plugin",
        distribution_version="2.4.0",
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
    payload["distribution_metadata_sha256"] = _distribution_metadata_sha256(
        "trusted-journal-plugin",
        "9.9.9",
    )
    payload["signature"] = sign_collector_plugin_manifest_payload(
        payload,
        signing_key=PROVENANCE_KEY,
    )
    provenance_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        IsolatedCollectorError,
        match="distribution_metadata_sha256 does not match",
    ):
        collector.collect(_plugin_context(tmp_path))


def test_isolated_collector_removes_provenance_key_before_plugin_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = (
        'import inspect\nimport os\n'
        'KEY_ENV = "CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY"\n'
        'KEY_AT_IMPORT = os.environ.get(KEY_ENV)\n\n'
        + _policy_probe_plugin_source(
            '''
            if KEY_AT_IMPORT is not None:
                raise RuntimeError("provenance key leaked to plugin import")
            if os.environ.get(KEY_ENV) is not None:
                raise RuntimeError("provenance key leaked to plugin collect")
            for frame_info in inspect.stack():
                for value in frame_info.frame.f_locals.values():
                    if value == "test-provenance-key":
                        raise RuntimeError("provenance key leaked through stack locals")
            '''
        )
    )
    module_path = _write_plugin_module(
        tmp_path,
        module_name="key_probe_plugin",
        source=source,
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

    result = registry_build.registry.get("journal_plugin").collect(_plugin_context(tmp_path))

    assert result.event_count == 1


def test_isolated_collector_child_environment_omits_unrelated_host_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHRONICLEX_TEST_HOST_SECRET", "host-secret-should-not-leak")
    source = (
        'import os\n'
        'SECRET_ENV = "CHRONICLEX_TEST_HOST_SECRET"\n'
        'SECRET_AT_IMPORT = os.environ.get(SECRET_ENV)\n\n'
        + _policy_probe_plugin_source(
            '''
            if SECRET_AT_IMPORT is not None:
                raise RuntimeError("host secret leaked to plugin import")
            if os.environ.get(SECRET_ENV) is not None:
                raise RuntimeError("host secret leaked to plugin collect")
            '''
        )
    )
    module_path = _write_plugin_module(
        tmp_path,
        module_name="environment_probe_plugin",
        source=source,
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

    result = registry_build.registry.get("journal_plugin").collect(_plugin_context(tmp_path))

    assert result.event_count == 1


def test_subprocess_environment_is_allowlisted() -> None:
    env = _subprocess_environment(
        signing_key=PROVENANCE_KEY,
        base_environment={
            "PATH": "runtime-path",
            "PYTHONPATH": "existing-pythonpath",
            "AWS_SECRET_ACCESS_KEY": "aws-secret-should-not-leak",
            "CHRONICLEX_TEST_HOST_SECRET": "host-secret-should-not-leak",
        },
    )

    assert env[PROVENANCE_KEY_ENV] == PROVENANCE_KEY
    assert env["PATH"] == "runtime-path"
    assert "existing-pythonpath" in env["PYTHONPATH"]
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "CHRONICLEX_TEST_HOST_SECRET" not in env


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


def _distribution_metadata_sha256(name: str, version: str) -> str:
    payload = {
        "metadata": (("Name", name),),
        "source": COLLECTOR_DISTRIBUTION_METADATA_SOURCE,
        "version": version,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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
    schema_version: int = 2,
    publisher_id: str | None = None,
    publisher_name: str | None = None,
    distribution_name: str | None = None,
    distribution_version: str | None = None,
    distribution_metadata_sha256: str | None = None,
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
        schema_version=schema_version,
        publisher_id=publisher_id,
        publisher_name=publisher_name,
        distribution_name=distribution_name,
        distribution_version=distribution_version,
        distribution_metadata_sha256=distribution_metadata_sha256,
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
    schema_version: int = 2,
    publisher_id: str | None = None,
    publisher_name: str | None = None,
    distribution_name: str | None = None,
    distribution_version: str | None = None,
    distribution_channel: str | None = None,
    distribution_origin: str | None = None,
    distribution_metadata_sha256: str | None = None,
    distribution_metadata_source: str | None = None,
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
        publisher_id=publisher_id,
        publisher_name=publisher_name,
        distribution_name=distribution_name,
        distribution_version=distribution_version,
        distribution_channel=distribution_channel,
        distribution_origin=distribution_origin,
        distribution_metadata_sha256=distribution_metadata_sha256,
        distribution_metadata_source=distribution_metadata_source,
        signing_key=PROVENANCE_KEY,
        schema_version=schema_version,
    )
    provenance_path_for_module(module_path).write_text(
        json.dumps(provenance_payload),
        encoding="utf-8",
    )
