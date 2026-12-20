"""The offline Linux profile must fail closed on suspend or a missing timer."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def session(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import qualify_private_session as module

    monkeypatch.setattr(module, "sys", SimpleNamespace(platform="linux"))
    return module


def test_operator_managed_linux_requires_continuous_elapsed_time(session, monkeypatch):
    boot = Mock(side_effect=[50.0, 55.0, 55.0, 62.0])
    timer = SimpleNamespace(
        CLOCK_BOOTTIME=7,
        clock_gettime=boot,
        monotonic=Mock(side_effect=[40.0, 45.0, 45.0, 50.0]),
    )
    monkeypatch.setattr(session, "time", timer)
    with session.offline_power_guard(True):
        pass
    with pytest.raises(RuntimeError, match="suspend"):
        with session.offline_power_guard(True):
            pass
    monkeypatch.delattr(timer, "CLOCK_BOOTTIME")
    with pytest.raises(AttributeError):
        with session.offline_power_guard(True):
            pytest.fail("unavailable timer admitted a workload")


@pytest.mark.parametrize("offset", [506.663, -506.663, 0.125])
def test_guest_clock_continuity_covers_intermediate_checkpoints(session, offset):
    from datetime import datetime, timedelta, timezone

    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    samples = []
    for step in (300, 600, 900):
        end = start + timedelta(seconds=step)
        observation = end + timedelta(seconds=offset if step == 600 else 0)
        samples.append(
            {
                "started_at_utc": start.isoformat(),
                "observed_at_utc": observation.isoformat(),
                "window_end_at_utc": end.isoformat(),
                "elapsed_seconds": step,
                "campaign_id": "same",
            }
        )
    if abs(offset) > 2:
        with pytest.raises(ValueError, match="clock discontinuity"):
            session.check_checkpoint_clocks(samples)
    else:
        session.check_checkpoint_clocks(samples)
        samples[1]["campaign_id"] = "other"
        with pytest.raises(ValueError, match="clock discontinuity"):
            session.check_checkpoint_clocks(samples)


@pytest.mark.parametrize("platform,managed", [("linux", False), ("win32", True)])
def test_existing_power_hold_remains_required(session, monkeypatch, platform, managed):
    session.sys.platform = platform
    hold = Mock(return_value=nullcontext())
    monkeypatch.setattr(session, "_hold_host_awake", hold)
    with session.offline_power_guard(managed):
        pass
    hold.assert_called_once_with(operator_managed_power=managed)
