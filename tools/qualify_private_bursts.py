"""Private-use offline burst qualification. Run from the feature checkout."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile

import benchmark_testnet_campaign_scale as scale


def limit(total: int) -> int:
    if type(total) is not int or not 1 <= total <= 25:
        raise ValueError("outside the mandatory private burst range")
    return 100 if total <= 5 else 250 if total <= 10 else 1000


def measure(total, grids):
    target = limit(total)
    if grids not in (1, 5) or total % grids:
        raise ValueError("uneven workload")
    trials = []
    for _ in range(2):
        with tempfile.TemporaryDirectory() as work:
            row = scale.run_campaign_smoke(
                Path(work),
                grid_count=grids,
                events_per_grid=total // grids,
                distinct=True,
                interval_ms=0,
                symbol_delay_seconds=0,
            )
        facts = row["correctness"]
        metrics = row["measurement"]
        row["qualified"] = (
            row["smoke_verdict"] == "PASS"
            and metrics["queue_age_p95_ms"] <= target
            and facts["checkpoint_ready"]
            and facts["sqlite_backup_projections_match"]
            and facts["applied_private_executions"]
            == facts["independent_posting_checks"]
            == total
            and facts["rest_duplicates"] == ["DUPLICATE"] * total
            and metrics["transaction_count"] == total
        )
        trials.append(row)
    same = (
        trials[0]["correctness"]["normalized"] == trials[1]["correctness"]["normalized"]
    )
    return dict(
        total=total,
        grids=grids,
        target_ms=target,
        trials=trials,
        passed=same and all(row["qualified"] for row in trials),
    )


def main(path):
    path.mkdir()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    passed = True
    for total in (1, 5, 10, 15, 20, 25):
        for grids in (1,) if total == 1 else (1, 5):
            result = measure(total, grids)
            result["revision"] = head
            (path / f"{total:02}-{grids}.json").write_text(json.dumps(result, indent=2))
            print(
                total,
                grids,
                result["passed"],
                [
                    round(t["measurement"]["queue_age_p95_ms"], 2)
                    for t in result["trials"]
                ],
                flush=True,
            )
            passed = passed and result["passed"]
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
