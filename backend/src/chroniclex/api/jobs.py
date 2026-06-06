"""In-process scan job tracking for local API progress reporting."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from threading import Lock
from typing import Any
from uuid import uuid4

from chroniclex.collectors.base import (
    CancellationCheck,
    CollectionCancelledError,
    CollectionProgress,
    ProgressSink,
)
from chroniclex.core.time import utc_now


class ScanJobStatus(StrEnum):
    """Lifecycle states for a local scan job."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ScanJobResult:
    """Collector aggregate returned by a completed scan job."""

    collectors: tuple[str, ...]
    events_collected: int
    warnings: tuple[str, ...]
    stats: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ScanJobSnapshot:
    """Immutable view of a scan job for API serialization."""

    id: str
    status: ScanJobStatus
    roots: tuple[str, ...]
    max_depth: int
    include_development_sources: bool
    started_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    current_collector: str | None
    stage: str
    current_path: str | None
    visited_paths: int
    events_collected: int
    collectors: tuple[str, ...]
    warnings: tuple[str, ...]
    stats: dict[str, Any]
    error: str | None


@dataclass(slots=True)
class _ScanJobRecord:
    id: str
    roots: tuple[str, ...]
    max_depth: int
    include_development_sources: bool
    status: ScanJobStatus = ScanJobStatus.QUEUED
    started_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    finished_at: datetime | None = None
    current_collector: str | None = None
    stage: str = "queued"
    current_path: str | None = None
    progress_by_collector: dict[str, CollectionProgress] = field(default_factory=dict)
    result: ScanJobResult | None = None
    error: str | None = None
    cancel_requested: bool = False


ScanJobWorker = Callable[[ProgressSink, CancellationCheck], ScanJobResult]


class ScanJobManager:
    """Run local scan jobs in a bounded background executor and expose snapshots."""

    def __init__(self, *, max_workers: int = 1) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="chroniclex-scan",
        )
        self._jobs: dict[str, _ScanJobRecord] = {}
        self._lock = Lock()

    def submit(
        self,
        *,
        roots: tuple[str, ...],
        max_depth: int,
        include_development_sources: bool,
        worker: ScanJobWorker,
    ) -> ScanJobSnapshot:
        job = _ScanJobRecord(
            id=str(uuid4()),
            roots=roots,
            max_depth=max_depth,
            include_development_sources=include_development_sources,
        )
        with self._lock:
            self._jobs[job.id] = job
        self._executor.submit(self._run_job, job.id, worker)
        return self.snapshot(job.id)

    def cancel(self, job_id: str) -> ScanJobSnapshot:
        with self._lock:
            job = self._jobs[job_id]
            if job.status in {
                ScanJobStatus.SUCCEEDED,
                ScanJobStatus.FAILED,
                ScanJobStatus.CANCELLED,
            }:
                return self._snapshot_locked(job)

            job.cancel_requested = True
            job.updated_at = utc_now()
            if job.status == ScanJobStatus.QUEUED:
                self._mark_cancelled_locked(job)
            else:
                job.stage = "cancelling"
            return self._snapshot_locked(job)

    def snapshot(self, job_id: str) -> ScanJobSnapshot:
        with self._lock:
            job = self._jobs[job_id]
            return self._snapshot_locked(job)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _run_job(self, job_id: str, worker: ScanJobWorker) -> None:
        if not self._mark_running(job_id):
            return
        try:
            result = worker(
                lambda progress: self._update_progress(job_id, progress),
                lambda: self.cancel_requested(job_id),
            )
        except CollectionCancelledError:
            self._mark_cancelled(job_id)
            return
        except Exception as exc:
            self._mark_failed(job_id, str(exc))
            return
        if self.cancel_requested(job_id):
            self._mark_cancelled(job_id)
            return
        self._mark_succeeded(job_id, result)

    def cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            return self._jobs[job_id].cancel_requested

    def _mark_running(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs[job_id]
            if job.cancel_requested or job.status == ScanJobStatus.CANCELLED:
                self._mark_cancelled_locked(job)
                return False
            job.status = ScanJobStatus.RUNNING
            job.stage = "running"
            job.updated_at = utc_now()
            return True

    def _update_progress(self, job_id: str, progress: CollectionProgress) -> None:
        with self._lock:
            job = self._jobs[job_id]
            job.current_collector = progress.collector_name
            job.stage = progress.stage
            job.current_path = progress.current_path
            job.progress_by_collector[progress.collector_name] = progress
            job.updated_at = utc_now()

    def _mark_succeeded(self, job_id: str, result: ScanJobResult) -> None:
        with self._lock:
            job = self._jobs[job_id]
            now = utc_now()
            job.status = ScanJobStatus.SUCCEEDED
            job.stage = "completed"
            job.current_path = None
            job.result = result
            job.updated_at = now
            job.finished_at = now

    def _mark_failed(self, job_id: str, error: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            now = utc_now()
            job.status = ScanJobStatus.FAILED
            job.stage = "failed"
            job.error = error
            job.updated_at = now
            job.finished_at = now

    def _mark_cancelled(self, job_id: str) -> None:
        with self._lock:
            self._mark_cancelled_locked(self._jobs[job_id])

    def _mark_cancelled_locked(self, job: _ScanJobRecord) -> None:
        now = utc_now()
        job.status = ScanJobStatus.CANCELLED
        job.stage = "cancelled"
        job.current_path = None
        job.updated_at = now
        job.finished_at = now

    def _snapshot_locked(self, job: _ScanJobRecord) -> ScanJobSnapshot:
        result = job.result
        if result is None:
            collectors = tuple(job.progress_by_collector)
            events_collected = sum(
                progress.events for progress in job.progress_by_collector.values()
            )
            warnings: tuple[str, ...] = ()
            stats: dict[str, Any] = {}
        else:
            collectors = result.collectors
            events_collected = result.events_collected
            warnings = result.warnings
            stats = result.stats

        return ScanJobSnapshot(
            id=job.id,
            status=job.status,
            roots=job.roots,
            max_depth=job.max_depth,
            include_development_sources=job.include_development_sources,
            started_at=job.started_at,
            updated_at=job.updated_at,
            finished_at=job.finished_at,
            current_collector=job.current_collector,
            stage=job.stage,
            current_path=job.current_path,
            visited_paths=sum(
                progress.visited for progress in job.progress_by_collector.values()
            ),
            events_collected=events_collected,
            collectors=collectors,
            warnings=warnings,
            stats=stats,
            error=job.error,
        )
