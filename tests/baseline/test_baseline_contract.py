from __future__ import annotations

import json
import ast
import tomllib
from pathlib import Path

from backend.app import app, health
from tools.check_architecture import _imports, _mutable_state_assignments


ROOT = Path(__file__).resolve().parents[2]


def test_canonical_workspace_contract_is_declared_at_repository_root() -> None:
    root_config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert root_config["tool"]["uv"]["workspace"]["members"] == [
        "gridlab",
        "gridlab-studio",
    ]
    assert root_config["tool"]["uv"]["required-version"].startswith("==")
    assert (ROOT / ".python-version").read_text(encoding="utf-8").strip() == "3.12.10"
    assert (ROOT / "uv.lock").is_file()


def test_one_product_version_drives_every_visible_surface() -> None:
    expected = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    engine_config = tomllib.loads(
        (ROOT / "gridlab" / "pyproject.toml").read_text(encoding="utf-8")
    )
    studio_config = tomllib.loads(
        (ROOT / "gridlab-studio" / "pyproject.toml").read_text(encoding="utf-8")
    )

    assert expected == "1.0.0"
    assert engine_config["project"]["version"] == expected
    assert studio_config["project"]["version"] == expected

    engine_version = (ROOT / "gridlab" / "src" / "gridlab" / "_version.py").read_text(
        encoding="utf-8"
    )
    assert f'__version__ = "{expected}"' in engine_version
    assert 'version="1.0.0"' not in (
        ROOT / "gridlab-studio" / "backend" / "app.py"
    ).read_text(encoding="utf-8")
    assert app.version == expected
    assert health()["version"] == expected


def test_baseline_has_one_operator_entry_point_and_inspectable_contracts() -> None:
    runner = ROOT / "tools" / "verify_baseline.py"
    catalogue = ROOT / "docs" / "current-normative-values.md"
    report = ROOT / "docs" / "baseline-report.md"
    architecture_baseline = ROOT / "architecture-baseline.json"
    quality_baseline = ROOT / "quality-baseline.json"

    assert runner.is_file()
    assert "python tools/verify_baseline.py" in report.read_text(encoding="utf-8")
    catalogue_text = catalogue.read_text(encoding="utf-8")
    assert "Superseded values (not effective)" in catalogue_text
    for system_life_evidence in (
        "Complete authoritative evidence",
        "Exact promotion datasets and captures",
        "Qualifying Paper, Testnet, and first-live bundles",
        "Critical incidents",
    ):
        assert any(
            line.startswith(f"| {system_life_evidence}")
            and "| **Life of the system** |" in line
            for line in catalogue_text.splitlines()
        )

    baseline = json.loads(architecture_baseline.read_text(encoding="utf-8"))
    assert baseline["schema_version"] == 1
    assert set(baseline["checks"]) == {
        "dependency_cycles",
        "forbidden_imports",
        "forbidden_legacy_references",
        "process_global_mutable_trading_state",
    }
    quality = json.loads(quality_baseline.read_text(encoding="utf-8"))
    assert set(quality["checks"]) == {"formatting", "lint", "typing", "coverage"}


def test_baseline_verifies_the_exact_locked_typed_frontend() -> None:
    package_path = ROOT / "gridlab-studio" / "frontend-typed" / "package.json"
    package = json.loads(package_path.read_text(encoding="utf-8"))
    runner = (ROOT / "tools" / "verify_baseline.py").read_text(encoding="utf-8")

    assert (package_path.parent / "pnpm-lock.yaml").is_file()
    assert "tools/verify_frontend.py" in runner.replace("\\", "/")
    assert package["packageManager"].startswith("pnpm@")
    for group in ("dependencies", "devDependencies"):
        assert all(
            not version.startswith(("^", "~", ">", "<", "*"))
            for version in package[group].values()
        )


def test_legacy_repositories_are_named_read_only_and_not_workspace_members() -> None:
    report = (ROOT / "docs" / "baseline-report.md").read_text(encoding="utf-8")
    for legacy_name in ("backtester_old", "grid-backtest-core", "grid-backtest-saas"):
        assert f"`{legacy_name}`" in report
        assert "read-only" in report


def test_architecture_analysis_resolves_package_relative_imports() -> None:
    tree = ast.parse("from .ledger import Ledger")
    assert list(_imports(tree, "gridlab.accounting", is_package=True)) == [
        "gridlab.accounting.ledger"
    ]


def test_architecture_analysis_detects_critical_and_studio_mutable_state() -> None:
    critical = ast.parse("_VENUE_PRESETS = {'BTCUSDT': object()}")
    studio = ast.parse("active_orders = []")
    assert _mutable_state_assignments(critical, "gridlab.execution.rules") == [
        "gridlab.execution.rules: module-level mutable _VENUE_PRESETS"
    ]
    assert _mutable_state_assignments(studio, "backend.runtime") == [
        "backend.runtime: module-level mutable active_orders"
    ]
    final_container = ast.parse("active_orders: Final[list[int]] = []")
    assert _mutable_state_assignments(final_container, "backend.runtime") == [
        "backend.runtime: module-level mutable active_orders"
    ]
    nested_tuple = ast.parse("active_orders = ([],)")
    constructed_tuple = ast.parse("active_orders = tuple([[]])")
    for tree in (nested_tuple, constructed_tuple):
        assert _mutable_state_assignments(tree, "backend.runtime") == [
            "backend.runtime: module-level mutable active_orders"
        ]


def test_architecture_analysis_exempts_only_imported_decimal_literal_calls() -> None:
    decimal_literal = ast.parse("from decimal import Decimal as D\nMINIMUM = D('0.01')")
    assert _mutable_state_assignments(decimal_literal, "gridlab.execution.rules") == []

    dynamic_decimal = ast.parse(
        "from decimal import Decimal\nMINIMUM = Decimal(make_value())"
    )
    assert _mutable_state_assignments(dynamic_decimal, "gridlab.execution.rules") == [
        "gridlab.execution.rules: module-level mutable MINIMUM"
    ]

    mutable_argument = ast.parse("from decimal import Decimal\nMINIMUM = Decimal([1])")
    assert _mutable_state_assignments(mutable_argument, "gridlab.execution.rules") == [
        "gridlab.execution.rules: module-level mutable MINIMUM"
    ]

    unimported_decimal = ast.parse("MINIMUM = Decimal('0.01')")
    assert _mutable_state_assignments(
        unimported_decimal, "gridlab.execution.rules"
    ) == ["gridlab.execution.rules: module-level mutable MINIMUM"]

    reassigned_decimal = ast.parse(
        "from decimal import Decimal\nDecimal = lambda value: []\nORDERS = Decimal('1')"
    )
    assert _mutable_state_assignments(
        reassigned_decimal, "gridlab.execution.rules"
    ) == ["gridlab.execution.rules: module-level mutable ORDERS"]

    reassigned_module = ast.parse(
        "import decimal\ndecimal = object()\nORDERS = decimal.Decimal('1')"
    )
    assert _mutable_state_assignments(reassigned_module, "gridlab.execution.rules") == [
        "gridlab.execution.rules: module-level mutable decimal",
        "gridlab.execution.rules: module-level mutable ORDERS",
    ]

    control_flow_reassignment = ast.parse(
        "from decimal import Decimal\n"
        "if enabled:\n    Decimal = factory\n"
        "ORDERS = Decimal('1')"
    )
    assert _mutable_state_assignments(
        control_flow_reassignment, "gridlab.execution.rules"
    ) == ["gridlab.execution.rules: module-level mutable ORDERS"]

    competing_import = ast.parse(
        "from decimal import Decimal\n"
        "from unrelated import Decimal\n"
        "ORDERS = Decimal('1')"
    )
    assert _mutable_state_assignments(competing_import, "gridlab.execution.rules") == [
        "gridlab.execution.rules: module-level mutable ORDERS"
    ]

    wildcard_import = ast.parse(
        "from decimal import Decimal\nfrom unrelated import *\nORDERS = Decimal('1')"
    )
    assert _mutable_state_assignments(wildcard_import, "gridlab.execution.rules") == [
        "gridlab.execution.rules: module-level mutable ORDERS"
    ]

    module_alias = ast.parse("import decimal as dec\nORDERS = dec.Decimal('1')")
    assert _mutable_state_assignments(module_alias, "gridlab.execution.rules") == [
        "gridlab.execution.rules: module-level mutable ORDERS"
    ]

    module_attribute_reassignment = ast.parse(
        "from decimal import Decimal\n"
        "Decimal.from_float = factory\n"
        "ORDERS = Decimal('1')"
    )
    assert _mutable_state_assignments(
        module_attribute_reassignment, "gridlab.execution.rules"
    ) == ["gridlab.execution.rules: module-level mutable ORDERS"]
