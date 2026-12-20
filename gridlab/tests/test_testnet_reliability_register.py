"""Guard the offline release register against omitted scope and unearned credit."""
from pathlib import Path
import runpy
import subprocess

import pytest

audit = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/verify_testnet_reliability.py"))["audit"]


def _rows():
    return [f"| R{i:02} | QA | OPEN | check {i} | - | - |" for i in range(1, 51)]


def test_pending_register_is_complete_in_scope_only(tmp_path):
    assert audit("\n".join(_rows()), tmp_path) == {"OPEN": 50}


def test_untracked_runtime_code_invalidates_evidence(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    source = tmp_path / "gridlab/src"
    source.mkdir(parents=True)
    (source / "new.py").write_text("changed = True", encoding="utf-8")
    folder = tmp_path / "analysis-reports/testnet"
    folder.mkdir(parents=True)
    (folder / "test.md").write_text("[R01] result", encoding="utf-8")
    rows = _rows()
    rows[0] = f"| R01 | QA | VERIFIED | claim | test.md | {'0' * 40} |"
    with pytest.raises(ValueError, match="untracked"):
        audit("\n".join(rows), tmp_path)


@pytest.mark.parametrize("change", ["missing", "duplicate", "absent_evidence", "unversioned", "wrong_result"])
def test_register_rejects_missing_scope_and_unearned_credit(tmp_path, change):
    rows = _rows()
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows.append(rows[0])
    else:
        folder = tmp_path / "analysis-reports/testnet"
        folder.mkdir(parents=True)
        if change != "absent_evidence":
            (folder / "test.md").write_text("[R02] unrelated result", encoding="utf-8")
        revision = "-" if change == "unversioned" else "0" * 40
        rows[0] = f"| R01 | QA | VERIFIED | claim | test.md | {revision} |"
    with pytest.raises(ValueError):
        audit("\n".join(rows), tmp_path)
