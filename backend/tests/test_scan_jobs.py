from __future__ import annotations

from threading import Event
from time import sleep

from chroniclex.api.jobs import ScanJobManager, ScanJobStatus
from chroniclex.collectors import CollectionCancelledError, CollectionProgress


def test_scan_job_manager_cancels_running_job_cooperatively() -> None:
    manager = ScanJobManager(max_workers=1)
    started = Event()

    def worker(progress_sink, cancellation_check):
        started.set()
        progress_sink(
            CollectionProgress(
                collector_name="filesystem",
                stage="walking",
                visited=1,
                events=0,
            )
        )
        while not cancellation_check():
            sleep(0.01)
        raise CollectionCancelledError("cancelled by test")

    try:
        submitted = manager.submit(
            roots=("E:\\example",),
            max_depth=1,
            include_development_sources=False,
            worker=worker,
        )
        assert started.wait(timeout=2)

        manager.cancel(submitted.id)

        for _ in range(100):
            snapshot = manager.snapshot(submitted.id)
            if snapshot.status == ScanJobStatus.CANCELLED:
                break
            sleep(0.01)

        assert snapshot.status == ScanJobStatus.CANCELLED
        assert snapshot.stage == "cancelled"
        assert snapshot.visited_paths == 1
    finally:
        manager.shutdown()
