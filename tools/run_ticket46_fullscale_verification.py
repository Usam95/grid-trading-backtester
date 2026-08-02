"""Run the real Ticket 46 durable-job path and capture a reproducible JSON report."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab-studio")]

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app  # noqa: E402
from backend.service import read_synchronized_production_archive  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="BTCEUR")
    parser.add_argument(
        "--archive",
        default=str(ROOT / "gridlab-studio" / ".studio" / "production-archive"),
    )
    parser.add_argument(
        "--database",
        default=str(ROOT / "gridlab-studio" / ".studio" / "ticket46-fullscale.sqlite3"),
    )
    parser.add_argument(
        "--output",
        default=str(
            ROOT
            / "analysis-reports"
            / "artifacts"
            / "ticket46-fullscale-verification.json"
        ),
    )
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    return parser.parse_args()


def _latest_verified_range(dataset: dict[str, Any]) -> dict[str, Any]:
    ranges = dataset.get("verified_ranges") or []
    if not ranges:
        raise ValueError(f"{dataset['symbol']} has no verified_ranges")
    return max(ranges, key=lambda item: item["end"])


def _phase_history(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    history: list[dict[str, Any]] = []
    for item in events:
        phase = item.get("phase")
        checkpoint = item.get("checkpoint")
        if (
            not history
            or history[-1]["phase"] != phase
            or history[-1]["checkpoint"] != checkpoint
        ):
            history.append({"phase": phase, "checkpoint": checkpoint})
    return history


def _request_body(
    dataset: dict[str, Any], verified_range: dict[str, Any]
) -> dict[str, Any]:
    start_open = float(verified_range["start_open_price"])
    end_close = float(verified_range["end_close_price"])
    lower = round(min(start_open, end_close) * 0.8, 2)
    upper = round(max(start_open, end_close) * 1.2, 2)
    return {
        "base": {
            "symbol": dataset["symbol"],
            "market_type": "spot",
            "initial_cash": 250.0,
            "bootstrap": {"base_fraction": 0.5, "side": "LONG"},
            "grid": {
                "levels": 12,
                "lower": lower,
                "upper": upper,
                "spacing": "arithmetic",
                "direction": "neutral",
                "stop_loss_frac": 0.12,
            },
            "sizing": {"mode": "fixed_quote", "value": 20.0},
            "fees": {"maker": 0.001, "taker": 0.001},
            "fill": {"mode": "conservative", "fill_on_touch": True},
            "n_trials": 1,
        },
        "dataset_id": dataset["dataset_id"],
        "start": verified_range["start"],
        "end": verified_range["end"],
        "analysis_interval": "1d",
    }


def main() -> None:
    args = _parse_args()
    archive_root = Path(args.archive)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    os.environ["GRIDLAB_STUDIO_PRODUCTION_ARCHIVE"] = str(archive_root)
    os.environ["GRIDLAB_STUDIO_DATABASE"] = args.database

    archive = read_synchronized_production_archive(archive_root)
    dataset = next(
        item
        for item in archive["datasets"]
        if str(item["symbol"]).upper() == args.symbol.upper()
    )
    verified_range = _latest_verified_range(dataset)
    body = _request_body(dataset, verified_range)

    phase_samples: list[dict[str, Any]] = []
    wall_started = time.monotonic()
    observed_started_at = datetime.now(timezone.utc).isoformat()

    with TestClient(app) as client:
        created = client.post("/api/studio/panel-robustness/jobs", json=body)
        created.raise_for_status()
        job = created.json()
        phase_samples.append(
            {
                "seconds_since_start": 0.0,
                "status": job["status"],
                "phase": job["phase"],
                "checkpoint": job.get("checkpoint"),
                "progress": job["progress"],
            }
        )
        while job["status"] not in {"COMPLETED", "FAILED", "CANCELLED", "RESUMABLE"}:
            time.sleep(args.poll_seconds)
            job = client.get(f"/api/studio/panel-robustness/jobs/{job['id']}").json()
            phase_samples.append(
                {
                    "seconds_since_start": round(time.monotonic() - wall_started, 3),
                    "status": job["status"],
                    "phase": job["phase"],
                    "checkpoint": job.get("checkpoint"),
                    "progress": job["progress"],
                    "elapsed_seconds": job.get("elapsed_seconds"),
                }
            )

    report = {
        "observed_started_at": observed_started_at,
        "archive_root": str(archive_root),
        "database": args.database,
        "symbol": dataset["symbol"],
        "dataset_id": dataset["dataset_id"],
        "selected_verified_range": verified_range,
        "request_body": body,
        "wall_clock_seconds": round(time.monotonic() - wall_started, 3),
        "phase_samples": phase_samples,
        "phase_history": _phase_history(phase_samples),
        "terminal_job": job,
    }
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output_path), "status": job["status"]}))


if __name__ == "__main__":
    main()
