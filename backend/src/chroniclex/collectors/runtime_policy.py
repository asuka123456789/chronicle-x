"""Runtime capability policy contracts for collector plugin execution."""

from __future__ import annotations

import builtins
import contextlib
import io
import os
import socket
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chroniclex.collectors.base import CollectionContext
from chroniclex.collectors.provenance import CollectorPluginProvenance


@dataclass(frozen=True)
class CollectorRuntimeCapabilityProfile:
    """Auditable capability matrix for a collector execution boundary.

    The profile is intentionally descriptive rather than aspirational: each field states what the
    current boundary does, what it does not do, and what must change before the product can claim a
    stronger OS/container sandbox or external publisher trust boundary.
    """

    filesystem_read_boundary: str
    network_boundary: str
    subprocess_boundary: str
    import_boundary: str
    integrity_boundary: str
    identity_boundary: str
    environment_boundary: str
    bypass_resistance: str
    residual_risks: tuple[str, ...]
    sandbox_upgrade_requirements: tuple[str, ...]

    def to_catalog_fields(self) -> dict[str, list[str] | str]:
        return {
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
        }


@dataclass(frozen=True)
class CollectorRuntimePolicy:
    """Catalog-visible runtime policy contract for a collector execution boundary.

    A policy describes the currently enforced boundary in stable product terms. It is not a
    replacement for the enforcement code: callers should expose these fields so users can audit the
    boundary, while runtime implementations use the same object to avoid catalog/enforcement drift.
    """

    name: str
    isolation_boundary: str
    host_access: str
    sandboxed: bool
    capability_profile: CollectorRuntimeCapabilityProfile
    allowed_path_scopes: tuple[str, ...] = ()
    denied_operations: tuple[str, ...] = ()

    def to_catalog_fields(self) -> dict[str, bool | list[str] | str]:
        """Return the catalog fields shared by API, CLI, and UI surfaces."""

        return {
            "runtime_policy": self.name,
            "isolation_boundary": self.isolation_boundary,
            "host_access": self.host_access,
            "sandboxed": self.sandboxed,
            "allowed_path_scopes": list(self.allowed_path_scopes),
            "denied_operations": list(self.denied_operations),
            **self.capability_profile.to_catalog_fields(),
        }


BUILTIN_COLLECTOR_RUNTIME_POLICY = CollectorRuntimePolicy(
    name="collector_contract_only",
    isolation_boundary="same_python_process",
    host_access="same_user_same_filesystem_same_network",
    sandboxed=False,
    capability_profile=CollectorRuntimeCapabilityProfile(
        filesystem_read_boundary="collector_contract_metadata_only_by_default",
        network_boundary="same_process_network_available_if_collector_uses_it",
        subprocess_boundary="same_process_subprocess_available_if_collector_uses_it",
        import_boundary="built_in_code_imported_with_backend",
        integrity_boundary="repository_source_and_installed_package_integrity_only",
        identity_boundary="project_maintainer_code_no_external_publisher_attestation",
        environment_boundary="same_process_environment_available_to_builtin_collectors",
        bypass_resistance="none_beyond_application_contracts",
        residual_risks=(
            "built_in_collectors_share_backend_process_privileges",
            "future_builtin_capability_expansion_must_be_reviewed_per_collector",
        ),
        sandbox_upgrade_requirements=(
            "keep_builtin_collectors_metadata_only_unless_explicitly_opted_in",
            "add_process_or_platform_boundary_before_running_unreviewed_builtin_like_extensions",
        ),
    ),
)

PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY = CollectorRuntimePolicy(
    name="explicit_roots_and_signed_package_files_no_network_no_subprocess",
    isolation_boundary="separate_python_process_with_runtime_policy_guards",
    host_access="same_user_same_os_privileges_python_runtime_guards",
    sandboxed=False,
    capability_profile=CollectorRuntimeCapabilityProfile(
        filesystem_read_boundary="common_python_file_apis_limited_to_explicit_roots_and_signed_package_files",
        network_boundary="common_socket_creation_denied_during_collect",
        subprocess_boundary="common_subprocess_launch_apis_denied_during_collect",
        import_boundary="main_process_avoids_plugin_import_child_revalidates_before_import",
        integrity_boundary="signed_sidecar_entry_module_package_files_and_distribution_metadata_when_available",
        identity_boundary="local_hmac_sidecar_statement_not_external_publisher_or_registry_trust",
        environment_boundary="allowlisted_child_environment_provenance_key_removed_before_plugin_import",
        bypass_resistance="python_runtime_guards_only_not_os_or_native_code_confinement",
        residual_risks=(
            "same_os_user_privileges",
            "native_extension_or_lower_level_os_api_bypass",
            "captured_callable_bypass_before_runtime_guard_installation",
            "no_external_publisher_identity_or_registry_attestation",
        ),
        sandbox_upgrade_requirements=(
            "spawn_with_os_or_container_filesystem_capabilities_limited_to_explicit_roots_and_signed_package_files",
            "deny_network_and_subprocess_at_process_or_platform_boundary_not_only_python_monkeypatches",
            "preserve_package_manifest_and_child_revalidation_before_sandbox_entry",
            "add_external_publisher_or_registry_trust_before_claiming_publisher_identity_verification",
        ),
    ),
    allowed_path_scopes=("explicit_collection_roots", "signed_plugin_package_files"),
    denied_operations=(
        "out_of_scope_common_filesystem",
        "dir_fd_filesystem_access",
        "socket_creation",
        "subprocess_launch",
    ),
)

SUPPORTED_COLLECTOR_RUNTIME_POLICIES = {
    PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.name: PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
}


def collector_runtime_policy_for_name(name: str) -> CollectorRuntimePolicy:
    """Resolve an executable collector runtime policy and fail closed for unknown names."""

    normalized_name = name.strip().lower()
    try:
        return SUPPORTED_COLLECTOR_RUNTIME_POLICIES[normalized_name]
    except KeyError as exc:
        supported = ", ".join(sorted(SUPPORTED_COLLECTOR_RUNTIME_POLICIES))
        raise ValueError(
            f"unsupported collector runtime policy: {name!r}; supported policies: {supported}"
        ) from exc


@contextlib.contextmanager
def enforce_collector_runtime_policy(
    provenance: CollectorPluginProvenance,
    context: CollectionContext,
    policy: CollectorRuntimePolicy = PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
) -> Iterator[None]:
    """Apply Python-level runtime guards around untrusted plugin collection.

    This is intentionally not described as an OS sandbox: the child still has the same OS user
    privileges, but common Python file APIs are restricted to explicit roots plus the verified
    plugin package boundary, socket creation is denied, and subprocess spawning is denied by default
    during collect().
    """

    if policy is not PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY:
        raise ValueError(f"unsupported collector runtime policy: {policy.name}")

    allowed_paths = _runtime_allowed_paths(provenance, context)
    original_open = builtins.open
    original_io_open = io.open
    original_os_open = os.open
    original_stat = os.stat
    original_lstat = os.lstat
    original_listdir = os.listdir
    original_scandir = os.scandir
    original_socket = socket.socket
    original_create_connection = socket.create_connection
    original_popen = subprocess.Popen
    original_run = subprocess.run
    original_call = subprocess.call
    original_check_call = subprocess.check_call
    original_check_output = subprocess.check_output
    original_system = os.system

    def checked_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        _ensure_runtime_path_allowed(
            file,
            allowed_paths,
            stat_func=original_stat,
            lstat_func=original_lstat,
        )
        return original_open(file, *args, **kwargs)

    def checked_io_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        _ensure_runtime_path_allowed(
            file,
            allowed_paths,
            stat_func=original_stat,
            lstat_func=original_lstat,
        )
        return original_io_open(file, *args, **kwargs)

    def checked_os_open(
        path: Any,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        _ensure_runtime_path_allowed(
            path,
            allowed_paths,
            dir_fd=dir_fd,
            stat_func=original_stat,
            lstat_func=original_lstat,
        )
        return original_os_open(path, flags, mode, dir_fd=dir_fd)

    def checked_stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        _ensure_runtime_path_allowed(
            path,
            allowed_paths,
            dir_fd=kwargs.get("dir_fd"),
            stat_func=original_stat,
            lstat_func=original_lstat,
        )
        return original_stat(path, *args, **kwargs)

    def checked_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        _ensure_runtime_path_allowed(
            path,
            allowed_paths,
            dir_fd=kwargs.get("dir_fd"),
            stat_func=original_stat,
            lstat_func=original_lstat,
        )
        return original_lstat(path, *args, **kwargs)

    def checked_listdir(path: Any = ".") -> Any:
        _ensure_runtime_path_allowed(
            path,
            allowed_paths,
            stat_func=original_stat,
            lstat_func=original_lstat,
        )
        return original_listdir(path)

    def checked_scandir(path: Any = ".") -> Any:
        _ensure_runtime_path_allowed(
            path,
            allowed_paths,
            stat_func=original_stat,
            lstat_func=original_lstat,
        )
        return original_scandir(path)

    def denied_socket(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError("collector runtime policy denies network access")

    def denied_subprocess(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError("collector runtime policy denies subprocess access")

    builtins.open = checked_open
    io.open = checked_io_open
    os.open = checked_os_open
    os.stat = checked_stat
    os.lstat = checked_lstat
    os.listdir = checked_listdir
    os.scandir = checked_scandir
    socket.socket = denied_socket  # type: ignore[misc, assignment]
    socket.create_connection = denied_socket
    subprocess.Popen = denied_subprocess  # type: ignore[misc, assignment]
    subprocess.run = denied_subprocess
    subprocess.call = denied_subprocess
    subprocess.check_call = denied_subprocess
    subprocess.check_output = denied_subprocess
    os.system = denied_subprocess
    try:
        yield
    finally:
        builtins.open = original_open
        io.open = original_io_open
        os.open = original_os_open
        os.stat = original_stat
        os.lstat = original_lstat
        os.listdir = original_listdir
        os.scandir = original_scandir
        socket.socket = original_socket  # type: ignore[misc]
        socket.create_connection = original_create_connection
        subprocess.Popen = original_popen  # type: ignore[misc]
        subprocess.run = original_run
        subprocess.call = original_call
        subprocess.check_call = original_check_call
        subprocess.check_output = original_check_output
        os.system = original_system


def _runtime_allowed_paths(
    provenance: CollectorPluginProvenance,
    context: CollectionContext,
) -> tuple[str, ...]:
    paths = (*tuple(context.roots), provenance.package_root)
    return tuple(_runtime_policy_path(path) for path in paths)


def _ensure_runtime_path_allowed(
    path: object,
    allowed_paths: tuple[str, ...],
    *,
    dir_fd: int | None = None,
    stat_func: Any | None = None,
    lstat_func: Any | None = None,
) -> None:
    if isinstance(path, int):
        return
    if dir_fd is not None:
        raise PermissionError("collector runtime policy denies dir_fd filesystem access")
    candidate = _runtime_policy_path(
        path,
        stat_func=stat_func,
        lstat_func=lstat_func,
    )
    if any(_runtime_path_is_within(candidate, allowed) for allowed in allowed_paths):
        return
    raise PermissionError(f"collector runtime policy denies filesystem access: {path}")


def _runtime_policy_path(
    path: Any,
    *,
    stat_func: Any | None = None,
    lstat_func: Any | None = None,
) -> str:
    current_stat = os.stat
    current_lstat = os.lstat
    if stat_func is not None:
        os.stat = stat_func
    if lstat_func is not None:
        os.lstat = lstat_func
    try:
        return str(Path(os.fspath(path)).resolve(strict=False))
    finally:
        os.stat = current_stat
        os.lstat = current_lstat


def _runtime_path_is_within(candidate: str, allowed: str) -> bool:
    if candidate == allowed:
        return True
    return candidate.startswith(f"{allowed}{os.sep}")
