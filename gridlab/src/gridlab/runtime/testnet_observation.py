"""Bounded multi-grid Spot Testnet observation with no order authority."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Generator
from concurrent.futures import Future
from contextlib import contextmanager, closing
import ctypes
from dataclasses import dataclass, field, replace, asdict
from datetime import timedelta
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import sqlite3
import sys
import threading
import time
from typing import Any
import uuid
from zoneinfo import ZoneInfo

from gridlab.accounting.allocation import (
    AllocationProjection,
    allocation_funding_batch,
    apply_posting_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.candle_simulation import CandleBar
from gridlab.canonical.configuration import Spacing
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.canonical.safety import (
    AllowedCommandClass,
    LifecycleFacts,
    SafetyEvaluation,
    SafetyPosture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_public import (
    BinanceConnectorIncident,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinancePublicKlineReadUnavailable,
    BinancePublicMarketEvent,
)
from gridlab.runtime.testnet import (
    TestnetGenerationLedger,
    testnet_account_marker_from_rest_snapshot,
)
from gridlab.runtime.testnet_application import (
    EnvironmentTestnetCredentialProvider,
    TestnetApplicationConfig,
    TestnetKlineBootstrap,
    TestnetKlineOverlapConflict,
    TestnetMarketPumpUnavailable,
    _TestnetMarketRecordPump,
    _create_testnet_rest_api,
    _read_testnet_clock_evidence,
    _redacted_kline_source,
    _start_testnet_read_task,
    _testnet_quote_age,
    _utc_now,
    reconcile_testnet_kline_overlap,
)
from gridlab.runtime.testnet_bootstrap_policy import default_testnet_bootstrap_policy
from gridlab.runtime.testnet_clock import TestnetClockUnavailable
from gridlab.runtime.testnet_observation_store import SQLiteTestnetObservationStore
from gridlab.runtime.testnet_private_api import TestnetApiError, TestnetRestEvidence
from gridlab.runtime.testnet_profiles import (
    TestnetGridProfile,
    load_testnet_account_manifest,
)
from gridlab.runtime.testnet_rules import (
    TestnetDiscoveryError,
    server_time_ms,
    venue_rules_from_exchange_info,
)
from gridlab.runtime.testnet_symbol_decisions import (
    TestnetCandleInput,
    TestnetClosedCandleWindow,
    TestnetSymbolFeedScheduler,
    TestnetSymbolVenueRules,
    build_testnet_grid_proposal,
)
from gridlab.runtime.testnet_transport import (
    OrderDisabledTestnetRestTransport,
    OrderDisabledTestnetUserStreamTransport,
    TestnetTransportError,
)
from gridlab.runtime.testnet_user_stream import (
    BinanceSpotTestnetUserDataStreamClient,
    TestnetStreamIdle,
    TestnetUserStreamError,
)


ROOT = Path(__file__).resolve().parents[4]
PAIR_COUNT = 2
FIVE_COUNT = 5
PAIR_SECONDS = 150
FIVE_SECONDS = 21_600
WARMUP_SECONDS = 180
DISK_RESERVE_BYTES = 2 * 1024**3
MAX_ACCOUNT_AGE = 5.0
MAX_QUOTE_AGE = 5.0
MAX_KLINE_RECEIPT_AGE = 15.0
MAX_KLINE_CLOSE_AGE = 75.0
READ_ERRORS = (TestnetApiError, TestnetTransportError, TestnetClockUnavailable, TimeoutError)
_ZERO_SECONDS = ExactDecimal.parse("0", kind="seconds")


def _wire_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _sync_control_parent(path: Path) -> None:
    """Make the published name durable. A sync failure must reach the caller."""
    if os.name != "posix":
        return
    descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".next")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(_wire_json(value) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    retry_until = time.monotonic() + 0.9
    retry_delays = (0.01, 0.02, 0.04, 0.08) + (0.1,) * 8
    for attempt, delay in enumerate(retry_delays):
        try:
            temporary.replace(path)
            break
        except PermissionError as exc:
            windows_sharing_error = getattr(exc, "winerror", None) in (5, 32, 33)
            if attempt >= 7 and (
                not windows_sharing_error
                or attempt == len(retry_delays) - 1
                or time.monotonic() + delay > retry_until
            ):
                raise
            time.sleep(delay)
    _sync_control_parent(path)


def _append_event(path: Path, name: str, **fields: Any) -> None:
    row = {"type": name, "recorded_at": _utc_now().identity_payload(), **fields}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(_wire_json(row) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


class ObservationRestTransport(OrderDisabledTestnetRestTransport):
    """Keep immutable read-only egress and count attempted requests without URLs or keys."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._requests: Counter[str] = Counter()
        self.denied = threading.Event()

    def request(self, method: str, path: str, **kwargs):
        if method != "GET" or path not in self._READ_PATHS:
            self.denied.set()
            raise PermissionError("order-disabled observation refused a REST operation")
        with self._lock:
            self._requests[path] += 1
        return super().request(method, path, **kwargs)

    def counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._requests)


def _configured_profiles() -> tuple[TestnetGridProfile, ...]:
    # Keep ETH/BTC's existing profile settings and use the five-grid SCALE
    # fixture's independent quantities, rung counts and spacing for its other symbols.
    source = load_testnet_account_manifest(
        ROOT / "gridlab/examples/testnet-multi-grid/account.example.json"
    )
    existing = {profile.symbol: profile for profile in source.grids}
    eth = existing["ETHUSDT"]
    extras = []
    for symbol, levels, spacing, principal in (
        ("ADAUSDT", 7, Spacing.GEOMETRIC, "12.00"),
        ("SOLUSDT", 3, Spacing.ARITHMETIC, "13.00"),
        ("XRPUSDT", 5, Spacing.GEOMETRIC, "14.00"),
    ):
        base = symbol.removesuffix("USDT").lower()
        extras.append(
            replace(
                eth,
                symbol=symbol,
                grid_id=f"{base}-observe",
                allocation_id=f"{base}-fixture",
                level_count_including_bounds=levels,
                spacing=spacing,
                allocated_quote=ExactDecimal.parse("100.00", kind="quote_quantity"),
                principal_quote=ExactDecimal.parse(principal, kind="quote_quantity"),
                local_max_open_buy_notional=ExactDecimal.parse("50.00", kind="quote_quantity"),
            )
        )
    return (eth, existing["BTCUSDT"], *extras)


def _verified_profiles(rest) -> tuple[tuple[TestnetGridProfile, TestnetSymbolVenueRules], ...]:
    response = rest.exchange_info()
    instruments = {
        row["symbol"]: row
        for row in response.body["symbols"]
        if row.get("status") == "TRADING"
        and row.get("isSpotTradingAllowed") is True
        and row.get("quoteAsset") == "USDT"
        and "LIMIT_MAKER" in row.get("orderTypes", ())
    }
    profiles = _configured_profiles()
    used = {profile.symbol for profile in profiles if profile.symbol in instruments}
    result = []
    for profile in profiles:
        if profile.symbol not in instruments:
            replacement = next(
                (
                    symbol
                    for symbol in ("BNBUSDT", "LTCUSDT", "DOGEUSDT", "LINKUSDT", "TRXUSDT")
                    if symbol in instruments and symbol not in used
                ),
                None,
            )
            if replacement is None:
                raise TestnetDiscoveryError("insufficient supported Testnet instruments")
            profile = replace(profile, symbol=replacement)
            used.add(replacement)
        rules = venue_rules_from_exchange_info(
            response.body,
            symbol=profile.symbol,
            source=EventSource("binance-testnet", f"exchangeInfo:{profile.symbol}"),
            observed_at=response.received_at,
        )
        result.append((profile, TestnetSymbolVenueRules(profile.symbol, rules)))
    return tuple(result)


def _account_marker(receipt: TestnetRestEvidence):
    return testnet_account_marker_from_rest_snapshot(receipt.body, ())


def _persist_account(store, run_id: str, sequence: int, evidence: TestnetRestEvidence) -> None:
    body = evidence.body
    store.append_balance_snapshot(
        receipt_id=f"{run_id}/account/{sequence}",
        received_at=evidence.received_at.identity_payload(),
        balance_body={"balances": body["balances"]},
        metadata={
            "kind": "account_snapshot",
            "source_channel": "binance-testnet-rest-account",
            "venue_update_time": str(body["updateTime"]),
            "source_payload_sha256": hashlib.sha256(
                evidence.raw_payload.encode("utf-8")
            ).hexdigest(),
            "commission_rates_json": _wire_json(
                {
                    key: body[key]
                    for key in (
                        "makerCommission",
                        "takerCommission",
                        "buyerCommission",
                        "sellerCommission",
                        "commissionRates",
                    )
                    if key in body
                }
            ),
            "account_permissions_json": _wire_json(
                {
                    key: body[key]
                    for key in (
                        "accountType",
                        "canTrade",
                        "canDeposit",
                        "canWithdraw",
                        "permissions",
                        "requireSelfTradePrevention",
                    )
                    if key in body
                }
            ),
        },
    )


def _closed_bar(event: BinancePublicMarketEvent) -> CandleBar:
    if event.closed_kline is None:
        raise ObservationBlocked("market observation is missing its closed candle")
    return event.closed_kline.candle_bar


def _hypothetical_decision(
    grid: GridObservation,
    at: DomainTime,
    run_id: str,
    candle_sequence: int | None = None,
) -> dict[str, Any]:
    # The fixture principal only exists in a pure in-memory scenario. Canonical
    # proposal output is reduced to non-executable diagnostic fields.
    profile, rules = grid.profile, grid.rules
    fixture_id = f"{run_id}/{profile.grid_id}"
    projection = apply_posting_batch(
        AllocationProjection.initial(fixture_id, profile.allocation_id),
        allocation_funding_batch(
            run_id=fixture_id,
            allocation_id=profile.allocation_id,
            grid_plan_epoch_id="observation-only",
            source_event_id="hypothetical-fixture-funding",
            event_time=at,
            processing_position=1,
            assets={
                "USDT": ExactDecimal.parse(
                    format(profile.allocated_quote.decimal, "f"),
                    kind="native_asset_quantity",
                )
            },
        ),
    )
    events = tuple(
        event
        for event in grid.bars
        if candle_sequence is None or _closed_bar(event).sequence <= candle_sequence
    )
    if not events:
        raise ValueError("scheduled candle has no verified source window")
    window = TestnetClosedCandleWindow(
        profile.symbol,
        grid.generation,
        "1m",
        tuple(_closed_bar(event) for event in events),
        events[-1].received_time,
    )
    safety = SafetyEvaluation(
        schema_version="safety-evaluation/v1",
        decision_time=at,
        input_fingerprint=content_identity(
            "testnet-observation-scenario/v1",
            {
                "profile": profile.effective_profile_id,
                "candle": events[-1].source_event_key,
            },
        ),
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
        replacement_allowed=False,
        downward_bound_shift_allowed=False,
        fixed_quote_sizing_increase_allowed=False,
        permitted_recovery_obligation_ids=(),
        clock_offset=_ZERO_SECONDS,
        scheduling_delay=_ZERO_SECONDS,
        round_trip_latency=_ZERO_SECONDS,
        lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=AdaptationState.RANGE_NORMAL,
            epoch_transition_state="STABLE",
            runtime_lifecycle="ACTIVE",
            reconciliation_state="RECONCILED",
        ),
        freshness=(),
        venue_evidence_id=rules.evidence.evidence_id,
        wind_down_deadline=None,
    )
    proposal = build_testnet_grid_proposal(
        profile=profile,
        policy=default_testnet_bootstrap_policy(),
        candles=window,
        venue_rules=rules,
        bootstrap_evidence=BootstrapEvidence(
            schema_version="bootstrap-evidence/v1",
            complete=True,
            net_base_confirmed=ExactDecimal.parse("0", kind="base_quantity"),
            evidence_id=f"{fixture_id}/hypothetical-bootstrap",
        ),
        allocation=projection,
        safety=safety,
        run_id=fixture_id,
        allocation_id=profile.allocation_id,
        decision_time=at,
    )
    return {
        "result": "refused" if proposal.decision.refusal_reason else "evaluated",
        "strategy_configuration_id": proposal.strategy_configuration.configuration_id,
        "epoch_id": proposal.epoch.epoch_id,
        "hypothetical_intents": len(proposal.decision.intents),
        "decision_reason": proposal.decision.refusal_reason,
        "executable_intents": 0,
    }


@dataclass(slots=True)
class GridObservation:
    profile: TestnetGridProfile
    rules: TestnetSymbolVenueRules
    bootstrap: TestnetKlineBootstrap
    pump: _TestnetMarketRecordPump
    generation: str = ""
    bars: tuple[BinancePublicMarketEvent, ...] = ()
    last_quote: BinancePublicMarketEvent | None = None
    next_kline: float = 0.0
    pending: Future | None = None
    feed_count: int = 0
    decisions: int = 0
    last_evaluated: int = 0
    registered: bool = False
    exhausted: bool = False
    problem: str | None = None
    conflict_count: int = 0
    observed_stream_rows: dict[int, BinancePublicMarketEvent] = field(default_factory=dict)
    unresolved_conflict: BinancePublicMarketEvent | None = None
    conflict_attempts: int = 0
    last_conflict_signature: str | None = None

    def _fetch_window(self, generation: str, rest, clock) -> tuple[str, tuple]:
        venue_time = server_time_ms(rest.server_time().body)
        return generation, self.bootstrap.fetch_initial_window(
            generation_identity=generation,
            received_at=clock(),
            venue_server_time_ms=venue_time,
        )

    def pump_records(self, scheduler: TestnetSymbolFeedScheduler, events: Path) -> None:
        if self.exhausted:
            return
        for _ in range(24):
            try:
                item = self.pump.poll(timeout_seconds=0)
            except TestnetMarketPumpUnavailable:
                self.exhausted, self.problem = True, "public_reconnect_budget_exhausted"
                return
            if item is None:
                return
            if isinstance(item, BinanceGenerationStarted):
                self.generation = item.generation.source_identity
                self.last_quote = None
                self.next_kline = 0.0
                if not self.registered:
                    scheduler.register_grid(
                        grid_id=self.profile.grid_id,
                        symbol=self.profile.symbol,
                        generation_identity=self.generation,
                    )
                    self.registered = True
                self.problem = "pending_candle_continuity"
            elif isinstance(item, (BinanceGenerationClosed, BinanceConnectorIncident)):
                if isinstance(item, BinanceGenerationClosed) or item.fatal:
                    self.generation = ""
                    self.last_quote = None
                    self.problem = "public_market_continuity_interrupted"
            elif (
                isinstance(item, BinancePublicMarketEvent)
                and item.generation_identity == self.generation
            ):
                if item.best_bid_offer is not None:
                    self.last_quote = item
                    if (
                        not item.stream_name.startswith("rest")
                        and "@bookTicker" in item.stream_name
                    ):
                        self.feed_count += 1
                if item.closed_kline is not None:
                    self.feed_count += 1
                    self.observed_stream_rows[item.source_sequence] = item
                    if len(self.observed_stream_rows) > 4:
                        del self.observed_stream_rows[min(self.observed_stream_rows)]
                    self.next_kline = 0.0
                    _append_event(
                        events,
                        "stream_candle",
                        symbol=self.profile.symbol,
                        source=_redacted_kline_source(item),
                    )

    def refresh_window(self, now: float, rest, clock, scheduler, events: Path) -> None:
        if self.pending is not None and self.pending.done():
            try:
                generation, rows = self.pending.result()
                if generation == self.generation:
                    self._admit_window(rows, scheduler, events=events)
            except TestnetKlineOverlapConflict as error:
                self._retain_kline_conflict(error, events)
            except (ValueError, BinancePublicKlineReadUnavailable, *READ_ERRORS) as error:
                self.problem = f"kline_refresh:{type(error).__name__}"
                _append_event(
                    events, "kline_refresh_refused", symbol=self.profile.symbol, reason=self.problem
                )
            self.pending = None
        if self.generation and self.pending is None and now >= self.next_kline:
            self.next_kline = now + 9.0
            self.pending = _start_testnet_read_task(
                partial(self._fetch_window, self.generation, rest, clock)
            )

    def _retain_kline_conflict(self, error: TestnetKlineOverlapConflict, events: Path) -> None:
        self.problem = "conflicting_closed_candle"
        prior = error.prior_event
        self.unresolved_conflict = prior
        self.conflict_attempts = 1
        self.conflict_count += 1
        self.last_conflict_signature = json.dumps(
            error.details.get("differing_fields", {}),
            sort_keys=True,
            separators=(",", ":"),
        )
        _append_event(events, "candle_conflict", interval="1m", **error.details)

    def _confirm_unresolved_conflict(self, rows, events: Path | None) -> bool:
        """Keep the grid held until a refreshed window matches the retained row exactly."""
        prior = self.unresolved_conflict
        if prior is None:
            return True
        bar = prior.closed_kline
        if bar is None:
            return False

        retained_rows = [prior]
        # A newer copy of the same stream candle remains independent evidence;
        # it must agree too, even if the original row has left the rolling buffer.
        retained_rows.extend(
            event
            for event in self.observed_stream_rows.values()
            if event.source_sequence == prior.source_sequence and event is not prior
        )
        try:
            for retained in retained_rows:
                reconcile_testnet_kline_overlap(
                    previous_closed_klines=(retained,),
                    replacement_closed_klines=rows,
                )
        except TestnetKlineOverlapConflict as error:
            self.problem = "conflicting_closed_candle"
            self.conflict_attempts += 1
            if events is not None:
                retry = {
                    "symbol": self.profile.symbol,
                    "open_time_ms": bar.open_time_ms,
                    "attempt": self.conflict_attempts,
                    "outcome": "overlap_still_conflicts",
                }
                differing_fields = error.details.get("differing_fields")
                signature = json.dumps(
                    differing_fields or {}, sort_keys=True, separators=(",", ":")
                )
                if differing_fields and signature != self.last_conflict_signature:
                    retry["differing_fields"] = differing_fields
                    self.last_conflict_signature = signature
                _append_event(events, "candle_conflict_retry", **retry)
            return False
        except ValueError:
            # Missing overlap is not an independent bootstrap or recovery.
            self.problem = "conflicting_closed_candle"
            self.conflict_attempts += 1
            if events is not None:
                _append_event(
                    events,
                    "candle_conflict_retry",
                    symbol=self.profile.symbol,
                    open_time_ms=bar.open_time_ms,
                    attempt=self.conflict_attempts,
                    outcome="exact_overlap_unavailable",
                )
            return False

        attempts = self.conflict_attempts
        self.unresolved_conflict = None
        self.conflict_attempts = 0
        self.last_conflict_signature = None
        if events is not None:
            _append_event(
                events,
                "candle_conflict_resolved",
                symbol=self.profile.symbol,
                open_time_ms=bar.open_time_ms,
                attempts=attempts,
                resolution="exact_candle_overlap",
            )
        return True

    def _admit_window(self, rows, scheduler, *, events: Path | None = None) -> None:
        if not self._confirm_unresolved_conflict(rows, events):
            return
        by_sequence = {row.source_sequence: row for row in rows}
        if self.bars:
            reconcile_testnet_kline_overlap(
                previous_closed_klines=self.bars, replacement_closed_klines=rows
            )
        for sequence, stream_row in self.observed_stream_rows.items():
            if sequence in by_sequence:
                reconcile_testnet_kline_overlap(
                    previous_closed_klines=(stream_row,),
                    replacement_closed_klines=rows,
                )
        tail = rows[-1]
        if not self.bars or self.bars[-1].generation_identity != self.generation:
            prior = _closed_bar(self.bars[-1]) if self.bars else None
            scheduler.reset_grid(
                grid_id=self.profile.grid_id,
                generation_identity=self.generation,
                after_sequence=prior.sequence if prior else None,
                after_closed_at=prior.closed_at if prior else None,
            )
        # A new generation can replay a verified closure, but must never
        # count the same economic observation twice.
        for row in rows:
            if row.source_sequence > self.last_evaluated and (
                row.source_sequence == tail.source_sequence
                or self.bars
                and row.source_sequence > self.bars[-1].source_sequence
            ):
                scheduler.enqueue(
                    TestnetCandleInput(
                        grid_id=self.profile.grid_id,
                        symbol=self.profile.symbol,
                        generation_identity=self.generation,
                        candle=_closed_bar(row),
                        received_at=row.received_time,
                    )
                )
        self.bars, self.problem = rows, None

    def state(self, at: DomainTime) -> tuple[str, str | None]:
        if self.problem:
            return ("refused", self.problem)
        if not self.generation or not self.bars or self.last_quote is None:
            return ("unknown", "market_warmup")
        if not 0 <= _testnet_quote_age(self.last_quote, at).total_seconds() <= MAX_QUOTE_AGE:
            return ("refused", "quote_stale")
        bar = self.bars[-1]
        if not 0 <= (at.value - bar.received_time.value).total_seconds() <= MAX_KLINE_RECEIPT_AGE:
            return ("refused", "closed_candle_receipt_stale")
        if (
            not 0
            <= (at.value - _closed_bar(bar).closed_at.value).total_seconds()
            <= MAX_KLINE_CLOSE_AGE
        ):
            return ("refused", "closed_candle_stale")
        return ("ready", None)


class SharedObservation:
    """One authenticated account reader, one user-data subscription, one writer."""

    def __init__(self, path: Path, credential, rest, clock, transport, run_id: str) -> None:
        self.path, self.rest, self.clock, self.run_id = path, rest, clock, run_id
        self.transport = transport
        self.stop = threading.Event()
        self.connected = threading.Event()
        self.private_messages: queue.Queue = queue.Queue(maxsize=256)
        self.client = BinanceSpotTestnetUserDataStreamClient(
            OrderDisabledTestnetUserStreamTransport(),
            credential,
            clock=clock,
            timestamp_clock=clock,
        )
        self.private_thread: Future[None] | None = None
        self.pending: Future | None = None
        self.next_account = 0.0
        self.receipts = 0
        self.private_count = 0
        self.read_failure: str | None = None
        self.discontinuities = 0
        self.opening_orders = rest.open_orders()
        if not isinstance(self.opening_orders.body, list):
            raise ValueError("opening order evidence must be a complete authenticated list")
        if self.opening_orders.body:
            raise ObservationBlocked("opening account has orders with unverified ownership")
        self.opening = rest.account()
        self.latest = self.opening
        self.marker = _account_marker(self.opening)
        self.account_ledger = TestnetGenerationLedger(credential)
        generation = self.account_ledger.establish(self.marker, at=self.opening.received_at)
        self.scope_id = content_identity("local-testnet-observation-scope/v1", run_id)
        self.generation_id = generation.generation_id
        self.store = SQLiteTestnetObservationStore(
            path / "observations.sqlite3",
            account_scope_id=self.scope_id,
            generation_id=self.generation_id,
        )
        self._commit(self.opening)
        self.private_thread = _start_testnet_read_task(self._observe_private)

    def _commit(self, receipt: TestnetRestEvidence) -> None:
        started = time.monotonic()
        _persist_account(self.store, self.run_id, self.receipts + 1, receipt)
        self.last_commit_ms = (time.monotonic() - started) * 1000
        self.receipts += 1
        self.latest = receipt

    def _observe_private(self) -> None:
        for attempt in range(4):
            if self.stop.is_set():
                return
            connection = None
            try:
                connection = self.client.connect()
                self.connected.set()
                while not self.stop.is_set():
                    try:
                        frame = connection.receive()
                    except TestnetStreamIdle:
                        continue
                    self.private_messages.put_nowait(("frame", frame))
            except (TestnetUserStreamError, TestnetTransportError, TimeoutError) as error:
                self.private_messages.put_nowait(("disconnect", type(error).__name__))
            finally:
                self.connected.clear()
                if connection is not None:
                    connection.close()
            if self.stop.wait(min(4, 2**attempt)):
                return
        if not self.stop.is_set():
            self.private_messages.put_nowait(("disconnect", "private_reconnect_budget_exhausted"))

    def poll(self, now: float) -> None:
        if self.private_thread is None:
            raise ObservationBlocked("private observer has not started")
        if self.private_thread.done() and self.private_thread.exception() is not None:
            raise ObservationBlocked("private observer integrity failure")
        for _ in range(24):
            try:
                kind, item = self.private_messages.get_nowait()
            except queue.Empty:
                break
            if kind == "disconnect":
                self.discontinuities += 1
                _append_event(
                    self.path / "events.jsonl", "private_stream_interruption", reason=item
                )
                self.next_account = 0.0
                continue
            self.private_count += 1
            event = item.event
            _append_event(
                self.path / "events.jsonl",
                "private_observation",
                event_kind=event.get("e"),
                exchange_event_time=event.get("E"),
                received_at=item.received_at.identity_payload(),
                source_payload_sha256=hashlib.sha256(item.raw_payload.encode("utf-8")).hexdigest(),
            )
            if event.get("e") == "outboundAccountPosition":
                # This is an incremental update with only the changed assets.
                body = {
                    "balances": [
                        {"asset": row["a"], "free": row["f"], "locked": row["l"]}
                        for row in event["B"]
                    ]
                }
                self.store.append_balance_snapshot(
                    receipt_id=f"{self.run_id}/private/{self.private_count}",
                    received_at=item.received_at.identity_payload(),
                    balance_body=body,
                    metadata={
                        "kind": "account_increment",
                        "source_channel": "binance-testnet-private-stream",
                        "venue_update_time": str(event["u"]),
                    },
                )
            if event.get("e") in {"outboundAccountPosition", "balanceUpdate", "executionReport"}:
                self.read_failure = "account_activity_awaiting_signed_overlap"
                self.next_account = 0.0
        if self.pending is not None and self.pending.done():
            try:
                response = self.pending.result()
            except READ_ERRORS as error:
                self.read_failure = f"account_read:{type(error).__name__}"
            else:
                marker = _account_marker(response)
                if marker.update_time_ms < self.marker.update_time_ms:
                    raise ObservationBlocked("Testnet account generation changed")
                self._commit(response)
                if marker.balances_digest != self.marker.balances_digest:
                    raise ObservationBlocked(
                        "authenticated balances changed during exclusive read-only observation"
                    )
                self.marker = marker
                self.read_failure = None
            self.pending = None
            self.next_account = now + 1.0
        if self.pending is None and now >= self.next_account:
            self.pending = _start_testnet_read_task(self.rest.account)

    def state(self, at: DomainTime, discipline) -> tuple[str, str | None]:
        if not self.connected.is_set():
            return ("refused", "private_subscription_unavailable")
        if not discipline.placement_ready:
            return ("refused", "clock_validation_unhealthy")
        if self.read_failure:
            return ("refused", self.read_failure)
        if not 0 <= (at.value - self.latest.received_at.value).total_seconds() <= MAX_ACCOUNT_AGE:
            return ("refused", "account_receipt_stale")
        return ("ready", None)

    def final_comparison(self) -> dict[str, Any]:
        if self.pending is not None:
            try:
                self.pending.result(timeout=12)
            except READ_ERRORS:
                pass
        final_account = self.rest.account()
        self._commit(final_account)
        final_open = self.rest.open_orders()
        if not isinstance(final_open.body, list):
            raise ValueError("terminal order evidence is invalid")
        final_marker = _account_marker(final_account)
        before = {item["asset"]: item for item in self.opening.body["balances"]}
        after = {item["asset"]: item for item in final_account.body["balances"]}
        changed_assets = sum(
            before.get(asset) != after.get(asset) for asset in before.keys() | after.keys()
        )
        return {
            "complete": True,
            "opening_open_orders": len(self.opening_orders.body),
            "terminal_open_orders": len(final_open.body),
            "changed_asset_count": changed_assets,
            "balances_match": self.opening.body["balances"] == final_account.body["balances"],
            "generation_time_monotonic": final_marker.update_time_ms >= self.marker.update_time_ms,
            "opening_receipt_at": self.opening.received_at.identity_payload(),
            "terminal_receipt_at": final_account.received_at.identity_payload(),
        }

    def close(self) -> None:
        self.stop.set()
        if self.private_thread is not None:
            self.private_thread.result(timeout=20)


class ObservationBlocked(RuntimeError):
    """Operator-safe failure reason for a mandatory observation boundary."""


def _process_telemetry() -> dict[str, Any]:
    result: dict[str, Any] = {"cpu_seconds": round(time.process_time(), 4)}
    if sys.platform == "win32":
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("faults", wintypes.DWORD),
                *(
                    (name, ctypes.c_size_t)
                    for name in (
                        "peak_rss",
                        "rss",
                        "peak_paged",
                        "paged",
                        "peak_nonpaged",
                        "nonpaged",
                        "pagefile",
                        "peak_pagefile",
                    )
                ),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        counts = Counters()
        counts.size = ctypes.sizeof(counts)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(Counters),
            wintypes.DWORD,
        ]
        if psapi.GetProcessMemoryInfo(
            kernel.GetCurrentProcess(), ctypes.byref(counts), counts.size
        ):
            result.update(rss_bytes=counts.rss, peak_rss_bytes=counts.peak_rss)
    else:
        import resource

        result["peak_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    return result


def _disk_telemetry(path: Path, *, database_name: str = "observations.sqlite3") -> dict[str, int]:
    def size(name: str) -> int:
        item = path / name
        try:
            return item.stat().st_size
        except FileNotFoundError:
            return 0

    return {
        "db_bytes": size(database_name),
        "wal_bytes": size(f"{database_name}-wal"),
        "event_bytes": size("events.jsonl"),
    }


def _verify_observation_copy(path: Path, shared: SharedObservation) -> dict[str, Any]:
    original = path / "observations.sqlite3"
    copy = path / "verified-backup.sqlite3"
    with (
        closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(copy)) as destination,
    ):
        source.backup(destination)
        if destination.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ObservationBlocked("observation backup failed SQLite integrity")
    verified = SQLiteTestnetObservationStore(
        copy,
        account_scope_id=shared.scope_id,
        generation_id=shared.generation_id,
    )
    digest = hashlib.sha256()
    receipt_count = 0
    snapshots = verified.iter_balance_snapshots()
    originals = shared.store.iter_balance_snapshots()
    if not isinstance(snapshots, Generator) or not isinstance(originals, Generator):
        raise ObservationBlocked("backup replay requires a closeable snapshot stream")
    with closing(snapshots) as copied, closing(originals) as original_rows:
        for row, original_row in zip(copied, original_rows, strict=True):
            if row != original_row:
                raise ObservationBlocked(
                    "observation backup replay differed from the original stream"
                )
            digest.update(
                (
                    _wire_json(
                        [
                            row.receipt_id,
                            row.received_at,
                            row.balance_body_sha256,
                            row.metadata_sha256,
                        ]
                    )
                    + "\n"
                ).encode()
            )
            receipt_count += 1
    if verified.stats() != shared.store.stats() or not receipt_count:
        raise ObservationBlocked("observation backup replay did not match committed counts")
    return {
        "verified": True,
        "backup_bytes": copy.stat().st_size,
        "verified_receipts": receipt_count,
        "replay_digest": "sha256:" + digest.hexdigest(),
    }


def _observation_status(state):
    from gridlab.runtime.testnet_observation_monitor import ObservationEvidence

    return ObservationEvidence(state[0], (state[1],) if state[1] else ())


def _run_stage(
    path: Path,
    settings,
    credential,
    *,
    stop_file: Path,
    revision: str,
    release_digest: str,
    duration: int,
) -> dict[str, Any]:
    from gridlab.runtime.testnet_observation_monitor import TestnetObservationMonitor

    path.mkdir()
    events = path / "events.jsonl"
    run_id = uuid.uuid4().hex
    symbols = [profile.symbol for profile, _ in settings]
    decl = {
        "schema_version": "testnet-multi-grid-observation/v1",
        "pid": os.getpid(),
        "source_revision": revision,
        "release_digest": release_digest,
        "environment": "binance-spot-testnet",
        "order_authority": False,
        "symbols": symbols,
        "profiles": [profile.to_payload() for profile, _ in settings],
        "profile_fixture_symbols": [
            profile.symbol for profile in _configured_profiles()[: len(settings)]
        ],
        "run_id": run_id,
        "requested_measured_seconds": duration,
        "data_directory": str(path),
        "graceful_stop_file": str(stop_file),
    }
    _write_json(path / "manifest.json", decl)
    _write_json(path / "startup.json", {"phase": "starting", **decl})
    scheduler = TestnetSymbolFeedScheduler(maximum_market_age=timedelta(seconds=75))
    grids: dict[str, GridObservation] = {}
    shared = monitor = None
    report: dict[str, Any] = {
        **decl,
        "status": "BLOCKED",
        "terminal_comparison": {"complete": False},
    }
    cleanup: dict[str, str] = {}
    transport = ObservationRestTransport()
    deadline = None
    try:
        rest, discipline, clock = _create_testnet_rest_api(
            credential,
            local_clock=_utc_now,
            monotonic=time.monotonic,
            rest_api_factory=None,
            transport_factory=lambda: transport,
        )
        if discipline is None:
            raise ObservationBlocked("Testnet clock discipline unavailable")
        shared = SharedObservation(path, credential, rest, clock, transport, run_id)
        for profile, rules in settings:
            config = TestnetApplicationConfig(symbol=profile.symbol, base_asset=profile.symbol[:-4])
            grids[profile.grid_id] = GridObservation(
                profile,
                rules,
                TestnetKlineBootstrap(config=config, receipt_clock=clock),
                _TestnetMarketRecordPump(config, wall_clock=clock, rest_api=rest),
            )
        warmup = time.monotonic() + WARMUP_SECONDS
        next_sample = next_clock = 0.0
        pending_clock = None
        clock_failure = None
        disk_peak = 0
        next_disk = 0.0
        while True:
            now = time.monotonic()
            if stop_file.exists():
                raise ObservationBlocked("graceful operator stop")
            if transport.denied.is_set():
                raise ObservationBlocked("read-only egress rejected a disallowed operation")
            if deadline is not None and now >= deadline:
                report["status"] = "OBSERVED"
                break
            if deadline is None and now >= warmup:
                raise ObservationBlocked("startup deadline expired before all symbols proved ready")
            if now >= next_disk:
                next_disk = now + 10
                if shutil.disk_usage(path).free < DISK_RESERVE_BYTES:
                    raise ObservationBlocked("disk free space below protected reserve")
            if pending_clock is not None and pending_clock.done():
                try:
                    pending_clock.result()
                    clock_failure = None
                except READ_ERRORS as error:
                    clock_failure = f"clock_recheck:{type(error).__name__}"
                pending_clock = None
            if pending_clock is None and (now >= next_clock or discipline.validation_retry_due):
                next_clock = now + 12.0
                pending_clock = _start_testnet_read_task(
                    lambda: _read_testnet_clock_evidence(discipline, rest, clock)
                )

            shared.poll(now)
            for grid in grids.values():
                grid.pump_records(scheduler, events)
                grid.refresh_window(now, rest, clock, scheduler, events)
            at = clock()
            shared_state = (
                ("refused", clock_failure) if clock_failure else shared.state(at, discipline)
            )
            consistently_ready = shared_state[0] == "ready"
            scheduler.set_shared_evidence_failure(
                None if consistently_ready else str(shared_state[1])
            )
            while (scheduled := scheduler.next_candle(now=at)) is not None:
                item = scheduled.market_input
                grid = grids[item.grid_id]
                grid_state = grid.state(at)
                if not scheduled.new_exposure_allowed or grid_state[0] != "ready":
                    reason = scheduled.refusal_reason or grid_state[1]
                    evaluation = {"result": "refused", "reason": reason, "executable_intents": 0}
                else:
                    try:
                        evaluation = _hypothetical_decision(grid, at, run_id, item.candle.sequence)
                    except ValueError as error:
                        evaluation = {
                            "result": "refused",
                            "reason": str(error),
                            "executable_intents": 0,
                        }
                source_event = next(
                    (
                        event
                        for event in reversed(grid.bars)
                        if _closed_bar(event).sequence == item.candle.sequence
                    ),
                    None,
                )
                _append_event(
                    events,
                    "candle_evaluation",
                    symbol=grid.profile.symbol,
                    **evaluation,
                    at=at.identity_payload(),
                    candle_sequence=item.candle.sequence,
                    candle_close=item.candle.closed_at.identity_payload(),
                    candle_source=_redacted_kline_source(source_event)
                    if source_event is not None
                    else None,
                )
                grid.last_evaluated = item.candle.sequence * 60_000
                grid.decisions += 1

            if now >= next_sample:
                next_sample = now + 1.0
                grid_states = {grid.profile.symbol: grid.state(at) for grid in grids.values()}
                disk = _disk_telemetry(path)
                disk_peak = max(disk_peak, sum(disk.values()))
                metrics = {
                    "order_authority": False,
                    "executable_intents": 0,
                    "rest_reads": transport.counts(),
                    "shared_reason": shared_state[1],
                    "private_frames": shared.private_count,
                    "last_commit_ms": shared.last_commit_ms,
                    "account_receipt_at": shared.latest.received_at.identity_payload(),
                    "account_receipts": shared.receipts,
                    **asdict(shared.store.stats()),
                    "private_interruptions": shared.discontinuities,
                    "clock": discipline.report(),
                    "symbols": {
                        grid.profile.symbol: {
                            "market_observations": grid.feed_count,
                            "closed_candle_evaluations": grid.decisions,
                            "reason": grid_states[grid.profile.symbol][1],
                            "conflicts": grid.conflict_count,
                            "quote_received_at": grid.last_quote.received_time.identity_payload()
                            if grid.last_quote
                            else None,
                            "candle_received_at": grid.bars[-1].received_time.identity_payload()
                            if grid.bars
                            else None,
                        }
                        for grid in grids.values()
                    },
                    **disk,
                    "peak_working_disk_bytes": disk_peak,
                    **_process_telemetry(),
                }
                first_sample = monitor is None
                if first_sample:
                    if (
                        consistently_ready
                        and shared.receipts >= 2
                        and all(
                            grid.feed_count
                            and grid.decisions
                            and grid_states[grid.profile.symbol][0] == "ready"
                            for grid in grids.values()
                        )
                    ):
                        start = _utc_now().value
                        monitor = TestnetObservationMonitor(
                            path / "status.json",
                            tuple(symbols),
                            started_at_utc=start,
                            monotonic=time.monotonic,
                            wall_clock=lambda: _utc_now().value,
                            duration_seconds=duration,
                            checkpoint_seconds=300
                            if duration == FIVE_SECONDS
                            else min(60, duration),
                        )
                        deadline = monitor.deadline_monotonic
                        decl.update(
                            started_at_utc=start.isoformat(),
                            cutoff_utc=monitor.deadline_at_utc.isoformat(),
                            started_at_berlin=start.astimezone(
                                ZoneInfo("Europe/Berlin")
                            ).isoformat(),
                            cutoff_berlin=monitor.deadline_at_utc.astimezone(
                                ZoneInfo("Europe/Berlin")
                            ).isoformat(),
                            opening_account_receipts=shared.receipts,
                            opening_market_counts={
                                grid.profile.symbol: grid.feed_count for grid in grids.values()
                            },
                        )
                        _write_json(path / "manifest.json", decl)
                    else:
                        _write_json(path / "startup.json", {"phase": "starting", **metrics})
                if monitor is not None:
                    monitor.sample(
                        shared=_observation_status(shared_state),
                        grids={
                            symbol: _observation_status(status)
                            for symbol, status in grid_states.items()
                        },
                        completed_at_monotonic=monitor.started_at_monotonic
                        if first_sample
                        else None,
                        observed_at_utc=monitor.started_at_utc if first_sample else at.value,
                        metrics=metrics,
                    )
            time.sleep(0.03)
    except ObservationBlocked as error:
        report["blocker"] = str(error)
    except TestnetApiError as error:
        report["blocker"] = {
            "error": type(error).__name__,
            "status": error.status_code,
            "code": error.error_code,
        }
    except Exception as error:
        report["blocker"] = {
            "error": type(error).__name__,
            "detail": str(error) if isinstance(error, (ValueError, OSError)) else None,
        }
    finally:
        if monitor is not None:
            try:
                reason = (
                    "scheduled_cutoff"
                    if report["status"] == "OBSERVED"
                    else "observer_stopped_early"
                )
                persisted = monitor.finish(reason=reason)
                report["measurement"] = json.loads(persisted.read_text(encoding="utf-8"))
            except Exception as error:
                cleanup["monitor"] = type(error).__name__
        if shared is not None:
            try:
                report["terminal_comparison"] = shared.final_comparison()
            except Exception as error:
                cleanup["authenticated_terminal_check"] = type(error).__name__
            try:
                shared.close()
            except Exception as error:
                cleanup["private_stream"] = type(error).__name__
        closers = {key: _start_testnet_read_task(grid.pump.close) for key, grid in grids.items()}
        for key, closer in closers.items():
            try:
                closer.result(timeout=20)
            except Exception as error:
                cleanup[f"public_stream:{key}"] = type(error).__name__
        if shared is not None:
            try:
                report["backup_replay"] = _verify_observation_copy(path, shared)
                report["persistence"] = asdict(shared.store.stats())
            except Exception as error:
                cleanup["backup_replay"] = type(error).__name__
        report.update(
            decl,
            cleanup_failures=cleanup,
            rest_reads=transport.counts(),
            order_requests=0,
            disallowed_rest_attempt=transport.denied.is_set(),
            executable_intents=0,
            grids={
                grid.profile.symbol: {
                    "market_observations": grid.feed_count,
                    "closed_candle_evaluations": grid.decisions,
                    "candle_conflicts": grid.conflict_count,
                }
                for grid in grids.values()
            },
            **_disk_telemetry(path),
            **_process_telemetry(),
        )
        _write_json(path / "final.json", report)
    return report


@contextmanager
def _hold_host_awake(*, operator_managed_power=False, keep_display_awake=False):
    if os.name != "nt":
        raise ObservationBlocked("host power hold requires the Windows runner")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    class PowerStatus(ctypes.Structure):
        _fields_ = [
            ("ac_line", ctypes.c_byte),
            ("battery_flag", ctypes.c_byte),
            ("battery_percent", ctypes.c_byte),
            ("system_status", ctypes.c_byte),
            ("battery_life", ctypes.c_uint32),
            ("battery_full_life", ctypes.c_uint32),
        ]

    status = PowerStatus()
    if not operator_managed_power and (
        not kernel.GetSystemPowerStatus(ctypes.byref(status)) or status.ac_line != 1
    ):
        raise ObservationBlocked("Windows AC power is not confirmed")
    kernel.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
    kernel.SetThreadExecutionState.restype = ctypes.c_uint32
    # Modern Standby can suspend an idle private campaign after display idle
    # despite ES_SYSTEM_REQUIRED. Request ES_DISPLAY_REQUIRED for bounded
    # campaigns that explicitly need it. Explicit sleep and lock still apply.
    flags = 0x80000001 | (0x00000002 if operator_managed_power or keep_display_awake else 0)
    if not kernel.SetThreadExecutionState(flags):
        raise ObservationBlocked("Windows sleep inhibitor could not be acquired")
    try:
        yield
    finally:
        if not kernel.SetThreadExecutionState(0x80000000):
            raise ObservationBlocked("Windows sleep inhibitor release could not be confirmed")


def _pair_passed(result: dict[str, Any]) -> bool:
    terminal = result["terminal_comparison"]
    monitor = result.get("measurement", {})
    metrics = monitor.get("metrics", {})
    return (
        result["status"] == "OBSERVED"
        and not result["cleanup_failures"]
        and not result["disallowed_rest_attempt"]
        and terminal.get("complete") is True
        and terminal["terminal_open_orders"] == terminal["opening_open_orders"] == 0
        and terminal["balances_match"]
        and terminal["generation_time_monotonic"]
        and result.get("backup_replay", {}).get("verified") is True
        and monitor.get("state") == "terminal"
        and monitor.get("samples", 0) >= 2
        and monitor.get("write_failures", 1) == 0
        and monitor.get("checkpoint_count", 0) == monitor.get("checkpoints_expected", -1)
        and metrics.get("shared_reason") is None
        and metrics.get("account_receipts", 0) > result.get("opening_account_receipts", 0)
        and all(
            row["market_observations"] > result.get("opening_market_counts", {}).get(symbol, 0)
            and row["closed_candle_evaluations"]
            and symbol in metrics.get("symbols", {})
            and metrics["symbols"][symbol]["reason"] is None
            for symbol, row in result["grids"].items()
        )
    )


def _release_identity() -> str:
    sources = ROOT / "gridlab/src/gridlab"
    files = (*sources.rglob("*.py"), *(ROOT / "gridlab/examples/testnet-multi-grid").glob("*.json"))
    return content_identity(
        "local-testnet-observation-release/v1",
        {
            path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files
        },
    )


def _write_morning_report(root: Path, summary: dict[str, Any]) -> None:
    lines = [
        "# GridLab Spot Testnet observation",
        "",
        f"- Supervisor outcome **{summary['status']}** at revision `{summary['source_revision']}`.",
        "- Order authority disabled throughout the observer.",
        f"- Windows power hold release recorded as **{summary.get('power_request_released', False)}**.",
        "- Linux endurance and Azure feasibility remain open. The local offline SCALE verdict is separate.",
    ]
    for key, label in (("two_symbol", "Two-symbol check"), ("five_symbol", "Five-symbol campaign")):
        stage = summary.get(key)
        if stage is None:
            lines += ["", f"## {label}", "", "No measured result was produced for this stage."]
            continue
        measurement = stage.get("measurement", {})
        metrics = measurement.get("metrics", {})
        elapsed = measurement.get("elapsed_seconds", 0)
        lines += [
            "",
            f"## {label}",
            "",
            f"- **{stage['status']}** for {', '.join(stage['symbols'])}. Recorded **{elapsed:.1f} seconds**.",
            f"- {stage.get('terminal_comparison', {}).get('changed_asset_count', 'Unknown')} changed assets and "
            f"{stage.get('terminal_comparison', {}).get('terminal_open_orders', 'unknown')} terminal open orders.",
            f"- {metrics.get('account_receipts', 'Unknown')} signed account receipts and "
            f"{metrics.get('distinct_balance_body_count', 'unknown')} distinct balance bodies at the final sample.",
            f"- {stage.get('db_bytes', 0):,} database bytes at shutdown and "
            f"{stage.get('backup_replay', {}).get('backup_bytes', 0):,} bytes in the verified backup.",
            f"- Cleanup failures **{len(stage.get('cleanup_failures', {}))}**. "
            f"See `{'two' if key == 'two_symbol' else 'five'}/final.json` for evidence.",
        ]
        if stage.get("blocker"):
            lines.append(f"- Blocker `{_wire_json(stage['blocker'])}`.")
        if measurement.get("readiness"):
            lines += [
                "",
                "| Scope | Ready seconds | Refused seconds | Unknown seconds |",
                "| --- | ---: | ---: | ---: |",
            ]
            for scope, outcome in measurement["readiness"].items():
                lines.append(
                    f"| {scope} | {outcome.get('ready_seconds', 0):.2f} | "
                    f"{outcome.get('refused_seconds', 0):.2f} | {outcome.get('unknown_seconds', 0):.2f} |"
                )
    (root / "morning-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _watchdog(root: Path, finished: threading.Event) -> None:
    # Stage deadlines are fixed independently. This is the outer fail-safe for
    # startup/terminal work that fails to return and would hold the laptop awake.
    maximum_seconds = FIVE_SECONDS + PAIR_SECONDS + 2 * WARMUP_SECONDS + 300
    if not finished.wait(maximum_seconds):
        try:
            _write_json(
                root / "watchdog.json",
                {
                    "status": "HARD_DEADLINE",
                    "pid": os.getpid(),
                    "recorded_at": _utc_now().identity_payload(),
                    "cleanup_verified": False,
                    "order_authority": False,
                },
            )
        finally:
            os._exit(124)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True, type=Path)
    parser.add_argument("--credential-file", type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--confirm-order-disabled-testnet", required=True, action="store_true")
    args = parser.parse_args(argv)
    root = args.run_root.resolve()
    root.mkdir(exist_ok=False, parents=True)
    stop_file = root / "request-stop"
    release = _release_identity()
    _write_json(
        root / "supervisor.json",
        {
            "pid": os.getpid(),
            "status": "STARTING",
            "release_digest": release,
            "source_revision": args.revision,
            "order_authority": False,
            "stop_file": str(stop_file),
        },
    )
    summary: dict[str, Any] = {
        "pid": os.getpid(),
        "status": "BLOCKED",
        "source_revision": args.revision,
        "release_digest": release,
        "order_authority": False,
    }
    finished = threading.Event()
    threading.Thread(
        target=_watchdog, args=(root, finished), name="testnet-observation-watchdog", daemon=True
    ).start()
    try:
        with _hold_host_awake():
            credential = (
                EnvironmentTestnetCredentialProvider(args.credential_file).load().for_adapter()
            )
            transport = ObservationRestTransport()
            rest, _discipline, _clock = _create_testnet_rest_api(
                credential,
                local_clock=_utc_now,
                monotonic=time.monotonic,
                rest_api_factory=None,
                transport_factory=lambda: transport,
            )
            settings = _verified_profiles(rest)
            pair = _run_stage(
                root / "two",
                settings[:PAIR_COUNT],
                credential,
                stop_file=stop_file,
                revision=args.revision,
                release_digest=release,
                duration=PAIR_SECONDS,
            )
            summary["two_symbol"] = pair
            if _pair_passed(pair) and not stop_file.exists():
                if _release_identity() != release:
                    raise ObservationBlocked("release changed between campaign stages")
                _write_json(root / "two-stage-passed.json", pair)
                summary["five_symbol"] = _run_stage(
                    root / "five",
                    settings[:FIVE_COUNT],
                    credential,
                    stop_file=stop_file,
                    revision=args.revision,
                    release_digest=release,
                    duration=FIVE_SECONDS,
                )
                five = summary["five_symbol"]
                if _pair_passed(five):
                    intersection = five["measurement"]["readiness"]["intersection"]
                    summary["status"] = (
                        "OBSERVATION_QUALIFIED"
                        if intersection["passes_threshold"]
                        else "OBSERVED_NOT_QUALIFIED"
                    )
                else:
                    summary["status"] = "FIVE_STAGE_INCOMPLETE"
        summary["power_request_released"] = True
    except ObservationBlocked as error:
        summary["blocker"] = str(error)
    except TestnetApiError as error:
        summary["blocker"] = {
            "error": type(error).__name__,
            "status": error.status_code,
            "code": error.error_code,
        }
    except Exception as error:
        summary["blocker"] = {"error": type(error).__name__}
    _write_json(root / "final.json", summary)
    _write_morning_report(root, summary)
    finished.set()
    return 0 if summary["status"] == "OBSERVATION_QUALIFIED" else 1


if __name__ == "__main__":
    sys.exit(main())
