# Benchmarks

Chronicle X collectors must remain responsive on large personal archives. Benchmarks are repeatable scripts that run against synthetic or caller-provided directories and report structured metrics.

## Filesystem collector benchmark

```powershell
python benchmarks/bench_collectors.py --root . --max-depth 4
```

The benchmark reports:

- collector name,
- roots scanned,
- event count,
- warning count,
- elapsed seconds,
- events per second.

## Interpreting results

Metadata-only filesystem scans should scale linearly with file count. If event throughput regresses, inspect:

- excessive `Path.resolve()` calls,
- repeated stat calls,
- hidden directory traversal,
- symlink traversal,
- JSON serialization in hot loops,
- UI polling frequency during collection.

## Benchmark policy

Every collector that reads local artifacts should include:

- a synthetic fixture benchmark,
- a real-directory benchmark mode,
- warnings count,
- event throughput,
- memory profile once large-directory tests are added.

