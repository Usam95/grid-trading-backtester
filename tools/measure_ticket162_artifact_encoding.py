"""Measure shared-market v2/gzip-9 against versioned v3/gzip-1 artifacts."""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import ExitStack
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
STUDIO_ROOT = ROOT / "gridlab-studio"
TEST_ROOT = STUDIO_ROOT / "tests"
for path in (ROOT, ROOT / "gridlab" / "src", STUDIO_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from backend import research_artifacts, research_shared_market_bars  # noqa: E402
from backend.research_artifacts import (  # noqa: E402
    SHARED_MARKET_BARS_STORAGE_VERSION_V1,
    SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2,
    build_artifact_record,
    canonical_json,
    decompress_json,
    _iter_canonical_json_bytes,
)
from backend import studio_runs as studio_runs_module  # noqa: E402
from backend.research_shared_market_bars import (  # noqa: E402
    prepare_shared_market_artifact_record,
)
from backend.studio_runs import SqliteStudioRunStore  # noqa: E402
from tools.measure_ticket160_shared_bars import (  # noqa: E402
    TRIAL_COUNT,
    _family,
    _run_store,
)


CURRENT_LEVEL = 9
ALTERNATIVE_LEVEL = 1
REPEATS = 3
STORE_REPEATS = 3
CURRENT_FORMAT = "current_shared_v2_gzip_level_9"
CANDIDATE_FORMAT = "versioned_shared_v3_gzip_level_1"
SOURCE_FILES = (
    "gridlab-studio/backend/research_artifacts.py",
    "gridlab-studio/backend/research_shared_market_bars.py",
    "gridlab-studio/backend/studio_runs.py",
    "gridlab-studio/tests/test_ticket160_shared_market_bars.py",
    "tools/measure_ticket160_shared_bars.py",
    "tools/measure_ticket162_artifact_encoding.py",
)


def _gzip_stream_json(value: Any, *, level: int) -> bytes:
    output = io.BytesIO()
    with gzip.GzipFile(
        fileobj=output,
        mode="wb",
        mtime=0,
        compresslevel=level,
    ) as archive:
        for chunk in _iter_canonical_json_bytes(value):
            archive.write(chunk)
    payload = bytearray(output.getvalue())
    payload[9] = research_artifacts._GZIP_OS_BYTE
    return bytes(payload)


def _logical_payloads(
    job: Any,
    trials: list[Any],
    *,
    storage_version: str,
    schema_version: str,
) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for trial in trials:
        record = build_artifact_record(job, trial, trial.result)
        record = prepare_shared_market_artifact_record(
            record,
            dataset_identity=job.identity.dataset,
            range_identity=job.identity.range,
            storage_version=storage_version,
            schema_version=schema_version,
        )
        for section, compressed in record["section_bytes"].items():
            payloads.append(
                {
                    "kind": "section",
                    "storage_key": f"{trial.ordinal}:{section}",
                    "value": decompress_json(compressed),
                    "current_payload": compressed,
                }
            )
        for chunk in record["shared_market_chunks"]:
            payloads.append(
                {
                    "kind": "market_chunk",
                    "storage_key": str(chunk["content_key"]),
                    "value": decompress_json(chunk["payload_blob"]),
                    "current_payload": chunk["payload_blob"],
                }
            )
        for chunk in record["shared_trial_value_chunks"]:
            payloads.append(
                {
                    "kind": "trial_value_chunk",
                    "storage_key": f"{trial.ordinal}:{chunk['chunk_index']}",
                    "value": decompress_json(chunk["payload_blob"]),
                    "current_payload": chunk["payload_blob"],
                }
            )
    return payloads


def _encode_all(payloads: list[dict[str, Any]], *, level: int) -> list[bytes]:
    return [_gzip_stream_json(item["value"], level=level) for item in payloads]


def _median(values: list[float]) -> float:
    return round(statistics.median(values), 6)


def _measure_encoding(payloads: list[dict[str, Any]], *, level: int) -> dict[str, Any]:
    samples: list[float] = []
    encoded: list[bytes] = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        current = _encode_all(payloads, level=level)
        samples.append(time.perf_counter() - started)
        encoded = current
    if any(
        actual != item["current_payload"]
        for item, actual in zip(payloads, encoded, strict=True)
    ):
        raise RuntimeError(
            f"gzip-level-{level} prototype does not match the selected artifact version"
        )

    logical_bytes = [canonical_json(item["value"]) for item in payloads]
    compressed_hash_samples: list[float] = []
    logical_hash_samples: list[float] = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        for payload in encoded:
            hashlib.sha256(payload).digest()
        compressed_hash_samples.append(time.perf_counter() - started)
        started = time.perf_counter()
        for payload in logical_bytes:
            hashlib.sha256(payload).digest()
        logical_hash_samples.append(time.perf_counter() - started)

    decode_samples: list[float] = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        for payload in encoded:
            decompress_json(payload)
        decode_samples.append(time.perf_counter() - started)

    section_bytes = sum(
        len(payload)
        for item, payload in zip(payloads, encoded, strict=True)
        if item["kind"] == "section"
    )
    trial_value_bytes = sum(
        len(payload)
        for item, payload in zip(payloads, encoded, strict=True)
        if item["kind"] == "trial_value_chunk"
    )
    unique_market_payloads: dict[str, bytes] = {}
    for item, payload in zip(payloads, encoded, strict=True):
        if item["kind"] == "market_chunk":
            previous = unique_market_payloads.setdefault(item["storage_key"], payload)
            if previous != payload:
                raise RuntimeError("identical market content encoded to different bytes")

    return {
        "compression_seconds": {
            "samples": [round(value, 6) for value in samples],
            "median": _median(samples),
            "payloads_per_pass": len(encoded),
        },
        "hashing_seconds": {
            "compressed_payload_sha256_samples": [
                round(value, 6) for value in compressed_hash_samples
            ],
            "compressed_payload_sha256_median": _median(compressed_hash_samples),
            "logical_content_sha256_samples": [
                round(value, 6) for value in logical_hash_samples
            ],
            "logical_content_sha256_median": _median(logical_hash_samples),
        },
        "decode_seconds": {
            "samples": [round(value, 6) for value in decode_samples],
            "median": _median(decode_samples),
        },
        "retained_payload_bytes": {
            "section_bytes": section_bytes,
            "per_trial_value_chunk_bytes": trial_value_bytes,
            "family_shared_market_chunk_bytes": sum(
                len(payload) for payload in unique_market_payloads.values()
            ),
            "total": section_bytes
            + trial_value_bytes
            + sum(len(payload) for payload in unique_market_payloads.values()),
            "encoded_market_chunks_before_storage_dedup": sum(
                len(payload)
                for item, payload in zip(payloads, encoded, strict=True)
                if item["kind"] == "market_chunk"
            ),
            "unique_market_chunks": len(unique_market_payloads),
        },
        "encoded_payloads": encoded,
    }


def _timed_methods() -> tuple[dict[str, list[float]], list[Any]]:
    timings: dict[str, list[float]] = defaultdict(list)
    patches: list[Any] = []
    for name in (
        "save_research_search_job",
        "get_research_search_job",
        "get_research_search_trial_artifact",
        "get_research_search_trial_exact_bar_range",
    ):
        original: Callable[..., Any] = getattr(SqliteStudioRunStore, name)

        def make_wrapper(
            method_name: str, method: Callable[..., Any]
        ) -> Callable[..., Any]:
            def timed(self: Any, *args: Any, **kwargs: Any) -> Any:
                started = time.perf_counter()
                try:
                    return method(self, *args, **kwargs)
                finally:
                    timings[method_name].append(time.perf_counter() - started)

            return timed

        patches.append(
            patch.object(
                SqliteStudioRunStore,
                name,
                new=make_wrapper(name, original),
            )
        )
    return timings, patches


def _measure_store(
    path: Path,
    project: Any,
    job: Any,
    trials: list[Any],
    *,
    level: int,
) -> dict[str, Any]:
    timings, timing_patches = _timed_methods()
    with ExitStack() as stack:
        for item in timing_patches:
            stack.enter_context(item)
        if level == CURRENT_LEVEL:
            original_prepare = research_shared_market_bars.prepare_shared_market_artifact_record

            def prepare_v2(record: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
                return original_prepare(
                    record,
                    dataset_identity=kwargs["dataset_identity"],
                    range_identity=kwargs["range_identity"],
                    storage_version=SHARED_MARKET_BARS_STORAGE_VERSION_V1,
                    schema_version=SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2,
                )

            stack.enter_context(
                patch.object(
                    studio_runs_module,
                    "prepare_shared_market_artifact_record",
                    new=prepare_v2,
                )
            )
        stored = _run_store(path, project, job, trials, shared=True)
    return {
        "stored_payload_bytes": stored["payload_bytes"],
        "database_file_bytes": stored["database_file_bytes"],
        "result_ids": stored["result_ids"],
        "artifact_ids": stored["artifact_ids"],
        "expanded_trial_count": stored["expanded_trial_count"],
        "job_save_wall_seconds": [
            round(value, 6) for value in timings["save_research_search_job"]
        ],
        "read_verification_seconds": {
            name: {
                "calls": len(values),
                "total": round(sum(values), 6),
                "samples": [round(value, 6) for value in values],
            }
            for name, values in timings.items()
            if name != "save_research_search_job"
        },
    }


def _summarize_store_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    if not runs:
        raise ValueError("at least one storage run is required")
    first = runs[0]
    for run in runs[1:]:
        for field in (
            "stored_payload_bytes",
            "result_ids",
            "artifact_ids",
            "expanded_trial_count",
        ):
            if run[field] != first[field]:
                raise RuntimeError(f"storage runs disagreed on {field}")

    read_methods = sorted(
        {
            method
            for run in runs
            for method in run["read_verification_seconds"]
        }
    )
    read_verification: dict[str, dict[str, Any]] = {}
    for method in read_methods:
        samples = [
            sample
            for run in runs
            for sample in run["read_verification_seconds"].get(method, {}).get(
                "samples", []
            )
        ]
        read_verification[method] = {
            "calls": len(samples),
            "total": round(sum(samples), 6),
            "median_seconds_per_call": _median(samples),
            "per_run_total_seconds": [
                round(
                    sum(
                        run["read_verification_seconds"].get(method, {}).get(
                            "samples", []
                        )
                    ),
                    6,
                )
                for run in runs
            ],
        }

    database_sizes = [int(run["database_file_bytes"]) for run in runs]
    save_samples = [
        sample for run in runs for sample in run["job_save_wall_seconds"]
    ]
    return {
        "store_runs": len(runs),
        "stored_payload_bytes": first["stored_payload_bytes"],
        "database_file_bytes": {
            "samples": database_sizes,
            "median": int(statistics.median(database_sizes)),
        },
        "expanded_trial_count": first["expanded_trial_count"],
        "job_save_wall_seconds": {
            "samples": save_samples,
            "median": _median(save_samples),
        },
        "read_verification_seconds": read_verification,
        "result_id_sequence_sha256": hashlib.sha256(
            canonical_json(first["result_ids"])
        ).hexdigest(),
        "artifact_id_sequence_sha256": hashlib.sha256(
            canonical_json(first["artifact_ids"])
        ).hexdigest(),
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def evaluate(manifest_path: Path) -> dict[str, Any]:
    project, job, trials, fixture = _family(manifest_path)
    measured = {
        CURRENT_FORMAT: _measure_encoding(
            _logical_payloads(
                job,
                trials,
                storage_version=SHARED_MARKET_BARS_STORAGE_VERSION_V1,
                schema_version=SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2,
            ),
            level=CURRENT_LEVEL,
        ),
        CANDIDATE_FORMAT: _measure_encoding(
            _logical_payloads(
                job,
                trials,
                storage_version=research_artifacts.SHARED_MARKET_BARS_STORAGE_VERSION,
                schema_version=research_artifacts.SHARED_MARKET_RESULT_ARTIFACT_SCHEMA,
            ),
            level=ALTERNATIVE_LEVEL,
        ),
    }
    with tempfile.TemporaryDirectory(prefix="ticket162-") as temporary:
        temp_root = Path(temporary)
        for name, level in (
            (CURRENT_FORMAT, CURRENT_LEVEL),
            (CANDIDATE_FORMAT, ALTERNATIVE_LEVEL),
        ):
            runs = [
                _measure_store(
                    temp_root / f"{name}-{run_index + 1}.sqlite3",
                    project,
                    job,
                    trials,
                    level=level,
                )
                for run_index in range(STORE_REPEATS)
            ]
            measured[name]["store"] = _summarize_store_runs(runs)

    current = measured[CURRENT_FORMAT]["store"]
    alternative = measured[CANDIDATE_FORMAT]["store"]
    identity_parity = {
        "result_ids_equal": (
            current["result_id_sequence_sha256"]
            == alternative["result_id_sequence_sha256"]
        ),
        "artifact_ids_equal": (
            current["artifact_id_sequence_sha256"]
            == alternative["artifact_id_sequence_sha256"]
        ),
        "all_trials_expanded": (
            current["expanded_trial_count"] == TRIAL_COUNT
            and alternative["expanded_trial_count"] == TRIAL_COUNT
        ),
    }
    if not all(identity_parity.values()):
        raise RuntimeError("bounded encoding strategies changed persisted identities")

    return {
        "schema": "ticket162-artifact-encoding-evaluation/v1",
        "measured_at_utc": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "source_revision": subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip(),
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "processor": platform.processor(),
        },
        "workload": {
            **fixture,
            "trial_count": len(trials),
            "manifest_sha256": _sha256_file(manifest_path),
            "range_identity": job.identity.range,
            "strategies": [
                "current shared-market v2 with deterministic gzip level 9",
                "versioned shared-market v3 with deterministic gzip level 1",
            ],
            "encoding_repeats": REPEATS,
            "store_runs_per_strategy": STORE_REPEATS,
            "admission": "temporary SqliteStudioRunStore; no Search job or capacity admission",
        },
        "identity_parity": identity_parity,
        "results": {
            name: {
                key: value
                for key, value in result.items()
                if key != "encoded_payloads"
            }
            for name, result in measured.items()
        },
        "limits": [
            "Each format has three independent SQLite store runs; payload encoding, SHA-256, decode, and end-to-end read verification are timed separately.",
            "The completed-trial fixture contains some configuration and summary fields outside the 16 canonical replays, so sizes are bounded format evidence rather than production Search family totals.",
            "This evaluation makes no economic, profitability, capacity, strict-replay readiness, or trading-authority claim.",
        ],
        "source_sha256": {
            relative: _sha256_file(ROOT / relative) for relative in SOURCE_FILES
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument(
        "--output",
        type=Path,
        help="optional JSON output path; omit to print the complete report to stdout",
    )
    args = parser.parse_args(argv)
    if not args.manifest.is_file():
        parser.error("--manifest must identify an available verified dataset manifest")
    report = evaluate(args.manifest)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    print(
        json.dumps(
            {
                "measured_at_utc": report["measured_at_utc"],
                "source_revision": report["source_revision"],
                "environment": report["environment"],
                "workload": report["workload"],
                "source_sha256": report["source_sha256"],
                "limits": report["limits"],
                "identity_parity": report["identity_parity"],
                "results": {
                    name: {
                        "compression": value["compression_seconds"],
                        "hashing": value["hashing_seconds"],
                        "decode": value["decode_seconds"],
                        "retained_payload_bytes": value["retained_payload_bytes"],
                        "store": {
                            key: value["store"][key]
                            for key in (
                                "store_runs",
                                "stored_payload_bytes",
                                "database_file_bytes",
                                "job_save_wall_seconds",
                                "read_verification_seconds",
                            )
                        },
                    }
                    for name, value in report["results"].items()
                },
            },
            indent=2,
            sort_keys=True,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
