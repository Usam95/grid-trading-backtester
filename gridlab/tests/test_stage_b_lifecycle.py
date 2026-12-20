"""Executable lifecycle, duplicate delivery and recovery with a recorded venue."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import replace
from decimal import Decimal

from test_testnet_campaign_application import (
    CampaignApplication,
    CampaignRunner,
    FixtureVenue,
    _manifest,
    _quote,
    run_campaign,
)


class RepeatingCycleVenue(FixtureVenue):
    """Drive one ETH order per private drain, preserving fixture venue semantics."""

    def __init__(self, manifest, directory):
        super().__init__(manifest, directory)
        self.cycles_driven = 0

    def drain_private(self):
        if self.cycles_driven == 3:
            return ()
        eth_orders = [row for row in self.orders.values()
                      if row["symbol"] == "ETHUSDT" and row["status"] in {"NEW", "PARTIALLY_FILLED"}]
        if not eth_orders:
            return ()
        row = eth_orders[-1]
        before = len(self.trades)
        frame = self.fill(row)
        if (len(self.trades) > before and row["side"] == "SELL"
                and self.orders[row["clientOrderId"]]["status"] == "FILLED"):
            self.cycles_driven += 1
        # Duplicate stream delivery must settle the execution exactly once.
        return frame, frame


def _small_manifest():
    template = _manifest(shared_cap="40")
    return replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2,
                principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))


def test_one_late_account_read_requires_fresh_overlap_before_resuming(tmp_path):
    from gridlab.runtime.testnet_transport import TestnetReadDeadlineExceeded

    class LateApplication(CampaignApplication):
        def refresh_account(self, *, reads=None):
            if reads is not None and not io.late:
                io.late = True
                io.seconds += 2.063
                raise TestnetReadDeadlineExceeded("late_response")
            return super().refresh_account(reads=reads)

    directory = tmp_path / "late"
    manifest = _small_manifest()
    io = FixtureVenue(manifest, directory)
    io.late = False
    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="late", directory=directory,
        seconds=8, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: LateApplication(
            *args, monotonic=lambda: io.seconds, sleep=io.sleep,
        ),
    )
    assert io.late
    batches = [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()
               if json.loads(line)["type"] == "account_read_batch"]
    failed = next(i for i, row in enumerate(batches) if not row["completed"])
    assert batches[failed + 1]["source"] == "overlap" and batches[failed + 1]["completed"]
    status = json.loads((directory / "status.json").read_text())
    assert status["reconciled"] and not status["order_authority"]
    assert {row["execution_state"] for row in status["orders"]} == {"CANCELLED"}


def test_second_late_read_stops_and_cancels_both_orders(tmp_path):
    from gridlab.runtime.testnet_transport import TestnetReadDeadlineExceeded

    class RepeatedTimeout(CampaignApplication):
        def refresh_account(self, *, reads=None):
            if reads is not None:
                io.failed = True
                raise TestnetReadDeadlineExceeded("late_response")
            return super().refresh_account(reads=reads)

        def reconcile(self, *, on_symbol_complete=None, reads=None):
            if io.failed and reads is not None:
                io.retries += 1
                raise TestnetReadDeadlineExceeded("late_response")
            return super().reconcile(on_symbol_complete=on_symbol_complete, reads=reads)

    directory = tmp_path / "twice"
    manifest = _small_manifest()
    io = FixtureVenue(manifest, directory)
    io.failed = False
    io.retries = 0
    assert not run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="twice", directory=directory,
        seconds=8, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: RepeatedTimeout(
            *args, monotonic=lambda: io.seconds, sleep=io.sleep,
        ),
    )
    status = json.loads((directory / "status.json").read_text())
    assert io.retries == 1 and status["reason"] == "TestnetReadDeadlineExceeded"
    assert status["reconciled"] and not status["order_authority"]
    assert [row["execution_state"] for row in status["orders"]] == ["CANCELLED"] * 2


def test_repeated_executable_cycles_and_duplicate_frames_are_idempotent(tmp_path):
    manifest = _small_manifest()
    directory = tmp_path / "cycles"
    venue = RepeatingCycleVenue(manifest, directory)

    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="repeat-cycles", directory=directory,
        seconds=8, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: CampaignApplication(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )

    terminal = json.loads((directory / "financial-terminal.json").read_text())
    eth = next(grid for grid in terminal["grids"] if grid["symbol"] == "ETHUSDT")
    assert venue.cycles_driven == 3
    filled_sells = sum(order["execution_state"] == "FILLED" and order["side"] == "SELL"
                        for order in eth["orders"])
    assert len(eth["completed_cycles"]) == filled_sells == 3
    assert {row["cycle_id"] for row in eth["inventory_lots"] if row["cycle_id"]} == {
        row["cycle_id"] for row in eth["completed_cycles"]
    }
    assert all(row["paired_order_state"] == "FILLED" for row in eth["inventory_lots"] if row["cycle_id"])
    assert [order["side"] for order in venue.placement_params if order["symbol"] == "ETHUSDT"] == [
        "BUY", "SELL", "BUY", "SELL", "BUY", "SELL", "BUY",
    ]
    assert all(order["type"] == "LIMIT_MAKER" for order in venue.placement_params)
    # One projection fill per native trade despite returning every private frame twice.
    assert len(eth["fills"]) == len(venue.trades)
    assert not terminal["unexplained_native_differences"]


def test_restart_reconciles_pending_orders_without_replaying_initial_admission(tmp_path):
    manifest = _small_manifest()
    directory = tmp_path / "interrupted"
    venue = FixtureVenue(manifest, directory, btc_recovery=60)

    class CrashBeforeCloseout(CampaignApplication):
        def closeout(self, routes, reason):
            raise OSError("simulated process loss before closeout")

    def app(*args):
        return CrashBeforeCloseout(*args, monotonic=lambda: venue.seconds, sleep=venue.sleep)

    try:
        run_campaign(
            stage="stage-a", manifest=manifest, campaign_id="restart-pending", directory=directory,
            seconds=2, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
            lock_root=tmp_path / "authority", application_factory=app,
        )
    except OSError as exc:
        assert "simulated process loss" in str(exc)
    else:
        raise AssertionError("fixture must crash before closeout")

    placements_before = len(venue.placement_params)
    saved_authorization = (directory / "authorization.json").read_bytes()
    from gridlab.runtime.testnet_campaign_stop_application import reconcile_stopped_campaign

    assert reconcile_stopped_campaign(directory, venue, lock_root=tmp_path / "authority")
    assert len(venue.placement_params) == placements_before
    assert len(venue.cancel_params) == placements_before - 1
    assert len(venue.trades) == 1
    terminal = json.loads((directory / "financial-terminal.json").read_text())
    btc = next(grid for grid in terminal["grids"] if grid["symbol"] == "BTCUSDT")
    [sell] = [row for row in btc["orders"] if row["side"] == "SELL"]
    assert sell["execution_state"] == "INTERNAL_OBLIGATION"
    assert sell["paired_obligation"]["origin_fill_id"] == btc["fills"][0]["fill_id"]
    assert btc["stop_state"]["status"] == "STOPPED"
    assert Decimal(btc["balances"]["BTC"]) == Decimal("0.00032")
    assert (directory / "authorization.json").read_bytes() == saved_authorization
    restored = CampaignRunner(directory / "campaign.sqlite3", campaign_id="restart-pending",
                              generation_id=venue.generation.generation_id)
    assert restored.admission.pending_commands() == ()
    assert all(restored.admission.stop_for_grid(grid.grid_id) is not None for grid in manifest.grids)


def test_btc_pair_after_book_recovery_with_duplicate_executions(tmp_path):
    class PairVenue(FixtureVenue):
        def drain_private(self):
            if len(self.trades) == 1:
                for row in self.orders.values():
                    if row["symbol"] == "BTCUSDT" and row["side"] == "SELL" and row["status"] == "NEW":
                        frame = self.fill(row)
                        return frame, frame
            return super().drain_private()

    manifest = _small_manifest()
    directory = tmp_path / "btc-pair"
    venue = PairVenue(manifest, directory, btc_recovery=1.6)
    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="btc-pair", directory=directory,
        seconds=6, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: CampaignApplication(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )
    terminal = json.loads((directory / "financial-terminal.json").read_text())
    btc = next(grid for grid in terminal["grids"] if grid["symbol"] == "BTCUSDT")
    assert len(btc["fills"]) == len(venue.trades) == 2
    orders = [order for order in venue.placement_params if order["symbol"] == "BTCUSDT"]
    assert [order["side"] for order in orders] == ["BUY", "SELL", "BUY"]
    assert all(order["type"] == "LIMIT_MAKER" for order in orders)
    assert len({order["newClientOrderId"] for order in orders}) == 3
    [sell] = [order for order in btc["orders"] if order["side"] == "SELL"]
    assert sell["paired_obligation"]["origin_fill_id"] in {fill["fill_id"] for fill in btc["fills"]}
    status = json.loads((directory / "status.json").read_text())
    assert status["reconciled"] and not status["order_authority"]
    assert len(btc["completed_cycles"]) == 1
    assert not terminal["unexplained_native_differences"]
    assert all(Decimal(item["reserved"]) == 0 for item in btc["balance_breakdown"].values())


def test_native_base_fee_reduces_paired_maker_sell_quantity_without_overselling(tmp_path):
    manifest = _small_manifest()
    directory = tmp_path / "base-fee"
    manifest = replace(manifest, unallocated_quote=_quote("25"), grids=tuple(
        replace(grid, allocated_quote=_quote("65" if grid.symbol == "BTCUSDT" else "60"),
                principal_quote=_quote("15"), fee_reserve_quote=_quote("5"),
                level_count_including_bounds=4 if grid.symbol == "BTCUSDT" else 2)
        for grid in manifest.grids
    ))
    venue = FixtureVenue(manifest, directory, btc_recovery=1.6)
    venue.btc_fee = Decimal("0.00000032")
    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="base-fee-edge", directory=directory,
        seconds=4, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: CampaignApplication(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )
    btc_sell = next(order for order in venue.placement_params
                    if order["symbol"] == "BTCUSDT" and order["side"] == "SELL")
    assert btc_sell["type"] == "LIMIT_MAKER"
    assert Decimal(btc_sell["quantity"]) == Decimal("0.00031")
    assert Decimal(btc_sell["quantity"]) <= Decimal("0.00032") - venue.btc_fee
    terminal = json.loads((directory / "financial-terminal.json").read_text())
    btc = next(grid for grid in terminal["grids"] if grid["symbol"] == "BTCUSDT")
    [pair] = [row["paired_obligation"] for row in btc["orders"] if row["side"] == "SELL"]
    assert pair["origin_fill_id"] == btc["fills"][0]["fill_id"]
    assert Decimal(pair["net_base"]) == Decimal("0.00031968")
    assert Decimal(pair["residual_base"]) == Decimal("0.00000968")
    assert Decimal(pair["sold_base"]) == 0
