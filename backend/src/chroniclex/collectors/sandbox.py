"""Collector sandbox backend selection and catalog diagnostics.

The current trusted-plugin executor is intentionally a guarded Python subprocess rather than an
OS/container sandbox. This module gives the registry one place to decide whether the selected
backend can satisfy a caller's sandbox requirements, and one catalog contract for reporting that
decision through API, CLI, and UI surfaces.
"""

from __future__ import annotations

from dataclasses import dataclass

from chroniclex.collectors.runtime_policy import (
    PYTHON_GUARDED_PLUGIN_RUNTIME_POLICY,
    CollectorRuntimePolicy,
)

DEFAULT_COLLECTOR_SANDBOX_BACKEND = "python_runtime_guards"


@dataclass(frozen=True, slots=True)
class CollectorSandboxLaunchSpec:
    """Subprocess launch contract produced by a collector sandbox backend."""

    backend_name: str
    execution_model: str
    runtime_policy_name: str
    os_enforced: bool
    child_arguments: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CollectorSandboxBackend:
    """Runtime backend selected for trusted collector plugin execution."""

    name: str
    execution_model: str
    runtime_policy: CollectorRuntimePolicy
    available: bool
    os_enforced: bool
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

    def validate_requirements(self, *, require_os_sandbox: bool) -> str | None:
        """Return a fail-closed reason when this backend cannot satisfy requirements."""

        if not self.available:
            return (
                self.unavailable_reason
                or f"collector sandbox backend is unavailable: {self.name}"
            )
        if require_os_sandbox and not self.os_enforced:
            return (
                "collector plugin requires OS/container sandbox, but selected backend "
                f"{self.name!r} is Python runtime guards only"
            )
        return None

    def to_catalog_fields(self, *, require_os_sandbox: bool) -> dict[str, bool | str | None]:
        """Return stable catalog diagnostics for API, CLI, and UI surfaces."""

        return {
            "sandbox_backend": self.name,
            "sandbox_backend_available": self.available,
            "sandbox_backend_os_enforced": self.os_enforced,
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
            runtime_policy_name=self.runtime_policy.name,
            os_enforced=self.os_enforced,
            child_arguments=("--runtime-policy", self.runtime_policy.name),
        )


PYTHON_RUNTIME_GUARDS_SANDBOX_BACKEND = CollectorSandboxBackend(
    name=DEFAULT_COLLECTOR_SANDBOX_BACKEND,
    execution_model="isolated_subprocess",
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
