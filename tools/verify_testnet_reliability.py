"""Audit the Stage B register. Use --require-complete for the offline acceptance gate."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "analysis-reports/testnet/runtime-reliability-register.md"
SCOPE = (
    "gridlab/src",
    "gridlab/tests",
    "gridlab-studio/frontend-typed/src/operations",
    "gridlab-studio/frontend-typed/tests/browser/ticket-172-testnet-offline-studio.spec.ts",
    "tools/benchmark_testnet_campaign_scale.py",
    "tools/benchmark_testnet_endurance.py",
    "tools/verify_testnet_nominal.py",
    "tools/qualify_private_bursts.py",
    "tools/qualify_private_session.py",
    "tools/verify_testnet_cycles.py",
    "tools/verify_testnet_reliability.py",
)


def audit(content: str, root: Path) -> Counter:
    states: Counter[str] = Counter()
    seen = set()
    revisions = set()
    for line in content.splitlines():
        if not line.startswith("| R"):
            continue
        key, owner, state, criterion, evidence, revision = (
            cell.strip() for cell in line.strip("|").split("|")
        )
        if key in seen or not owner or not criterion:
            raise ValueError(f"{key} duplicated or incomplete")
        seen.add(key)
        if state not in {"OPEN", "PARTIAL", "BLOCKED", "VERIFIED"}:
            raise ValueError(f"{key} invalid state {state}")
        if state in {"VERIFIED", "PARTIAL"} or evidence != "-":
            path = (root / "analysis-reports/testnet" / evidence).resolve()
            if (
                not path.is_relative_to(root.resolve())
                or not path.is_file()
                or not path.stat().st_size
            ):
                raise ValueError(f"{key} missing evidence {evidence}")
        if state == "VERIFIED":
            if len(revision) != 40 or any(
                c not in "0123456789abcdef" for c in revision
            ):
                raise ValueError(f"{key} requires the tested Git commit")
            if f"[{key}]" not in path.read_text(encoding="utf-8"):
                raise ValueError(f"{key} missing explicit result in {evidence}")
            revisions.add(revision)
        states[state] += 1
    required = {f"R{i:02}" for i in range(1, 51)}
    if seen != required:
        raise ValueError(f"register mismatch {sorted(required ^ seen)}")
    if revisions:
        untracked = subprocess.check_output(
            ["git", "ls-files", "--others", "--exclude-standard", "--", *SCOPE],
            cwd=root,
        )
        if untracked:
            raise ValueError(
                "untracked implementation or tests invalidate the tested revision"
            )
    for revision in revisions:
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", revision, "HEAD"],
            cwd=root,
            check=True,
        )
        subprocess.run(
            ["git", "diff", "--exit-code", "--stat", revision, "--", *SCOPE],
            cwd=root,
            check=True,
        )
    return states


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()
    states = audit(REGISTER.read_text(encoding="utf-8"), ROOT)
    complete = states["VERIFIED"] == 50
    print("50 sections", dict(states), "REVIEW REQUIRED" if complete else "NO-GO")
    return int(args.require_complete and not complete)


if __name__ == "__main__":
    raise SystemExit(main())
