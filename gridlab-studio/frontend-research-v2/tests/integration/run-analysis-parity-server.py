"""Serve the real Studio API over an isolated synthetic Parquet archive."""
from __future__ import annotations

import argparse
import atexit
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

import pandas as pd

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab-studio")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    temp_root = Path(tempfile.gettempdir()).resolve()
    data_dir = Path(tempfile.mkdtemp(prefix="ticket61-analysis-parity-", dir=temp_root)).resolve()
    if data_dir.parent != temp_root or not data_dir.name.startswith("ticket61-analysis-parity-"):
        raise RuntimeError("Unexpected temporary analysis fixture directory")
    atexit.register(shutil.rmtree, data_dir, ignore_errors=True)
    archive = data_dir / "archive"
    archive.mkdir()
    os.environ["GRIDLAB_STUDIO_DATABASE"] = str(data_dir / "studio.sqlite3")
    os.environ["GRIDLAB_HOLDOUT_DATABASE"] = str(data_dir / "holdout.sqlite3")
    os.environ["GRIDLAB_STUDIO_PRODUCTION_ARCHIVE"] = str(archive)

    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(minutes=30)
    times = pd.date_range(start, end, freq="1min", inclusive="left")
    closes = [100.0 + i * 0.1 + (i % 4) * 0.03 for i in range(len(times))]
    frame = pd.DataFrame({
        "open_time": times,
        "open": closes,
        "high": [value + 0.2 for value in closes],
        "low": [value - 0.2 for value in closes],
        "close": closes,
        "volume": [1.0 + i / 100 for i in range(len(times))],
    })
    partition_path = archive / "BTCEUR" / "2025-01.parquet"
    partition_path.parent.mkdir()
    frame.to_parquet(partition_path, index=False)
    coverage = {"start": start.isoformat(), "end": end.isoformat()}
    partition = {
        "month": "2025-01", "interval": "1m", "partition_id": "ticket61-analysis-partition-v1",
        "path": str(partition_path.relative_to(archive)), "coverage_start": start.isoformat(),
        "coverage_end": end.isoformat(), "active": True, "verification_status": "verified",
        "quality": {"rows": len(frame), "gaps": 0, "duplicates": 0, "out_of_order": 0, "invalid_records": 0},
    }
    index = {
        "archive_id": "ticket61-analysis-fixture", "retrieved_at": end.isoformat(), "status": "ready",
        "sources": [], "preview": {"pending_partitions": 0}, "blocking_reasons": [],
        "datasets": [{
            "symbol": "BTCEUR", "dataset_id": "ticket61-analysis-dataset-v1", "quote_asset": "EUR",
            "coverage": {"first_date": start.date().isoformat(), "last_date": start.date().isoformat(),
                         "intervals": ["1m"], "known_gap_dates": [], "evidence_urls": []},
            "analysis_ranges": [coverage], "verified_ranges": [coverage], "total_rows": len(frame),
            "stored_bytes": partition_path.stat().st_size, "estimated_download_bytes": 0,
            "estimated_additional_storage_bytes": 0, "partition_identities": [partition["partition_id"]],
            "pending_partition_months": [], "partitions": [partition],
        }],
    }
    (archive / "index.json").write_text(json.dumps(index), encoding="utf-8")

    import uvicorn
    from backend.app import app
    uvicorn.run(app, host="127.0.0.1", port=args.port, lifespan="off")


if __name__ == "__main__":
    main()
