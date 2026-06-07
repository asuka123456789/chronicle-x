"""Runtime policy contract tests for collector execution boundaries."""

from __future__ import annotations

import pytest
from chroniclex.collectors.runtime_policy import (
    BUILTIN_COLLECTOR_RUNTIME_POLICY,
    PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
    CollectorRuntimePolicy,
    enforce_collector_runtime_policy,
)


def test_builtin_runtime_policy_catalog_fields_are_stable() -> None:
    assert BUILTIN_COLLECTOR_RUNTIME_POLICY.to_catalog_fields() == {
        "runtime_policy": "collector_contract_only",
        "isolation_boundary": "same_python_process",
        "host_access": "same_user_same_filesystem_same_network",
        "sandboxed": False,
    }


def test_plugin_runtime_policy_catalog_fields_are_stable() -> None:
    assert PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.to_catalog_fields() == {
        "runtime_policy": "explicit_roots_and_signed_package_files_no_network_no_subprocess",
        "isolation_boundary": "separate_python_process_with_runtime_policy_guards",
        "host_access": "same_user_same_os_privileges_python_runtime_guards",
        "sandboxed": False,
    }
    assert PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.allowed_path_scopes == (
        "explicit_collection_roots",
        "signed_plugin_package_files",
    )
    assert PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.denied_operations == (
        "out_of_scope_common_filesystem",
        "dir_fd_filesystem_access",
        "socket_creation",
        "subprocess_launch",
    )


def test_runtime_policy_enforcement_fails_closed_for_unknown_policy() -> None:
    unsupported = CollectorRuntimePolicy(
        name="future_policy",
        isolation_boundary="future_boundary",
        host_access="future_host_access",
        sandboxed=False,
    )

    with pytest.raises(
        ValueError,
        match="unsupported collector runtime policy",
    ), enforce_collector_runtime_policy(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        policy=unsupported,
    ):
        pass
