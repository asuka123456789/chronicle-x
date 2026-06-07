"""Collector sandbox backend selection, launch contracts, and catalog diagnostics.

The current trusted-plugin executor is intentionally a guarded Python subprocess rather than an
OS/container sandbox. This module gives the registry one place to decide whether the selected
backend can satisfy a caller's sandbox requirements, one catalog contract for reporting that
decision through API, CLI, and UI surfaces, and one launch contract for backend-owned child
arguments and environment shaping.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import util as importlib_util

from chroniclex.collectors.runtime_policy import (
    PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
    CollectorRuntimePolicy,
)

DEFAULT_COLLECTOR_SANDBOX_BACKEND = "python_runtime_guards"
PROVENANCE_KEY_ENV = "CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY"

DEFAULT_ALLOWED_CHILD_ENVIRONMENT_KEYS = (
    "COMSPEC",
    "HOME",
    "LOCALAPPDATA",
    "PATH",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "USERPROFILE",
    "WINDIR",
)


@dataclass(frozen=True, slots=True)
class CollectorSandboxEnvironmentSpec:
    """Allowlisted child environment contract produced by a sandbox backend."""

    allowed_parent_keys: tuple[str, ...] = DEFAULT_ALLOWED_CHILD_ENVIRONMENT_KEYS
    provenance_key_env: str = PROVENANCE_KEY_ENV
    force_python_utf8: bool = True

    def __post_init__(self) -> None:
        """Normalize environment allowlist fields before launch specs expose them."""

        normalized_keys = tuple(
            sorted({key.strip().upper() for key in self.allowed_parent_keys if key.strip()})
        )
        if not normalized_keys:
            raise ValueError("collector sandbox environment allowlist must not be empty")
        object.__setattr__(self, "allowed_parent_keys", normalized_keys)

        provenance_key_env = self.provenance_key_env.strip()
        if not provenance_key_env:
            raise ValueError("collector sandbox provenance key environment name must not be empty")
        object.__setattr__(self, "provenance_key_env", provenance_key_env)

    def build_child_environment(
        self,
        *,
        signing_key: str,
        base_environment: Mapping[str, str] | None = None,
        python_path_entries: tuple[str, ...] | None = None,
    ) -> dict[str, str]:
        """Build the allowlisted child environment for verified plugin execution."""

        source_env = os.environ if base_environment is None else base_environment
        allowed_keys = frozenset(self.allowed_parent_keys)
        env = {
            key: value
            for key, value in source_env.items()
            if key.upper() in allowed_keys
        }

        selected_python_path_entries = (
            tuple(sys.path) if python_path_entries is None else python_path_entries
        )
        current_pythonpath = os.pathsep.join(
            path for path in selected_python_path_entries if path
        )
        existing_pythonpath = source_env.get("PYTHONPATH")
        if current_pythonpath and existing_pythonpath:
            env["PYTHONPATH"] = f"{current_pythonpath}{os.pathsep}{existing_pythonpath}"
        elif current_pythonpath:
            env["PYTHONPATH"] = current_pythonpath
        elif existing_pythonpath:
            env["PYTHONPATH"] = existing_pythonpath
        if self.force_python_utf8:
            env.setdefault("PYTHONUTF8", "1")
        env[self.provenance_key_env] = signing_key
        return env


DEFAULT_COLLECTOR_SANDBOX_ENVIRONMENT_SPEC = CollectorSandboxEnvironmentSpec()


@dataclass(frozen=True, slots=True)
class CollectorSandboxAvailabilityStatus:
    """Probe result for whether a sandbox backend can currently launch children."""

    available: bool
    reason: str | None
    evidence: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CollectorSandboxLaunchSpec:
    """Subprocess launch contract produced by a collector sandbox backend."""

    backend_name: str
    execution_model: str
    child_module: str
    runtime_policy_name: str
    os_enforced: bool
    child_arguments: tuple[str, ...]
    environment_spec: CollectorSandboxEnvironmentSpec

    def child_environment(
        self,
        *,
        signing_key: str,
        base_environment: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """Build the child environment required by this launch spec."""

        return self.environment_spec.build_child_environment(
            signing_key=signing_key,
            base_environment=base_environment,
        )


@dataclass(frozen=True, slots=True)
class CollectorSandboxBackend:
    """Runtime backend selected for trusted collector plugin execution."""

    name: str
    execution_model: str
    child_module: str
    runtime_policy: CollectorRuntimePolicy
    available: bool
    os_enforced: bool
    child_environment_spec: CollectorSandboxEnvironmentSpec = (
        DEFAULT_COLLECTOR_SANDBOX_ENVIRONMENT_SPEC
    )
    unavailable_reason: str | None = None

    def __post_init__(self) -> None:
        """Normalize and validate backend metadata before it reaches catalog surfaces."""

        normalized_name = self.name.strip().lower()
        if not normalized_name:
            raise ValueError("collector sandbox backend name must not be empty")
        object.__setattr__(self, "name", normalized_name)

        if not self.execution_model.strip():
            raise ValueError(
                f"collector sandbox backend {self.name!r} execution model must not be empty"
            )
        child_module = self.child_module.strip()
        if not child_module:
            raise ValueError(
                f"collector sandbox backend {self.name!r} child module must not be empty"
            )
        object.__setattr__(self, "child_module", child_module)
        if self.os_enforced and not self.runtime_policy.sandboxed:
            raise ValueError(
                f"collector sandbox backend {self.name!r} cannot report OS enforcement "
                "while its runtime policy is not cataloged as sandboxed"
            )
        if self.available and self.unavailable_reason is not None:
            raise ValueError(
                f"collector sandbox backend {self.name!r} cannot be both available "
                "and have an unavailable reason"
            )
        if self.unavailable_reason is not None and not self.unavailable_reason.strip():
            raise ValueError(
                f"collector sandbox backend {self.name!r} unavailable reason must not be empty"
            )

    def availability_status(self) -> CollectorSandboxAvailabilityStatus:
        """Return current backend availability with concrete launch evidence."""

        evidence: tuple[str, ...] = (
            f"execution_model={self.execution_model}",
            f"runtime_policy={self.runtime_policy.name}",
            f"child_module={self.child_module}",
            f"os_enforced={str(self.os_enforced).lower()}",
        )
        if not self.available:
            return CollectorSandboxAvailabilityStatus(
                available=False,
                reason=(
                    self.unavailable_reason
                    or f"collector sandbox backend is unavailable: {self.name}"
                ),
                evidence=evidence,
            )

        child_module_spec_found = importlib_util.find_spec(self.child_module) is not None
        evidence = (
            *evidence,
            f"child_module_spec_found={str(child_module_spec_found).lower()}",
        )
        if not child_module_spec_found:
            return CollectorSandboxAvailabilityStatus(
                available=False,
                reason=(
                    "collector sandbox backend child runner module is unavailable: "
                    f"{self.child_module}"
                ),
                evidence=evidence,
            )
        return CollectorSandboxAvailabilityStatus(
            available=True,
            reason=None,
            evidence=evidence,
        )

    def validate_requirements(self, *, require_os_sandbox: bool) -> str | None:
        """Return a fail-closed reason when this backend cannot satisfy requirements."""

        availability_status = self.availability_status()
        if not availability_status.available:
            return availability_status.reason
        if require_os_sandbox and not self.os_enforced:
            return (
                "collector plugin requires OS/container sandbox, but selected backend "
                f"{self.name!r} is Python runtime guards only"
            )
        return None

    def to_catalog_fields(
        self, *, require_os_sandbox: bool
    ) -> dict[str, bool | list[str] | str | None]:
        """Return stable catalog diagnostics for API, CLI, and UI surfaces."""

        availability_status = self.availability_status()
        return {
            "sandbox_backend": self.name,
            "sandbox_backend_available": availability_status.available,
            "sandbox_backend_os_enforced": self.os_enforced,
            "sandbox_backend_availability_evidence": list(
                availability_status.evidence
            ),
            "sandbox_required": require_os_sandbox,
            "sandbox_failure_reason": self.validate_requirements(
                require_os_sandbox=require_os_sandbox
            ),
        }

    def child_launch_spec(self) -> CollectorSandboxLaunchSpec:
        """Return the child-process launch contract for this backend."""

        return CollectorSandboxLaunchSpec(
            backend_name=self.name,
            execution_model=self.execution_model,
            child_module=self.child_module,
            runtime_policy_name=self.runtime_policy.name,
            os_enforced=self.os_enforced,
            child_arguments=("--runtime-policy", self.runtime_policy.name),
            environment_spec=self.child_environment_spec,
        )


PYTHON_RUNTIME_GUARDS_SANDBOX_BACKEND = CollectorSandboxBackend(
    name=DEFAULT_COLLECTOR_SANDBOX_BACKEND,
    execution_model="isolated_subprocess",
    child_module="chroniclex.collectors.isolated",
    runtime_policy=PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
    available=True,
    os_enforced=False,
)

SUPPORTED_COLLECTOR_SANDBOX_BACKENDS = {
    PYTHON_RUNTIME_GUARDS_SANDBOX_BACKEND.name: PYTHON_RUNTIME_GUARDS_SANDBOX_BACKEND,
}


def collector_sandbox_backend_for_name(name: str) -> CollectorSandboxBackend:
    """Resolve a sandbox backend name and fail closed for unknown values."""

    normalized_name = name.strip().lower()
    try:
        return SUPPORTED_COLLECTOR_SANDBOX_BACKENDS[normalized_name]
    except KeyError as exc:
        supported = ", ".join(sorted(SUPPORTED_COLLECTOR_SANDBOX_BACKENDS))
        raise ValueError(
            f"unsupported collector sandbox backend: {name!r}; supported backends: {supported}"
        ) from exc
