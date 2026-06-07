"""Out-of-process runner for signed collector plugin entry points."""

from __future__ import annotations

import argparse
import importlib.metadata as importlib_metadata
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, TypeGuard

from chroniclex.collectors.base import CollectionContext, CollectionResult, CollectorManifest
from chroniclex.collectors.provenance import (
    CollectorPluginProvenance,
    distribution_metadata_sha256_for_distribution,
    load_collector_plugin_provenance,
)
from chroniclex.collectors.runtime_policy import (
    PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
    CollectorRuntimePolicy,
    collector_runtime_policy_for_name,
    enforce_collector_runtime_policy,
)
from chroniclex.collectors.sandbox import (
    PYTHON_RUNTIME_GUARDS_SANDBOX_BACKEND,
    CollectorSandboxBackend,
)
from chroniclex.domain.events import LifeEvent

PROVENANCE_KEY_ENV = "CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY"


class _RuntimeCollector(Protocol):
    manifest: CollectorManifest

    def collect(self, context: CollectionContext) -> CollectionResult:
        """Collect events in the child process."""


class IsolatedCollectorError(RuntimeError):
    """Raised when an isolated collector subprocess cannot return a valid result."""


_ALLOWED_CHILD_ENVIRONMENT_KEYS = frozenset(
    {
        "COMSPEC",
        "HOME",
        "LOCALAPPDATA",
        "PATH",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "USERPROFILE",
        "WINDIR",
        "PYTHONIOENCODING",
        "PYTHONUTF8",
    }
)


@dataclass(frozen=True, slots=True)
class IsolatedCollectorProxy:
    """Collector proxy that executes verified plugin code in a child Python process."""

    provenance: CollectorPluginProvenance
    signing_key: str
    timeout_seconds: float = 30.0
    sandbox_backend: CollectorSandboxBackend = PYTHON_RUNTIME_GUARDS_SANDBOX_BACKEND

    @property
    def manifest(self) -> CollectorManifest:
        return self.provenance.collector_manifest()

    @property
    def runtime_policy(self) -> CollectorRuntimePolicy:
        return self.sandbox_backend.runtime_policy

    def collect(self, context: CollectionContext) -> CollectionResult:
        sandbox_failure_reason = self.sandbox_backend.validate_requirements(
            require_os_sandbox=False
        )
        if sandbox_failure_reason is not None:
            raise IsolatedCollectorError(sandbox_failure_reason)

        request = _context_to_payload(context)
        launch_spec = self.sandbox_backend.child_launch_spec()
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
            *launch_spec.child_arguments,
        ]
        if self.provenance.package_name is not None:
            command.extend(("--package-name", self.provenance.package_name))
        if self.provenance.package_version is not None:
            command.extend(("--package-version", self.provenance.package_version))
        publisher_provenance = self.provenance.publisher_provenance
        if (
            publisher_provenance is not None
            and publisher_provenance.distribution_metadata_sha256 is not None
        ):
            command.extend(
                (
                    "--distribution-metadata-sha256",
                    publisher_provenance.distribution_metadata_sha256,
                )
            )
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


def _subprocess_environment(
    *,
    signing_key: str,
    base_environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build an allowlisted child environment for verified plugin execution.

    The child process needs Python import paths plus a transient local HMAC key so it can revalidate
    provenance before import. It should not inherit unrelated host secrets such as cloud credentials
    or application tokens merely because the parent desktop process has them in its environment. The
    child removes the HMAC key before importing plugin code. This remains hardening, not a protected
    secret boundary against malicious trusted plugins running as the same OS user.
    """

    source_env = os.environ if base_environment is None else base_environment
    env = {
        key: value
        for key, value in source_env.items()
        if key.upper() in _ALLOWED_CHILD_ENVIRONMENT_KEYS
    }
    current_pythonpath = os.pathsep.join(path for path in sys.path if path)
    existing_pythonpath = source_env.get("PYTHONPATH")
    if current_pythonpath and existing_pythonpath:
        env["PYTHONPATH"] = f"{current_pythonpath}{os.pathsep}{existing_pythonpath}"
    elif current_pythonpath:
        env["PYTHONPATH"] = current_pythonpath
    elif existing_pythonpath:
        env["PYTHONPATH"] = existing_pythonpath
    env.setdefault("PYTHONUTF8", "1")
    env[PROVENANCE_KEY_ENV] = signing_key
    return env


def _pop_provenance_signing_key(parser: argparse.ArgumentParser) -> str:
    """Return the child-process HMAC key and remove it before plugin import."""

    signing_key = os.environ.pop(PROVENANCE_KEY_ENV, None)
    if not signing_key:
        parser.error(f"missing required environment variable: {PROVENANCE_KEY_ENV}")
    return signing_key


def run_isolated_entry_point(
    *,
    entry_point_group: str,
    entry_point_name: str,
    entry_point_value: str,
    signing_key: str,
    request: dict[str, Any],
    runtime_policy_name: str = PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.name,
    package_name: str | None = None,
    package_version: str | None = None,
    distribution_metadata_sha256: str | None = None,
) -> dict[str, Any]:
    """Load a verified plugin in a child process and return its JSON-safe result."""

    runtime_policy = collector_runtime_policy_for_name(runtime_policy_name)
    entry_point = _RuntimeEntryPoint(
        name=entry_point_name,
        value=entry_point_value,
        group=entry_point_group,
    )
    expected_distribution_metadata_sha256 = _verified_distribution_metadata_sha256(
        package_name=package_name,
        parent_observed_sha256=distribution_metadata_sha256,
    )
    provenance = load_collector_plugin_provenance(
        entry_point,
        signing_key=signing_key,
        package_name=package_name,
        package_version=package_version,
        distribution_metadata_sha256=expected_distribution_metadata_sha256,
    )
    del signing_key
    collector = _load_collector(entry_point)
    _validate_runtime_manifest(provenance, collector.manifest)
    context = _context_from_payload(request)
    with enforce_collector_runtime_policy(provenance, context, policy=runtime_policy):
        result = collector.collect(context)
    return {
        "collector_name": result.collector_name,
        "started_at": result.started_at.isoformat(),
        "finished_at": result.finished_at.isoformat(),
        "events": [event.to_dict() for event in result.events],
        "warnings": list(result.warnings),
        "stats": dict(result.stats),
    }


def _verified_distribution_metadata_sha256(
    *,
    package_name: str | None,
    parent_observed_sha256: str | None,
) -> str | None:
    """Return the distribution metadata digest the child should enforce before import."""

    child_observed_sha256 = _distribution_metadata_sha256_for_package(package_name)
    if child_observed_sha256 is None:
        return parent_observed_sha256
    if parent_observed_sha256 is not None and child_observed_sha256 != parent_observed_sha256:
        raise IsolatedCollectorError(
            "installed distribution metadata fingerprint changed after registry build"
        )
    return child_observed_sha256


def _distribution_metadata_sha256_for_package(package_name: str | None) -> str | None:
    if package_name is None:
        return None
    try:
        distribution = importlib_metadata.distribution(package_name)
    except importlib_metadata.PackageNotFoundError:
        return None
    return distribution_metadata_sha256_for_distribution(distribution)


def main() -> None:
    parser = argparse.ArgumentParser(description="Chronicle X isolated collector runner")
    parser.add_argument("--entry-point-group", required=True)
    parser.add_argument("--entry-point-name", required=True)
    parser.add_argument("--entry-point-value", required=True)
    parser.add_argument(
        "--runtime-policy",
        default=PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY.name,
        help="Collector runtime policy contract to enforce in the child process",
    )
    parser.add_argument("--package-name", default=None)
    parser.add_argument("--package-version", default=None)
    parser.add_argument("--distribution-metadata-sha256", default=None)
    args = parser.parse_args()
    request = json.loads(sys.stdin.read())
    payload = run_isolated_entry_point(
        entry_point_group=args.entry_point_group,
        entry_point_name=args.entry_point_name,
        entry_point_value=args.entry_point_value,
        signing_key=_pop_provenance_signing_key(parser),
        request=request,
        runtime_policy_name=args.runtime_policy,
        package_name=args.package_name,
        package_version=args.package_version,
        distribution_metadata_sha256=args.distribution_metadata_sha256,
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
