"""Runtime policy contract tests for collector execution boundaries."""

from __future__ import annotations

import pytest
from chroniclex.collectors.runtime_policy import (
    BUILTIN_COLLECTOR_RUNTIME_POLICY,
    PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
    CollectorRuntimeCapabilityProfile,
    CollectorRuntimePolicy,
    collector_runtime_policy_for_name,
    enforce_collector_runtime_policy,
)


def test_builtin_runtime_policy_catalog_fields_are_stable() -> None:
    assert BUILTIN_COLLECTOR_RUNTIME_POLICY.to_catalog_fields() == {
        "runtime_policy": "collector_contract_only",
        "isolation_boundary": "same_python_process",
        "host_access": "same_user_same_filesystem_same_network",
        "sandboxed": False,
        "allowed_path_scopes": [],
        "denied_operations": [],
        "filesystem_read_boundary": "collector_contract_metadata_only_by_default",
        "network_boundary": "same_process_network_available_if_collector_uses_it",
        "subprocess_boundary": "same_process_subprocess_available_if_collector_uses_it",
        "import_boundary": "built_in_code_imported_with_backend",
        "integrity_boundary": "repository_source_and_installed_package_integrity_only",
        "identity_boundary": "project_maintainer_code_no_external_publisher_attestation",
        "environment_boundary": "same_process_environment_available_to_builtin_collectors",
        "bypass_resistance": "none_beyond_application_contracts",
        "residual_risks": [
            "built_in_collectors_share_backend_process_privileges",
            "future_builtin_capability_expansion_must_be_reviewed_per_collector",
        ],
        "sandbox_upgrade_requirements": [
            "keep_builtin_collectors_metadata_only_unless_explicitly_opted_in",
            "add_process_or_platform_boundary_before_running_unreviewed_builtin_like_extensions",
        ],
    }


def test_plugin_runtime_policy_catalog_fields_are_stable() -> None:
    assert PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.to_catalog_fields() == {
        "runtime_policy": "explicit_roots_and_signed_package_files_no_network_no_subprocess",
        "isolation_boundary": "separate_python_process_with_runtime_policy_guards",
        "host_access": "same_user_same_os_privileges_python_runtime_guards",
        "sandboxed": False,
        "allowed_path_scopes": [
            "explicit_collection_roots",
            "signed_plugin_package_files",
        ],
        "denied_operations": [
            "out_of_scope_common_filesystem",
            "dir_fd_filesystem_access",
            "socket_creation",
            "subprocess_launch",
        ],
        "filesystem_read_boundary": (
            "common_python_file_apis_limited_to_explicit_roots_and_signed_package_files"
        ),
        "network_boundary": "common_socket_creation_denied_during_collect",
        "subprocess_boundary": "common_subprocess_launch_apis_denied_during_collect",
        "import_boundary": "main_process_avoids_plugin_import_child_revalidates_before_import",
        "integrity_boundary": (
            "signed_sidecar_entry_module_package_files_and_distribution_metadata_when_available"
        ),
        "identity_boundary": (
            "local_hmac_sidecar_statement_not_external_publisher_or_registry_trust"
        ),
        "environment_boundary": (
            "allowlisted_child_environment_provenance_key_removed_before_plugin_import"
        ),
        "bypass_resistance": "python_runtime_guards_only_not_os_or_native_code_confinement",
        "residual_risks": [
            "same_os_user_privileges",
            "native_extension_or_lower_level_os_api_bypass",
            "captured_callable_bypass_before_runtime_guard_installation",
            "no_external_publisher_identity_or_registry_attestation",
        ],
        "sandbox_upgrade_requirements": [
            "spawn_with_os_or_container_filesystem_capabilities_limited_to_explicit_roots_and_signed_package_files",
            "deny_network_and_subprocess_at_process_or_platform_boundary_not_only_python_monkeypatches",
            "preserve_package_manifest_and_child_revalidation_before_sandbox_entry",
            "add_external_publisher_or_registry_trust_before_claiming_publisher_identity_verification",
        ],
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


def test_runtime_policy_resolution_is_explicit_and_fail_closed() -> None:
    assert (
        collector_runtime_policy_for_name(
            " EXPLICIT_ROOTS_AND_SIGNED_PACKAGE_FILES_NO_NETWORK_NO_SUBPROCESS "
        )
        is PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY
    )

    with pytest.raises(ValueError, match="unsupported collector runtime policy"):
        collector_runtime_policy_for_name("future_policy_without_enforcement")


def test_runtime_policy_enforcement_fails_closed_for_unknown_policy() -> None:
    unsupported = CollectorRuntimePolicy(
        name="future_policy",
        isolation_boundary="future_boundary",
        host_access="future_host_access",
        sandboxed=False,
        capability_profile=CollectorRuntimeCapabilityProfile(
            filesystem_read_boundary="future_filesystem_boundary",
            network_boundary="future_network_boundary",
            subprocess_boundary="future_subprocess_boundary",
            import_boundary="future_import_boundary",
            integrity_boundary="future_integrity_boundary",
            identity_boundary="future_identity_boundary",
            environment_boundary="future_environment_boundary",
            bypass_resistance="future_bypass_resistance",
            residual_risks=("future_residual_risk",),
            sandbox_upgrade_requirements=("future_upgrade_requirement",),
        ),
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
