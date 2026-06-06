from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from time import perf_counter

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = REPO_ROOT / "backend" / "src"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from chroniclex.collectors import (  # noqa: E402
    CollectionContext,
    DevelopmentSourceCollector,
    FileSystemCollector,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Chronicle X collectors")
    parser.add_argument("--root", action="append", default=None, help="Root path to scan")
    parser.add_argument("--max-depth", type=int, default=4)
    parser.add_argument(
        "--collector",
        choices=("filesystem", "development_sources"),
        default="filesystem",
    )
    args = parser.parse_args()

    collector = (
        FileSystemCollector()
        if args.collector == "filesystem"
        else DevelopmentSourceCollector()
    )
    context = CollectionContext(
        roots=tuple(Path(root) for root in (args.root or ["."])),
        max_depth=args.max_depth,
    )

    started = perf_counter()
    result = collector.collect(context)
    elapsed_seconds = perf_counter() - started
    events_per_second = (
        result.event_count / elapsed_seconds if elapsed_seconds else result.event_count
    )

    print(
        json.dumps(
            {
                "collector": result.collector_name,
                "roots": [str(root) for root in context.roots],
                "events": result.event_count,
                "warnings": len(result.warnings),
                "elapsed_seconds": round(elapsed_seconds, 6),
                "events_per_second": round(events_per_second, 2),
                "stats": result.stats,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
