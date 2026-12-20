"""Exercise STOP while the real bounded private pump is backlogged offline."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest

from gridlab.runtime.testnet_campaign_application import CampaignApplication, run_campaign
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignPrivatePump as _PrivatePump
from gridlab.runtime.testnet_user_stream import (
    TestnetUserDataFrame as _PrivateFrame,
    TestnetUserDataStreamSupervisor as _Supervisor,
)
from test_testnet_campaign_application import FixtureVenue, _manifest, _quote


@pytest.mark.parametrize("offered", [520, 2048])
def test_operator_stop_latches_during_saturated_private_handoff_with_slow_signed_read(
    tmp_path, monkeypatch, offered,
):
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "operator-stop-campaign"
    io = FixtureVenue(manifest, directory, drive_cycle=True)
    io.delay_overlap = True

    stream_started = Event()
    queue_full = Event()
    stream_finished = Event()
    read_started = Event()
    release_read = Event()
    frame_holder: dict[str, _PrivateFrame] = {}

    def frames(_supervisor):
        assert stream_started.wait(3), "private pump was not activated"
        frame = frame_holder["frame"]
        for index in range(offered):
            if index == 256:
                queue_full.set()
            yield frame
        stream_finished.set()

    monkeypatch.setattr(_Supervisor, "frames", frames)

    original_request = io.request

    def delayed_request(method, path, *, query="", api_key=None, **kwargs):
        if path == "/api/v3/myTrades" and io.trades:
            read_started.set()
            assert release_read.wait(5), "signed read remained blocked"
        return original_request(method, path, query=query, api_key=api_key, **kwargs)

    io.request = delayed_request
    received_frames = 0
    ingested_frames = 0
    stop_placement_count: int | None = None
    pump: _PrivatePump | None = None
    stopped = False

    original_drain = io.drain_private

    def drain_private():
        nonlocal pump, received_frames, stop_placement_count, stopped
        if pump is None:
            initial = original_drain()
            if initial:
                frame_holder["frame"] = initial[0]
                pump = _PrivatePump(
                    credential=io.credential, rest=io.rest, clock=io.clock,
                    symbols=("ETHUSDT", "BTCUSDT"),
                    trade_cursors={"ETHUSDT": -1, "BTCUSDT": -1},
                    client_factory=lambda _credential: SimpleNamespace(),
                )
                io.private = pump
                stream_started.set()
            return initial
        if not stopped:
            # The worker read is intentionally held while the pump reaches its
            # 256-frame bound. Latch operator STOP before returning backlog to
            # settlement/dispatch; then drain the accepted burst losslessly.
            if read_started.is_set() and queue_full.wait(3):
                assert io.application is not None
                io.application.runner.admission.request_stop(grid_id=None, requested_at=io.clock())
                stop_placement_count = len(io.placement_params)
                stopped = True
            else:
                return ()
        batch = pump.drain()
        assert len(batch) <= 256
        received_frames += len(batch)
        release_read.set()
        return batch

    io.drain_private = drain_private

    def make_application(*args):
        nonlocal ingested_frames
        app = CampaignApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)
        io.application = app
        original_ingest = app.runner.ingest_private_frames

        def count_ingest(frames):
            nonlocal ingested_frames
            for observation, receipt in original_ingest(frames):
                ingested_frames += 1
                yield observation, receipt

        app.runner.ingest_private_frames = count_ingest
        return app

    try:
        result = run_campaign(
            stage="stage-a", manifest=manifest, campaign_id="operator-stop-saturation",
            directory=directory, seconds=4, source_revision="1" * 40, io=io,
            power_guard=nullcontext(), lock_root=tmp_path / "authority",
            application_factory=make_application,
        )
    finally:
        release_read.set()
        if pump is not None:
            pump.close()

    status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    terminal = json.loads((directory / "financial-terminal.json").read_text(encoding="utf-8"))
    events = [json.loads(line) for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()]

    assert result is False, status
    assert read_started.is_set() and queue_full.is_set() and stopped
    assert ingested_frames >= received_frames > 0
    assert stop_placement_count is not None
    assert len(io.placement_params) == stop_placement_count
    assert status["order_authority"] is False
    [authority] = (tmp_path / "authority").glob("*.json")
    marker = json.loads(authority.read_text(encoding="utf-8"))
    assert not marker.get("qualified")
    assert marker["active"] is (offered == 2048)
    if offered == 2048:
        assert received_frames < offered
        assert status["state"] == "RECONCILIATION_REQUIRED"
        assert status["reconciled"] is False and status["private_handoff_pending"] is True
        return
    assert stream_finished.is_set() and received_frames == offered
    assert status["state"] == "STOPPED" and not status["private_handoff_pending"]
    assert status["reconciled"] is True
    assert not terminal["unexplained_native_differences"]
    assert any(event.get("type") == "account_read_batch" for event in events)


def test_empty_queue_is_not_a_terminal_boundary_while_private_producer_holds_frame(monkeypatch):
    entered, release = Event(), Event()
    frame = SimpleNamespace(event={}, received_at=None)

    def frames(_supervisor):
        yield frame

    def before_enqueue(_self, _event):
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(_Supervisor, "frames", frames)
    monkeypatch.setattr(_PrivatePump, "_advance_stream_cursor", before_enqueue)
    pump = _PrivatePump(
        credential=None, rest=None, clock=lambda: None, symbols=("ETHUSDT",),
        trade_cursors={"ETHUSDT": -1}, client_factory=lambda _credential: SimpleNamespace(),
    )
    try:
        assert entered.wait(3)
        assert pump.drain() == ()
        pump.seal_handoff()
        assert pump.pending_handoff
        release.set()
        pump._thread.join(3)
        assert not pump._thread.is_alive()
        assert pump.pending_handoff
        assert pump.drain() == (frame,)
        assert not pump.pending_handoff
    finally:
        release.set()
        pump.close()
