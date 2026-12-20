"""Bounded offline saturation probe for STOP, account reads, and settlement.

This uses the real CampaignApplication, venue adapters, durable runner and
observation monitor. FixtureVenue supplies signed HTTP responses and the
private backlog; it is not evidence about live Testnet latency or capacity.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from threading import Event, Thread, get_ident

import pytest
from contextlib import ExitStack, closing, nullcontext
from dataclasses import replace

from gridlab.runtime.testnet_campaign_application import CampaignApplication, run_campaign
from test_testnet_campaign_application import FixtureVenue, _manifest, _quote


def test_rule_refresh_only_reads_stop_for_due_grid_and_never_renews_a_stopped_grid():
    now = datetime.now(timezone.utc)
    stop = Mock(return_value=object())
    old = SimpleNamespace(evidence=SimpleNamespace(observed_at=SimpleNamespace(value=now - timedelta(hours=1))))
    fresh = SimpleNamespace(evidence=SimpleNamespace(observed_at=SimpleNamespace(value=now)))
    owner = SimpleNamespace(
        runner=SimpleNamespace(admission=SimpleNamespace(stop_for_grid=stop)),
        monotonic=lambda: 50, current_rules={"fresh": fresh, "retry": old, "due": old},
        rule_retry_at={"retry": 51}, pinned_rules={},
    )
    CampaignApplication.refresh_one_grid(owner, (), SimpleNamespace(value=now))
    stop.assert_called_once_with("due")


def test_read_hold_is_rechecked_before_more_market_work(tmp_path):
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "read-recovery"
    io = FixtureVenue(manifest, directory)
    history = []

    class Observed(CampaignApplication):
        def publish(self, state, **fields):
            super().publish(state, **fields)
            if state == "ACTIVE":
                self.account_recheck_requested = True

        def reconcile(self, *, on_symbol_complete=None, reads=None):
            if reads is not None and "mandatory" not in history:
                history.append("mandatory")
                io.seconds += 0.8
            return super().reconcile(on_symbol_complete=on_symbol_complete, reads=reads)

        def refresh_account(self, *, reads=None):
            if reads is not None:
                history.append("timer")
                io.seconds += 0.8
            return super().refresh_account(reads=reads)

        def sample_readiness(self, hold=None):
            history.append(hold or "sample")
            return super().sample_readiness(hold)

        def evaluate_markets(self, *args):
            history.append("evaluate")
            return super().evaluate_markets(*args)

    run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="private-recovery",
        directory=directory, seconds=6, source_revision="1" * 40, io=io,
        power_guard=nullcontext(), lock_root=tmp_path / "authority",
        application_factory=lambda *args: Observed(*args, monotonic=lambda: io.seconds, sleep=io.sleep),
    )
    index = history.index("account_overlap_in_progress", history.index("mandatory"))
    assert history[index + 1] == "sample"
    # A slow scheduled read leaves fresh evidence usable, but its completion
    # still requires a new sample before the next strategy evaluation.
    timer = history.index("timer")
    assert history[timer + 1:timer + 3] == ["sample", "sample"]
    assert history.index("evaluate", timer) > timer + 2


def test_readiness_retains_sampling_margin_under_owner_jitter(tmp_path):
    directory = tmp_path / "jitter"
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    io = FixtureVenue(manifest, directory)
    calls = 0

    def jitter(seconds):
        nonlocal calls
        calls += 1
        io.sleep(seconds + (0.32 if calls % 10 == 0 else 0))

    run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="stage-b-jitter",
        directory=directory, seconds=6, source_revision="1" * 40, io=io,
        power_guard=nullcontext(), lock_root=tmp_path / "authority",
        application_factory=lambda *args: CampaignApplication(
            *args, monotonic=lambda: io.seconds, sleep=jitter,
        ),
    )
    monitor = json.loads((directory / "readiness.terminal.json").read_text(encoding="utf-8"))
    assert calls >= 30
    assert monitor["readiness"]["intersection"]["unknown"] == 0


def test_stop_settles_during_delayed_account_read_and_duplicate_private_backlog(tmp_path):
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "saturated-campaign"
    io = FixtureVenue(manifest, directory, drive_cycle=True)
    # FixtureVenue returns each execution report twice and delays signed
    # myTrades by 550 ms of the application clock after a fill.
    io.delay_overlap = True

    result = run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="stage-b-saturation",
        directory=directory, seconds=4, source_revision="1" * 40, io=io,
        power_guard=nullcontext(), lock_root=tmp_path / "authority",
        application_factory=lambda *args: CampaignApplication(
            *args, monotonic=lambda: io.seconds, sleep=io.sleep,
        ),
    )

    status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    terminal = json.loads((directory / "financial-terminal.json").read_text(encoding="utf-8"))
    events = [json.loads(line) for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    batches = [event for event in events if event.get("type") == "account_read_batch"]
    read_attempts = [attempt for batch in batches for attempt in batch.get("requests", [])]
    trade_reads = [attempt for attempt in read_attempts if attempt.get("operation") == "my_trades"]
    monitor = json.loads((directory / "readiness.json").read_text(encoding="utf-8"))

    assert result is True
    assert status["state"] == "STOPPED" and status["reason"] == "deadline"
    assert status["reconciled"] is True and status["order_authority"] is False
    assert io.trades
    assert not terminal["unexplained_native_differences"]
    assert any(grid["fills"] for grid in terminal["grids"] if grid["symbol"] == "ETHUSDT")

    # The delayed signed read overlapped repeated private reports. The reports
    # retained their original identity and were deduplicated by settlement.
    assert trade_reads, batches
    counts = status["telemetry"]["active_reads"]
    assert counts["batches"] == len(batches)
    assert counts["scheduled"] == len(read_attempts)
    assert counts["received"] == sum(row["outcome"] == "received" for row in read_attempts)
    assert counts["transport_attempts"] == sum(len(row.get("transport") or []) for row in read_attempts)
    assert all(batch.get("processed_at") and batch.get("received_at") for batch in batches if batch["completed"])
    decision_counts = status["telemetry"]["follow_on_decisions"]
    assert decision_counts["admitted"] >= 1
    assert decision_counts["admitted"] + decision_counts["refused"] == decision_counts["evaluations"]
    assert any(attempt.get("transport") for attempt in trade_reads)
    assert all(attempt.get("scheduled_utc_ns") is not None for attempt in trade_reads)
    assert all(attempt.get("invoked_utc_ns") is not None for attempt in trade_reads)
    assert all(attempt.get("returned_utc_ns") is not None for attempt in trade_reads)
    assert all(attempt.get("received_at") for attempt in trade_reads)
    assert max(attempt["owner_elapsed_ms"] for attempt in trade_reads) >= 500
    observed_transport = [sample for attempt in trade_reads for sample in attempt.get("transport", [])]
    assert observed_transport
    assert all(sample.get("duration_seconds") is not None for sample in observed_transport)
    assert any(attempt.get("operation") == "account" for attempt in read_attempts)
    assert any(event.get("type") == "readiness_sample" for event in events)
    assert monitor["samples"] > 0
    assert monitor["write_failures"] == 0
    assert (directory / "financial-terminal.json").is_file()


def test_slow_periodic_report_returns_to_stop_before_backup_or_active_publication(tmp_path, monkeypatch):
    import gridlab.runtime.testnet_campaign_application as application

    monkeypatch.setattr(application, "_REPORT_PERIOD_SECONDS", 1)
    monkeypatch.setattr(application, "_RESTORE_PERIOD_SECONDS", 1)
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "slow-report"
    io = FixtureVenue(manifest, directory, drive_cycle=True)
    observed = []

    class SlowReport(CampaignApplication):
        def reports(self, elapsed, *, terminal=False):
            super().reports(elapsed, terminal=terminal)
            if not terminal:
                io.seconds += 1.5
                self.runner.admission.request_stop(grid_id=None, requested_at=io.clock())
                observed.append("latch")

        def backup(self):
            observed.append("backup")
            return super().backup()

        def publish(self, state, **fields):
            if observed:
                observed.append(state)
            super().publish(state, **fields)

    assert not run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="slow-report", directory=directory,
        seconds=6, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: SlowReport(*args, monotonic=lambda: io.seconds, sleep=io.sleep),
    )
    assert observed == ["latch", "STOPPING", "backup", "STOPPED"]
    status = json.loads((directory / "status.json").read_text())
    assert status["reason"] == "account_stop"
    assert status["telemetry"]["periodic_work"]["report"]["last_ms"] >= 1500
    assert not status["order_authority"] and status["reconciled"]
    monitor = json.loads((directory / "readiness.json").read_text())
    assert monitor["readiness"]["intersection"]["unknown_observed_seconds"] > 0


@pytest.mark.parametrize("operation", ["read_testnet_report_checkpoint", "capture_testnet_local_backup", "exchange_info"])
def test_stop_cancels_on_owner_before_slow_maintenance_returns(tmp_path, monkeypatch, operation):
    import gridlab.runtime.testnet_campaign_application as application

    timer = {"read_testnet_report_checkpoint": "_REPORT_PERIOD_SECONDS",
             "capture_testnet_local_backup": "_RESTORE_PERIOD_SECONDS", "exchange_info": "_RULE_RECHECK_SECONDS"}[operation]
    monkeypatch.setattr(application, timer, 1)
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "stop-in-maintenance"
    io = FixtureVenue(manifest, directory)
    owner = get_ident()
    target = io.rest if operation == "exchange_info" else application
    request, original = io.request, getattr(target, operation)
    cancelled = Event()
    calls = []

    def observe_cancel(method, *args, **kwargs):
        response = request(method, *args, **kwargs)
        if method == "DELETE":
            assert get_ident() == owner
            cancelled.set()
        return response

    def slow(*args, **kwargs):
        if not calls:
            calls.append(get_ident())
            with ExitStack() as stack:
                if operation != "exchange_info":
                    snapshot = stack.enter_context(closing(sqlite3.connect(args[0])))
                    snapshot.execute("BEGIN")
                    snapshot.execute("SELECT COUNT(*) FROM sqlite_schema").fetchone()
                stopper = Thread(target=io.app.runner.admission.request_stop,
                                 kwargs={"grid_id": None, "requested_at": io.clock()})
                stopper.start()
                calls.append(cancelled.wait(3))
            stopper.join(3)
            assert not stopper.is_alive()
        if operation == "exchange_info":
            # A late public read must not be used after the latch.
            return None
        return original(*args, **kwargs)

    def make(*args):
        io.app = CampaignApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)
        return io.app

    io.request = observe_cancel
    monkeypatch.setattr(target, operation, slow)
    assert not run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="maintenance", directory=directory,
        seconds=6, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority", application_factory=make,
    )
    assert calls[0] != owner and calls[1] is True
    assert not list(directory.glob(".maintenance-*"))
    assert len(io.cancel_params) == 2 and len(io.placement_params) == 2
    status = json.loads((directory / "status.json").read_text())
    assert status["reason"] == "account_stop" and status["reconciled"]
    assert not status["order_authority"]
