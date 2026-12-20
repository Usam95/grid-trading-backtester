"""Matched lossless SQLite benchmark for Testnet account observation receipts.

No venue/network is used. The raw-body control models the previous simple
append-only persistence shape; it uses the same canonical payloads, per-row
transactions, SQLite DELETE journaling and FULL synchronous durability as the
compact receipt store.
It is a control implementation, not a claim about a historical production DB.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gridlab" / "src"))

from gridlab.runtime.testnet_observation_store import SQLiteTestnetObservationStore  # noqa: E402

GRID_COUNT = 5
ASSET_COUNT = 550
RECEIPT_COUNT = 1000
NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)


def build_receipts(
    count: int = RECEIPT_COUNT, asset_count: int = ASSET_COUNT
) -> list[tuple[str, str, dict[str, Any], dict[str, Any]]]:
    """Produce realistic repeated balances with sparse economic transitions."""
    assets = [f"ASSET{i:03d}" for i in range(asset_count - 1)] + (
        ["BNB"] if asset_count else []
    )
    base = {
        "balances": [
            {
                "asset": asset,
                "free": "10.00000000" if index % 17 == 0 else "0.00000000",
                "locked": "1.00000000" if index < GRID_COUNT else "0.00000000",
            }
            for index, asset in enumerate(assets)
        ],
    }
    transitions = {
        max(1, count // 5): ("free_balance_changed", 0, "11.00000000", None),
        max(2, 2 * count // 5): ("balance_reverted", 0, "10.00000000", None),
        max(3, 3 * count // 5): ("locked_only_changed", 1, None, "2.00000000"),
        max(4, 4 * count // 5): ("fee_asset_changed", -1, "0.25000000", None),
        max(5, 9 * count // 10): ("locked_balance_reverted", 1, None, "1.00000000"),
    }
    current = json.loads(json.dumps(base))
    receipts = []
    for index in range(count):
        if index in transitions:
            _, asset_index, free_value, locked_value = transitions[index]
            target_index = asset_count - 1 if asset_index == -1 else asset_index
            row = current["balances"][target_index]
            if free_value is not None:
                row["free"] = free_value
            if locked_value is not None:
                row["locked"] = locked_value
        received_at = (
            (NOW + timedelta(seconds=index)).isoformat().replace("+00:00", "Z")
        )
        receipt_id = f"balance-{index:04d}"
        metadata = {
            "kind": "account_balance_snapshot",
            "source_channel": "recorded-testnet-rest-account-snapshot",
            "exchange_received_at": received_at,
        }
        receipts.append(
            (receipt_id, received_at, json.loads(json.dumps(current)), metadata)
        )
    return receipts


def _raw_control(
    path: Path, receipts: list[tuple[str, str, dict[str, Any], dict[str, Any]]]
) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS raw_receipts (receipt_id TEXT PRIMARY KEY, received_at TEXT NOT NULL, body TEXT NOT NULL, metadata TEXT NOT NULL)"
        )
        elapsed_ms: list[float] = []
        wal_peak = 0
        db_peak = 0
        journal_peak = 0
        for receipt_id, received_at, body, metadata in receipts:
            started = time.perf_counter()
            with connection:
                connection.execute(
                    "INSERT INTO raw_receipts VALUES (?, ?, ?, ?)",
                    (
                        receipt_id,
                        received_at,
                        json.dumps(body, separators=(",", ":"), sort_keys=True),
                        json.dumps(metadata, separators=(",", ":"), sort_keys=True),
                    ),
                )
            elapsed_ms.append((time.perf_counter() - started) * 1000)
            wal_path = Path(str(path) + "-wal")
            wal_peak = max(
                wal_peak, wal_path.stat().st_size if wal_path.exists() else 0
            )
            db_peak = max(db_peak, path.stat().st_size if path.exists() else 0)
            journal_path = Path(str(path) + "-journal")
            journal_peak = max(
                journal_peak,
                journal_path.stat().st_size if journal_path.exists() else 0,
            )
        rows = connection.execute(
            "SELECT receipt_id, received_at, body, metadata FROM raw_receipts ORDER BY receipt_id"
        ).fetchall()
    return {
        "elapsed_ms": elapsed_ms,
        "receipt_count": len(rows),
        "body_bytes": sum(len(row[2].encode("utf-8")) for row in rows),
        "metadata_bytes": sum(len(row[3].encode("utf-8")) for row in rows),
        "wal_peak_bytes": wal_peak,
        "database_peak_bytes": db_peak,
        "journal_peak_bytes": journal_peak,
        "rows": rows,
    }


def _tree_bytes(path: Path) -> int:
    return sum(file.stat().st_size for file in path.rglob("*") if file.is_file())


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    return ordered[
        min(len(ordered) - 1, int((len(ordered) - 1) * percentile + 0.999999))
    ]


def run_benchmark(
    output_dir: Path, *, count: int = RECEIPT_COUNT, asset_count: int = ASSET_COUNT
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    receipts = build_receipts(count, asset_count)
    raw_dir, compact_dir = output_dir / "raw", output_dir / "compact"
    raw_db = raw_dir / "observer.sqlite"
    compact_db = compact_dir / "observer.sqlite"
    raw = _raw_control(raw_db, receipts)
    store = SQLiteTestnetObservationStore(
        compact_db,
        account_scope_id="benchmark-account-scope",
        generation_id="benchmark-generation",
    )
    compact_ms = []
    compact_wal_peak = 0
    compact_db_peak = 0
    compact_journal_peak = 0
    for receipt_id, received_at, body, metadata in receipts:
        started = time.perf_counter()
        store.append_balance_snapshot(
            receipt_id=receipt_id,
            received_at=received_at,
            balance_body=body,
            metadata=metadata,
        )
        compact_ms.append((time.perf_counter() - started) * 1000)
        wal_path = Path(str(compact_db) + "-wal")
        compact_wal_peak = max(
            compact_wal_peak, wal_path.stat().st_size if wal_path.exists() else 0
        )
        compact_db_peak = max(
            compact_db_peak, compact_db.stat().st_size if compact_db.exists() else 0
        )
        journal_path = Path(str(compact_db) + "-journal")
        compact_journal_peak = max(
            compact_journal_peak,
            journal_path.stat().st_size if journal_path.exists() else 0,
        )
    readback = store.read_balance_snapshots()
    stats = store.stats()
    with closing(sqlite3.connect(raw_db)) as connection:
        raw_rows = connection.execute(
            "SELECT receipt_id, received_at, body, metadata FROM raw_receipts ORDER BY receipt_id"
        ).fetchall()
    expected = [
        (
            rid,
            ts,
            json.dumps(body, separators=(",", ":"), sort_keys=True),
            json.dumps(meta, separators=(",", ":"), sort_keys=True),
        )
        for rid, ts, body, meta in receipts
    ]
    actual = [
        (o.receipt_id, o.received_at, o.balance_body_json, o.metadata_json)
        for o in readback
    ]
    exact_retry = store.append_balance_snapshot(
        receipt_id=receipts[0][0],
        received_at=receipts[0][1],
        balance_body=receipts[0][2],
        metadata=receipts[0][3],
    )
    expected_conflict_rejections = 0
    try:
        store.append_balance_snapshot(
            receipt_id=receipts[0][0],
            received_at=receipts[1][1],
            balance_body=receipts[0][2],
            metadata=receipts[0][3],
        )
    except ValueError:
        expected_conflict_rejections = 1
    exact_decimal_nonnegative = all(
        Decimal(balance["free"]) >= 0 and Decimal(balance["locked"]) >= 0
        for observation in readback
        for balance in observation.balance_body["balances"]
    )
    body_ids = {
        json.dumps(body, separators=(",", ":"), sort_keys=True)
        for _, _, body, _ in receipts
    }
    sizes = {
        "raw_db": raw_db.stat().st_size,
        "raw_wal_peak": raw["wal_peak_bytes"],
        "raw_database_peak": raw["database_peak_bytes"],
        "raw_journal_peak": raw["journal_peak_bytes"],
        "compact_db": compact_db.stat().st_size,
        "compact_wal_peak": compact_wal_peak,
        "compact_database_peak": compact_db_peak,
        "compact_journal_peak": compact_journal_peak,
        "raw_tree": _tree_bytes(raw_dir),
        "compact_tree": _tree_bytes(compact_dir),
        "staging_bytes": _tree_bytes(output_dir / "staging")
        if (output_dir / "staging").exists()
        else 0,
        "spool_bytes": _tree_bytes(output_dir / "spool")
        if (output_dir / "spool").exists()
        else 0,
    }
    report = {
        "scope": "offline matched SQLite benchmark; raw-body control is a benchmark analogue, not a historical production implementation",
        "workload": {
            "receipt_count": count,
            "asset_count": asset_count,
            "grid_count": GRID_COUNT,
            "distinct_balance_bodies": len(body_ids),
            "freshness_values": count,
        },
        "raw_control": {
            "p95_append_ms": _percentile(raw["elapsed_ms"], 0.95),
            "total_seconds": sum(raw["elapsed_ms"]) / 1000,
            "receipt_count": raw["receipt_count"],
            "body_bytes": raw["body_bytes"],
            "metadata_bytes": raw["metadata_bytes"],
        },
        "compact_store": {
            "p95_append_ms": _percentile(compact_ms, 0.95),
            "total_seconds": sum(compact_ms) / 1000,
            "receipt_count": len(readback),
            "stats": asdict(stats),
        },
        "sizes": sizes,
        "integrity": {
            "readback_count_matches": len(readback) == count,
            "receipt_ids_unique": len({r.receipt_id for r in readback}) == count,
            "raw_and_compact_rows_identical": raw_rows == expected == actual,
            "exact_retry_idempotent": exact_retry.receipt_id == receipts[0][0]
            and store.stats().observation_count == count,
            "changed_receipt_rejected": expected_conflict_rejections == 1,
            "exact_decimal_nonnegative": exact_decimal_nonnegative,
            "replayed_balance_rows": count * asset_count,
            "unexpected_errors": 0,
        },
    }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, help="directory for matched benchmark artifacts"
    )
    parser.add_argument("--receipts", type=int, default=RECEIPT_COUNT)
    parser.add_argument("--assets", type=int, default=ASSET_COUNT)
    args = parser.parse_args()
    if args.output is None:
        with tempfile.TemporaryDirectory(
            prefix="testnet-observation-bench-"
        ) as temporary:
            report = run_benchmark(
                Path(temporary), count=args.receipts, asset_count=args.assets
            )
            print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(
            json.dumps(
                run_benchmark(
                    args.output, count=args.receipts, asset_count=args.assets
                ),
                indent=2,
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
