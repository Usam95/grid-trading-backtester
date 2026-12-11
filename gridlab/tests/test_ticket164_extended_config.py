"""Offline regression coverage for explicitly extended Testnet run profiles."""

from pathlib import Path

import pytest

from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetMode, main


def test_strategy_config_defaults_to_five_minute_active_window() -> None:
    config = TestnetApplicationConfig()

    assert config.mode is TestnetMode.STRATEGY
    assert config.active_duration_seconds == 300


def test_strategy_config_accepts_explicit_one_hour_profile(tmp_path: Path) -> None:
    config = TestnetApplicationConfig(
        database_path=tmp_path / "strategy.sqlite3",
        active_duration_seconds=3_600,
    )

    assert config.active_duration_seconds == 3_600
    assert config.runtime_limits().active_duration_seconds == 3_600


@pytest.mark.parametrize("action", ["start", "restart"])
def test_extended_cli_checks_its_default_monitor_path_before_start(
    tmp_path: Path, action: str,
) -> None:
    db = tmp_path / "strategy.sqlite3"
    db.with_suffix(f".{action}.monitor.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FileExistsError, match="monitoring evidence already exists"):
        main(
            [action],
            environ={
                "GRIDLAB_TESTNET_MODE": "strategy",
                "GRIDLAB_TESTNET_DATABASE": str(db),
                "GRIDLAB_TESTNET_ACTIVE_SECONDS": "3600",
            },
        )


def test_strategy_config_rejects_unsupported_duration_between_profiles(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="active duration"):
        TestnetApplicationConfig(
            database_path=tmp_path / "strategy.sqlite3",
            active_duration_seconds=3_599,
        )


def test_order_smoke_config_keeps_five_minute_cap(tmp_path: Path) -> None:
    default = TestnetApplicationConfig(
        mode=TestnetMode.ORDER_SMOKE,
        database_path=tmp_path / "smoke-default.sqlite3",
    )
    assert default.active_duration_seconds == 300

    with pytest.raises(ValueError, match="active duration"):
        TestnetApplicationConfig(
            mode=TestnetMode.ORDER_SMOKE,
            database_path=tmp_path / "smoke-extended.sqlite3",
            active_duration_seconds=3_600,
        )
