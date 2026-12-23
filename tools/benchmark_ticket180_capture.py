"""Bounded offline gzip writer benchmark using a public capture fixture."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import tempfile
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from gridlab.runtime.hourly_capture import HourlyCapture, verified_lines

MAX_RECORDS = 512
MAX_FIXTURE_BYTES = 2 * 1024 * 1024
MAX_LINE_BYTES = 256 * 1024


def load_public_fixture(path: Path) -> list[bytes]:
    records = []
    size = 0
    with path.open("rb") as source:
        while len(records) < MAX_RECORDS:
            line = source.readline(MAX_LINE_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                raise ValueError("fixture record exceeds bounded JSONL framing")
            size += len(line)
            if size > MAX_FIXTURE_BYTES:
                break
            row = json.loads(line)
            if row.get("kind") == "public_market":
                records.append(line)
    if not records:
        raise ValueError("fixture contains no public market records")
    return records


def percentile(values: list[float], fraction: float) -> float:
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)]


def run_case(records: list[bytes], writers: int, root: Path) -> dict:
    barrier = threading.Barrier(writers + 1)
    timestamp = datetime(2026, 12, 22, 19, tzinfo=timezone.utc)
    release = [0]

    def write(index: int) -> list[float]:
        lag = []
        with HourlyCapture(root / str(index)) as capture:
            barrier.wait(timeout=30)
            for record in records:
                capture.write(record, at=timestamp)
                lag.append((time.perf_counter_ns() - release[0]) / 1_000_000)
        return lag

    tracemalloc.start()
    cpu_start = time.process_time()
    try:
        with ThreadPoolExecutor(max_workers=writers) as pool:
            futures = [pool.submit(write, i) for i in range(writers)]
            release[0] = time.perf_counter_ns()
            barrier.wait(timeout=30)
            lags = [lag for future in futures for lag in future.result(timeout=60)]
        elapsed = (time.perf_counter_ns() - release[0]) / 1_000_000_000
        cpu = time.process_time() - cpu_start
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    compressed = 0
    disk = 0
    for i in range(writers):
        directory = root / str(i)
        if list(verified_lines(directory)) != records:
            raise RuntimeError("reconstructed fixture differs from source bytes")
        compressed += sum(path.stat().st_size for path in directory.glob("*.jsonl.gz"))
        disk += sum(path.stat().st_size for path in directory.iterdir() if path.is_file())
    raw = sum(map(len, records)) * writers
    return {
        "writers": writers, "records": len(lags), "raw_bytes": raw, "gzip_bytes": compressed,
        "sealed_disk_bytes": disk, "elapsed_seconds": round(elapsed, 4),
        "records_per_second": round(len(lags) / elapsed, 1), "cpu_seconds": round(cpu, 4),
        "peak_traced_python_bytes": peak,
        "burst_completion_lag_ms": {f"p{int(p * 100)}": round(percentile(lags, p), 3) for p in (0.5, 0.95, 0.99)},
        "verified_exact": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    records = load_public_fixture(args.fixture)
    with tempfile.TemporaryDirectory(prefix="ticket180-burst-") as temporary:
        results = []
        for writers in (1, 2, 5):
            root = Path(temporary) / str(writers)
            root.mkdir()
            results.append(run_case(records, writers, root))
    print(json.dumps({"fixture_sha256": hashlib.sha256(b"".join(records)).hexdigest(),
                      "results": results}, indent=2))


if __name__ == "__main__":
    main()
