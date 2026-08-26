from __future__ import annotations

from pathlib import Path

from tools import check_architecture


def test_architecture_check_passes_on_real_tree() -> None:
    findings = check_architecture.findings()

    assert findings["forbidden_legacy_references"] == []
    assert check_architecture.main([]) == 0


def test_architecture_check_flags_synthetic_legacy_reference(tmp_path: Path) -> None:
    frontend_source = tmp_path / "gridlab-studio" / "frontend-typed" / "src"
    frontend_source.mkdir(parents=True, exist_ok=True)
    (frontend_source / "legacy.ts").write_text(
        'import legacy from "grid_backtest_core";\n',
        encoding="utf-8",
    )

    findings = check_architecture.findings_for_root(tmp_path)

    assert findings["forbidden_legacy_references"] == [
        "gridlab-studio/frontend-typed/src/legacy.ts: references grid_backtest_core"
    ]
