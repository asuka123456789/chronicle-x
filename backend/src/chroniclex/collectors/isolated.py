"""Out-of-process runner for signed collector plugin entry points."""

from __future__ import annotations

import argparse
import builtins
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, TypeGuard

from chroniclex.collectors.base import CollectionContext, CollectionResult, CollectorManifest
from chroniclex.collectors.provenance import (
    CollectorPluginProvenance,
    load_collector_plugin_provenance,
)
from chroniclex.domain.events import LifeEvent

PROVENANCE_KEY_ENV = "CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY"


class _RuntimeCollector(Protocol):
    manifest: CollectorManifest

    def collect(self, context: CollectionContext) -> CollectionResult:
        """Collect events in the child process."""


class IsolatedCollectorError(RuntimeError):
    """Raised when an isolated collector subprocess cannot return a valid result."""


@dataclass(frozen=True, slots=True)
class IsolatedCollectorProxy:
    """Collector proxy that executes verified plugin code in a child Python process."""

    provenance: CollectorPluginProvenance
    signing_key: str
    timeout_seconds: float = 30.0

    @property
    def manifest(self) -> CollectorManifest:
        return self.provenance.collector_manifest()

    def collect(self, context: CollectionContext) -> CollectionResult:
        request = _context_to_payload(context)
        command = [
            sys.executable,
            "-m",
            "chroniclex.collectors.isolated",
            "--entry-point-group",
            self.provenance.entry_point_group,
            "--entry-point-name",
            self.provenance.entry_point_name,
            "--entry-point-value",
            self.provenance.entry_point_value,
        ]
        if self.provenance.package_name is not None:
            command.extend(("--package-name", self.provenance.package_name))
        if self.provenance.package_version is not None:
            command.extend(("--package-version", self.provenance.package_version))
        completed = subprocess.run(
            command,
            input=json.dumps(request, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
            check=False,
            env=_subprocess_environment(signing_key=self.signing_key),
        )
        if completed.returncode != 0:
            stderr = completed.stderr.strip()
            raise IsolatedCollectorError(
                f"isolated collector failed with code {completed.returncode}: {stderr}"
            )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise IsolatedCollectorError("isolated collector returned invalid JSON") from exc
        return _result_from_payload(payload)


def _subprocess_environment(*, signing_key: str) -> dict[str, str]:
    """Preserve import paths and pass the provenance key outside argv."""

    env = dict(os.environ)
    current_pythonpath = os.pathsep.join(path for path in sys.path if path)
    existing_pythonpath = env.get("PYTHONPATH")
    if current_pythonpath and existing_pythonpath:
        env["PYTHONPATH"] = f"{current_pythonpath}{os.pathsep}{existing_pythonpath}"
    elif current_pythonpath:
        env["PYTHONPATH"] = current_pythonpath
    env[PROVENANCE_KEY_ENV] = signing_key
    return env


def run_isolated_entry_point(
    *,
    entry_point_group: str,
    entry_point_name: str,
    entry_point_value: str,
    signing_key: str,
    request: dict[str, Any],
    package_name: str | None = None,
    package_version: str | None = None,
) -> dict[str, Any]:
    """Load a verified plugin in a child process and return its JSON-safe result."""

    entry_point = _RuntimeEntryPoint(
        name=entry_point_name,
        value=entry_point_value,
        group=entry_point_group,
    )
    provenance = load_collector_plugin_provenance(
        entry_point,
        signing_key=signing_key,
        package_name=package_name,
        package_version=package_version,
    )
    collector = _load_collector(entry_point)
    _validate_runtime_manifest(provenance, collector.manifest)
    context = _context_from_payload(request)
    with _collector_runtime_policy(provenance, context):
        result = collector.collect(context)
    return {
        "collector_name": result.collector_name,
        "started_at": result.started_at.isoformat(),
        "finished_at": result.finished_at.isoformat(),
        "events": [event.to_dict() for event in result.events],
        "warnings": list(result.warnings),
        "stats": dict(result.stats),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Chronicle X isolated collector runner")
    parser.add_argument("--entry-point-group", required=True)
    parser.add_argument("--entry-point-name", required=True)
    parser.add_argument("--entry-point-value", required=True)
    parser.add_argument("--package-name", default=None)
    parser.add_argument("--package-version", default=None)
    args = parser.parse_args()
    signing_key = os.environ.get(PROVENANCE_KEY_ENV)
    if not signing_key:
        parser.error(f"missing required environment variable: {PROVENANCE_KEY_ENV}")
    request = json.loads(sys.stdin.read())
    payload = run_isolated_entry_point(
        entry_point_group=args.entry_point_group,
        entry_point_name=args.entry_point_name,
        entry_point_value=args.entry_point_value,
        signing_key=signing_key,
        request=request,
        package_name=args.package_name,
        package_version=args.package_version,
    )
    print(json.dumps(payload, ensure_ascii=False))


@dataclass(frozen=True, slots=True)
class _RuntimeEntryPoint:
    name: str
    value: str
    group: str

    def load(self) -> object:
        module_name, _, attribute = self.value.partition(":")
        module = __import__(module_name, fromlist=[attribute] if attribute else ())
        loaded: object = module
        for part in attribute.split(".") if attribute else ():
            loaded = getattr(loaded, part)
        return loaded


def _load_collector(entry_point: _RuntimeEntryPoint) -> _RuntimeCollector:
    loaded = entry_point.load()
    if isinstance(loaded, type):
        candidate = loaded()
        if _is_runtime_collector(candidate):
            return candidate
    if _is_runtime_collector(loaded):
        return loaded
    if callable(loaded):
        candidate = loaded()
        if _is_runtime_collector(candidate):
            return candidate
    raise TypeError("entry point did not resolve to a Collector")


def _validate_runtime_manifest(
    provenance: CollectorPluginProvenance,
    manifest: CollectorManifest,
) -> None:
    """Ensure imported collector metadata matches the signed provenance manifest."""

    signed_manifest = provenance.collector_manifest()
    mismatches: list[str] = []
    if manifest.name != signed_manifest.name:
        mismatches.append("name")
    if manifest.version != signed_manifest.version:
        mismatches.append("version")
    if manifest.description != signed_manifest.description:
        mismatches.append("description")
    if tuple(manifest.supported_platforms) != tuple(signed_manifest.supported_platforms):
        mismatches.append("supported_platforms")
    runtime_capabilities = tuple(capability.value for capability in manifest.capabilities)
    signed_capabilities = tuple(capability.value for capability in signed_manifest.capabilities)
    if runtime_capabilities != signed_capabilities:
        mismatches.append("capabilities")
    if tuple(manifest.safety_notes) != tuple(signed_manifest.safety_notes):
        mismatches.append("safety_notes")
    if mismatches:
        raise IsolatedCollectorError(
            "collector runtime manifest does not match signed provenance: "
            + ", ".join(mismatches)
        )


def _is_runtime_collector(candidate: object) -> TypeGuard[_RuntimeCollector]:
    return isinstance(getattr(candidate, "manifest", None), CollectorManifest) and callable(
        getattr(candidate, "collect", None)
    )


@contextlib.contextmanager
def _collector_runtime_policy(
    provenance: CollectorPluginProvenance,
    context: CollectionContext,
) -> Iterator[None]:
    """Apply Python-level runtime guards around untrusted plugin collection.

    This is intentionally not described as an OS sandbox: the child still has the same OS user
    privileges, but common Python file APIs are restricted to explicit roots plus the verified
    plugin package boundary, socket creation is denied, and subprocess spawning is denied by
    default during collect().
    """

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
        _ensure_runtime_path_allowed(file, allowed_paths)
        return original_open(file, *args, **kwargs)

    def checked_io_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        _ensure_runtime_path_allowed(file, allowed_paths)
        return original_io_open(file, *args, **kwargs)

    def checked_os_open(
        path: Any,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        _ensure_runtime_path_allowed(path, allowed_paths, dir_fd=dir_fd)
        return original_os_open(path, flags, mode, dir_fd=dir_fd)

    def checked_stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        _ensure_runtime_path_allowed(path, allowed_paths, dir_fd=kwargs.get("dir_fd"))
        return original_stat(path, *args, **kwargs)

    def checked_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        _ensure_runtime_path_allowed(path, allowed_paths, dir_fd=kwargs.get("dir_fd"))
        return original_lstat(path, *args, **kwargs)

    def checked_listdir(path: Any = ".") -> Any:
        _ensure_runtime_path_allowed(path, allowed_paths)
        return original_listdir(path)

    def checked_scandir(path: Any = ".") -> Any:
        _ensure_runtime_path_allowed(path, allowed_paths)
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
    subprocess.Popen = denied_subprocess  # type: ignore[misc,assignment]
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
) -> None:
    if isinstance(path, int):
        return
    if dir_fd is not None:
        raise PermissionError("collector runtime policy denies dir_fd filesystem access")
    candidate = _runtime_policy_path(path)
    if any(_runtime_path_is_within(candidate, allowed) for allowed in allowed_paths):
        return
    raise PermissionError(f"collector runtime policy denies filesystem access: {path}")


def _runtime_policy_path(path: Any) -> str:
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    return os.path.normcase(os.path.abspath(os.path.expanduser(os.fsdecode(path))))


def _runtime_path_is_within(candidate: str, allowed: str) -> bool:
    if candidate == allowed:
        return True
    return candidate.startswith(f"{allowed}{os.sep}")


def _context_to_payload(context: CollectionContext) -> dict[str, Any]:
    return {
        "roots": [str(root) for root in context.roots],
        "started_at": context.started_at.isoformat(),
        "max_depth": context.max_depth,
        "max_events_per_source": context.max_events_per_source,
        "include_hidden": context.include_hidden,
        "follow_symlinks": context.follow_symlinks,
        "content_preview_bytes": context.content_preview_bytes,
        "document_redaction_policy": context.document_redaction_policy,
        "document_redaction_rules": list(context.document_redaction_rules),
        "include_precise_locations": context.include_precise_locations,
    }


def _context_from_payload(payload: dict[str, Any]) -> CollectionContext:
    return CollectionContext(
        roots=tuple(Path(root) for root in payload["roots"]),
        started_at=_payload_time(payload, "started_at"),
        max_depth=int(payload["max_depth"]),
        max_events_per_source=int(payload["max_events_per_source"]),
        include_hidden=bool(payload["include_hidden"]),
        follow_symlinks=bool(payload["follow_symlinks"]),
        content_preview_bytes=int(payload["content_preview_bytes"]),
        document_redaction_policy=str(payload["document_redaction_policy"]),
        document_redaction_rules=tuple(str(rule) for rule in payload["document_redaction_rules"]),
        include_precise_locations=bool(payload["include_precise_locations"]),
    )


def _result_from_payload(payload: object) -> CollectionResult:
    if not isinstance(payload, dict):
        raise IsolatedCollectorError("isolated collector result must be a JSON object")
    events = tuple(LifeEvent.from_dict(event) for event in payload.get("events", []))
    return CollectionResult(
        collector_name=str(payload["collector_name"]),
        started_at=_payload_time(payload, "started_at"),
        finished_at=_context_fallback_time(payload, "finished_at"),
        events=events,
        warnings=tuple(str(warning) for warning in payload.get("warnings", [])),
        stats=dict(payload.get("stats", {})),
    )


def _payload_time(payload: dict[str, Any], field: str) -> datetime:
    return datetime.fromisoformat(str(payload[field]))


def _context_fallback_time(payload: dict[str, Any], field: str) -> datetime:
    return _payload_time(payload, field)


if __name__ == "__main__":
    main()
