from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import (
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    normalize_binance_public_message,
)
from gridlab.runtime.isolated import IngressItemKind
from gridlab.runtime.market_data import MarketKline
from test_ticket108_process_next_canonical_orders import (
    AT,
    _admit_fill,
    _boot_runtime_with_accepted_initial_buy,
)

MINUTE_MS = 60_000


def _at(ms: int) -> DomainTime:
    return DomainTime(AT.value + timedelta(milliseconds=ms))


def _rest_candle(booted, open_ms: int) -> tuple[MarketKline, str, str]:
    """A REST-style candle: its own received time, not a live observation."""
    close_ms = open_ms + 59_999
    candle = MarketKline(
        schema_version="market-kline/v1",
        source_event_key=f"binance-spot:{booted.context.symbol}:kline:1m:{open_ms}",
        source_sequence=open_ms,
        symbol=booted.context.symbol,
        interval="1m",
        open_time_ms=open_ms,
        close_time_ms=close_ms,
        event_time=DomainTime(datetime.fromtimestamp(close_ms / 1000, tz=timezone.utc)),
        received_time=_at(0),
        open="100",
        high="101",
        low="99",
        close="100",
        volume="2",
    )
    row = json.dumps([open_ms, "100", "101", "99", "100", "2", close_ms], separators=(",", ":"))
    return candle, row, f"{open_ms:064x}"[-64:]


def _live_kline(booted, open_ms: int, received_ms: int):
    close_ms = open_ms + 59_999
    raw = json.dumps(
        {
            "stream": f"{booted.context.symbol.lower()}@kline_1m",
            "data": {
                "e": "kline",
                "E": close_ms + 1,
                "s": booted.context.symbol,
                "k": {
                    "t": open_ms,
                    "T": close_ms,
                    "s": booted.context.symbol,
                    "i": "1m",
                    "f": 1,
                    "L": 2,
                    "o": "100",
                    "c": "100",
                    "h": "101",
                    "l": "99",
                    "v": "2",
                    "n": 2,
                    "x": True,
                    "q": "200",
                    "V": "1",
                    "Q": "100",
                    "B": "0",
                },
            },
        },
        separators=(",", ":"),
    )
    record = normalize_binance_public_message(
        raw,
        config=BinancePublicMarketDataConfig(
            symbol=booted.context.symbol,
            kline_1m_enabled=True,
            max_exchange_event_age_seconds=2.0,
            max_exchange_future_skew_seconds=1.0,
        ),
        received_time=_at(received_ms),
        generation_identity=booted.generation.source_identity,
    )
    assert record is not None and record.closed_kline is not None
    return record


def _window_minutes(booted) -> int:
    policy = booted.seed.active_epoch.configuration.adaptation_policy
    return int(policy.observation_window / timedelta(minutes=1))


def _admit_bootstrap(booted, *, last_open_ms: int, count: int) -> None:
    rest = [
        _rest_candle(booted, last_open_ms - index * MINUTE_MS) for index in reversed(range(count))
    ]
    booted.runtime.admit_paper_bootstrap_candles(
        history_identity="sha256:" + "c" * 64,
        endpoint="https://data-api.binance.vision/api/v3/klines",
        response_payload_sha256="d" * 64,
        candles=tuple(item[0] for item in rest),
        row_payloads=tuple(item[1] for item in rest),
        row_payload_sha256=tuple(item[2] for item in rest),
    )


def _admit_live(booted, open_ms: int, received_ms: int):
    ingress = BinancePublicMarketDataRuntimeIngress(
        booted.runtime, policy_identity=booted.market_policy.identity
    )
    ingress.bind_generation(BinanceGenerationStarted(booted.generation))
    record = _live_kline(booted, open_ms, received_ms)
    receipt = ingress.admit_closed_kline(record, committed_at=_at(received_ms + 5))
    assert receipt.admitted, receipt
    entry = booted.runtime.process_next(committed_at=_at(received_ms + 10))
    assert entry is not None
    return record, ingress, entry


def _pending_observations(runtime):
    return [
        item
        for item in runtime.pending_ingress()
        if item.kind is IngressItemKind.ADAPTATION_OBSERVATION
    ]


def _first_live_open_ms() -> int:
    return int(AT.value.timestamp() * 1000) - MINUTE_MS


def test_bootstrap_candles_seed_the_first_live_window_with_rest_provenance(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    live_open = _first_live_open_ms()
    count = _window_minutes(booted)
    _admit_bootstrap(booted, last_open_ms=live_open - MINUTE_MS, count=count)

    with runtime._connect() as connection:
        rows = connection.execute(
            "SELECT source_sequence, history_identity, row_payload FROM paper_bootstrap_candles "
            "ORDER BY source_sequence"
        ).fetchall()
        live_rows = connection.execute(
            "SELECT COUNT(*) FROM runtime_ingress WHERE source_stream LIKE '%kline%'"
        ).fetchone()[0]
    assert [row[0] for row in rows] == [
        live_open - (count - index) * MINUTE_MS for index in range(count)
    ]
    assert {row[1] for row in rows} == {"sha256:" + "c" * 64}
    assert live_rows == 0  # REST candles are never ingress observations

    _record, _ingress, _entry = _admit_live(booted, live_open, 850)
    (observation_item,) = _pending_observations(runtime)
    observation = observation_item.adaptation_observation
    assert observation.complete and observation.observed_count == count
    assert observation.sequence_start == (live_open - (count - 1) * MINUTE_MS) // MINUTE_MS
    assert observation.sequence_end == live_open // MINUTE_MS
    assert observation_item.event.payload["bootstrap_history_identity"] == "sha256:" + "c" * 64


def test_bootstrap_admission_is_idempotent_and_rejects_a_conflicting_candle(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    live_open = _first_live_open_ms()
    _admit_bootstrap(booted, last_open_ms=live_open - MINUTE_MS, count=3)
    _admit_bootstrap(booted, last_open_ms=live_open - MINUTE_MS, count=3)
    candle, row, digest = _rest_candle(booted, live_open - MINUTE_MS)
    changed = replace(candle, close="100.5")
    with pytest.raises(ValueError, match="bootstrap_candle_conflict"):
        booted.runtime.admit_paper_bootstrap_candles(
            history_identity="sha256:" + "c" * 64,
            endpoint="https://data-api.binance.vision/api/v3/klines",
            response_payload_sha256="d" * 64,
            candles=(changed,),
            row_payloads=(row,),
            row_payload_sha256=(digest,),
        )
    with booted.runtime._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM paper_bootstrap_candles").fetchone()[0] == 3


def test_window_rolls_from_rest_candles_into_live_candles_without_gap_or_duplicate(
    tmp_path,
) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    live_open = _first_live_open_ms()
    count = _window_minutes(booted)
    _admit_bootstrap(booted, last_open_ms=live_open - MINUTE_MS, count=count)

    windows = []
    for index in range(2):
        _admit_live(booted, live_open + index * MINUTE_MS, 850 + index * MINUTE_MS)
        (item,) = _pending_observations(runtime)
        windows.append(item)
        assert runtime.process_next(committed_at=_at(900 + index * MINUTE_MS)) is not None
    first, second = (item.adaptation_observation for item in windows)
    assert first.observed_count == second.observed_count == count
    assert first.sequence_end == live_open // MINUTE_MS
    assert second.sequence_start == first.sequence_start + 1
    assert second.sequence_end == first.sequence_end + 1
    assert "bootstrap_history_identity" in windows[0].event.payload
    # The second window still reaches back into the REST history by one candle.
    assert "bootstrap_history_identity" in windows[1].event.payload


def test_missing_interval_at_the_handoff_is_a_durable_refusal(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    live_open = _first_live_open_ms()
    count = _window_minutes(booted)
    # REST history ends two minutes before the live candle: one minute is missing.
    _admit_bootstrap(booted, last_open_ms=live_open - 2 * MINUTE_MS, count=count)

    _record, _ingress, entry = _admit_live(booted, live_open, 850)
    assert entry.transition_payload["kind"] == "paper-adaptation-refusal/v1"
    assert (
        entry.transition_payload["refusal_reason"] == "paper_adaptation_window_invalid:ValueError"
    )
    assert not _pending_observations(runtime)
    assert runtime.projection().dispatch_interlock_active


def test_boundary_duplicate_never_enters_the_window_twice(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    live_open = _first_live_open_ms()
    count = _window_minutes(booted)
    # The newest REST candle repeats the first live candle's interval.
    _admit_bootstrap(booted, last_open_ms=live_open, count=count)

    _record, _ingress, _entry = _admit_live(booted, live_open, 850)
    (item,) = _pending_observations(runtime)
    observation = item.adaptation_observation
    assert observation.sequence_end == live_open // MINUTE_MS
    assert observation.observed_count == count
    assert observation.sequence_end - observation.sequence_start == count - 1


def test_exchange_stamp_ahead_of_local_clock_within_skew_still_builds_the_window(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    live_open = _first_live_open_ms()
    _admit_bootstrap(booted, last_open_ms=live_open - MINUTE_MS, count=_window_minutes(booted))
    ingress = BinancePublicMarketDataRuntimeIngress(
        runtime, policy_identity=booted.market_policy.identity
    )
    ingress.bind_generation(BinanceGenerationStarted(booted.generation))
    # Received 250 ms before the exchange event stamp: a behind local clock.
    record = _live_kline(booted, live_open, -250)
    assert ingress.admit_closed_kline(record, committed_at=_at(20)).admitted
    assert runtime.process_next(committed_at=_at(30)) is not None
    assert len(_pending_observations(runtime)) == 1
    assert not runtime.projection().dispatch_interlock_active


def test_adaptation_completed_before_start_is_retained_without_freezing(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    live_open = _first_live_open_ms()
    _admit_bootstrap(booted, last_open_ms=live_open - MINUTE_MS, count=_window_minutes(booted))
    runtime.recover(recovered_at=_at(5))
    assert runtime.projection().runtime_phase.value == "FROZEN_READY"

    _admit_live(booted, live_open, 850)
    entry = runtime.process_next(committed_at=_at(860))
    assert entry is not None
    assert entry.transition_payload["kind"] == "paper-adaptation-observation-retained/v1"
    assert runtime.projection().runtime_phase.value == "FROZEN_READY"
    assert not runtime.command_states() or all(
        state.lifecycle.value != "DISPATCHED" for state in runtime.command_states()
    )


def test_early_full_fill_reacts_using_durable_bootstrap_adaptation(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    live_open = _first_live_open_ms()
    _admit_bootstrap(booted, last_open_ms=live_open - MINUTE_MS, count=_window_minutes(booted))
    _admit_live(booted, live_open, 850)  # fewer than a window of live candles
    assert runtime.process_next(committed_at=_at(860)) is not None  # the observation

    _admit_fill(booted)
    entry = runtime.process_next(committed_at=_at(920))
    assert entry is not None
    payload = entry.transition_payload
    assert payload["kind"] == "paper-canonical-order-decision/v1"
    assert payload.get("refusal_reason") is None
    assert payload["paper_market_effects"]["allocation_fill_ids"]
    assert entry.changed_commands
    assert not runtime.projection().dispatch_interlock_active
