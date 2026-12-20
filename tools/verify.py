"""Situation-aware verification profile selection and command composition."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Sequence


class Profile(str, Enum):
    AUTO = "auto"
    DOCS = "docs"
    FRONTEND = "frontend"
    FAST = "fast"
    FULL = "full"
    RESEARCH_INTEGRITY = "research-integrity"


@dataclass(frozen=True)
class ProfileSelection:
    profile: Profile
    reasons: tuple[str, ...]


_RANK = {
    Profile.DOCS: 0,
    Profile.FRONTEND: 1,
    Profile.FAST: 2,
    Profile.RESEARCH_INTEGRITY: 3,
    Profile.FULL: 4,
}
_BUDGET_SECONDS = {
    Profile.DOCS: 30,
    Profile.FRONTEND: 120,
    Profile.FAST: 90,
    Profile.RESEARCH_INTEGRITY: 600,
    Profile.FULL: 3_600,
}
ROOT = Path(__file__).resolve().parents[1]

_RESEARCH_PARTS = (
    "gridlab/src/gridlab/research/",
    "gridlab/src/gridlab/data/binance_",
    "gridlab/tests/test_ticket16_walk_forward.py",
    "gridlab/tests/test_ticket17_panel_robustness.py",
    "gridlab-studio/backend/panel_robustness_jobs.py",
    "gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py",
    "analysis/",
)
_INFRA_PARTS = (
    "tools/verify",
    "tests/baseline/test_verification",
    "pyproject.toml",
    "uv.lock",
)
_ALL_PYTHON_TARGETS = ("tests/baseline", "gridlab/tests", "gridlab-studio/tests")
_FAST_PYTHON_TARGETS = (
    "tests/baseline",
    "gridlab/tests/test_canonical_adaptive.py",
    "gridlab/tests/test_epoch_transition.py",
)


def _is_documentation(path: str) -> bool:
    return path == "README.md" or path.endswith(".md") or path.startswith("docs/")


def _is_frontend(path: str) -> bool:
    return path.startswith(
        (
            "gridlab-studio/frontend-typed/",
            "gridlab-studio/frontend-typed-dist/",
            "gridlab-studio/frontend-research-v2/",
            "gridlab-studio/frontend-research-v2-dist/",
        )
    )


def _is_verification_infrastructure(path: str) -> bool:
    return path.endswith(("pyproject.toml", "uv.lock")) or any(
        path.startswith(part) for part in _INFRA_PARTS
    )


def _normalise(path: str) -> str:
    return str(PurePosixPath(path.replace("\\", "/").lstrip("./")))


def parse_changed_paths(diff_output: str, untracked_output: str) -> tuple[str, ...]:
    """Return stable repository-relative paths from Git command output."""
    paths = {
        _normalise(line.strip())
        for output in (diff_output, untracked_output)
        for line in output.splitlines()
        if line.strip()
    }
    return tuple(sorted(paths))


def working_tree_paths() -> tuple[str, ...]:
    """Read tracked and untracked working-tree changes for AUTO routing."""
    diff = subprocess.run(
        ["git", "diff", "--name-only", "HEAD"],
        cwd=ROOT,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if diff.returncode or untracked.returncode:
        raise RuntimeError("could not inspect working-tree paths for AUTO verification")
    return parse_changed_paths(diff.stdout or "", untracked.stdout or "")


def route_profile(changed_paths: Sequence[str]) -> ProfileSelection:
    """Select the narrowest safe profile for a set of changed repository paths."""
    paths = tuple(_normalise(path) for path in changed_paths)
    if not paths:
        return ProfileSelection(Profile.FAST, ("no changed paths declared",))
    if any(_is_verification_infrastructure(path) for path in paths):
        return ProfileSelection(
            Profile.FULL, ("verification infrastructure changes require the full gate",)
        )

    candidates: list[tuple[Profile, str]] = []
    if all(_is_documentation(path) for path in paths):
        candidates.append((Profile.DOCS, "documentation-only changes"))
    if all(_is_frontend(path) for path in paths):
        candidates.append(
            (
                Profile.FRONTEND,
                "Studio frontend changes (typed Studio or Research Studio V2)",
            )
        )
    if any(any(path.startswith(part) for part in _RESEARCH_PARTS) for path in paths):
        candidates.append(
            (Profile.RESEARCH_INTEGRITY, "research/data/evidence changes")
        )
    has_product_change = any(
        not _is_documentation(path) and not _is_frontend(path) for path in paths
    )
    if not has_product_change and any(_is_frontend(path) for path in paths):
        candidates.append(
            (
                Profile.FRONTEND,
                "Studio frontend changes (typed Studio or Research Studio V2)",
            )
        )
    if not candidates or has_product_change:
        candidates.append((Profile.FAST, "product or Python changes"))

    selected, _ = max(candidates, key=lambda item: _RANK[item[0]])
    reasons = tuple(reason for profile, reason in candidates if profile is selected)
    if not reasons:
        reasons = tuple(reason for _, reason in candidates)
    return ProfileSelection(selected, reasons)


def budget_seconds(profile: Profile) -> int:
    """Return the profile's advisory wall-clock budget."""
    if profile is Profile.AUTO:
        raise ValueError("AUTO must be resolved before selecting a time budget")
    return _BUDGET_SECONDS[profile]


def _pytest_command(
    executable: str,
    *,
    marker: str | None,
    workers: int | None,
    coverage: bool,
    targets: Sequence[str] = _ALL_PYTHON_TARGETS,
) -> tuple[str, ...]:
    command = [executable, "-m", "pytest"]
    if workers is not None:
        command.extend(["-n", str(workers), "--dist", "loadfile"])
    if marker:
        command.extend(["-m", marker])
    if coverage:
        command.extend(
            [
                "--cov=gridlab",
                "--cov=gridlab-studio",
                "--cov-branch",
                "--cov-report=json:.artifacts/coverage.json",
            ]
        )
    command.append("--durations=10")
    command.extend(targets)
    return tuple(command)


def compose_commands(
    profile: Profile, *, workers: int = 2, executable: str = "python"
) -> list[tuple[str, ...]]:
    """Return deterministic commands without executing them."""
    if workers < 1 or workers > 8:
        raise ValueError("workers must be between 1 and 8")
    if profile is Profile.AUTO:
        raise ValueError("AUTO requires changed paths and cannot be composed directly")
    if profile is Profile.DOCS:
        return [(executable, "tools/check_quality_baseline.py", "--static")]
    if profile is Profile.FRONTEND:
        return [(executable, "tools/verify_frontend.py", "--profile", "fast")]

    commands: list[tuple[str, ...]] = [
        (executable, "tools/version_contract.py"),
        (executable, "tools/check_architecture.py"),
        (executable, "tools/check_quality_baseline.py", "--static"),
    ]
    if profile is Profile.FULL:
        commands.extend(
            [
                (executable, "tools/verify_frontend.py"),
                _pytest_command(
                    executable,
                    marker="performance_budget",
                    workers=None,
                    coverage=False,
                ),
                _pytest_command(
                    executable,
                    marker="not performance_budget",
                    workers=workers,
                    coverage=True,
                ),
                (executable, "tools/check_quality_baseline.py", "--coverage"),
            ]
        )
    else:
        is_research = profile is Profile.RESEARCH_INTEGRITY
        marker = "research_integrity" if is_research else "not research_integrity"
        commands.append(
            _pytest_command(
                executable,
                marker=marker,
                workers=workers,
                coverage=False,
                targets=_ALL_PYTHON_TARGETS if is_research else _FAST_PYTHON_TARGETS,
            )
        )
    return commands


def _run(command: Sequence[str]) -> int:
    print("+", subprocess.list2cmdline(list(command)), flush=True)
    started_at = time.monotonic()
    exit_code = subprocess.run(list(command), cwd=ROOT, check=False).returncode
    print(
        f"Command exit: {exit_code}; elapsed: {time.monotonic() - started_at:.1f}s",
        flush=True,
    )
    return exit_code


def _report_elapsed(profile: Profile, started_at: float) -> None:
    elapsed = time.monotonic() - started_at
    budget = budget_seconds(profile)
    print(f"Verification elapsed: {elapsed:.1f}s; advisory budget: {budget}s")
    if elapsed > budget:
        print(
            f"WARNING: {profile.value} exceeded its advisory budget by "
            f"{elapsed - budget:.1f}s"
        )


def main(argv: list[str] | None = None) -> int:
    started_at = time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        choices=[profile.value for profile in Profile],
        default=Profile.AUTO.value,
    )
    parser.add_argument(
        "--changed",
        action="append",
        default=[],
        help="changed path; repeat for multiple paths",
    )
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args(argv)

    requested = Profile(args.profile)
    changed_paths = tuple(args.changed) or (
        working_tree_paths() if requested is Profile.AUTO else ()
    )
    selection = (
        route_profile(changed_paths)
        if requested is Profile.AUTO
        else ProfileSelection(requested, ("explicit profile",))
    )
    print(f"Selected profile: {selection.profile.value}")
    for reason in selection.reasons:
        print(f"Reason: {reason}")
    for command in compose_commands(
        selection.profile, workers=args.workers, executable=sys.executable
    ):
        exit_code = _run(command)
        if exit_code:
            _report_elapsed(selection.profile, started_at)
            return exit_code
    _report_elapsed(selection.profile, started_at)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
