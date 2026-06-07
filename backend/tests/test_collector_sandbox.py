"""Sandbox backend contract tests."""

from __future__ import annotations

import os

import pytest
from chroniclex.collectors.runtime_policy import PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY
from chroniclex.collectors.sandbox import (
    PROVENANCE_KEY_ENV,
    PYTHON_RUNTIME_GUARDS_SANDBOX_BACKEND,
    CollectorSandboxBackend,
    CollectorSandboxEnvironmentSpec,
    collector_sandbox_backend_for_name,
)


def test_collector_sandbox_backend_normalizes_names() -> None:
    backend = CollectorSandboxBackend(
        name=" Python_Runtime_Guards ",
        execution_model="isolated_subprocess",
        runtime_policy=PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
        available=True,
        os_enforced=False,
    )

    assert backend.name == "python_runtime_guards"
    assert collector_sandbox_backend_for_name(" PYTHON_RUNTIME_GUARDS ").name == (
        "python_runtime_guards"
    )


def test_collector_sandbox_backend_child_launch_spec_names_policy_contract() -> None:
    launch_spec = PYTHON_RUNTIME_GUARDS_SANDBOX_BACKEND.child_launch_spec()

    assert launch_spec.backend_name == "python_runtime_guards"
    assert launch_spec.execution_model == "isolated_subprocess"
    assert launch_spec.runtime_policy_name == PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.name
    assert launch_spec.os_enforced is False
    assert launch_spec.child_arguments == (
        "--runtime-policy",
        PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.name,
    )
    assert launch_spec.environment_spec.provenance_key_env == PROVENANCE_KEY_ENV


def test_collector_sandbox_environment_spec_builds_allowlisted_child_environment() -> None:
    environment_spec = CollectorSandboxEnvironmentSpec(
        allowed_parent_keys=("path", "PYTHONUTF8", "tmp")
    )

    env = environment_spec.build_child_environment(
        signing_key="test-signing-key",
        base_environment={
            "PATH": "C:/safe-bin",
            "TMP": "C:/tmp",
            "PYTHONUTF8": "0",
            "CLOUD_TOKEN": "must-not-cross",
            "PYTHONPATH": "existing_pythonpath",
        },
        python_path_entries=("repo_backend_src", "repo_plugins"),
    )

    assert env == {
        "PATH": "C:/safe-bin",
        "TMP": "C:/tmp",
        "PYTHONUTF8": "0",
        "PYTHONPATH": os.pathsep.join(
            ("repo_backend_src", "repo_plugins", "existing_pythonpath")
        ),
        PROVENANCE_KEY_ENV: "test-signing-key",
    }


def test_collector_sandbox_environment_spec_rejects_empty_allowlist() -> None:
    with pytest.raises(ValueError, match="environment allowlist must not be empty"):
        CollectorSandboxEnvironmentSpec(allowed_parent_keys=(" ",))


def test_collector_sandbox_environment_spec_rejects_empty_provenance_key_name() -> None:
    with pytest.raises(ValueError, match="environment name must not be empty"):
        CollectorSandboxEnvironmentSpec(provenance_key_env=" ")


def test_collector_sandbox_backend_rejects_empty_execution_model() -> None:
    with pytest.raises(ValueError, match="execution model must not be empty"):
        CollectorSandboxBackend(
            name="future_backend",
            execution_model=" ",
            runtime_policy=PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
            available=True,
            os_enforced=False,
        )


def test_collector_sandbox_backend_rejects_os_enforcement_without_sandboxed_policy() -> None:
    with pytest.raises(ValueError, match="cannot report OS enforcement"):
        CollectorSandboxBackend(
            name="future_os_backend",
            execution_model="isolated_subprocess",
            runtime_policy=PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
            available=True,
            os_enforced=True,
        )


def test_collector_sandbox_backend_rejects_conflicting_availability_reason() -> None:
    with pytest.raises(ValueError, match="cannot be both available"):
        CollectorSandboxBackend(
            name="future_backend",
            execution_model="isolated_subprocess",
            runtime_policy=PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
            available=True,
            os_enforced=False,
            unavailable_reason="not installed",
        )


def test_collector_sandbox_backend_rejects_blank_unavailable_reason() -> None:
    with pytest.raises(ValueError, match="unavailable reason must not be empty"):
        CollectorSandboxBackend(
            name="future_backend",
            execution_model="isolated_subprocess",
            runtime_policy=PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
            available=False,
            os_enforced=False,
            unavailable_reason=" ",
        )
