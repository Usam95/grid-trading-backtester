"""Regression coverage for importing the package from a clean source checkout."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_clean_source_checkout_imports_gridlab_and_facade() -> None:
    source_root = Path(__file__).parents[1] / "src"
    code = (
        f"import sys; sys.path.insert(0, {str(source_root)!r}); "
        "import gridlab; from gridlab.api.facade import run_backtest; "
        "assert callable(run_backtest)"
    )

    completed = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=source_root.parent,
        env={"PATH": __import__("os").environ["PATH"]},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
