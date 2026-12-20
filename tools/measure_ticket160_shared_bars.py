"""Run Ticket 160's bounded, offline artifact-family storage evaluation."""

from __future__ import annotations

import copy
import argparse
import hashlib
import json
import statistics
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
STUDIO_ROOT = ROOT / "gridlab-studio"
TEST_ROOT = STUDIO_ROOT / "tests"
for path in (ROOT / "gridlab" / "src", STUDIO_ROOT, TEST_ROOT):
    sys.path.insert(0, str(path))

from backend import studio_runs as studio_runs_module  # noqa: E402
from backend.gridlab_runs import _range_identity  # noqa: E402
from backend.research_artifacts import (  # noqa: E402
    build_artifact_record,
    canonical_json,
    partition_payloads,
)
from backend.research_grid_trade_evidence import build_grid_trade_evidence  # noqa: E402
from backend.research_shared_market_bars import (  # noqa: E402
    prepare_shared_market_artifact_record,
)
from backend.studio_runs import SqliteStudioRunStore  # noqa: E402
from test_ticket57_results_workspace import (  # noqa: E402
    _completed_trial,
    _project,
)
from test_ticket58_grid_trade_evidence import _source  # noqa: E402
from test_ticket73_trial_artifacts import _artifact_job  # noqa: E402


TRIAL_COUNT = 16
ENCODING_REPEATS = 3
REPORT_PATH = ROOT / "analysis-reports" / "ticket-160-shared-bars-size-evaluation.md"


def _family(manifest_path: Path) -> tuple[Any, Any, list[Any], dict[str, Any]]:
    from gridlab.data.binance_archive import load_manifested_candles
    from gridlab.config.config import BacktestConfig
    from gridlab.config.models import FeeConfig, FillConfig, SlippageConfig
    from gridlab.core.enums import FillMode
    from gridlab.data.source import InMemoryDataSource
    from gridlab.engine.engine import BacktestEngine
    from gridlab.strategy.grid import GridStrategy
    from gridlab.strategy.policies.range import StaticRange
    from gridlab.strategy.policies.sizing import FixedBaseSizing
    from gridlab.strategy.policies.spacing import ArithmeticSpacing

    candles = load_manifested_candles(manifest_path)
    if not candles:
        raise RuntimeError("verified manifest contains no candles")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    dataset_identity = manifest["dataset_id"]
    bar_count = len(candles)
    closes = [candle.close for candle in candles]
    market_bars = [
        {
            "bar_index": candle.index,
            "timestamp": candle.timestamp.isoformat(),
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "volume": candle.volume,
        }
        for candle in candles
    ]
    market_digest = hashlib.sha256(canonical_json(market_bars)).hexdigest()
    range_identity = _range_identity(
        dataset_identity,
        datetime.fromisoformat(manifest["identity"]["start"]),
        datetime.fromisoformat(manifest["identity"]["end"]),
    )
    if (
        range_identity
        != "0dae451062e9076774d740defda83953e602f8713df23198f03431b9eba51eb7"
    ):
        raise RuntimeError(
            "canonical range identity does not match Ticket 156 evidence"
        )
    lower = min(closes) * 0.9
    upper = max(closes) * 1.1

    project = _project("project-ticket160-storage")
    source_job = _artifact_job(project.id, "ticket160-storage-family")
    trials = []
    for ordinal in range(TRIAL_COUNT):
        execution = BacktestEngine(
            BacktestConfig(
                symbol="BTCEUR",
                base_asset="BTC",
                quote_currency="EUR",
                initial_cash=1000.0,
                fees=FeeConfig(0.001, 0.001),
                slippage=SlippageConfig(0.0, 0.0),
                fill=FillConfig(mode=FillMode.CONSERVATIVE),
            )
        ).run(
            InMemoryDataSource(symbol="BTCEUR", _candles=candles),
            GridStrategy(
                range_policy=StaticRange(lower, upper),
                spacing_policy=ArithmeticSpacing(),
                sizing_policy=FixedBaseSizing(1.0),
                levels=4 + ordinal,
                direction="long",
            ),
        )
        trial_source = replace(
            _source(execution, candles),
            dataset_identity=dataset_identity,
            range_identity=range_identity,
            execution_identity=f"execution:ticket160:{ordinal}",
        )
        evidence = build_grid_trade_evidence(trial_source)
        if evidence.status != "computed" or evidence.exact_source.status != "computed":
            raise RuntimeError(f"trial {ordinal} did not produce exact grid evidence")
        trial = _completed_trial(ordinal)
        result = copy.deepcopy(trial.result)
        result["grid_trade_evidence"] = evidence.model_dump(mode="json")
        result["provenance"]["execution_identity"] = trial_source.execution_identity
        result["provenance"]["dataset_identity"] = dataset_identity
        result["provenance"]["range_identity"] = range_identity
        result["dataset"]["snapshot"]["dataset_identity"] = dataset_identity
        result["dataset"]["snapshot"]["range_identity"] = range_identity
        result["dataset"]["selection"]["dataset"]["dataset_id"] = dataset_identity
        result["engine"].update(
            {
                "bars": bar_count,
                "price_curve": [bar["close"] for bar in market_bars],
                "equity_curve": list(trial_source.equity),
                "final_equity": float(trial_source.equity[-1]),
            }
        )
        trials.append(trial.model_copy(update={"result": result, "result_id": None}))

    job = source_job.model_copy(
        update={
            "trials": trials,
            "identity": source_job.identity.model_copy(
                update={"dataset": dataset_identity, "range": range_identity}
            ),
            "preview": source_job.preview.model_copy(
                update={
                    "dataset_identity": dataset_identity,
                    "range_identity": range_identity,
                    "generated_trial_count": TRIAL_COUNT,
                }
            ),
            "planned_trials": TRIAL_COUNT,
            "attempted_trials": TRIAL_COUNT,
            "completed_trials": TRIAL_COUNT,
            "failed_trials": 0,
            "invalid_trials": 0,
            "duplicate_trials": 0,
            "rejected_trials": 0,
        }
    )
    fixture = {
        "bar_count": bar_count,
        "trial_count": TRIAL_COUNT,
        "dataset_identity": dataset_identity,
        "range_identity": range_identity,
        "market_ohlcv_sha256": market_digest,
        "canonical_ohlcv_content_bytes_per_trial": len(canonical_json(market_bars)),
        "duplicated_ohlcv_logical_bytes_for_16_trials": 15
        * len(canonical_json(market_bars)),
        "market_rows_shared_across_trials": True,
        "trial_equity_variation": "canonical engine outputs from distinct grid levels 4 through 19",
        "provenance": "checksum-verified manifested OHLCV; 16 canonical engine replays with distinct grid levels",
        "trial_execution": "16 genuine canonical engine replays; grid levels 4 through 19",
    }
    return project, job, trials, fixture


def _encoding_times(job: Any, trials: list[Any]) -> dict[str, Any]:
    original_prepare = studio_runs_module.prepare_shared_market_artifact_record
    baseline_samples: list[float] = []
    shared_samples: list[float] = []
    try:
        for _ in range(ENCODING_REPEATS):
            started = time.perf_counter()
            for trial in trials:
                build_artifact_record(job, trial, trial.result)
            baseline_samples.append(time.perf_counter() - started)

            started = time.perf_counter()
            for trial in trials:
                record = build_artifact_record(job, trial, trial.result)
                prepare_shared_market_artifact_record(
                    record,
                    dataset_identity=job.identity.dataset,
                    range_identity=job.identity.range,
                )
            shared_samples.append(time.perf_counter() - started)
    finally:
        studio_runs_module.prepare_shared_market_artifact_record = original_prepare
    return {
        "repeats": ENCODING_REPEATS,
        "baseline_seconds": [round(value, 6) for value in baseline_samples],
        "baseline_median_seconds": round(statistics.median(baseline_samples), 6),
        "shared_seconds": [round(value, 6) for value in shared_samples],
        "shared_median_seconds": round(statistics.median(shared_samples), 6),
    }


def _run_store(
    path: Path,
    project: Any,
    job: Any,
    trials: list[Any],
    *,
    shared: bool,
) -> dict[str, Any]:
    original_prepare = studio_runs_module.prepare_shared_market_artifact_record
    if not shared:
        studio_runs_module.prepare_shared_market_artifact_record = (
            lambda record, **_kwargs: record
        )
    try:
        with SqliteStudioRunStore(path) as store:
            store.save_project(project)
            store.save_research_search_job(job)
            sizes = cast(
                dict[str, Any], store.measure_research_trial_artifact_storage(job.id)
            )
            per_trial_column = (
                "studio_research_trial_artifact_shared_chunks"
                if shared
                else "studio_research_trial_artifact_exact_chunks"
            )
            per_trial_payloads = [
                int(row[0])
                for row in store._connection.execute(
                    "SELECT (SELECT COALESCE(SUM(length(s.payload_blob)), 0) "
                    "FROM studio_research_trial_artifact_sections s WHERE s.artifact_id = b.artifact_id) "
                    f"+ (SELECT COALESCE(SUM(length(c.payload_blob)), 0) FROM {per_trial_column} c "
                    "WHERE c.artifact_id = b.artifact_id) "
                    "FROM studio_research_trial_artifact_bindings b WHERE b.job_id = ? "
                    "ORDER BY b.trial_ordinal",
                    (job.id,),
                ).fetchall()
            ]
            persisted = store.get_research_search_job(job.id)
            if persisted is None:
                raise RuntimeError("stored measurement job could not be read")
            if len(persisted.trials) != TRIAL_COUNT:
                raise RuntimeError("stored measurement trial count changed")
            for expected, actual in zip(trials, persisted.trials, strict=True):
                exact = store.get_research_search_trial_artifact(
                    project.id,
                    job.id,
                    actual.ordinal,
                    "grid_and_trades",
                    expected_result_id=actual.result_id,
                )
                expected_payload = partition_payloads(expected.result)[
                    "grid_and_trades"
                ]
                actual_payload = exact["payload"]
                for key, value in expected_payload.items():
                    if (
                        key not in {"exact_bars", "exact_source"}
                        and actual_payload[key] != value
                    ):
                        raise RuntimeError(
                            f"normalized exact-bar section changed for trial {actual.ordinal}:{key}"
                        )
                bars = store.get_research_search_trial_exact_bar_range(
                    project.id,
                    job.id,
                    actual.ordinal,
                    expected_result_id=cast(str, actual.result_id),
                    expected_artifact_id=cast(str, actual.artifact_id),
                    expected_artifact_digest=cast(str, actual.artifact_digest),
                    exact_source=actual_payload["exact_source"],
                    identity=actual_payload["identity"],
                    start_bar_index=0,
                    end_bar_index=len(expected_payload["exact_bars"]) - 1,
                )
                if bars != expected_payload["exact_bars"]:
                    raise RuntimeError(
                        f"exact bar expansion changed for trial {actual.ordinal}"
                    )
                performance = store.get_research_search_trial_artifact(
                    project.id,
                    job.id,
                    actual.ordinal,
                    "performance",
                    expected_result_id=actual.result_id,
                )["payload"]["engine"]
                if (
                    performance.get("price_curve")
                    != expected.result["engine"]["price_curve"]
                ):
                    raise RuntimeError(
                        f"performance price curve changed for trial {actual.ordinal}"
                    )
        return {
            "payload_bytes": int(sizes["detailed_artifact_bytes"]),
            "section_bytes": int(sizes["detailed_artifact_bytes"])
            - int(sizes["exact_bar_chunk_bytes"]),
            "exact_bar_chunk_bytes": int(sizes["exact_bar_chunk_bytes"]),
            "shared_market_bar_chunk_bytes": int(
                sizes["shared_market_bar_chunk_bytes"]
            ),
            "shared_trial_value_chunk_bytes": int(
                sizes["shared_trial_value_chunk_bytes"]
            ),
            "inline_exact_bar_chunk_bytes": int(sizes["inline_exact_bar_chunk_bytes"]),
            "index_bytes": int(sizes["index_bytes"]),
            "result_ids": [trial.result_id for trial in persisted.trials],
            "artifact_ids": [trial.artifact_id for trial in persisted.trials],
            "database_file_bytes": path.stat().st_size,
            "expanded_trial_count": TRIAL_COUNT,
            "per_trial_retained_payload_bytes": {
                "min": min(per_trial_payloads),
                "median": statistics.median(per_trial_payloads),
                "max": max(per_trial_payloads),
            },
        }
    finally:
        studio_runs_module.prepare_shared_market_artifact_record = original_prepare


def _markdown(
    *,
    fixture: dict[str, Any],
    baseline: dict[str, Any],
    shared: dict[str, Any],
    encoding: dict[str, Any],
) -> str:
    payload_savings = baseline["payload_bytes"] - shared["payload_bytes"]
    payload_percent = 100.0 * payload_savings / baseline["payload_bytes"]
    database_change = shared["database_file_bytes"] - baseline["database_file_bytes"]
    database_percent = 100.0 * database_change / baseline["database_file_bytes"]
    identities_match = (
        baseline["result_ids"] == shared["result_ids"]
        and baseline["artifact_ids"] == shared["artifact_ids"]
    )
    timings = (
        f"baseline median `{encoding['baseline_median_seconds']:.6f}s`; "
        f"shared median `{encoding['shared_median_seconds']:.6f}s`"
    )
    return f"""# Ticket 160 — Shared market bars size evaluation

Measured: `{datetime.now(timezone.utc).isoformat()}`

## Decision

The bounded format prototype retained **{baseline["payload_bytes"]:,} payload bytes** in the inline representation and **{shared["payload_bytes"]:,} bytes** with versioned shared market chunks, a reduction of **{payload_savings:,} bytes ({payload_percent:.2f}%)**. SQLite database files were {baseline["database_file_bytes"]:,} and {shared["database_file_bytes"]:,} bytes respectively (change {database_change:+,} bytes, {database_percent:+.2f}%). These figures compare this prototype's serialized artifacts; they are not representative production Search artifact-family totals.

## Input and limits

- Input: {fixture["provenance"]}; {fixture["bar_count"]} verified manifested OHLCV bars and {fixture["trial_count"]} trial artifacts.
- Dataset identity: `{fixture["dataset_identity"]}`.
- Range identity: `{fixture["range_identity"]}`.
- OHLCV content SHA-256: `{fixture["market_ohlcv_sha256"]}`.
- Canonical raw OHLCV content: {fixture["canonical_ohlcv_content_bytes_per_trial"]:,} bytes per artifact; 15 duplicate copies represent {fixture["duplicated_ohlcv_logical_bytes_for_16_trials"]:,} logical bytes in a 16-trial inline family.
- Every artifact was written through `SqliteStudioRunStore`; the bounded exact-bar reader expanded all {shared["expanded_trial_count"]} trials and each expanded bar list exactly matched the input evidence. The returned performance close curve also matched each trial's declared series.
- Stored result IDs: baseline and shared identities matched: `{identities_match}`.
- Market bars, equity curves, and grid evidence come from 16 canonical engine replays with distinct grid levels over the same manifested range. The surrounding `_completed_trial()` schema fixtures retain fixture-derived parameters, configuration identities, and some summary sections that do not describe those configurations. Treat byte totals strictly as a bounded format prototype, not representative production Search artifact-family totals. This does not measure economics across regimes, profitability, strict replay readiness, capacity, or trading authority.

## Retained bytes

| Storage measure | Existing inline chunks | Shared market chunks |
|---|---:|---:|
| Compressed sections | {baseline["section_bytes"]:,} | {shared["section_bytes"]:,} |
| Exact-bar payloads | {baseline["exact_bar_chunk_bytes"]:,} | {shared["exact_bar_chunk_bytes"]:,} |
| Shared OHLCV chunk | 0 | {shared["shared_market_bar_chunk_bytes"]:,} |
| Per-trial equity/anchor chunks | 0 | {shared["shared_trial_value_chunk_bytes"]:,} |
| Total retained payload bytes | {baseline["payload_bytes"]:,} | {shared["payload_bytes"]:,} |
| SQLite database file | {baseline["database_file_bytes"]:,} | {shared["database_file_bytes"]:,} |

Per-trial retained bytes, excluding the one family-level shared OHLCV chunk: inline section/exact-bar payload min/median/max `{baseline["per_trial_retained_payload_bytes"]["min"]:,}` / `{baseline["per_trial_retained_payload_bytes"]["median"]:,.1f}` / `{baseline["per_trial_retained_payload_bytes"]["max"]:,}`; shared section/trial-value payload min/median/max `{shared["per_trial_retained_payload_bytes"]["min"]:,}` / `{shared["per_trial_retained_payload_bytes"]["median"]:,.1f}` / `{shared["per_trial_retained_payload_bytes"]["max"]:,}`. The shared OHLCV payload is counted once at family level ({shared["shared_market_bar_chunk_bytes"]:,} bytes).

The shared representation stored one OHLCV chunk for all 16 artifacts and one trial-value chunk per artifact. V2 also replaces the repeated close-only performance series with an identity-bound reference to the shared OHLCV chunks. Result IDs and artifact IDs remained unchanged; v2 section manifests are versioned and differ by design.

## Encoding and verification

Encoding plus hashing for one full 16-artifact family, measured over {encoding["repeats"]} repetitions: {timings}. Samples: baseline `{encoding["baseline_seconds"]}`; shared `{encoding["shared_seconds"]}`. The timing samples are noisy and do not demonstrate an encoding-speed improvement.

Exact result-ID equality: `{identities_match}`. Exact-bar expansions: `{shared["expanded_trial_count"]}/{shared["expanded_trial_count"]}`. Corruption and legacy-reader behavior are covered by `gridlab-studio/tests/test_ticket160_shared_market_bars.py`.

## Reproduction

Run from the repository root with the repository Python environment:

```powershell
.\\.venv\\Scripts\\python.exe tools\\measure_ticket160_shared_bars.py --manifest <path-to-verified-manifest.json>
```

The evaluator compares separate temporary SQLite databases, first with the v1 inline writer and then with the v2 writer. It runs no Search service, production archive scan, network acquisition, or economic gate.
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--manifest", required=True, type=Path, help="verified dataset manifest.json"
    )
    args = parser.parse_args()
    project, job, trials, fixture = _family(args.manifest)
    encoding = _encoding_times(job, trials)
    with tempfile.TemporaryDirectory(prefix="ticket160-shared-bars-") as temp_dir:
        temp_root = Path(temp_dir)
        baseline = _run_store(
            temp_root / "baseline.sqlite3", project, job, trials, shared=False
        )
        shared = _run_store(
            temp_root / "shared.sqlite3", project, job, trials, shared=True
        )
    report = _markdown(
        fixture=fixture,
        baseline=baseline,
        shared=shared,
        encoding=encoding,
    )
    compact_storage_fields = (
        "payload_bytes",
        "section_bytes",
        "exact_bar_chunk_bytes",
        "shared_market_bar_chunk_bytes",
        "shared_trial_value_chunk_bytes",
        "inline_exact_bar_chunk_bytes",
        "database_file_bytes",
        "expanded_trial_count",
        "per_trial_retained_payload_bytes",
    )
    output = {
        "dataset_identity": fixture["dataset_identity"],
        "bar_count": fixture["bar_count"],
        "range_identity": fixture["range_identity"],
        "market_ohlcv_sha256": fixture["market_ohlcv_sha256"],
        "canonical_ohlcv_content_bytes_per_trial": fixture[
            "canonical_ohlcv_content_bytes_per_trial"
        ],
        "duplicated_ohlcv_logical_bytes_for_16_trials": fixture[
            "duplicated_ohlcv_logical_bytes_for_16_trials"
        ],
        "baseline": {key: baseline[key] for key in compact_storage_fields},
        "shared": {key: shared[key] for key in compact_storage_fields},
        "payload_savings_bytes": baseline["payload_bytes"] - shared["payload_bytes"],
        "payload_savings_percent": round(
            100
            * (baseline["payload_bytes"] - shared["payload_bytes"])
            / baseline["payload_bytes"],
            4,
        ),
        "database_change_bytes": shared["database_file_bytes"]
        - baseline["database_file_bytes"],
        "database_change_percent": round(
            100
            * (shared["database_file_bytes"] - baseline["database_file_bytes"])
            / baseline["database_file_bytes"],
            4,
        ),
        "result_ids_unchanged": baseline["result_ids"] == shared["result_ids"],
        "artifact_ids_unchanged": baseline["artifact_ids"] == shared["artifact_ids"],
        "encoding": encoding,
    }
    rendered = json.dumps(output, indent=2, sort_keys=True)
    temp_output = Path(tempfile.gettempdir()) / "ticket160-shared-bars-measurement.json"
    temp_output.write_text(rendered, encoding="utf-8")
    print(rendered, flush=True)
    try:
        REPORT_PATH.write_text(report, encoding="utf-8")
    except OSError as exc:
        print(
            json.dumps(
                {"report_write_error": str(exc), "saved_json": str(temp_output)}
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
