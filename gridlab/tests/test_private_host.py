from datetime import datetime, timezone
import pytest
from gridlab.runtime import testnet_private_host as host


def test_independent_clock(monkeypatch):
    monkeypatch.setattr(host, "_sample", lambda url: 5.2 if "microsoft" in url else 5.6)
    clock = host.reference_clock()
    assert abs((clock().value - datetime.now(timezone.utc)).total_seconds() - 5.4) < .1


@pytest.mark.parametrize("offset", [7, 100, -100])
def test_bad_clock(monkeypatch, offset):
    monkeypatch.setattr(host, "_sample", lambda url: 5 if "microsoft" in url else offset)
    with pytest.raises(RuntimeError):
        host.reference_clock()


def test_operator_managed_power_keeps_sleep_hold(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from gridlab.runtime import testnet_observation as obs

    kernel = Mock()
    monkeypatch.setattr(obs, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(obs.ctypes, "WinDLL", lambda *a, **k: kernel, raising=False)
    with obs._hold_host_awake(operator_managed_power=True):
        kernel.SetThreadExecutionState.assert_called_once_with(0x80000003)
    kernel.GetSystemPowerStatus.assert_not_called()
    kernel.SetThreadExecutionState.assert_called_with(0x80000000)
    kernel.GetSystemPowerStatus.return_value = False
    with pytest.raises(obs.ObservationBlocked):
        with obs._hold_host_awake():
            pytest.fail("default guard must refuse")
