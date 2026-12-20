from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

import pytest

from gridlab.accounting.allocation import Account, AccountBalance, AllocationProjection
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.candle_simulation import CandleBar
from gridlab.canonical.configuration import Spacing
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.safety import (
    AllowedCommandClass,
    LifecycleFacts,
    SafetyEvaluation,
    SafetyPosture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet_symbol_decisions import (
    TestnetCandleInput,
    TestnetClosedCandleWindow,
    TestnetSymbolFeedScheduler,
    TestnetSymbolVenueRules,
    build_testnet_grid_proposal,
)
from gridlab.runtime.testnet_profiles import TestnetGridProfile as _TestnetGridProfile
from gridlab.runtime.testnet_profiles import load_testnet_account_manifest
from gridlab.runtime.testnet_bootstrap_policy import (
    TestnetGridBootstrapPolicy as _TestnetGridBootstrapPolicy,
    default_testnet_bootstrap_policy,
)
from gridlab.runtime.binance_public import BinancePublicMarketDataConfig, normalize_binance_public_message
from gridlab.runtime.market_data import DepthDerivedBBOObservation
from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolMarketRouter


_MANIFEST = load_testnet_account_manifest(
    Path(__file__).parents[1] / "examples" / "testnet-multi-grid" / "account.example.json"
)


def _normalized_public_event(symbol: str, kind: str, generation: str, received: DomainTime):
    stream = f"{symbol.lower()}@{kind}"
    if kind == "kline_1m":
        opened_ms = int(received.value.timestamp() * 1000) // 60_000 * 60_000 - 60_000
        data = {
            "e": "kline", "E": int(received.value.timestamp() * 1000), "s": symbol,
            "k": {"t": opened_ms, "T": opened_ms + 59_999, "s": symbol, "i": "1m",
                  "f": 1, "L": 2, "o": "2000", "c": "2000", "h": "2001",
                  "l": "1999", "v": "1", "n": 2, "x": True,
                  "q": "2000", "V": "1", "Q": "2000", "B": "0"},
        }
        config = BinancePublicMarketDataConfig(symbol=symbol, kline_1m_enabled=True)
    else:
        stream = f"{symbol.lower()}@bookTicker"
        data = {"u": 7, "s": symbol, "b": "2000", "B": "1", "a": "2001", "A": "1"}
        config = BinancePublicMarketDataConfig(symbol=symbol)
    raw = json.dumps({"stream": stream, "data": data}, separators=(",", ":"))
    return normalize_binance_public_message(
        raw, config=config, received_time=received, generation_identity=generation
    )

def _ex(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _profile(
    *,
    grid_id: str,
    symbol: str,
    allocation_id: str,
    allocated_quote: str,
    levels: int,
    principal: str,
    fee_reserve: str,
    spacing: Spacing = Spacing.GEOMETRIC,
) -> _TestnetGridProfile:
    source = next(grid for grid in _MANIFEST.grids if grid.symbol == symbol)
    return replace(
        source,
        grid_id=grid_id,
        allocation_id=allocation_id,
        allocated_quote=_ex(allocated_quote, "quote_quantity"),
        level_count_including_bounds=levels,
        spacing=spacing,
        principal_quote=_ex(principal, "quote_quantity"),
        fee_reserve_quote=_ex(fee_reserve, "quote_quantity"),
    )


def _policy() -> _TestnetGridBootstrapPolicy:
    return default_testnet_bootstrap_policy()


def _window(symbol: str, generation: str, now: DomainTime, start_sequence: int) -> TestnetClosedCandleWindow:
    reference = Decimal("2000") if symbol == "ETHUSDT" else Decimal("50000")
    candles = tuple(
        CandleBar(
            sequence=start_sequence + index,
            closed_at=DomainTime(now.value - timedelta(minutes=5 - index)),
            open=_ex(format(reference, "f"), "price"),
            high=_ex(format(reference * Decimal("1.001"), "f"), "price"),
            low=_ex(format(reference * Decimal("0.999"), "f"), "price"),
            close=_ex(format(reference, "f"), "price"),
            volume=_ex("10", "base_quantity"),
        )
        for index in range(6)
    )
    return TestnetClosedCandleWindow(
        symbol=symbol,
        generation_identity=generation,
        interval="1m",
        candles=candles,
        received_at=now,
    )


def _rules(symbol: str, now: DomainTime) -> TestnetSymbolVenueRules:
    is_eth = symbol == "ETHUSDT"
    return TestnetSymbolVenueRules(
        symbol=symbol,
        evidence=VenueRuleEvidence(
            schema_version="venue-rules/v1",
            source=EventSource("binance-testnet", f"exchangeInfo:{symbol}"),
            observed_at=now,
            environment="testnet",
            tick_size=_ex("0.01" if is_eth else "0.10", "price_increment"),
            step_size=_ex("0.00001" if is_eth else "0.000001", "quantity_increment"),
            minimum_price=_ex("0.01", "price"),
            maximum_price=None,
            minimum_quantity=_ex("0.0001" if is_eth else "0.000001", "base_quantity"),
            maximum_quantity=None,
            minimum_notional=_ex("5", "quote_quantity"),
            maximum_notional=None,
            max_open_orders=100,
        ),
    )


def _allocation(profile: _TestnetGridProfile, run_id: str) -> AllocationProjection:
    empty = AllocationProjection.initial(run_id, profile.allocation_id)
    return replace(
        empty,
        balances=(
            AccountBalance("USDT", Account.AVAILABLE, profile.allocated_quote.decimal),
        ),
    )


def _safety(state: AdaptationState, now: DomainTime) -> SafetyEvaluation:
    return SafetyEvaluation(
        schema_version="safety-evaluation/v1",
        decision_time=now,
        input_fingerprint=content_identity("ticket167-safety-input/v1", {"at": now}),
        posture=SafetyPosture.NORMAL,
        hazards=(),
        reason_codes=(),
        loss_warning=False,
        daily_loss_latched=False,
        run_drawdown_latched=False,
        global_stop_latched=False,
        allowed_command_classes=(
            AllowedCommandClass.EXPOSURE_INCREASING,
            AllowedCommandClass.PLACEMENT,
        ),
        placement_allowed=True,
        replacement_allowed=True,
        downward_bound_shift_allowed=True,
        fixed_quote_sizing_increase_allowed=False,
        permitted_recovery_obligation_ids=(),
        clock_offset=_ex("0", "seconds"),
        scheduling_delay=_ex("0", "seconds"),
        round_trip_latency=_ex("0", "seconds"),
        lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=state,
            epoch_transition_state="STABLE",
            runtime_lifecycle="ACTIVE",
            reconciliation_state="RECONCILED",
        ),
        freshness=(),
        venue_evidence_id="ticket167-synthetic-venue-evidence",
        wind_down_deadline=None,
    )


def _proposal(profile: _TestnetGridProfile, now: DomainTime):
    window = _window(profile.symbol, f"generation-{profile.symbol}", now, 100)
    return build_testnet_grid_proposal(
        profile=profile,
        policy=_policy(),
        candles=window,
        venue_rules=_rules(profile.symbol, now),
        bootstrap_evidence=BootstrapEvidence(
            schema_version="bootstrap-evidence/v1",
            complete=True,
            net_base_confirmed=_ex("0", "base_quantity"),
            evidence_id=f"bootstrap-{profile.grid_id}",
        ),
        allocation=_allocation(profile, f"run-{profile.grid_id}"),
        safety=_safety(AdaptationState.RANGE_NORMAL, now),
        run_id=f"run-{profile.grid_id}",
        allocation_id=profile.allocation_id,
        decision_time=now,
    )


def test_distinct_profiles_produce_real_symbol_bound_canonical_proposals_alone_and_interleaved():
    now = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
    eth = _profile(
        grid_id="eth-a", symbol="ETHUSDT", allocation_id="alloc-eth",
        allocated_quote="60.00", levels=3, principal="10.00", fee_reserve="1.00",
    )
    btc = _profile(
        grid_id="btc-b", symbol="BTCUSDT", allocation_id="alloc-btc",
        allocated_quote="75.00", levels=5, principal="12.50", fee_reserve="2.00",
        spacing=Spacing.ARITHMETIC,
    )

    isolated_eth = _proposal(eth, now)
    isolated_btc = _proposal(btc, now)
    interleaved = tuple(_proposal(profile, now) for profile in (eth, btc, eth, btc))

    assert interleaved == (isolated_eth, isolated_btc, isolated_eth, isolated_btc)
    assert isolated_eth.strategy_configuration.rung_count == 3
    assert isolated_eth.strategy_configuration.spacing is Spacing.GEOMETRIC
    assert isolated_eth.strategy_configuration.fixed_quote_principal == eth.principal_quote
    assert isolated_btc.strategy_configuration.rung_count == 5
    assert isolated_btc.strategy_configuration.spacing is Spacing.ARITHMETIC
    assert isolated_btc.strategy_configuration.fixed_quote_principal == btc.principal_quote
    assert isolated_eth.epoch.venue_rules.tick_size != isolated_btc.epoch.venue_rules.tick_size
    assert isolated_eth.decision.intents and isolated_btc.decision.intents
    assert {intent.side for intent in isolated_eth.decision.intents} == {"BUY"}
    assert {intent.side for intent in isolated_btc.decision.intents} == {"BUY"}
    assert isolated_eth.cause.event_id != isolated_btc.cause.event_id

    changed_eth = replace(eth, level_count_including_bounds=4)
    changed_eth_proposal = _proposal(changed_eth, now)
    assert changed_eth.effective_profile_id != eth.effective_profile_id
    assert changed_eth_proposal.strategy_configuration.rung_count == 4
    assert changed_eth_proposal.epoch.epoch_id != isolated_eth.epoch.epoch_id
    assert changed_eth_proposal.decision != isolated_eth.decision
    assert _proposal(btc, now) == isolated_btc


def test_normalized_market_router_keeps_quote_depth_and_generation_state_symbol_local():
    now = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
    eth = _profile(grid_id="eth-a", symbol="ETHUSDT", allocation_id="a-eth",
                   allocated_quote="60", levels=3, principal="10", fee_reserve="1")
    btc = _profile(grid_id="btc-b", symbol="BTCUSDT", allocation_id="a-btc",
                   allocated_quote="75", levels=5, principal="12.5", fee_reserve="2",
                   spacing=Spacing.ARITHMETIC)
    router = TestnetSymbolMarketRouter(
        profiles=(eth, btc), generation_by_symbol={"ETHUSDT": "eth-g1", "BTCUSDT": "btc-g1"}
    )

    eth_quote = _normalized_public_event("ETHUSDT", "bookTicker", "eth-g1", now)
    btc_candle = _normalized_public_event("BTCUSDT", "kline_1m", "btc-g1", now)
    assert eth_quote is not None and btc_candle is not None
    assert router.receive_market_event(eth_quote).accepted
    assert router.receive_market_event(btc_candle).accepted
    assert router.latest_quote("ETHUSDT") is not None
    assert router.latest_quote("BTCUSDT") is None
    assert router.receive_market_event(eth_quote).reason == "market_quote_out_of_order"
    assert router.scheduler.next_candle(now=now).market_input.symbol == "BTCUSDT"

    generation = f"sha256:{'a' * 64}"
    depth = DepthDerivedBBOObservation(
        schema_version="market-depth-derived-bbo/v1",
        source_event_key=f"binance-depth-derived-bbo:ETHUSDT:{generation}:101",
        source_sequence_scope=f"depth-derived:{generation}", source_sequence=101,
        symbol="ETHUSDT", depth_generation_identity=generation,
        transport_generation_identity="eth-g1", snapshot_identity=f"sha256:{'b' * 64}",
        snapshot_last_update_id=100, snapshot_limit=2, first_update_id=100, final_update_id=101,
        event_time=now, received_time=now, bid_price="2000", bid_quantity="1",
        ask_price="2001", ask_quantity="1", bid_coverage_bound="1999",
        ask_coverage_bound="2002", coverage_status="WITHIN_INITIAL_SNAPSHOT",
        derivation_rule_version="binance-depth-derived-bbo/v1", source_payload_identity="c" * 64,
    )
    assert router.receive_depth_observation(depth).accepted
    assert router.latest_quote("ETHUSDT") == eth_quote.best_bid_offer
    assert router.accepted_depth("ETHUSDT") == depth
    assert router.receive_depth_observation(depth).reason == "market_depth_out_of_order"
    btc_quote = _normalized_public_event("BTCUSDT", "bookTicker", "btc-g1", now)
    assert btc_quote is not None and router.receive_market_event(btc_quote).accepted
    mislabeled_quote = replace(eth_quote, book_ticker=btc_quote.book_ticker)
    assert router.receive_market_event(mislabeled_quote).reason == "market_quote_scope_mismatch"
    assert router.latest_quote("ETHUSDT") == eth_quote.best_bid_offer
    router.rebind_after_verified_overlap(
        symbol="ETHUSDT", generation_identity="eth-g2", after_sequence=None, after_closed_at=None
    )
    assert router.latest_quote("ETHUSDT") is None
    assert router.accepted_depth("ETHUSDT") is None
    assert router.latest_quote("BTCUSDT") == btc_quote.best_bid_offer
    stale_eth_quote = _normalized_public_event("ETHUSDT", "bookTicker", "eth-g1", now)
    assert stale_eth_quote is not None
    assert router.receive_market_event(stale_eth_quote).reason == "market_generation_mismatch"
    wrong_generation = _normalized_public_event("BTCUSDT", "bookTicker", "eth-g1", now)
    wrong_symbol = _normalized_public_event("LTCUSDT", "bookTicker", "ltc-g1", now)
    assert wrong_generation is not None and wrong_symbol is not None
    assert router.receive_market_event(wrong_generation).reason == "market_generation_mismatch"
    assert router.receive_market_event(wrong_symbol).reason == "unknown_market_symbol"


def _feed_input(
    grid_id: str,
    symbol: str,
    sequence: int,
    now: DomainTime,
    *,
    received_at: DomainTime | None = None,
    generation: str = "g1",
    closed_at: DomainTime | None = None,
) -> TestnetCandleInput:
    close = closed_at or DomainTime(now.value - timedelta(minutes=12 - sequence))
    price = "2000" if symbol == "ETHUSDT" else "50000"
    return TestnetCandleInput(
        grid_id=grid_id,
        symbol=symbol,
        generation_identity=generation,
        candle=CandleBar(
            sequence=sequence,
            closed_at=close,
            open=_ex(price, "price"),
            high=_ex(price, "price"),
            low=_ex(price, "price"),
            close=_ex(price, "price"),
            volume=_ex("10", "base_quantity"),
        ),
        received_at=received_at or now,
    )


def test_bounded_round_robin_is_fair_and_evaluates_each_decision_key_once():
    now = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
    scheduler = TestnetSymbolFeedScheduler(maximum_pending_per_grid=3)
    scheduler.register_grid(grid_id="eth-a", symbol="ETHUSDT", generation_identity="g1", last_sequence=10)
    scheduler.register_grid(grid_id="btc-b", symbol="BTCUSDT", generation_identity="g1", last_sequence=10)
    items = (
        _feed_input("eth-a", "ETHUSDT", 11, now),
        _feed_input("eth-a", "ETHUSDT", 12, now),
        _feed_input("btc-b", "BTCUSDT", 11, now),
        _feed_input("btc-b", "BTCUSDT", 12, now),
    )
    for item in items:
        assert scheduler.enqueue(item).accepted

    scheduled = tuple(scheduler.next_candle(now=now) for _ in range(4))
    assert [item.market_input.grid_id for item in scheduled if item is not None] == [
        "eth-a", "btc-b", "eth-a", "btc-b",
    ]
    assert all(item is not None and item.new_exposure_allowed for item in scheduled)
    duplicate = scheduler.enqueue(items[0])
    assert not duplicate.accepted
    assert duplicate.reason == "duplicate_or_old_candle"
    assert scheduler.next_candle(now=now) is None


def test_symbol_gap_and_staleness_hold_only_that_grid_and_recover_with_watermark():
    now = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
    scheduler = TestnetSymbolFeedScheduler(maximum_market_age=timedelta(minutes=2))
    start = DomainTime(now.value - timedelta(minutes=2))
    scheduler.register_grid(
        grid_id="eth-a", symbol="ETHUSDT", generation_identity="g1",
        last_sequence=10, last_closed_at=start,
    )
    scheduler.register_grid(
        grid_id="btc-b", symbol="BTCUSDT", generation_identity="g1",
        last_sequence=10, last_closed_at=start,
    )
    assert scheduler.enqueue(_feed_input("eth-a", "ETHUSDT", 12, now)).accepted
    assert scheduler.enqueue(_feed_input("btc-b", "BTCUSDT", 11, now)).accepted
    gap = scheduler.next_candle(now=now)
    healthy = scheduler.next_candle(now=now)
    assert gap is not None and gap.refusal_reason == "symbol_candle_sequence_gap"
    assert healthy is not None and healthy.market_input.grid_id == "btc-b"
    assert healthy.new_exposure_allowed

    assert scheduler.enqueue(_feed_input("eth-a", "ETHUSDT", 11, now)).accepted
    recovered = scheduler.next_candle(now=now)
    after_gap = scheduler.next_candle(now=now)
    assert recovered is not None and recovered.market_input.candle.sequence == 11
    assert after_gap is not None and after_gap.market_input.candle.sequence == 12

    stale = TestnetSymbolFeedScheduler(maximum_market_age=timedelta(seconds=90))
    stale.register_grid(
        grid_id="eth-a", symbol="ETHUSDT", generation_identity="g1",
        last_sequence=10, last_closed_at=DomainTime(now.value - timedelta(minutes=3)),
    )
    stale.register_grid(grid_id="btc-b", symbol="BTCUSDT", generation_identity="g1", last_sequence=10)
    late = _feed_input(
        "eth-a", "ETHUSDT", 11, now,
        received_at=DomainTime(now.value - timedelta(seconds=30)),
        closed_at=DomainTime(now.value - timedelta(minutes=2)),
    )
    current = _feed_input("btc-b", "BTCUSDT", 11, now)
    assert stale.enqueue(late).accepted
    assert stale.enqueue(current).accepted
    stale_result = stale.next_candle(now=now)
    current_result = stale.next_candle(now=now)
    assert stale_result is not None and stale_result.refusal_reason == "symbol_closed_candle_stale"
    assert current_result is not None and current_result.market_input.grid_id == "btc-b"
    stale.reset_grid(
        grid_id="eth-a", generation_identity="g2", after_sequence=11,
        after_closed_at=late.candle.closed_at,
    )
    assert not stale.enqueue(replace(late, generation_identity="g1")).accepted

    with pytest.raises(ValueError, match="cannot roll back"):
        stale.reset_grid(
            grid_id="eth-a", generation_identity="g2", after_sequence=None,
            after_closed_at=late.candle.closed_at,
        )
    with pytest.raises(ValueError, match="cannot regress"):
        stale.reset_grid(
            grid_id="eth-a", generation_identity="g2", after_sequence=11,
            after_closed_at=DomainTime(late.candle.closed_at.value - timedelta(minutes=1)),
        )

    stale_receipt = TestnetSymbolFeedScheduler(maximum_market_age=timedelta(seconds=90))
    stale_receipt.register_grid(grid_id="eth-a", symbol="ETHUSDT", generation_identity="g1", last_sequence=10)
    late_receipt = _feed_input(
        "eth-a", "ETHUSDT", 11, now,
        received_at=DomainTime(now.value - timedelta(seconds=95)),
        closed_at=DomainTime(now.value - timedelta(minutes=2)),
    )
    assert stale_receipt.enqueue(late_receipt).accepted
    stale_receipt_result = stale_receipt.next_candle(now=now)
    assert stale_receipt_result is not None
    assert stale_receipt_result.refusal_reason == "symbol_market_evidence_stale"


def test_time_gap_and_queue_overflow_require_local_recovery_and_do_not_starve_peer():
    now = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
    scheduler = TestnetSymbolFeedScheduler(maximum_pending_per_grid=1)
    scheduler.register_grid(
        grid_id="eth-a", symbol="ETHUSDT", generation_identity="g1",
        last_sequence=10, last_closed_at=DomainTime(now.value - timedelta(minutes=2)),
    )
    scheduler.register_grid(grid_id="btc-b", symbol="BTCUSDT", generation_identity="g1", last_sequence=10)
    bad_time = _feed_input(
        "eth-a", "ETHUSDT", 11, now,
        closed_at=DomainTime(now.value - timedelta(seconds=30)),
    )
    assert scheduler.enqueue(bad_time).accepted
    time_gap = scheduler.next_candle(now=now)
    assert time_gap is not None and time_gap.refusal_reason == "symbol_candle_time_gap"
    overflow = scheduler.enqueue(_feed_input("eth-a", "ETHUSDT", 12, now))
    assert not overflow.accepted and overflow.reason == "symbol_candle_time_gap"
    with pytest.raises(ValueError, match="cannot roll back"):
        scheduler.reset_grid(
            grid_id="eth-a", generation_identity="g1", after_sequence=9,
            after_closed_at=DomainTime(now.value - timedelta(minutes=3)),
        )

    fresh_generation_input = _feed_input(
        "eth-a", "ETHUSDT", 11, now, generation="g2",
        closed_at=DomainTime(now.value - timedelta(minutes=1)),
    )
    scheduler.reset_grid(
        grid_id="eth-a", generation_identity="g2", after_sequence=10,
        after_closed_at=DomainTime(now.value - timedelta(minutes=2)),
    )
    assert scheduler.enqueue(fresh_generation_input).accepted
    assert scheduler.enqueue(_feed_input("btc-b", "BTCUSDT", 11, now)).accepted
    first = scheduler.next_candle(now=now)
    second = scheduler.next_candle(now=now)
    assert first is not None and second is not None
    assert {first.market_input.grid_id, second.market_input.grid_id} == {"eth-a", "btc-b"}

    bounded = TestnetSymbolFeedScheduler(maximum_pending_per_grid=1)
    bounded.register_grid(grid_id="eth-a", symbol="ETHUSDT", generation_identity="g1", last_sequence=10)
    bounded.register_grid(grid_id="btc-b", symbol="BTCUSDT", generation_identity="g1", last_sequence=10)
    assert bounded.enqueue(_feed_input("eth-a", "ETHUSDT", 11, now)).accepted
    full = bounded.enqueue(_feed_input("eth-a", "ETHUSDT", 12, now))
    assert not full.accepted and full.reason == "symbol_feed_queue_overflow"
    assert bounded.enqueue(_feed_input("btc-b", "BTCUSDT", 11, now)).accepted
    assert bounded.next_candle(now=now).market_input.grid_id == "btc-b"


def test_enqueue_rejects_receipt_that_precedes_the_closed_candle():
    now = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
    scheduler = TestnetSymbolFeedScheduler()
    scheduler.register_grid(grid_id="eth-a", symbol="ETHUSDT", generation_identity="g1", last_sequence=10)
    invalid = _feed_input(
        "eth-a", "ETHUSDT", 11, now,
        received_at=DomainTime(now.value - timedelta(minutes=2)),
        closed_at=DomainTime(now.value - timedelta(minutes=1)),
    )
    result = scheduler.enqueue(invalid)
    assert not result.accepted
    assert result.reason == "market_receipt_precedes_candle_close"


def test_shared_evidence_failure_blocks_new_exposure_without_dropping_candles():
    now = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
    scheduler = TestnetSymbolFeedScheduler()
    scheduler.register_grid(grid_id="eth-a", symbol="ETHUSDT", generation_identity="g1", last_sequence=10)
    scheduler.register_grid(grid_id="btc-b", symbol="BTCUSDT", generation_identity="g1", last_sequence=10)
    for item in (
        _feed_input("eth-a", "ETHUSDT", 11, now),
        _feed_input("btc-b", "BTCUSDT", 11, now),
    ):
        assert scheduler.enqueue(item).accepted

    scheduler.set_shared_evidence_failure("account_clock_uncertain")
    blocked = (scheduler.next_candle(now=now), scheduler.next_candle(now=now))
    assert all(item is not None for item in blocked)
    assert {item.refusal_reason for item in blocked if item is not None} == {
        "shared_evidence_failed:account_clock_uncertain",
    }
    assert all(item is not None and not item.new_exposure_allowed for item in blocked)
    scheduler.set_shared_evidence_failure(None)
    assert scheduler.next_candle(now=now) is None


@pytest.mark.parametrize("interval", ["5m", "1h"])
def test_proposal_rejects_unsupported_candle_interval(interval: str):
    now = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
    candles = _window("ETHUSDT", "g1", now, 100)
    with pytest.raises(ValueError, match="only closed 1m"):
        TestnetClosedCandleWindow(
            symbol="ETHUSDT",
            generation_identity="g1",
            interval=interval,
            candles=candles.candles,
            received_at=now,
        )
