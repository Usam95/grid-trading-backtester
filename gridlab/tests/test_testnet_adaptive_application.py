"""Offline T07 application exercise. Signed requests stay inside the fixture."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_epoch_budget import AccountEpochBudget
from gridlab.runtime.testnet_epoch_facts import SuccessorReview, range_retirement_allowed
from gridlab.runtime.testnet_campaign_application import (
    CampaignApplication,
    _CampaignEvents,
    _account_owner,
    run_campaign,
)
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
from test_private_testnet_campaigns import _prior_files
from test_stage_b_lifecycle import FixtureVenue, _quote, _small_manifest
from test_ticket164_testnet_transport import response
from test_ticket168_testnet_shared_admission import NOW
from test_ticket169_testnet_campaign_runner import _priced_window


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _prior_authority(root, venue, *, stage="t06", duration=10800):
    owner = _account_owner(venue.account_evidence)
    AccountEpochBudget(root / f"{owner}.json", DomainTime(venue.clock().value - timedelta(days=1)))
    prior = root / "prior"
    balances = {row["asset"]: row["free"] for row in venue.account_evidence.body["balances"]}
    identity = _prior_files(prior, stage, duration, owner, balances=balances)
    (root / f"{owner}.json").write_text(
        json.dumps(
            {
                **identity,
                "active": False,
                "qualified": True,
                "readiness_passed": True,
                "stage": stage,
                "duration_seconds": duration,
            }
        ),
        encoding="utf-8",
    )


class _MovingVenue(FixtureVenue):
    stop_after = 425

    def price_at_minute(self, minute):
        return self.moved if 3 <= minute <= 5 else Decimal("1550")

    def __init__(self, manifest, directory, moved):
        super().__init__(manifest, directory)
        self.writes = []
        self.moved = moved
        grid = next(g for g in self.grids.values() if g.profile.symbol == "ETHUSDT")
        self.original = grid.proposal_inputs
        grid.proposal_inputs = self.market
        self.windows = {}

    def market(self, at):
        market = self.original(at)
        elapsed = int((at.value - NOW.value).total_seconds() // 60)
        if elapsed not in self.windows:
            original = market.candles
            # Move for minutes 3–5, then return to the original reference.
            # Minutes 6 and 7 confirm the reverse move inside the successor cooldown.
            bars = tuple(
                replace(
                    _priced_window("ETHUSDT", self.price_at_minute(elapsed + i - 5)).candles[i],
                    sequence=bar.sequence + elapsed,
                    closed_at=DomainTime(bar.closed_at.value + timedelta(minutes=elapsed)),
                )
                for i, bar in enumerate(original.candles)
            )
            self.windows[elapsed] = replace(original, candles=bars)
        market.candles = replace(self.windows[elapsed], received_at=at)
        price = market.candles.candles[-1].close.decimal
        market.best_bid_offer = replace(
            market.best_bid_offer,
            bid_price=str(price - Decimal(".01")),
            ask_price=str(price + Decimal(".01")),
            source_sequence=elapsed + 1,
            source_event_key=f"depth-{elapsed}",
        )
        return market

    def request(self, method, path, **kwargs):
        result = super().request(method, path, **kwargs)
        if method in {"POST", "DELETE"}:
            self.writes.append((method, self.seconds))
        return result

    def sleep(self, seconds):
        self.seconds += 1 if self.orders else seconds
        control = self.directory / "start.json"
        preview = self.directory / "preview.json"
        if preview.exists() and not control.exists():
            control.write_text(
                json.dumps(
                    {
                        "preview_set_digest": _read(preview)["preview_set_digest"],
                        "operator_id": "recorded-operator",
                        "adaptation_policy": "testnet-canonical-buy-successor/v1",
                    }
                ),
                encoding="utf-8",
            )
        if self.seconds >= self.stop_after:
            SQLiteTestnetAdmissionStore(self.directory / "campaign.sqlite3").request_stop(
                grid_id=None,
                requested_at=self.clock(),
            )


def _exercise(tmp_path, venue_type, price, *, delay_after_overlap=False, dual=False):
    full = _small_manifest()
    eth = next(grid for grid in full.grids if grid.symbol == "ETHUSDT")
    profile = replace(eth, level_count_including_bounds=3)
    manifest = replace(full, grids=(profile,), unallocated_quote=_quote("90"))
    if dual:
        manifest = replace(
            full,
            unallocated_quote=_quote("30"),
            grids=tuple(
                replace(
                    g,
                    level_count_including_bounds=3 if g.symbol == "ETHUSDT" else 2,
                    allocated_quote=_quote("60"),
                )
                for g in full.grids
            ),
        )
    stage = "t06" if dual else "t07"
    directory = tmp_path / stage
    venue = venue_type(manifest, directory, Decimal(price))
    if dual:
        _prior_authority(tmp_path, venue, stage="t05", duration=7200)
    else:
        _prior_authority(tmp_path, venue)
    delayed_marks = []

    class ObservedApplication(CampaignApplication):
        pending_cutoff = None

        def reconcile(self, *, on_symbol_complete=None, reads=None):
            if delay_after_overlap and reads is not None:
                # A report tick can start a new overlap without sleeping. Its
                # receipt must be strictly newer than the cancellation posting.
                venue.seconds = round(venue.seconds + 0.001, 6)
            result = super().reconcile(on_symbol_complete=on_symbol_complete, reads=reads)
            if delay_after_overlap and reads is not None:
                # The owner processes the signed checkpoint after receipt.
                venue.seconds = round(venue.seconds + 0.001, 6)
                self.pending_cutoff = result.checkpoint.cutoff
            return result

        def evaluate_markets(self, plan, at):
            if self.pending_cutoff is not None:
                if venue.clock().value - self.pending_cutoff.value == timedelta(milliseconds=1):
                    delayed_marks.append((self.pending_cutoff, at))
                self.pending_cutoff = None
            return super().evaluate_markets(plan, at)

    def application(*args):
        def advance(seconds):
            # The synthetic clock can outrun the real file writer. Wait for
            # outstanding writes before advancing another simulated second.
            if isinstance(app._event, _CampaignEvents):
                app._event._drain()
            venue.sleep(seconds)

        app = ObservedApplication(*args, monotonic=lambda: venue.seconds, sleep=advance)
        return app

    # The explicit account STOP intentionally ends this exercise before qualification.
    assert not run_campaign(
        stage=stage,
        manifest=manifest,
        campaign_id=stage,
        directory=directory,
        seconds=10800 if dual else 1800,
        source_revision="1" * 40,
        io=venue,
        power_guard=nullcontext(),
        lock_root=tmp_path,
        application_factory=application,
    )
    status = _read(directory / "status.json")
    assert status["reason"] == "account_stop", (status.get("failure_site"), status.get("detail"))
    assert status["state"] == "STOPPED" and status["reconciled"] is True
    assert status["order_authority"] is False
    assert status["adaptation_policy"] == "testnet-canonical-buy-successor/v1"
    assert len(status["orders"]) == len(venue.orders)
    for row in status["orders"]:
        actual = venue.orders[row["client_order_id"]]
        assert row["side"] == actual["side"]
        assert Decimal(row["price"]) == Decimal(actual["price"])
        assert Decimal(row["base_quantity"]) == Decimal(actual["origQty"])
        assert row["role"]
    if delay_after_overlap:
        assert delayed_marks and all(mark == cutoff for cutoff, mark in delayed_marks)
        assert {event["at"] for event in status["adaptation_history"]} <= {
            cutoff.identity_payload() for cutoff, _ in delayed_marks
        }
    return profile, directory, venue, status


def test_dual_grid_rotation_never_redispatches_the_other_grid(tmp_path):
    profile, directory, venue, status = _exercise(tmp_path, _MovingVenue, "1552", dual=True)
    assert [event["grid_id"] for event in status["adaptation_history"]] == [profile.grid_id] * 3
    assert sorted(p["symbol"] for p in venue.placement_params) == ["BTCUSDT", "ETHUSDT", "ETHUSDT"]
    assert len({p["newClientOrderId"] for p in venue.placement_params}) == 3
    ledger = _read(directory / "financial-terminal.json")
    assert not ledger["unexplained_native_differences"]
    assert {g["symbol"]: len(g["orders"]) for g in ledger["grids"]} == {"BTCUSDT": 1, "ETHUSDT": 2}
    assert all(o["execution_state"] == "CANCELLED" for g in ledger["grids"] for o in g["orders"])


@pytest.mark.parametrize("price", ["1548", "1552", "1557"], ids=["down", "up", "above-range"])
def test_active_buy_successor_reconciles_then_stops(tmp_path, price, monkeypatch):
    reviews = []
    evaluate = SuccessorReview.evaluate

    def observe(review, epoch):
        safety = evaluate(review, epoch)
        reviews.append((review, epoch, safety))
        return safety

    monkeypatch.setattr(SuccessorReview, "evaluate", observe)
    profile, directory, venue, status = _exercise(tmp_path, _MovingVenue, price)
    history = status["adaptation_history"]
    assert [event["phase"] for event in history] == ["CANCELLING", "RECONCILED", "ACTIVE"]
    intent, reconciled, active = history
    assert reconciled["source_reasons"] == (["range_exhausted"] if price == "1557" else [])
    assert reconciled["source_safety"] != reconciled["successor_safety"]
    assert [safety.fingerprint for _, _, safety in reviews] == [
        reconciled["successor_safety"],
        active["activation_safety"],
        active["dispatch_safety"],
    ]
    assert all(
        epoch.epoch_id == active["successor"]
        and safety.placement_allowed
        and safety.posture.value == "NORMAL"
        for _, epoch, safety in reviews
    )
    if price == "1557":
        review, epoch, safety = reviews[-1]
        assert not range_retirement_allowed(safety)
        quote = review.market.best_bid_offer
        for bid, ask in (("1540", "1540.01"), ("1570", "1570.01")):
            shifted = replace(quote, bid_price=bid, ask_price=ask)
            changed = replace(review, market=replace(review.market, best_bid_offer=shifted))
            with pytest.raises(ValueError, match="non-crossing|successor safety refused"):
                evaluate(changed, epoch)
        stale = replace(review, at=DomainTime(review.at.value + timedelta(seconds=6)))
        with pytest.raises(ValueError, match="fresh evidence"):
            evaluate(stale, epoch)
    assert intent["direction"] == ("down" if Decimal(price) < 1550 else "up")
    assert not intent["sells"] and reconciled["evidence_id"]
    assert intent["source"] == active["source"] != active["successor"] == reconciled["successor"]
    assert active["authorization_id"] != _read(directory / "authorization.json")["authorization_id"]
    assert active["preview_digest"] != _read(directory / "preview.json")["preview_set_digest"]
    assert [method for method, _ in venue.writes] == ["POST", "DELETE", "POST", "DELETE"]
    initial, cancel, successor, stop = [at for _, at in venue.writes]
    assert initial + 300 <= cancel <= successor < stop
    transition_times = [
        (datetime.fromisoformat(event["at"]) - NOW.value).total_seconds() for event in history
    ]
    assert transition_times[0] == cancel < transition_times[1] < successor == transition_times[2]
    assert successor < 420 < successor + 120
    first, second = venue.placement_params
    assert all((p["side"], p["type"]) == ("BUY", "LIMIT_MAKER") for p in (first, second))
    assert (Decimal(second["price"]) - Decimal(first["price"])) * (Decimal(price) - 1550) > 0
    clients = [p["newClientOrderId"] for p in (first, second)]
    assert len(set(clients)) == 2
    assert [p["origClientOrderId"] for p in venue.cancel_params] == clients
    assert not venue.trades
    terminal = _read(directory / "financial-terminal.json")
    assert (
        not terminal["unexplained_native_differences"] and not terminal["unsettled_native_deltas"]
    )
    assert terminal["report_readiness"]["consistent"] is True
    assert {
        asset: Decimal(value) for asset, value in terminal["observed_account_balances"].items()
    } == {row["asset"]: Decimal(row["free"]) for row in venue.account_evidence.body["balances"]}
    [grid] = terminal["grids"]
    assert len(grid["epoch_ids"]) == len(grid["orders"]) == 2
    assert not grid["fills"] and not grid["fees_by_asset"]
    assert grid["history_limits"]["inventory_lots_total"] == 0
    assert (
        Decimal(grid["balance_breakdown"]["USDT"]["available"]) == profile.allocated_quote.decimal
    )
    assert Decimal(grid["balance_breakdown"]["USDT"]["reserved"]) == 0
    by_client = {order["client_order_id"]: order for order in grid["orders"]}
    assert set(by_client) == set(clients)
    assert intent["buys"] == [by_client[clients[0]]["managed_order_id"]]
    assert by_client[clients[0]]["epoch_id"] == intent["source"]
    assert by_client[clients[1]]["epoch_id"] == active["successor"]
    for order in grid["orders"]:
        native = venue.orders[order["client_order_id"]]
        assert str(native["orderId"]) == str(order["venue_order_id"])
        assert Decimal(native["origQty"]) == Decimal(order["requested_base_quantity"])
        assert Decimal(native["executedQty"]) == Decimal(order["cumulative_base_quantity"]) == 0
        [reservation] = order["reservations"]
        assert (
            reservation["state"] == "RECONCILED_TERMINAL" and Decimal(reservation["quantity"]) == 0
        )
        assert native["status"] == "CANCELED" and order["execution_state"] == "CANCELLED"


class _RepeatedVenue(_MovingVenue):
    stop_after = 965

    def poll(self):
        super().poll()
        # Like the live adapter, retain the last admitted evidence. Reading a
        # property after reconciliation must not generate a future observation.
        last = getattr(self, "_private_sample", None)
        if last is None or self.clock().value - last.value >= timedelta(seconds=1):
            self._clock_sample = super().clock_evidence
            self._private_sample = super().private_observed_at

    @property
    def clock_evidence(self):
        return getattr(self, "_clock_sample", super().clock_evidence)

    @property
    def private_observed_at(self):
        return getattr(self, "_private_sample", super().private_observed_at)

    def price_at_minute(self, minute):
        return Decimal("1552") if minute >= 12 else super().price_at_minute(minute)

    def request(self, method, path, **kwargs):
        if path == "/api/v3/exchangeInfo":
            # The ten-minute public revalidation must match the initial fixture rules.
            assert method == "GET" and kwargs["query"] == "symbol=ETHUSDT"
            return response(
                200,
                {
                    "symbols": [
                        {
                            "symbol": "ETHUSDT",
                            "status": "TRADING",
                            "isSpotTradingAllowed": True,
                            "orderTypes": ["LIMIT_MAKER"],
                            "permissions": ["SPOT"],
                            "filters": [
                                {
                                    "filterType": "PRICE_FILTER",
                                    "tickSize": "0.01",
                                    "minPrice": "0.01",
                                },
                                {
                                    "filterType": "LOT_SIZE",
                                    "stepSize": "0.00001",
                                    "minQty": "0.0001",
                                },
                                {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
                                {"filterType": "MAX_NUM_ORDERS", "maxNumOrders": 100},
                            ],
                        }
                    ]
                },
            )
        return super().request(method, path, **kwargs)


def test_return_above_base_inventory_ceiling_retains_buy_until_stop(tmp_path):
    class ReturnVenue(_RepeatedVenue):
        stop_after = 625

    profile, directory, venue, status = _exercise(tmp_path, ReturnVenue, "1552")
    history = status["adaptation_history"]
    assert [event["phase"] for event in history] == ["CANCELLING", "RECONCILED", "ACTIVE"]
    assert history[0]["direction"] == "up"
    refusal = status["adaptation_refusal"]
    assert refusal["grid_id"] == profile.grid_id
    assert refusal["reason"] == "successor_admission"
    assert refusal["gate"] == "maximum_planned_inventory"
    assert refusal["gate_reason"] == "planned_inventory_exceeds_maximum_inventory"
    assert refusal["source_epoch_id"] == history[-1]["successor"]
    assert Decimal(refusal["source_reference"]) == 1552
    assert Decimal(refusal["reference"]) == 1550
    assert datetime.fromisoformat(history[-1]["at"]) < datetime.fromisoformat(refusal["at"])
    assert datetime.fromisoformat(refusal["at"]) <= venue.clock().value
    assert refusal["base_asset"] == "ETH"
    assert Decimal(refusal["base_holdings"]) == Decimal(refusal["reserved_base"]) == 0
    assert Decimal(refusal["retained_base"]) == 0
    signal = status["strategy"][profile.grid_id]["recenter"]
    assert signal["eligible"] and Decimal(signal["reference"]) == 1552
    assert list(map(Decimal, signal["closes"])) == [1550, 1550]
    original, successor = venue.placement_params
    # Returning to 1550 would require more base asset than this epoch permits.
    assert Decimal(original["quantity"]) > Decimal(successor["quantity"])
    # Admission counts both geometric BUY obligations. Only the lower BUY
    # is submitted because its paired SELL occupies the middle rung.
    quantities = list(map(Decimal, refusal["buy_quantities"]))
    assert quantities == [Decimal(original["quantity"]), Decimal("0.00967")]
    ceiling = Decimal(refusal["maximum_planned_inventory"])
    assert ceiling == Decimal(successor["quantity"]) + Decimal("0.00966")
    assert sum(quantities) > ceiling
    assert [method for method, _ in venue.writes] == ["POST", "DELETE", "POST", "DELETE"]
    assert venue.writes[-1][1] >= venue.stop_after
    assert [p["origClientOrderId"] for p in venue.cancel_params] == [
        original["newClientOrderId"],
        successor["newClientOrderId"],
    ]
    terminal = _read(directory / "financial-terminal.json")
    assert terminal["report_readiness"]["consistent"] is True
    assert (
        not terminal["unexplained_native_differences"] and not terminal["unsettled_native_deltas"]
    )
    [grid] = terminal["grids"]
    assert not grid["fills"] and not grid["fees_by_asset"]
    assert grid["history_limits"]["inventory_lots_total"] == 0
    assert (
        Decimal(grid["balance_breakdown"]["USDT"]["available"]) == profile.allocated_quote.decimal
    )
    assert Decimal(grid["balance_breakdown"]["USDT"]["reserved"]) == 0


def test_timing_observations_record_only_distinct_boundaries(tmp_path):
    from types import SimpleNamespace
    from gridlab.runtime.testnet_bootstrap_policy import default_testnet_bootstrap_policy

    observations = []
    app = SimpleNamespace(
        status={"predecessor": {"epochs": ["old"]}},
        path=tmp_path,
        _timing_observations={},
        _event=lambda path, name, **event: observations.append(event),
    )
    budget = AccountEpochBudget(
        tmp_path / "fixture.json", DomainTime(NOW.value - timedelta(days=1))
    )
    budget.reserve("first", "old", "new", NOW)
    adaptive = SimpleNamespace(budget=budget, started={"eth": NOW}, completed={"eth": [NOW]})
    policy = default_testnet_bootstrap_policy().adaptation_policy
    epoch = SimpleNamespace(
        epoch_id="new",
        plan=SimpleNamespace(reference_price=SimpleNamespace(decimal=Decimal("100.01"))),
        configuration=SimpleNamespace(adaptation_policy=policy),
    )
    plan = SimpleNamespace(proposals=[SimpleNamespace(grid_id="eth", epoch=epoch)])

    def observe(micros):
        instant = DomainTime(NOW.value + timedelta(microseconds=micros))
        CampaignApplication._observe_epoch_timing(app, adaptive, plan, instant)
        return instant.identity_payload()

    observe(0)
    for delta in range(1, 200):
        observe(delta)
    before_cooldown = observe(119_999_999)
    cooldown = observe(120_000_000)
    observe(120_000_000)
    observe(0)
    before_residence = observe(299_999_999)
    residence = observe(300_000_000)
    assert len(observations) == 3
    initial, second, third = observations
    assert initial["account_budget_available"] is False
    assert second["account_budget_available"] is True
    assert second["previous_cutoff"] == before_cooldown
    assert second["at"] == initial["cooldown_until"] == cooldown
    assert third["previous_cutoff"] == before_residence
    assert third["at"] == initial["residence_until"] == residence
    assert third["local_transitions"] + third["inherited_transitions"] == third["policy_maximum"]
    assert third["account_reservations_today"] == 1
    assert len(app._timing_observations) == 1


def test_two_successors_block_third_move_in_same_day(tmp_path):
    profile, directory, venue, status = _exercise(
        tmp_path,
        _RepeatedVenue,
        "1548",
        delay_after_overlap=True,
    )
    history = status["adaptation_history"]
    assert [event["phase"] for event in history] == ["CANCELLING", "RECONCILED", "ACTIVE"] * 2
    assert [history[i]["direction"] for i in (0, 3)] == ["down", "up"]
    for start in (0, 3):
        trigger, _, active = history[start : start + 3]
        source = Decimal(trigger["source_reference"])
        target = Decimal(active["successor_reference"])
        closes = trigger["trigger_closes"]
        assert len(closes) == 2
        earlier, later = (datetime.fromisoformat(bar["at"]) for bar in closes)
        assert (later - earlier).total_seconds() == 60
        assert later <= datetime.fromisoformat(trigger["at"])
        values = [Decimal(bar["close"]) for bar in closes]
        assert trigger["regime"] == "RANGE_NORMAL"
        if trigger["direction"] == "down":
            assert max(*values, target) < source
        else:
            assert min(*values, target) > source
    assert history[2]["successor_reference"] == history[3]["source_reference"]
    assert [method for method, _ in venue.writes] == ["POST", "DELETE"] * 3
    first, cancel, second, recancel, third, stop = [at for _, at in venue.writes]
    assert first + 300 <= cancel < second and second + 300 <= recancel < third
    assert third + 300 < 960 < stop
    # The last two bars still signal an upward move after both timing guards expire.
    signal = status["strategy"][profile.grid_id]["recenter"]
    assert signal["eligible"] and Decimal(signal["reference"]) == 1550
    assert list(map(Decimal, signal["closes"])) == [1552, 1552]
    assert datetime.fromisoformat(signal["closed_at"]) == NOW.value + timedelta(minutes=16)
    epochs = [history[0]["source"], history[2]["successor"], history[5]["successor"]]
    timing = [
        row
        for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line))["type"] == "epoch_timing_observation"
    ]
    assert 3 <= len(timing) <= 11
    assert list(dict.fromkeys(row["epoch_id"] for row in timing)) == epochs
    assert timing[0]["account_reservations_today"] == 0
    assert timing[-1]["account_reservations_today"] == timing[-1]["local_transitions"] == 2
    # The per-grid cap still blocks a third move after the account cooldown.
    assert timing[-1]["account_budget_available"] is True
    assert timing[-1]["policy_maximum"] == 2
    assert timing[-1]["reference"] == history[5]["successor_reference"]
    [ledger] = tmp_path.glob("*.epochs.json")
    assert [r["successor"] for r in _read(ledger)["reservations"]] == epochs[1:]
    assert len(set(epochs)) == 3
    assert history[2]["authorization_id"] != history[5]["authorization_id"]
    assert history[2]["preview_digest"] != history[5]["preview_digest"]
    clients = [order["newClientOrderId"] for order in venue.placement_params]
    assert len(set(clients)) == 3
    assert [p["origClientOrderId"] for p in venue.cancel_params] == clients
    assert not venue.trades
    terminal = _read(directory / "financial-terminal.json")
    assert (
        not terminal["unexplained_native_differences"] and not terminal["unsettled_native_deltas"]
    )
    assert terminal["report_readiness"]["consistent"] is True
    [grid] = terminal["grids"]
    assert not grid["fills"] and not grid["fees_by_asset"]
    assert grid["history_limits"]["inventory_lots_total"] == 0
    assert (
        Decimal(grid["balance_breakdown"]["USDT"]["available"]) == profile.allocated_quote.decimal
    )
    assert Decimal(grid["balance_breakdown"]["USDT"]["reserved"]) == 0
    by_client = {order["client_order_id"]: order for order in grid["orders"]}
    assert set(by_client) == set(clients)
    assert [by_client[key]["epoch_id"] for key in clients] == epochs
    for i, key in enumerate(clients):
        order = by_client[key]
        assert str(venue.orders[key]["orderId"]) == str(order["venue_order_id"])
        assert order["side"] == "BUY" and order["execution_state"] == "CANCELLED"
        [reservation] = order["reservations"]
        assert (
            reservation["state"] == "RECONCILED_TERMINAL" and Decimal(reservation["quantity"]) == 0
        )
        if i < 2:
            intent, reconciled, active = history[3 * i : 3 * i + 3]
            assert intent["buys"] == [order["managed_order_id"]]
            assert intent["source"] == active["source"] == epochs[i]
            assert reconciled["successor"] == active["successor"] == epochs[i + 1]
