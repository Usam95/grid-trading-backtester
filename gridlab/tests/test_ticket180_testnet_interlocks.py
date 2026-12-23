from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gridlab.runtime.testnet_campaign_application import (
    CampaignApplication,
    CampaignBlocked,
    _record_capture,
)
from gridlab.runtime.testnet_campaign_ingress import decode_campaign_private_frames


def application():
    app = CampaignApplication.__new__(CampaignApplication)
    app.campaign_capture = SimpleNamespace(failed=Event())
    app.runner = SimpleNamespace(admission=SimpleNamespace(request_stop=Mock()))
    app.io = SimpleNamespace(clock=lambda: "clock")
    app.poll_market = Mock()
    return app


@pytest.mark.parametrize("failure", ["exception", "signal"])
def test_capture_failure_latches_stop_at_shared_and_wire_gates(failure):
    app = application()
    if failure == "signal":
        app.campaign_capture.failed.set()
        operation = Mock()
    else:
        operation = Mock(side_effect=OSError("disk unavailable"))
    _record_capture(app, operation, object())
    app.campaign_capture.failed.clear()
    assert app.shared_hold("now") == "capture_failed"
    assert not app.shared_ready("now")
    with pytest.raises(CampaignBlocked, match="capture failure"):
        app.placement_guard("grid", object(), "now")
    app.runner.admission.request_stop.assert_called_with(grid_id=None, requested_at="clock")


def test_recording_exception_does_not_interrupt_private_reconciliation():
    app = application()
    event = SimpleNamespace(
        event={"e": "balanceUpdate", "a": "USDT", "d": "1", "E": 1, "T": 2},
        received_at="receipt", raw_payload="payload",
    )
    (observation,) = decode_campaign_private_frames(
        (event,), account_scope_id="account", generation_id="generation"
    )
    assert observation.balance_delta.asset == "USDT"
    _record_capture(app, Mock(side_effect=ValueError("encoding failed")), observation)
    assert observation.reconciliation_required == "authenticated_balance_delta_requires_full_snapshot"
    assert app.shared_hold("now") == "capture_failed"


def test_opening_failure_refuses_preview_and_requests_stop(tmp_path, monkeypatch):
    from gridlab.runtime import testnet_opening_capture

    app = application()
    app.campaign_capture.directory = tmp_path
    app.runner.manifest = object()
    app.io.grids = {"grid": SimpleNamespace(bars=("bar",), profile=SimpleNamespace(symbol="BTCUSDT"))}
    app.io.clock_evidence = object()
    app.io.last_clock_samples = ("sample",)
    app.io.exchange_info_evidence = {"BTCUSDT": object()}
    writer = Mock(side_effect=OSError("disk full"))
    monkeypatch.setattr(testnet_opening_capture, "write_testnet_opening_capture", writer)
    with pytest.raises(CampaignBlocked, match="opening"):
        app._capture_preview("plan", "markets", "allocations", "checkpoint")
    assert writer.call_args.kwargs["public_bars"] == {"BTCUSDT": ("bar",)}
    assert writer.call_args.kwargs["clock_samples"] == ("sample",)
    app.runner.admission.request_stop.assert_called_once_with(grid_id=None, requested_at="clock")
    assert app.shared_hold("now") == "capture_failed"
