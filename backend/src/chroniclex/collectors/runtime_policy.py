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
    allowed_path_scopes: tuple[str, ...] = ()
    denied_operations: tuple[str, ...] = ()

    def to_catalog_fields(self) -> dict[str, bool | str]:
        """Return the catalog fields shared by API, CLI, and UI surfaces."""

        return {
            "runtime_policy": self.name,
            "isolation_boundary": self.isolation_boundary,
            "host_access": self.host_access,
            "sandboxed": self.sandboxed,
        }


BUILTIN_COLLECTOR_RUNTIME_POLICY = CollectorRuntimePolicy(
    name="collector_contract_only",
    isolation_boundary="same_python_process",
    host_access="same_user_same_filesystem_same_network",
    sandboxed=False,
)

PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY = CollectorRuntimePolicy(
    name="explicit_roots_and_signed_package_files_no_network_no_subprocess",
    isolation_boundary="separate_python_process_with_runtime_policy_guards",
    host_access="same_user_same_os_privileges_python_runtime_guards",
    sandboxed=False,
    allowed_path_scopes=("explicit_collection_roots", "signed_plugin_package_files"),
    denied_operations=(
        "out_of_scope_common_filesystem",
        "dir_fd_filesystem_access",
        "socket_creation",
        "subprocess_launch",
    ),
)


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
