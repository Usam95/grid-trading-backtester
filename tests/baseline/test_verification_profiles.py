from __future__ import annotations

import subprocess
import sys

from tools.verify import (
    Profile,
    budget_seconds,
    compose_commands,
    parse_changed_paths,
    route_profile,
)


def _commands(profile: Profile, *, workers: int = 3) -> list[tuple[str, ...]]:
    return compose_commands(profile, workers=workers)


def test_explicit_profiles_are_stable_and_validated() -> None:
    assert tuple(Profile) == (
        Profile.AUTO,
        Profile.DOCS,
        Profile.FRONTEND,
        Profile.FAST,
        Profile.FULL,
        Profile.RESEARCH_INTEGRITY,
    )
    assert route_profile(["docs/README.md"]).profile is Profile.DOCS


def test_auto_routes_representative_changed_paths() -> None:
    assert route_profile(["docs/guide.md"]).profile is Profile.DOCS
    assert (
        route_profile(["gridlab-studio/frontend-typed/src/App.tsx"]).profile
        is Profile.FRONTEND
    )
    assert (
        route_profile(["gridlab/src/gridlab/accounting/ledger.py"]).profile
        is Profile.FAST
    )
    assert (
        route_profile(["gridlab/src/gridlab/research/panel_robustness.py"]).profile
        is Profile.RESEARCH_INTEGRITY
    )
    assert route_profile(["tools/verify.py"]).profile is Profile.FULL
    assert route_profile(["gridlab/pyproject.toml"]).profile is Profile.FULL


def test_auto_does_not_treat_every_backend_or_engine_test_as_research() -> None:
    assert route_profile(["gridlab-studio/backend/app.py"]).profile is Profile.FAST
    assert route_profile(["gridlab/tests/test_engine.py"]).profile is Profile.FAST
    assert (
        route_profile(["gridlab/src/gridlab/research/panel_robustness.py"]).profile
        is Profile.RESEARCH_INTEGRITY
    )
    assert (
        route_profile(["gridlab-studio/backend/panel_robustness_jobs.py"]).profile
        is Profile.RESEARCH_INTEGRITY
    )


def test_auto_recognises_generated_typed_frontend_output() -> None:
    assert (
        route_profile(["gridlab-studio/frontend-typed-dist/index.html"]).profile
        is Profile.FRONTEND
    )


def test_auto_routes_research_studio_v2_frontend_to_frontend_profile() -> None:
    assert (
        route_profile(["gridlab-studio/frontend-research-v2/src/App.tsx"]).profile
        is Profile.FRONTEND
    )
    assert (
        route_profile(["gridlab-studio/frontend-research-v2-dist/index.html"]).profile
        is Profile.FRONTEND
    )
    selection = route_profile(
        [
            "gridlab-studio/frontend-typed/src/App.tsx",
            "gridlab-studio/frontend-research-v2/src/App.tsx",
        ]
    )
    assert selection.profile is Profile.FRONTEND


def test_working_tree_outputs_are_normalised_and_deduplicated() -> None:
    assert parse_changed_paths(
        "tools/verify.py\n docs/testing/verification-strategy.md\n",
        "tools/verify.py\nnew-file.md\n",
    ) == (
        "docs/testing/verification-strategy.md",
        "new-file.md",
        "tools/verify.py",
    )


def test_auto_mixed_changes_select_the_stricter_applicable_profile() -> None:
    selection = route_profile(
        ["docs/guide.md", "gridlab-studio/frontend-typed/src/App.tsx"]
    )
    assert selection.profile is Profile.FRONTEND
    assert selection.reasons

    selection = route_profile(["gridlab/src/gridlab/research/panel.py", "README.md"])
    assert selection.profile is Profile.RESEARCH_INTEGRITY


def test_fast_is_bounded_and_excludes_expensive_evidence() -> None:
    commands = _commands(Profile.FAST)
    rendered = [" ".join(command) for command in commands]
    pytest_command = next(
        command for command in commands if command[2:4] == ("pytest", "-n")
    )

    assert pytest_command[pytest_command.index("-n") + 1] == "3"
    assert "--dist" in pytest_command
    assert "loadfile" in pytest_command
    assert "not research_integrity" in pytest_command
    assert "tests/baseline" in pytest_command
    assert "gridlab/tests/test_canonical_adaptive.py" in pytest_command
    assert "gridlab/tests/test_epoch_transition.py" in pytest_command
    assert "gridlab/tests" not in pytest_command
    assert "gridlab-studio/tests" not in pytest_command
    assert not any("--cov" in part for command in commands for part in command)
    assert not any("test:browser" in line for line in rendered)


def test_research_integrity_selects_marked_tests_explicitly() -> None:
    commands = _commands(Profile.RESEARCH_INTEGRITY, workers=2)
    pytest_command = next(
        command for command in commands if command[2:4] == ("pytest", "-n")
    )
    assert "-m" in pytest_command
    assert pytest_command[pytest_command.index("-m", 3) + 1] == "research_integrity"
    assert "2" in pytest_command


def test_profiles_have_advisory_time_budgets() -> None:
    assert budget_seconds(Profile.FAST) < budget_seconds(Profile.RESEARCH_INTEGRITY)
    assert budget_seconds(Profile.FRONTEND) < budget_seconds(Profile.FULL)


def test_full_retains_branch_coverage_and_browser_verification() -> None:
    commands = _commands(Profile.FULL)
    rendered = [" ".join(command) for command in commands]
    assert any("--cov-branch" in part for command in commands for part in command)
    assert any(
        "--cov-report=json:.artifacts/coverage.json" in part
        for command in commands
        for part in command
    )
    assert any("tools/verify_frontend.py" in line for line in rendered)
    pytest_command = next(
        command for command in commands if command[2:4] == ("pytest", "-n")
    )
    assert pytest_command[pytest_command.index("-n") + 1] == "3"
    assert pytest_command[pytest_command.index("--dist") + 1] == "loadfile"
    assert "--durations=10" in pytest_command
    assert pytest_command[pytest_command.index("-m", 3) + 1] == "not performance_budget"
    performance_command = next(
        command
        for command in commands
        if command[2:5] == ("pytest", "-m", "performance_budget")
    )
    assert "-n" not in performance_command
    assert not any(part.startswith("--cov") for part in performance_command)
    assert commands.index(performance_command) < commands.index(pytest_command)


def test_baseline_uses_the_same_full_command_composition() -> None:
    baseline = _commands(Profile.FULL)
    assert any(
        "tools/verify_frontend.py" in part for command in baseline for part in command
    )
    assert any("--cov-branch" in part for command in baseline for part in command)


def test_historical_baseline_entry_point_can_start() -> None:
    result = subprocess.run(
        [sys.executable, "tools/verify_baseline.py", "--help"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
