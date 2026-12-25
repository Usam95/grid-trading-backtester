"""Explicit, bounded local launch for the non-qualifying Engineering Paper profile.

This composition uses public Binance Spot data and the existing SQLite runtime
and in-process Paper adapter. It has no authenticated venue transport.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import math
import platform
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterator, Mapping, TypedDict, cast

from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationObservation
from gridlab.canonical.candle_simulation import CandleBar, build_observation_from_closed_candles
from gridlab.canonical.configuration import AdaptationPolicy, Spacing, StrategyConfiguration
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.initial_epoch import (
    ActivationGateOutcome,
    BootstrapEvidence,
    InitialEpochActivation,
    PlanAdmissionContext,
    derive_initial_epoch,
)
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
from gridlab.canonical.safety import (
    MVP_MAX_BUY_PRINCIPAL,
    CapitalCommitmentFacts,
    ClockEvidence,
    EvidenceClass,
    EvidenceCondition,
    FreshnessEvidence,
    LifecycleFacts,
    LossFacts,
    RangeCondition,
    SafetyRecoveryFacts,
    SymbolCondition,
    VenueConditionEvidence,
    evaluate_safety_posture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import (
    BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE,
    BINANCE_PUBLIC_REST_ENDPOINT,
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeReconciliationPolicy,
    BinanceHttpResponse,
    BinanceConnectorIncident,
    BinanceDepthDerivedBBOObservationRecord,
    BinanceDepthSnapshotRecord,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    BinancePublicMarketDataConnector,
    PersistentBinancePublicAggregateTradesRestTransport,
    BinancePublicMarketEvent,
    BinancePublicProtocolError,
    BinancePublicTransportError,
    _RejectBinancePublicRestRedirect,
)
from gridlab.runtime.binance_runner import (
    BinanceOperatingInterval,
    BinancePublicRuntimeRunner,
    BinanceRunnerResult,
    BinanceTradeFreshnessCounters,
)
from gridlab.runtime.binance_safety_source import (
    BinanceSafetySourceCollector,
    BinanceSafetySourcePolicyV1,
    BinanceServerTimeEvidenceV1,
    UrllibBinanceSafetyRestTransport,
)
from gridlab.runtime.contracts import RuntimeSeed
from gridlab.runtime.engineering_context import EngineeringPaperRunContext
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.isolated import (
    IngressCapacityPolicy,
    OperatorCommandKind,
    OperatorCommandRequest,
    OperatorCommandLifecycle,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
    make_engineering_allocation_ingress_item,
)
from gridlab.runtime.market_data import MarketDataGeneration, MarketKline
from gridlab.runtime.paper import PaperModeAdapter, PaperSimulationSnapshot
from gridlab.runtime.paper_clock import calibrate_paper_clock
from gridlab.runtime.paper_market_buffer import buffer_paper_market_records
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.paper_clock_venue import production_venue_rules_from_exchange_info
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_safety_inputs import PaperLiquidationCostPolicyV1
from gridlab.runtime.paper_store import EngineeringPaperSnapshotStore


PAPER_SYMBOL = "BTCUSDT"
PAPER_BASE_ASSET = "BTC"
PAPER_QUOTE_ASSET = "USDT"
DEFAULT_SHAKEDOWN_SECONDS = 30 * 60
MAX_SHAKEDOWN_SECONDS = 30 * 60
MIN_SHAKEDOWN_SECONDS = 60
MAX_RUN_RECORDS = 500_000
# Source counts validated wire events too, including those never admitted
# by the runner. Allow 500 records/s over 30 minutes plus startup headroom.
MAX_SOURCE_RECORDS = 1_000_000
MAX_LIVE_KLINE_HANDOFF_SECONDS = 90
MAX_INITIAL_BASELINE_START_SECONDS = 90
MAX_INITIAL_KLINE_RESPONSE_BYTES = 64 * 1024
# Keep room for short bursts while the consumer reconciles a REST trade page.
# The independent byte cap remains the primary memory bound.
MAX_BUFFERED_MARKET_FRAMES = 8192
MAX_BUFFERED_MARKET_BYTES = 2 * 1024 * 1024
PAPER_SAFETY_REFRESH_SECONDS = 20
ADAPTATION_CANDLE_COUNT = 5
SHAKEDOWN_CAPITAL = ExactDecimal.parse("500", kind="quote_quantity")
SHAKEDOWN_QUOTE_ALLOCATION = ExactDecimal.parse("400", kind="quote_quantity")
SHAKEDOWN_FEE_RESERVE = ExactDecimal.parse("25", kind="quote_quantity")
SHAKEDOWN_PRINCIPAL = ExactDecimal.parse(str(MVP_MAX_BUY_PRINCIPAL), kind="quote_quantity")
SHAKEDOWN_FEE_RATE = Decimal("0.001")
SHAKEDOWN_INITIAL_BASE = ExactDecimal.parse("0", kind="base_quantity")
MAX_ENGINEERING_PAPER_CLOCK_SKEW = timedelta(milliseconds=1500)


class _PaperRuntimeOptions(TypedDict):
    seed: RuntimeSeed
    ingress_policy: IngressCapacityPolicy
    engineering_profile: EngineeringPaperProfile
    engineering_run_context: EngineeringPaperRunContext
    engineering_execution_policy: EngineeringPaperExecutionPolicy
    paper_capital_safety_policy: PaperCapitalSafetyPolicy
    engineering_safety_source_policy: BinanceSafetySourcePolicyV1
    paper_liquidation_cost_policy: PaperLiquidationCostPolicyV1
    paper_valuation_maximum_age: timedelta
    market_data_generation_identity: str
    paper_market_freshness_policy: BinanceAggregateTradeReconciliationPolicy


class _LiquidationValues(TypedDict):
    fee_asset: str
    quote_fee_rate: ExactDecimal
    price_impact_rate: ExactDecimal


@dataclass(frozen=True, slots=True)
class EngineeringPaperShakedownPlan:
    """All strategy and simulator assumptions for one local shakedown."""

    adaptation_policy: AdaptationPolicy
    configuration: StrategyConfiguration
    observation: AdaptationObservation
    activation: InitialEpochActivation
    execution_policy: EngineeringPaperExecutionPolicy
    market_policy: BinanceAggregateTradeReconciliationPolicy
    safety_source_policy: BinanceSafetySourcePolicyV1
    liquidation_cost_policy: PaperLiquidationCostPolicyV1


@dataclass(frozen=True, slots=True)
class EngineeringPaperLaunchResult:
    """Local run outcome and the path to its durable evidence."""

    run_id: str
    database_path: Path
    evidence_path: Path
    runner_result: BinanceRunnerResult
    evidence: dict[str, object]


@dataclass(frozen=True, slots=True)
class _InitialKlineHistory:
    """Exact public REST candle history used only to seed initial adaptation."""

    source_identity: str
    endpoint: str
    symbol: str
    interval: str
    request_started_at: DomainTime
    response_received_at: DomainTime
    request_duration_seconds: float
    server_time_evidence: BinanceServerTimeEvidenceV1
    response_payload: str
    response_payload_sha256: str
    candles: tuple[MarketKline, ...]
    row_payloads: tuple[str, ...]
    row_payload_sha256: tuple[str, ...]

    @property
    def latest_sequence(self) -> int:
        return self.candles[-1].source_sequence


def validate_shakedown_duration(duration_seconds: object) -> int:
    if (
        type(duration_seconds) is not int
        or duration_seconds < MIN_SHAKEDOWN_SECONDS
        or duration_seconds > MAX_SHAKEDOWN_SECONDS
    ):
        raise ValueError("Paper shakedown duration must be an integer from 60 through 1800 seconds")
    return duration_seconds


def engineering_paper_shakedown_adaptation_policy() -> AdaptationPolicy:
    """Return the explicitly short, engineering-only five-minute regime policy."""
    return AdaptationPolicy(
        schema_version="adaptation-policy/v1",
        observation_window=timedelta(minutes=5),
        maximum_observation_age=timedelta(minutes=2),
        trend_threshold=ExactDecimal.parse("0.005", kind="ratio"),
        high_volatility_threshold=ExactDecimal.parse("0.008", kind="ratio"),
        confirmation_count=2,
        hysteresis=ExactDecimal.parse("0.001", kind="ratio"),
        minimum_epoch_residence=timedelta(minutes=5),
        transition_cooldown=timedelta(minutes=2),
        transition_expiry=timedelta(minutes=5),
        maximum_transitions_per_day=2,
        # The smaller BUY principal needs room for a venue quantity step
        # and both fees at BTC-scale prices. Canonical cycle checks still apply.
        normal_width=ExactDecimal.parse("0.065", kind="ratio"),
        high_volatility_width=ExactDecimal.parse("0.08", kind="ratio"),
        maximum_width=ExactDecimal.parse("0.08", kind="ratio"),
        maximum_upward_shift=ExactDecimal.parse("0.01", kind="ratio"),
    )


def engineering_paper_shakedown_configuration(
    *,
    reference_price: ExactDecimal,
    execution_policy_identity: str,
) -> StrategyConfiguration:
    if reference_price.kind != "price" or reference_price.decimal <= 0:
        raise ValueError("a positive exact market reference price is required")
    if not execution_policy_identity.startswith("sha256:"):
        raise ValueError("the Paper execution policy identity is required")
    price = reference_price.decimal
    risk_profile_identity = content_identity(
        "engineering-paper-shakedown-risk-profile/v1",
        {
            "evidence_authority": "NON_QUALIFYING",
            "capital_envelope": SHAKEDOWN_CAPITAL,
            "opening_grid_allocation": SHAKEDOWN_QUOTE_ALLOCATION,
            "fee_reserve": SHAKEDOWN_FEE_RESERVE,
            "fixed_quote_principal": SHAKEDOWN_PRINCIPAL,
            "maximum_runtime_seconds": MAX_SHAKEDOWN_SECONDS,
            "maximum_simulated_base_holdings": SHAKEDOWN_INITIAL_BASE,
        },
    )
    return StrategyConfiguration(
        schema_version="strategy-configuration/v1",
        symbol=PAPER_SYMBOL,
        base_asset=PAPER_BASE_ASSET,
        quote_asset=PAPER_QUOTE_ASSET,
        adaptation_policy=engineering_paper_shakedown_adaptation_policy(),
        rung_count=3,
        spacing=Spacing.GEOMETRIC,
        fixed_quote_principal=SHAKEDOWN_PRINCIPAL,
        maker_fee=ExactDecimal.parse("0.001", kind="fee_rate"),
        taker_fee=ExactDecimal.parse("0.001", kind="fee_rate"),
        maximum_quote_capital=SHAKEDOWN_CAPITAL,
        fee_reserve=SHAKEDOWN_FEE_RESERVE,
        stop_price=ExactDecimal.parse(format(price * Decimal("0.60"), "f"), kind="price"),
        lower_bound_limit=ExactDecimal.parse(format(price * Decimal("0.65"), "f"), kind="price"),
        upper_bound_limit=ExactDecimal.parse(format(price * Decimal("1.40"), "f"), kind="price"),
        execution_policy_id=execution_policy_identity,
        risk_profile_id=risk_profile_identity,
    )


def derive_engineering_paper_shakedown_epoch(
    *,
    configuration: StrategyConfiguration,
    candles: tuple[CandleBar, ...],
    decision_time: DomainTime,
    generation_identity: str,
    venue_rules: VenueRuleEvidence,
) -> InitialEpochActivation:
    if type(configuration) is not StrategyConfiguration:
        raise TypeError("initial Paper plan requires the canonical strategy configuration")
    if not isinstance(generation_identity, str) or not generation_identity.strip():
        raise ValueError("initial Paper plan requires a source generation identity")
    policy = configuration.adaptation_policy
    if len(candles) < ADAPTATION_CANDLE_COUNT:
        raise ValueError("five consecutive closed one-minute candles are required")
    observation = build_observation_from_closed_candles(
        policy=policy,
        candles=candles,
        decision_time=decision_time,
        source=EventSource(
            system="binance-public",
            stream=f"kline_1m:{generation_identity}",
        ),
    )
    if observation.observed_count != ADAPTATION_CANDLE_COUNT:
        raise ValueError("initial Paper observation must use exactly five closed candles")
    activation = derive_initial_epoch(
        configuration=configuration,
        observation=observation,
        decision_time=decision_time,
        activation_price=observation.reference_price,
        derivation_causation_id=observation.observation_id,
        venue_rules=venue_rules,
        bootstrap_evidence=BootstrapEvidence.incomplete(),
        admission_context=PlanAdmissionContext.initial(),
        initial_roles=("BUY",),
    )
    if activation.epoch is None or not activation.ladder_placement_allowed:
        failed_gates = tuple(
            f"{gate.name}={gate.reason}"
            for gate in activation.gates
            if gate.outcome is not ActivationGateOutcome.PASSED
        )
        reasons = "; ".join(failed_gates) or "ladder_placement_refused_without_failed_gate"
        raise ValueError(f"canonical initial Paper plan was refused: {reasons}")
    return activation


def engineering_paper_shakedown_execution_policy() -> EngineeringPaperExecutionPolicy:
    """Return the bounded local simulator policy for the selected preset."""
    return EngineeringPaperExecutionPolicy(
        fee_rate=SHAKEDOWN_FEE_RATE,
        fee_asset=PAPER_QUOTE_ASSET,
        base_asset=PAPER_BASE_ASSET,
        quote_asset=PAPER_QUOTE_ASSET,
        participation_cap=Decimal("0.05"),
        queue_ahead=Decimal("0.0001"),
        # Canonical safety reserves ten open-order slots as headroom. The
        # remaining ten are the local simulator's bounded active-order cap.
        max_open_orders=20,
        initial_roles=("BUY",),
    )


def build_engineering_paper_shakedown_plan(
    *,
    candles: tuple[MarketKline, ...],
    decision_time: DomainTime,
    generation_identity: str,
    venue_rules: VenueRuleEvidence,
) -> EngineeringPaperShakedownPlan:
    execution_policy = engineering_paper_shakedown_execution_policy()
    candle_bars = tuple(item.candle_bar for item in candles)
    configuration = engineering_paper_shakedown_configuration(
        reference_price=candle_bars[-1].close,
        execution_policy_identity=execution_policy.identity,
    )
    activation = derive_engineering_paper_shakedown_epoch(
        configuration=configuration,
        candles=candle_bars,
        decision_time=decision_time,
        generation_identity=generation_identity,
        venue_rules=venue_rules,
    )
    market_policy = _market_policy()
    safety_source_policy = _safety_source_policy()
    liquidation_values: _LiquidationValues = {
        "fee_asset": PAPER_QUOTE_ASSET,
        "quote_fee_rate": ExactDecimal.parse("0.001", kind="rate"),
        "price_impact_rate": ExactDecimal.parse("0.002", kind="rate"),
    }
    liquidation_policy = PaperLiquidationCostPolicyV1(
        schema_version="engineering-paper-liquidation-cost-policy/v1",
        **liquidation_values,
        policy_identity=content_identity(
            "engineering-paper-liquidation-cost-policy/v1", liquidation_values
        ),
    )
    assert activation.epoch is not None
    observation = activation.epoch.observation
    return EngineeringPaperShakedownPlan(
        adaptation_policy=configuration.adaptation_policy,
        configuration=configuration,
        observation=observation,
        activation=activation,
        execution_policy=execution_policy,
        market_policy=market_policy,
        safety_source_policy=safety_source_policy,
        liquidation_cost_policy=liquidation_policy,
    )


def launch_local_engineering_paper(
    *,
    duration_seconds: int = DEFAULT_SHAKEDOWN_SECONDS,
    confirm_start: bool,
    repository_root: Path | None = None,
    capture_directory: Path | None = None,
) -> EngineeringPaperLaunchResult:
    """Run one bounded public-data Paper session; all order effects stay local."""
    duration = validate_shakedown_duration(duration_seconds)
    if confirm_start is not True:
        raise ValueError("pass --confirm-start to explicitly start local Paper simulation")
    root = _repository_root(repository_root)
    revision = _reproducible_revision(root)
    source_identity = content_identity(
        "engineering-paper-source-revision/v1", {"git_commit": revision}
    )
    build_identity = content_identity(
        "engineering-paper-build/v1",
        {
            "python_implementation": sys.implementation.name,
            "python_version": platform.python_version(),
            "platform": sys.platform,
        },
    )
    launch_started_at = _utc_now()
    launch_started_monotonic = time.monotonic()
    launch_attempt_identity = content_identity(
        "engineering-paper-launch-attempt/v1",
        {
            "source_identity": source_identity,
            "started_at": launch_started_at.value.isoformat(),
            "nonce": uuid.uuid4().hex,
        },
    )

    market_policy = _market_policy()
    safety_policy = _safety_source_policy()
    connector_config = _market_data_config(market_policy)
    safety_transport = UrllibBinanceSafetyRestTransport()
    aggregate_transport = PersistentBinancePublicAggregateTradesRestTransport()
    clock = _utc_now
    clock_report: dict[str, object] | None = None
    stop_event = threading.Event()
    market_resources = ExitStack()
    runtime: SQLiteModeIsolatedRuntime | None = None
    runtime_options: _PaperRuntimeOptions | None = None
    active_records_iterator: Iterator[object] | None = None
    runner_result: BinanceRunnerResult | None = None
    freshness_counters: BinanceTradeFreshnessCounters | None = None
    active_runtime_started_at: DomainTime | None = None
    active_runtime_ended_at: DomainTime | None = None
    active_runtime_seconds: float | None = 0.0
    operating_interval = BinanceOperatingInterval(clock=lambda: clock())
    failure: str | None = None
    plan: EngineeringPaperShakedownPlan | None = None
    seed: RuntimeSeed | None = None
    profile: EngineeringPaperProfile | None = None
    context: EngineeringPaperRunContext | None = None
    capital_policy: PaperCapitalSafetyPolicy | None = None
    initial_candle_history: _InitialKlineHistory | None = None
    live_generation: MarketDataGeneration | None = None
    initial_live_kline: BinancePublicMarketEvent | None = None
    active_generation_identity: str | None = None
    pre_start_records_discarded = 0
    backfilled_histories: list[_InitialKlineHistory] = []
    depth_recovery_diagnostics: list[dict[str, int | str]] = []

    def retain_depth_recovery_diagnostic(event: Mapping[str, int | str]) -> None:
        if event.get("event") not in {
            "depth_book_invalidated",
            "depth_resnapshot_started",
            "depth_resnapshot_received",
            "depth_resnapshot_failed",
        }:
            return
        if len(depth_recovery_diagnostics) < 32:
            depth_recovery_diagnostics.append(dict(event))

    live_kline_handoff_seconds: float | None = None
    startup_preparation_seconds: float | None = None
    database_path: Path | None = None
    campaign_capture = None
    evidence_path: Path | None = None
    failure_stage = "public_rest_kline_history"
    startup_failure_path = (
        root
        / "analysis-reports"
        / "engineering-paper"
        / "reports"
        / f"ticket108-paper-startup-{launch_attempt_identity.removeprefix('sha256:')[:16]}.json"
    )

    try:
        failure_stage = "production_clock_calibration"
        calibration = calibrate_paper_clock(
            BinanceSafetySourceCollector(
                transport=safety_transport, policy=safety_policy, clock=_utc_now
            ).sample_server_time
        )
        clock = calibration.now
        clock_report = calibration.report()
        if capture_directory is not None:
            from gridlab.runtime.binance_public import BinancePublicMarketDataEnvironment
            from gridlab.runtime.campaign_capture import CampaignCapture

            campaign_capture = market_resources.enter_context(CampaignCapture(
                capture_directory, BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC,
                (PAPER_SYMBOL,), clock=clock, on_failure=stop_event.set,
            ))
        safety_collector = BinanceSafetySourceCollector(
            transport=safety_transport,
            policy=safety_policy,
            clock=clock,
            clock_uncertainty=calibration.uncertainty,
        )
        failure_stage = "public_safety_and_plan"
        exchange_info = safety_collector.collect_exchange_info(symbol=PAPER_SYMBOL)
        initial_candle_history = _fetch_initial_kline_history(
            symbol=PAPER_SYMBOL,
            safety_collector=safety_collector,
            adaptation_policy=engineering_paper_shakedown_adaptation_policy(),
            maximum_response_seconds=market_policy.max_rest_response_duration_seconds,
            clock=clock,
        )
        venue_rules = production_venue_rules_from_exchange_info(exchange_info)
        plan = build_engineering_paper_shakedown_plan(
            candles=initial_candle_history.candles,
            decision_time=clock(),
            generation_identity=initial_candle_history.source_identity,
            venue_rules=venue_rules,
        )
        epoch = plan.activation.epoch
        assert epoch is not None
        if (
            exchange_info.symbol != PAPER_SYMBOL
            or exchange_info.base_asset != PAPER_BASE_ASSET
            or exchange_info.quote_asset != PAPER_QUOTE_ASSET
        ):
            raise ValueError("live Binance exchangeInfo does not match the fixed BTCUSDT preset")
        active_generation_identity = content_identity(
            "engineering-paper-active-market-generation/v1",
            {
                "symbol": PAPER_SYMBOL,
                "initial_kline_history_identity": initial_candle_history.source_identity,
                "launch_nonce": uuid.uuid4().hex,
            },
        )

        release_identity = content_identity(
            "engineering-paper-local-release/v1",
            {
                "source_identity": source_identity,
                "build_identity": build_identity,
                "purpose": "bounded-non-qualifying-local-paper-shakedown",
            },
        )
        profile = EngineeringPaperProfile(
            strategy_configuration_identity=plan.configuration.configuration_id,
            source_identity=source_identity,
            build_identity=build_identity,
            release_identity=release_identity,
            simulator_identity=plan.execution_policy.identity,
            market_data_policy_identity=plan.market_policy.identity,
        )
        allocation_source_identity = content_identity(
            "engineering-paper-virtual-allocation-source/v1",
            {
                "symbol": PAPER_SYMBOL,
                "base_asset": PAPER_BASE_ASSET,
                "quote_asset": PAPER_QUOTE_ASSET,
                "initial_base_holdings": SHAKEDOWN_INITIAL_BASE,
                "initial_quote_holdings": SHAKEDOWN_QUOTE_ALLOCATION,
                "authority": "explicit-local-engineering-paper-virtual-allocation",
            },
        )
        run_id = content_identity(
            "engineering-paper-shakedown-run/v1",
            {
                "profile_identity": profile.profile_identity,
                "initial_epoch_identity": epoch.epoch_id,
                "initial_observation_identity": plan.observation.observation_id,
                "market_generation_identity": active_generation_identity,
                "allocation_source_identity": allocation_source_identity,
            },
        )
        allocation_id = content_identity(
            "engineering-paper-allocation/v1",
            {"run_id": run_id, "allocation_source_identity": allocation_source_identity},
        )
        context = EngineeringPaperRunContext(
            run_id=run_id,
            profile_identity=profile.profile_identity,
            strategy_configuration_identity=plan.configuration.configuration_id,
            symbol=PAPER_SYMBOL,
            base_asset=PAPER_BASE_ASSET,
            quote_asset=PAPER_QUOTE_ASSET,
            allocation_id=allocation_id,
            allocation_source_identity=allocation_source_identity,
            base_allocation_commitment=SHAKEDOWN_INITIAL_BASE,
            quote_allocation_commitment=SHAKEDOWN_QUOTE_ALLOCATION,
            initial_base_holdings=SHAKEDOWN_INITIAL_BASE,
            initial_quote_holdings=SHAKEDOWN_QUOTE_ALLOCATION,
        )
        assert epoch.plan.maximum_planned_inventory is not None
        capital_policy = PaperCapitalSafetyPolicy(
            run_id=run_id,
            allocation_id=allocation_id,
            epoch_id=epoch.epoch_id,
            base_asset=PAPER_BASE_ASSET,
            quote_asset=PAPER_QUOTE_ASSET,
            source_commitment_identity=allocation_source_identity,
            source_commitment_value=SHAKEDOWN_QUOTE_ALLOCATION,
            capital_envelope=SHAKEDOWN_CAPITAL,
            fee_reserve=SHAKEDOWN_FEE_RESERVE,
            projected_obligation_fees=ExactDecimal.parse("1", kind="quote_quantity"),
            projected_terminal_fees=ExactDecimal.parse("1", kind="quote_quantity"),
            proposed_maximum_inventory=epoch.plan.maximum_planned_inventory,
            maximum_planned_inventory=epoch.plan.maximum_planned_inventory,
            simulator_policy_identity=plan.execution_policy.identity,
            local_simulator_max_order_count=plan.execution_policy.max_open_orders,
        )
        seed = _runtime_seed(
            run_id=run_id,
            epoch=epoch,
            venue_rules=venue_rules,
            decision_time=clock(),
            execution_policy=plan.execution_policy,
            capital_policy=capital_policy,
        )
        data_dir = root / ".scratch"
        suffix = run_id.removeprefix("sha256:")[:16]
        database_path = data_dir / f"engineering-paper-{suffix}.sqlite3"
        evidence_path = (
            root
            / "analysis-reports"
            / "engineering-paper"
            / "reports"
            / f"ticket108-paper-shakedown-{suffix}.json"
        )
        failure_stage = "durable_runtime_setup"
        runtime_options = {
            "seed": seed,
            "ingress_policy": _ingress_policy(),
            "engineering_profile": profile,
            "engineering_run_context": context,
            "engineering_execution_policy": plan.execution_policy,
            "paper_capital_safety_policy": capital_policy,
            "engineering_safety_source_policy": plan.safety_source_policy,
            "paper_liquidation_cost_policy": plan.liquidation_cost_policy,
            "paper_valuation_maximum_age": timedelta(seconds=5),
            "market_data_generation_identity": active_generation_identity,
            "paper_market_freshness_policy": plan.market_policy,
        }
        runtime = SQLiteModeIsolatedRuntime(database_path, **runtime_options)
        allocation_item = make_engineering_allocation_ingress_item(
            context=context,
            event_time=clock(),
            received_time=clock(),
        )
        allocation_receipt = runtime.admit_transport_observation(
            allocation_item,
            committed_at=clock(),
        )
        if not allocation_receipt.admitted:
            raise RuntimeError("explicit simulated allocation could not be durably admitted")
        if runtime.process_next(committed_at=clock()) is None:
            raise RuntimeError("simulated allocation ingress was not processed")
        allocation = runtime.allocation_projection()
        if (
            allocation.balance(PAPER_BASE_ASSET) != Decimal("0")
            or allocation.balance(PAPER_QUOTE_ASSET) != SHAKEDOWN_QUOTE_ALLOCATION.decimal
        ):
            raise RuntimeError("persisted simulated balances differ from the explicit preset")

        ingress = BinancePublicMarketDataRuntimeIngress(
            runtime,
            policy_identity=plan.market_policy.identity,
        )
        paper_adapter = PaperModeAdapter(
            execution_policy=plan.execution_policy,
            profile=profile,
        )

        def confirm_start_after_baseline(at: DomainTime) -> None:
            _confirm_paper_start(runtime, seed, at, clock)

        assert active_generation_identity is not None
        active_connector = BinancePublicMarketDataConnector(
            connector_config,
            aggregate_trade_rest_transport=aggregate_transport,
            wall_clock=clock,
            generation_identity_factory=lambda: active_generation_identity,
            diagnostic_observer=retain_depth_recovery_diagnostic,
        )
        active_records_iterator = market_resources.enter_context(
            buffer_paper_market_records(
                active_connector.records(stop_event=stop_event, max_reconnects=0),
                stop_event=stop_event,
                max_records=MAX_BUFFERED_MARKET_FRAMES,
                max_bytes=MAX_BUFFERED_MARKET_BYTES,
                max_source_records=MAX_SOURCE_RECORDS,
            )
        )
        assert initial_candle_history is not None
        runtime.admit_paper_bootstrap_candles(
            history_identity=initial_candle_history.source_identity,
            endpoint=initial_candle_history.endpoint,
            response_payload_sha256=initial_candle_history.response_payload_sha256,
            candles=initial_candle_history.candles,
            row_payloads=initial_candle_history.row_payloads,
            row_payload_sha256=initial_candle_history.row_payload_sha256,
        )
        backfilled_histories.clear()

        def backfill_missed_klines(expected: int, observed: int) -> None:
            history = _fetch_initial_kline_history(
                symbol=PAPER_SYMBOL,
                safety_collector=safety_collector,
                adaptation_policy=engineering_paper_shakedown_adaptation_policy(),
                maximum_response_seconds=market_policy.max_rest_response_duration_seconds,
                clock=clock,
            )
            _admit_missing_klines(runtime, history, expected, observed)
            backfilled_histories.append(history)

        (
            live_generation,
            initial_live_kline,
            active_records_iterator,
            pre_start_records_discarded,
            live_kline_handoff_seconds,
        ) = _await_live_kline_handoff(
            active_records_iterator,
            expected_generation_identity=active_generation_identity,
            expected_sequence=initial_candle_history.latest_sequence + 60_000,
            stop_event=stop_event,
            backfill=backfill_missed_klines,
        )
        startup_preparation_seconds = time.monotonic() - launch_started_monotonic
        runner = BinancePublicRuntimeRunner(
            connector=active_connector,
            ingress=ingress,
            runtime=runtime,
            clock=clock,
            paper_adapter=paper_adapter,
            safety_source_collector=safety_collector,
            safety_source_refresh_interval=timedelta(seconds=PAPER_SAFETY_REFRESH_SECONDS),
            paper_market_policy=plan.market_policy,
        )
        failure_stage = "active_runtime"
        try:
            assert initial_live_kline is not None and live_generation is not None
            with runtime.paper_batch_writer():
                freshness_counters = BinanceTradeFreshnessCounters()
                runner_result = runner.run(
                    operator_start_confirmed=True,
                    stop_event=stop_event,
                    max_records=MAX_RUN_RECORDS,
                    max_seconds=duration,
                    records=_prepend_record(initial_live_kline, active_records_iterator),
                    initial_generation=live_generation,
                    start_after_initial_baseline=confirm_start_after_baseline,
                    max_startup_seconds=MAX_INITIAL_BASELINE_START_SECONDS,
                    operating_interval=operating_interval,
                    freshness_counters=freshness_counters,
                )
            if campaign_capture is not None and campaign_capture.failed.is_set():
                raise RuntimeError("Paper capture failed and requested frozen recovery")
        finally:
            active_runtime_started_at = operating_interval.started_at
            active_runtime_ended_at = operating_interval.ended_at
            active_runtime_seconds = operating_interval.seconds
    except Exception as exc:
        failure = f"{type(exc).__name__}: {exc}"
        stop_event.set()
        if active_records_iterator is not None:
            close = getattr(active_records_iterator, "close", None)
            if callable(close):
                close()
        if runtime is not None:
            try:
                runtime.recover(recovered_at=clock())
            except Exception as recover_exc:
                failure += f"; recovery failed: {type(recover_exc).__name__}: {recover_exc}"
        if runtime is None:
            startup_failure = _startup_failure_report(
                attempt_identity=launch_attempt_identity,
                started_at=launch_started_at,
                failed_at=clock(),
                failure_stage=failure_stage,
                failure=failure,
                source_revision=revision,
                source_identity=source_identity,
                build_identity=build_identity,
                operator_start_confirmed=confirm_start is True,
                market_policy=market_policy,
                connector_config=connector_config,
                requested_duration_seconds=duration,
                database_path=database_path,
                initial_candle_history=initial_candle_history,
            )
            startup_failure["production_clock"] = clock_report
            _write_json_atomically(startup_failure_path, startup_failure)
            raise RuntimeError(
                f"Paper launch aborted before runtime start; startup evidence saved to "
                f"{startup_failure_path}: {failure}"
            ) from exc
    finally:
        stop_event.set()
        try:
            if active_records_iterator is not None:
                close = getattr(active_records_iterator, "close", None)
                if callable(close):
                    close()
        finally:
            try:
                market_resources.close()
            except Exception as exc:
                if campaign_capture is None or runtime is None:
                    raise
                close_failure = f"capture shutdown failed: {type(exc).__name__}"
                failure = f"{failure}; {close_failure}" if failure else close_failure
                try:
                    runtime.recover(recovered_at=clock())
                except Exception as recovery_error:
                    failure += f"; recovery failed: {type(recovery_error).__name__}"
            finally:
                aggregate_transport.close()

    if (
        runtime is None
        or runtime_options is None
        or seed is None
        or profile is None
        or context is None
        or capital_policy is None
        or initial_candle_history is None
        or active_generation_identity is None
        or database_path is None
        or evidence_path is None
        or plan is None
    ):
        raise RuntimeError(f"Paper launch did not reach runtime initialization: {failure}")

    if campaign_capture is not None and campaign_capture.failed.is_set() and failure is None:
        failure = "Paper capture failed during shutdown"
    evidence = _collect_run_evidence(
        runtime=runtime,
        runtime_options=runtime_options,
        database_path=database_path,
        profile=profile,
        context=context,
        market_data_generation_identity=active_generation_identity,
        initial_candle_history=initial_candle_history,
        live_generation=live_generation,
        initial_live_kline=initial_live_kline,
        pre_start_records_discarded=pre_start_records_discarded,
        live_kline_handoff_seconds=live_kline_handoff_seconds,
        handoff_backfills=tuple(backfilled_histories),
        startup_preparation_seconds=startup_preparation_seconds,
        execution_policy=plan.execution_policy,
        runner_result=runner_result,
        freshness_counters=freshness_counters,
        active_runtime_started_at=active_runtime_started_at,
        active_runtime_ended_at=active_runtime_ended_at,
        active_runtime_seconds=active_runtime_seconds,
        active_runtime_certified=operating_interval.certified,
        plan=plan,
        requested_duration_seconds=duration,
        failure=failure,
        depth_recovery_diagnostics=tuple(depth_recovery_diagnostics),
        clock=clock,
    )
    evidence["production_clock"] = clock_report
    if capture_directory is not None:
        from gridlab.runtime.campaign_capture import MAX_JOURNAL_EXPORT_BYTES, export_journal

        try:
            count = export_journal(
                database_path,
                capture_directory / "runtime-journal",
                testnet=False,
                hourly=True,
                max_bytes=MAX_JOURNAL_EXPORT_BYTES,
            )
        except Exception as exc:
            evidence["recording"] = {"journal_exported": False, "error_type": type(exc).__name__}
            _write_json_atomically(evidence_path, evidence)
            raise
        evidence["recording"] = {
            "journal_exported": True, "journal_rows": count,
            "recorder_failed": campaign_capture is None or campaign_capture.failed.is_set()
            or bool(failure and "capture shutdown failed" in failure),
        }
    _write_json_atomically(evidence_path, evidence)
    if runner_result is None:
        raise RuntimeError(f"Paper runner failed; evidence saved to {evidence_path}: {failure}")
    if evidence["run_state"] != "BOUNDED_PAPER_RUN_COMPLETED":
        raise RuntimeError(
            "Paper run did not meet its operational acceptance checks; "
            f"evidence saved to {evidence_path}"
        )
    return EngineeringPaperLaunchResult(
        run_id=seed.run_id,
        database_path=database_path,
        evidence_path=evidence_path,
        runner_result=runner_result,
        evidence=evidence,
    )


def _market_policy() -> BinanceAggregateTradeReconciliationPolicy:
    return BinanceAggregateTradeReconciliationPolicy(
        # Paper's single-writer journal can add several seconds of bounded
        # residence to otherwise fresh reconciled trades during REST bursts.
        # Pilot 08 measured 5.171 s from a fresh trade to the end of a 381-row
        # REST page's journal drain, so keep a finite ten-second processing
        # window. Pilot 18 reached 4.181/4.002 s depth event/receive age.
        # Pilot 23 reached 4.843 s since the latest reconciled trade and
        # 4.363 s of trade/depth skew while depth itself was only 0.480 s old.
        # Align the Paper trade and cross-stream windows with the five-second
        # depth and valuation limits; inputs older than five seconds fail closed.
        max_aggregate_event_age_seconds=10.0,
        max_websocket_receive_age_seconds=3.0,
        max_rest_response_duration_seconds=3.0,
        max_rest_latest_trade_age_seconds=5.0,
        max_last_reconciled_aggregate_age_seconds=10.0,
        reconciliation_deadline_seconds=5.0,
        max_depth_event_age_seconds=5.0,
        max_depth_receive_age_seconds=5.0,
        # Aggregate trades and depth updates are independent public streams.
        # Permit up to five seconds between their event times while both
        # remain within their own freshness bounds; larger skew stays stale.
        max_aggregate_depth_event_skew_seconds=5.0,
        max_exchange_future_skew_seconds=MAX_ENGINEERING_PAPER_CLOCK_SKEW.total_seconds(),
        # Release reconciled trades sooner during a burst. The poller still
        # allows only one request in flight and enforces the rolling budget.
        rest_poll_interval_seconds=0.25,
        rest_weight_budget_per_minute=960,
        max_pending_aggregate_events=BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE,
        pause_on_quiet_source=True,
    )


def _safety_source_policy() -> BinanceSafetySourcePolicyV1:
    return BinanceSafetySourcePolicyV1(
        timeout_seconds=2.0,
        max_response_bytes=2 * 1024 * 1024,
        max_clock_skew=MAX_ENGINEERING_PAPER_CLOCK_SKEW,
        max_observation_age=timedelta(seconds=30),
    )


def _market_data_config(
    policy: BinanceAggregateTradeReconciliationPolicy,
) -> BinancePublicMarketDataConfig:
    return BinancePublicMarketDataConfig(
        symbol=PAPER_SYMBOL,
        aggregate_trade_stream_enabled=True,
        raw_trade_stream_enabled=False,
        aggregate_trade_reconciliation_policy=policy,
        # Keep BBO reconstruction bounded while covering fast moves beyond the
        # narrow 100-level range observed during the public warmup shakedown.
        depth_snapshot_limit=1000,
        max_message_bytes=256 * 1024,
        max_snapshot_bytes=2 * 1024 * 1024,
        max_aggregate_trade_response_bytes=2 * 1024 * 1024,
        max_buffered_frames=MAX_BUFFERED_MARKET_FRAMES,
        # Allow decoding to continue briefly while reconciliation publishes a page.
        generation_mailbox_capacity=16,
        max_buffered_bytes=MAX_BUFFERED_MARKET_BYTES,
        max_dedupe_entries=4096,
        max_event_age_seconds=3.0,
        max_exchange_event_age_seconds=3.0,
        max_exchange_future_skew_seconds=policy.max_exchange_future_skew_seconds,
        depth_bridge_timeout_seconds=5.0,
        max_snapshot_attempts=3,
        # A bounded in-generation snapshot refresh repairs exhausted initial
        # price coverage while preserving the existing market event stream.
        max_depth_snapshot_recoveries=3,
        max_reconnects=0,
        connection_timeout_seconds=10.0,
        receive_poll_seconds=0.25,
        close_timeout_seconds=5.0,
        websocket_internal_queue_frames=1,
        kline_1m_enabled=True,
    )


def _fetch_initial_kline_history(
    *,
    symbol: str,
    safety_collector: BinanceSafetySourceCollector,
    adaptation_policy: AdaptationPolicy,
    maximum_response_seconds: float,
    clock: Callable[[], DomainTime] | None = None,
) -> _InitialKlineHistory:
    """Fetch exact, closed public 1m candles without starting the market stream."""
    if not isinstance(safety_collector, BinanceSafetySourceCollector):
        raise TypeError("initial candle fetch requires validated Binance server-time evidence")
    if not isinstance(adaptation_policy, AdaptationPolicy):
        raise TypeError("initial candle fetch requires the canonical adaptation policy")
    if not math.isfinite(maximum_response_seconds) or maximum_response_seconds <= 0:
        raise ValueError("initial candle response deadline must be positive")
    if symbol != PAPER_SYMBOL:
        raise ValueError("initial candle fetch symbol differs from the fixed Paper preset")

    now = clock or _utc_now
    server_time_evidence = safety_collector.collect_server_time()
    request_started_at = now()
    if not server_time_evidence.is_fresh_at(request_started_at, policy=safety_collector.policy):
        raise BinancePublicProtocolError("server-time evidence expired before candle fetch")
    endpoint = f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/klines"
    query = urllib.parse.urlencode(
        {"symbol": symbol, "interval": "1m", "limit": ADAPTATION_CANDLE_COUNT + 1}
    )
    request_url = f"{endpoint}?{query}"
    request = urllib.request.Request(
        request_url,
        method="GET",
        headers={"Accept": "application/json"},
    )
    started_monotonic = time.monotonic()
    try:
        opener = urllib.request.build_opener(_RejectBinancePublicRestRedirect("klines"))
        with opener.open(request, timeout=maximum_response_seconds) as response:
            body = response.read(MAX_INITIAL_KLINE_RESPONSE_BYTES + 1)
            response_url = response.geturl()
            status_code = int(response.status)
    except urllib.error.HTTPError as exc:
        raise BinancePublicTransportError(
            f"public Binance kline endpoint returned HTTP {exc.code}", status_code=exc.code
        ) from exc
    except (
        urllib.error.URLError,
        TimeoutError,
        ConnectionError,
        OSError,
    ) as exc:
        raise BinancePublicTransportError("public Binance kline request failed") from exc
    response_received_at = now()
    request_duration_seconds = time.monotonic() - started_monotonic
    parsed_url = urllib.parse.urlsplit(response_url)
    expected_url = urllib.parse.urlsplit(request_url)
    if (
        parsed_url.scheme != "https"
        or parsed_url.netloc.lower() != "data-api.binance.vision"
        or parsed_url.path != "/api/v3/klines"
        or parsed_url.query != expected_url.query
        or parsed_url.fragment
    ):
        raise BinancePublicTransportError(
            "public Binance kline endpoint escaped the fixed market-data route"
        )
    response = BinanceHttpResponse(status_code, {}, body)
    return _parse_initial_kline_history(
        response=response,
        symbol=symbol,
        request_started_at=request_started_at,
        response_received_at=response_received_at,
        request_duration_seconds=request_duration_seconds,
        server_time_evidence=server_time_evidence,
        adaptation_policy=adaptation_policy,
        safety_policy=safety_collector.policy,
        maximum_response_seconds=maximum_response_seconds,
    )


def _parse_initial_kline_history(
    *,
    response: BinanceHttpResponse,
    symbol: str,
    request_started_at: DomainTime,
    response_received_at: DomainTime,
    request_duration_seconds: float,
    server_time_evidence: BinanceServerTimeEvidenceV1,
    adaptation_policy: AdaptationPolicy,
    safety_policy: BinanceSafetySourcePolicyV1,
    maximum_response_seconds: float,
) -> _InitialKlineHistory:
    if response.status_code != 200:
        raise BinancePublicTransportError(
            f"public Binance kline endpoint returned HTTP {response.status_code}",
            status_code=response.status_code,
        )
    if len(response.body) > MAX_INITIAL_KLINE_RESPONSE_BYTES:
        raise BinancePublicProtocolError("public Binance kline response exceeded its byte limit")
    if (
        response_received_at.value < request_started_at.value
        or request_duration_seconds < 0
        or not math.isfinite(request_duration_seconds)
        or request_duration_seconds > maximum_response_seconds
    ):
        raise BinancePublicProtocolError("public Binance kline response exceeded its deadline")
    if not server_time_evidence.is_fresh_at(request_started_at, policy=safety_policy):
        raise BinancePublicProtocolError("initial candle server-time evidence is stale")
    if server_time_evidence.measured_clock_skew > safety_policy.max_clock_skew:
        raise BinancePublicProtocolError(
            "initial candle server-time evidence exceeds clock-skew policy"
        )
    try:
        payload = response.body.decode("utf-8")
        rows = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BinancePublicProtocolError(
            "public Binance kline response is not valid UTF-8 JSON"
        ) from exc
    if not isinstance(rows, list) or len(rows) < ADAPTATION_CANDLE_COUNT:
        raise BinancePublicProtocolError("public Binance returned too few initial Kline rows")

    server_time = server_time_evidence.server_time.value
    server_epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    server_delta = server_time - server_epoch
    server_time_ms = (
        server_delta.days * 86_400_000
        + server_delta.seconds * 1000
        + server_delta.microseconds // 1000
    )
    parsed_rows: list[tuple[tuple[int, str, str, str, str, str, int], str, str]] = []
    previous_open_time: int | None = None
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != 12
            or type(row[0]) is not int
            or type(row[6]) is not int
            or type(row[8]) is not int
            or any(type(value) is not str for value in (*row[1:6], row[7], *row[9:12]))
        ):
            raise BinancePublicProtocolError("public Binance Kline row has an invalid shape")
        open_time_ms, close_time_ms = row[0], row[6]
        if (
            open_time_ms <= 0
            or open_time_ms % 60_000 != 0
            or close_time_ms != open_time_ms + 59_999
            or (previous_open_time is not None and open_time_ms <= previous_open_time)
        ):
            raise BinancePublicProtocolError("public Binance Kline rows are unordered or malformed")
        previous_open_time = open_time_ms
        row_payload = json.dumps(row, separators=(",", ":"), ensure_ascii=False)
        row_hash = hashlib.sha256(row_payload.encode("utf-8")).hexdigest()
        parsed_rows.append(
            (
                (open_time_ms, row[1], row[2], row[3], row[4], row[5], close_time_ms),
                row_payload,
                row_hash,
            )
        )

    closed_rows = [item for item in parsed_rows if item[0][6] < server_time_ms]
    if len(closed_rows) < ADAPTATION_CANDLE_COUNT:
        raise BinancePublicProtocolError(
            "public Binance history has fewer than five closed candles"
        )
    selected_rows = closed_rows[-ADAPTATION_CANDLE_COUNT:]
    selected_open_times = tuple(item[0][0] for item in selected_rows)
    if any(
        right - left != 60_000 for left, right in zip(selected_open_times, selected_open_times[1:])
    ):
        raise BinancePublicProtocolError("public Binance closed candle history contains a gap")
    latest_close_age_seconds = (server_time_ms - selected_rows[-1][0][6] - 1) / 1000
    if (
        latest_close_age_seconds < 0
        or latest_close_age_seconds > adaptation_policy.maximum_observation_age.total_seconds()
    ):
        raise BinancePublicProtocolError(
            "latest closed Binance candle exceeds adaptation freshness"
        )

    candles = tuple(
        MarketKline(
            schema_version="market-kline/v1",
            source_event_key=(f"binance-spot:{symbol}:kline:1m:{row[0]}"),
            source_sequence=row[0],
            symbol=symbol,
            interval="1m",
            open_time_ms=row[0],
            close_time_ms=row[6],
            event_time=DomainTime(server_epoch + timedelta(milliseconds=row[6])),
            received_time=response_received_at,
            open=row[1],
            high=row[2],
            low=row[3],
            close=row[4],
            volume=row[5],
        )
        for row, _, _ in selected_rows
    )
    endpoint = f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/klines"
    response_hash = hashlib.sha256(response.body).hexdigest()
    source_identity = content_identity(
        "engineering-paper-rest-kline-history/v1",
        {
            "endpoint": endpoint,
            "symbol": symbol,
            "interval": "1m",
            "response_payload_sha256": response_hash,
            "server_time_evidence_identity": server_time_evidence.identity,
            "selected_sequences": tuple(candle.source_sequence for candle in candles),
        },
    )
    return _InitialKlineHistory(
        source_identity=source_identity,
        endpoint=endpoint,
        symbol=symbol,
        interval="1m",
        request_started_at=request_started_at,
        response_received_at=response_received_at,
        request_duration_seconds=request_duration_seconds,
        server_time_evidence=server_time_evidence,
        response_payload=payload,
        response_payload_sha256=response_hash,
        candles=candles,
        row_payloads=tuple(item[1] for item in selected_rows),
        row_payload_sha256=tuple(item[2] for item in selected_rows),
    )


def _confirm_paper_start(runtime, seed, at: DomainTime, clock, *, operator_id=None) -> None:
    assert runtime is not None and seed is not None
    request_id = uuid.uuid4().hex
    request_time = at
    receipt = runtime.admit_operator_command(
        OperatorCommandRequest(
            schema_version="operator-command-request/v1",
            kind=OperatorCommandKind.START,
            operator_id=operator_id or f"local-cli:{getpass.getuser()}",
            environment="ENGINEERING_PAPER",
            run_id=seed.run_id,
            idempotency_key=f"engineering-paper-start-{request_id}",
            nonce=request_id,
            requested_at=request_time,
            expires_at=DomainTime(request_time.value + timedelta(minutes=1)),
        ),
        admitted_at=request_time,
    )
    if (
        not receipt.admitted
        or receipt.lifecycle is not OperatorCommandLifecycle.PREVIEW_ISSUED
        or receipt.preview is None
        or receipt.preview.availability.value != "PREVIEW_REQUIRED"
    ):
        raise RuntimeError(
            "durable operator START preview was refused: "
            f"{receipt.refusal_reason or 'preview_unavailable'}"
        )
    confirmed = runtime.confirm_operator_command(
        receipt.command_id,
        confirmed_at=clock(),
    )
    if (
        not confirmed.admitted
        or runtime.projection().runtime_phase is not RuntimePhase.OPERATING
    ):
        raise RuntimeError(
            "durable operator START confirmation did not enter OPERATING: "
            f"{confirmed.refusal_reason or 'confirmation_not_applied'}"
        )


def _admit_missing_klines(runtime, history, expected, observed):
    selected = [
        index
        for index, candle in enumerate(history.candles)
        if expected <= candle.source_sequence < observed
    ]
    if len(selected) != (observed - expected) // 60_000:
        raise ValueError("REST backfill does not cover the missed live Kline interval")
    runtime.admit_paper_bootstrap_candles(
        history_identity=history.source_identity,
        endpoint=history.endpoint,
        response_payload_sha256=history.response_payload_sha256,
        candles=tuple(history.candles[index] for index in selected),
        row_payloads=tuple(history.row_payloads[index] for index in selected),
        row_payload_sha256=tuple(history.row_payload_sha256[index] for index in selected),
    )


def _await_live_kline_handoff(
    records: Iterator[object],
    *,
    expected_generation_identity: str,
    expected_sequence: int,
    stop_event: threading.Event,
    backfill: Callable[[int, int], None] | None = None,
    symbol: str = PAPER_SYMBOL,
) -> tuple[MarketDataGeneration, BinancePublicMarketEvent, Iterator[object], int, float]:
    """Require the first live closed Kline to immediately follow the REST history."""
    started = time.monotonic()
    iterator = iter(records)
    try:
        first_record = next(iterator)
    except StopIteration as exc:
        raise RuntimeError("Binance connector ended before live generation startup") from exc
    if not isinstance(first_record, BinanceGenerationStarted):
        raise RuntimeError("Binance connector did not begin with generation evidence")
    generation = first_record.generation
    if (
        generation.source_name != "binance-public"
        or generation.ended_at is not None
        or generation.source_identity != expected_generation_identity
        or f"{symbol.lower()}@kline_1m" not in generation.subscriptions
    ):
        raise ValueError("active generation does not match the REST-to-WebSocket handoff")

    skipped_records = 0
    for _ in range(MAX_RUN_RECORDS):
        if stop_event.is_set():
            raise RuntimeError("operator stopped before REST-to-WebSocket Kline continuity")
        if time.monotonic() - started > MAX_LIVE_KLINE_HANDOFF_SECONDS:
            raise TimeoutError(
                "next contiguous live Binance Kline did not arrive within 90 seconds"
            )
        try:
            record = next(iterator)
        except StopIteration as exc:
            raise RuntimeError("Binance connector ended before the contiguous live Kline") from exc
        if isinstance(record, BinanceConnectorIncident):
            if (
                not record.fatal
                and record.incident.kind == "AGGREGATE_TRADE_SOURCE_QUIET"
                and record.generation_identity == generation.source_identity
            ):
                skipped_records += 1
                continue
            raise RuntimeError(
                f"Binance connector incident before Paper start: {record.incident.kind}: "
                f"{record.incident.detail} (generation={record.generation_identity})"
            )
        if isinstance(record, BinanceGenerationClosed):
            raise RuntimeError("Binance generation closed before REST-to-WebSocket continuity")
        if isinstance(record, BinanceGenerationStarted):
            raise RuntimeError("Binance connector changed generation before Paper start")
        record_generation_identity = _record_generation_identity(record)
        if (
            record_generation_identity is not None
            and record_generation_identity != generation.source_identity
        ):
            raise ValueError("pre-start market record belongs to a different generation")
        if isinstance(record, BinancePublicMarketEvent) and record.closed_kline is not None:
            candle = record.closed_kline
            if candle.symbol != symbol or candle.interval != "1m":
                raise ValueError("live handoff Kline differs from the fixed Paper market")
            if candle.source_sequence != expected_sequence:
                gap_ms = candle.source_sequence - expected_sequence
                if (
                    backfill is None
                    or gap_ms <= 0
                    or gap_ms % 60_000
                    or gap_ms > ADAPTATION_CANDLE_COUNT * 60_000
                ):
                    raise ValueError(
                        "REST-to-WebSocket Kline sequence is not contiguous: "
                        f"expected={expected_sequence}, observed={candle.source_sequence}"
                    )
                # A minute boundary passed between the REST fetch and the stream
                # connection: the missed closed candles are fetched, not assumed.
                backfill(expected_sequence, candle.source_sequence)
            return generation, record, iterator, skipped_records, time.monotonic() - started
        skipped_records += 1
    raise RuntimeError("live Kline handoff exceeded the bounded record limit")


def _prepend_record(first: object, records: Iterator[object]) -> Iterator[object]:
    yield first
    yield from records


def _record_generation_identity(record: object) -> str | None:
    if isinstance(
        record,
        (BinanceAggregateTradeObservationRecord, BinanceDepthDerivedBBOObservationRecord),
    ):
        return record.generation.source_identity
    if isinstance(record, (BinanceDepthSnapshotRecord, BinancePublicMarketEvent)):
        return record.generation_identity
    return None


def _runtime_seed(
    *,
    run_id: str,
    epoch: GridPlanEpoch,
    venue_rules: VenueRuleEvidence,
    decision_time: DomainTime,
    execution_policy: EngineeringPaperExecutionPolicy,
    capital_policy: PaperCapitalSafetyPolicy,
) -> RuntimeSeed:
    assert epoch.plan.maximum_planned_inventory is not None
    capital = CapitalCommitmentFacts(
        schema_version="capital-commitment-facts/v1",
        allocation_fingerprint=content_identity(
            "engineering-paper-seed-allocation/v1", {"run_id": run_id}
        ),
        epoch_id=epoch.epoch_id,
        capital_envelope=capital_policy.capital_envelope,
        committed_principal=ExactDecimal.parse("0", kind="quote_quantity"),
        fee_reserve=capital_policy.fee_reserve,
        projected_obligation_fees=capital_policy.projected_obligation_fees,
        projected_terminal_fees=capital_policy.projected_terminal_fees,
        exposure_increasing_buy_principals=(),
        effective_managed_orders=0,
        foreign_open_orders=0,
        authenticated_order_limit=execution_policy.max_open_orders,
        current_inventory=SHAKEDOWN_INITIAL_BASE,
        pending_buy_inventory=SHAKEDOWN_INITIAL_BASE,
        transition_bootstrap_inventory=SHAKEDOWN_INITIAL_BASE,
        proposed_maximum_inventory=epoch.plan.maximum_planned_inventory,
        maximum_planned_inventory=epoch.plan.maximum_planned_inventory,
    )
    loss = LossFacts(
        schema_version="loss-facts/v1",
        initial_equity=capital_policy.source_commitment_value,
        risk_day_baseline=capital_policy.source_commitment_value,
        run_high_water_mark=capital_policy.source_commitment_value,
        conservative_liquidation_equity=capital_policy.source_commitment_value,
        prior_daily_loss_latched=False,
        prior_run_drawdown_latched=False,
        guardrail_recovery_approved=False,
        global_stop_latched=False,
    )
    freshness = tuple(
        FreshnessEvidence(
            schema_version="freshness-evidence/v1",
            evidence_class=evidence_class,
            condition=EvidenceCondition.MISSING,
            observed_at=None,
            evidence_id=content_identity(
                "engineering-paper-unobserved-seed-freshness/v1",
                {"run_id": run_id, "evidence_class": evidence_class.value},
            ),
        )
        for evidence_class in EvidenceClass
    )
    seed_safety = evaluate_safety_posture(
        decision_time=decision_time,
        capital=capital,
        loss=loss,
        freshness=freshness,
        clock=ClockEvidence(
            schema_version="clock-evidence/v1",
            condition=EvidenceCondition.MISSING,
            request_sent_at=decision_time,
            response_received_at=decision_time,
            venue_time=decision_time,
            scheduling_delay=ExactDecimal.parse("0", kind="duration_seconds"),
            authenticated_timestamp_rejected=False,
            evidence_id=content_identity(
                "engineering-paper-unobserved-seed-clock/v1", {"run_id": run_id}
            ),
        ),
        lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=epoch.decision.state,
            epoch_transition_state="IDLE",
            runtime_lifecycle="FROZEN_READY",
            reconciliation_state="NOT_STARTED",
        ),
        recovery=SafetyRecoveryFacts(
            schema_version="safety-recovery-facts/v1",
            prior_frozen_latched=False,
            frozen_recovery_approved=False,
        ),
        range_condition=RangeCondition.IN_RANGE,
        recovery_obligations=(),
        venue=VenueConditionEvidence(
            schema_version="venue-condition-evidence/v1",
            condition=SymbolCondition.SUSPENDED,
            observed_at=decision_time,
            evidence_id=content_identity(
                "engineering-paper-unverified-seed-venue/v1", {"run_id": run_id}
            ),
            source="unverified-seed-fact; current exchangeInfo is separately journaled",
            wind_down_deadline=None,
        ),
        prior_global_stop_latched=False,
    )
    return RuntimeSeed(
        schema_version="mode-isolated-runtime-seed/v1",
        run_id=run_id,
        environment="ENGINEERING_PAPER",
        active_epoch=epoch,
        active_epoch_started_at=decision_time,
        last_transition_completed_at=None,
        transitions_in_current_day=0,
        venue_rules=venue_rules,
        bootstrap_evidence=BootstrapEvidence.incomplete(),
        admission_context=PlanAdmissionContext.initial(),
        safety=seed_safety,
        inventory_basis=InventoryBasis(
            basis_id=content_identity(
                "engineering-paper-zero-virtual-inventory-basis/v1", {"run_id": run_id}
            ),
            source="explicit-engineering-paper-virtual-allocation",
            base_asset=capital_policy.base_asset,
            quantity=SHAKEDOWN_INITIAL_BASE,
            authoritative=True,
            reconciled_at=decision_time,
        ),
        old_orders=(),
        late_fill_postings=(),
        request_submitted=False,
        cancellation_submitted=False,
        reconciliation_complete=True,
        activation_committed=True,
        replacement_order_ids=(),
        grid_lifecycle="ACTIVE",
    )


def _ingress_policy() -> IngressCapacityPolicy:
    return IngressCapacityPolicy(
        schema_version="runtime-ingress-capacity-policy/v1",
        max_items=4096,
        max_bytes=32 * 1024 * 1024,
        max_oldest_age=timedelta(minutes=5),
        max_persistence_latency=timedelta(seconds=10),
        max_freshness=timedelta(minutes=10),
        min_disk_headroom_bytes=128 * 1024 * 1024,
    )


def _certified_duration_met(
    seconds: float | None, *, certified: bool, minimum_seconds: int
) -> bool:
    return (
        certified and seconds is not None and math.isfinite(seconds) and seconds >= minimum_seconds
    )


def _collect_run_evidence(
    *,
    runtime: SQLiteModeIsolatedRuntime,
    runtime_options: _PaperRuntimeOptions,
    database_path: Path,
    profile: EngineeringPaperProfile,
    context: EngineeringPaperRunContext,
    market_data_generation_identity: str,
    initial_candle_history: _InitialKlineHistory,
    live_generation: MarketDataGeneration | None,
    initial_live_kline: BinancePublicMarketEvent | None,
    pre_start_records_discarded: int,
    live_kline_handoff_seconds: float | None,
    handoff_backfills: tuple[_InitialKlineHistory, ...],
    startup_preparation_seconds: float | None,
    execution_policy: EngineeringPaperExecutionPolicy,
    runner_result: BinanceRunnerResult | None,
    freshness_counters: BinanceTradeFreshnessCounters | None = None,
    active_runtime_started_at: DomainTime | None,
    active_runtime_ended_at: DomainTime | None,
    active_runtime_seconds: float | None,
    active_runtime_certified: bool,
    plan: EngineeringPaperShakedownPlan,
    requested_duration_seconds: int,
    failure: str | None,
    depth_recovery_diagnostics: tuple[dict[str, int | str], ...],
    clock: Callable[[], DomainTime],
) -> dict[str, object]:
    allocation_before_recovery = runtime.allocation_projection()
    projection = runtime.projection()
    paper_before = _load_paper_snapshot(
        database_path=database_path,
        profile=profile,
        context=context,
        generation_identity=market_data_generation_identity,
        execution_policy=execution_policy,
    )
    reopened = SQLiteModeIsolatedRuntime(database_path, **runtime_options)
    recovered = reopened.recover(recovered_at=clock())
    allocation_after_recovery = reopened.allocation_projection()
    paper_after = _load_paper_snapshot(
        database_path=database_path,
        profile=profile,
        context=context,
        generation_identity=market_data_generation_identity,
        execution_policy=execution_policy,
    )
    no_pending_input = not reopened.pending_ingress()
    no_automatic_replay = (
        reopened.process_next(committed_at=clock()) is None
        and allocation_after_recovery.fingerprint == allocation_before_recovery.fingerprint
        and paper_after["snapshot_identity"] == paper_before["snapshot_identity"]
    )
    journal, outbox, commands = _sqlite_counts(database_path)
    ingress_progress = _runtime_ingress_progress(database_path)
    dispatch_progress = _runtime_dispatch_progress(database_path)
    successful_start = any(
        command.kind is OperatorCommandKind.START
        and command.lifecycle is OperatorCommandLifecycle.APPLIED
        for command in reopened.operator_commands()
    )
    runner_started = runner_result is not None and successful_start
    observed_generation = runner_result.generation if runner_result is not None else None
    durable_generation_identities = cast(list[str], ingress_progress["generation_identities"])
    observed_generation_identity = (
        observed_generation.source_identity
        if observed_generation is not None
        else durable_generation_identities[0]
        if len(durable_generation_identities) == 1
        else None
    )
    generation_matches_context = observed_generation_identity == market_data_generation_identity
    paper_dispatches = runner_result.paper_dispatches if runner_result is not None else None
    measured_runtime_seconds = active_runtime_seconds
    startup_warmup_seconds = initial_candle_history.request_duration_seconds + (
        live_kline_handoff_seconds or 0.0
    )
    integrity = bool(paper_after["integrity_passed"])
    recovery_ok = (
        recovered.runtime_phase is RuntimePhase.FROZEN_READY
        and allocation_after_recovery.fingerprint == allocation_before_recovery.fingerprint
        and paper_after["snapshot_identity"] == paper_before["snapshot_identity"]
        and no_automatic_replay
        and no_pending_input
    )
    requested_duration_met = _certified_duration_met(
        measured_runtime_seconds,
        certified=active_runtime_certified,
        minimum_seconds=requested_duration_seconds,
    )
    bounded_completion = (
        failure is None
        and runner_result is not None
        and runner_result.stop_reason in {"time_budget", "record_budget", "operator_stop"}
        and runner_started
        and generation_matches_context
        and paper_dispatches is not None
        and paper_dispatches > 0
        and requested_duration_met
        and integrity
        and recovery_ok
    )
    run_state = "BOUNDED_PAPER_RUN_COMPLETED" if bounded_completion else "PAPER_RUN_REQUIRES_REVIEW"
    assert plan.activation.epoch is not None
    return {
        "schema_version": "engineering-paper-shakedown-report/v2",
        "run_state": run_state,
        "profile_kind": "ENGINEERING_PAPER",
        "evidence_authority": "NON_QUALIFYING",
        "execution_mode": "PAPER_SIMULATED",
        "market_data_access": "PUBLIC_ONLY",
        "credentials_used": False,
        "real_orders_sent": False,
        "raw_trade_completeness_claimed": False,
        "pair": {
            "symbol": PAPER_SYMBOL,
            "base_asset": PAPER_BASE_ASSET,
            "quote_asset": PAPER_QUOTE_ASSET,
        },
        "strategy": {
            "configuration_identity": plan.configuration.configuration_id,
            "grid_plan_epoch_identity": plan.activation.epoch.epoch_id,
            "initial_adaptation_state": plan.activation.decision_state.value,
            "observation_identity": plan.observation.observation_id,
            "reference_price": str(plan.observation.reference_price.decimal),
            "observation_window_minutes": 5,
            "rung_count": plan.configuration.rung_count,
            "spacing": plan.configuration.spacing.value,
            "fixed_quote_principal": str(plan.configuration.fixed_quote_principal.decimal),
            "maximum_quote_capital": str(plan.configuration.maximum_quote_capital.decimal),
            "fee_reserve": str(plan.configuration.fee_reserve.decimal),
            "stop_price": str(plan.configuration.stop_price.decimal),
            "lower_bound_limit": str(plan.configuration.lower_bound_limit.decimal),
            "upper_bound_limit": str(plan.configuration.upper_bound_limit.decimal),
            "initial_order_roles": list(execution_policy.initial_roles),
            "maker_fee_assumption": str(plan.configuration.maker_fee.decimal),
            "taker_fee_assumption": str(plan.configuration.taker_fee.decimal),
            "adaptive_policy_identity": plan.adaptation_policy.policy_id,
            "adaptation_policy": {
                "observation_window_seconds": (
                    plan.adaptation_policy.observation_window.total_seconds()
                ),
                "maximum_observation_age_seconds": (
                    plan.adaptation_policy.maximum_observation_age.total_seconds()
                ),
                "trend_threshold": str(plan.adaptation_policy.trend_threshold.decimal),
                "high_volatility_threshold": str(
                    plan.adaptation_policy.high_volatility_threshold.decimal
                ),
                "confirmation_count": plan.adaptation_policy.confirmation_count,
                "hysteresis": str(plan.adaptation_policy.hysteresis.decimal),
                "minimum_epoch_residence_seconds": (
                    plan.adaptation_policy.minimum_epoch_residence.total_seconds()
                ),
                "transition_cooldown_seconds": (
                    plan.adaptation_policy.transition_cooldown.total_seconds()
                ),
                "transition_expiry_seconds": (
                    plan.adaptation_policy.transition_expiry.total_seconds()
                ),
                "maximum_transitions_per_day": (plan.adaptation_policy.maximum_transitions_per_day),
                "normal_width": str(plan.adaptation_policy.normal_width.decimal),
                "high_volatility_width": str(plan.adaptation_policy.high_volatility_width.decimal),
                "maximum_width": str(plan.adaptation_policy.maximum_width.decimal),
                "maximum_upward_shift": str(plan.adaptation_policy.maximum_upward_shift.decimal),
            },
        },
        "virtual_allocation": {
            "source_identity": context.allocation_source_identity,
            "maximum_quote_capital": str(SHAKEDOWN_CAPITAL.decimal),
            "initial_base_holdings": str(context.initial_base_holdings.decimal),
            "initial_quote_holdings": str(context.initial_quote_holdings.decimal),
            "fee_reserve": str(SHAKEDOWN_FEE_RESERVE.decimal),
            "maximum_simulator_open_orders": execution_policy.max_open_orders,
        },
        "market": {
            "market_data_policy_identity": plan.market_policy.identity,
            "market_data_policy": asdict(plan.market_policy),
            "connector_config": asdict(_market_data_config(plan.market_policy)),
            "safety_source_policy_identity": plan.safety_source_policy.identity,
            "safety_source_policy": {
                "timeout_seconds": plan.safety_source_policy.timeout_seconds,
                "max_response_bytes": plan.safety_source_policy.max_response_bytes,
                "max_clock_skew_seconds": (
                    plan.safety_source_policy.max_clock_skew.total_seconds()
                ),
                "max_observation_age_seconds": (
                    plan.safety_source_policy.max_observation_age.total_seconds()
                ),
            },
            "venue_rule_evidence_identity": plan.activation.epoch.venue_rules.evidence_id,
            "venue_rules": {
                "observed_at": plan.activation.epoch.venue_rules.observed_at.value.isoformat(),
                "tick_size": str(plan.activation.epoch.venue_rules.tick_size.decimal),
                "step_size": str(plan.activation.epoch.venue_rules.step_size.decimal),
                "minimum_price": str(plan.activation.epoch.venue_rules.minimum_price.decimal),
                "minimum_quantity": str(plan.activation.epoch.venue_rules.minimum_quantity.decimal),
                "minimum_notional": str(plan.activation.epoch.venue_rules.minimum_notional.decimal),
                "maximum_open_orders": plan.activation.epoch.venue_rules.max_open_orders,
                "symbol_status": plan.activation.epoch.venue_rules.symbol_status,
            },
            "generation_identity": observed_generation_identity,
            "expected_generation_identity": market_data_generation_identity,
            "generation_bound_to_run_context": generation_matches_context,
            "aggregate_trade_freshness": ingress_progress["aggregate_trade_freshness"],
            "endpoint_comparison_report": (
                "analysis-reports/engineering-paper/reports/"
                "ticket108-aggregate-endpoint-comparison-2026-12-07.json"
            ),
            "subscriptions": list(
                live_generation.subscriptions
                if live_generation is not None
                else _market_data_config(plan.market_policy).stream_names
            ),
            "initial_kline_history": _initial_kline_history_evidence(initial_candle_history),
            "live_kline_handoff": {
                "expected_next_sequence": initial_candle_history.latest_sequence + 60_000,
                "backfilled_history_identities": [
                    history.source_identity for history in handoff_backfills
                ],
                "observed_sequence": (
                    initial_live_kline.closed_kline.source_sequence
                    if initial_live_kline is not None
                    and initial_live_kline.closed_kline is not None
                    else None
                ),
                "generation_identity": (
                    live_generation.source_identity if live_generation is not None else None
                ),
                "gap_free": (
                    initial_live_kline is not None
                    and initial_live_kline.closed_kline is not None
                    and (
                        initial_live_kline.closed_kline.source_sequence
                        == initial_candle_history.latest_sequence + 60_000
                        or bool(handoff_backfills)
                    )
                ),
                "wait_seconds": live_kline_handoff_seconds,
                "pre_start_records_discarded": pre_start_records_discarded,
            },
            "startup_market_data_preparation_seconds": startup_warmup_seconds,
            "source_limitation": (
                "REST-observed aggregate trades and sequence-validated bounded depth; "
                "not proof of complete raw-trade delivery"
            ),
        },
        "simulator_assumptions": {
            "identity": execution_policy.identity,
            "fee_rate": str(execution_policy.fee_rate),
            "fee_asset": execution_policy.fee_asset,
            "participation_cap": str(execution_policy.participation_cap),
            "queue_ahead_base_quantity": str(execution_policy.queue_ahead),
            "maximum_open_orders": execution_policy.max_open_orders,
            "initial_base_holdings": str(context.initial_base_holdings.decimal),
            "initial_quote_holdings": str(context.initial_quote_holdings.decimal),
            "no_private_account_or_order_transport": True,
        },
        "identities": {
            "run_id": context.run_id,
            "profile_identity": profile.profile_identity,
            "run_context_identity": context.identity,
            "release_identity": profile.release_identity,
            "build_identity": profile.build_identity,
            "source_identity": profile.source_identity,
        },
        "persistence": {
            "sqlite_database": str(database_path.resolve()),
            "journal_entries": journal,
            "outbox_lifecycle_counts": outbox,
            "operator_command_counts": commands,
            "ingress_kinds": _ingress_kind_counts(database_path),
            "runtime_ingress_progress": ingress_progress,
            "transition_kinds": _transition_kind_counts(database_path),
            "allocation_processing_position": allocation_after_recovery.processing_position,
            "allocation_fingerprint": allocation_after_recovery.fingerprint,
            "balances": _allocation_balances(allocation_after_recovery),
            "managed_orders": len(allocation_after_recovery.managed_orders),
            "fills": len(allocation_after_recovery.fills),
            "fees_by_asset": _allocation_fee_totals(allocation_after_recovery),
            "paired_obligations": len(allocation_after_recovery.pair_obligations),
            "completed_cycles": len(allocation_after_recovery.completed_cycles),
            "paper_snapshot": paper_after,
        },
        "operation": {
            "requested_duration_seconds": requested_duration_seconds,
            "startup_market_data_preparation_seconds": startup_warmup_seconds,
            "startup_preparation_duration_seconds": startup_preparation_seconds,
            "live_kline_handoff_max_seconds": MAX_LIVE_KLINE_HANDOFF_SECONDS,
            "initial_baseline_start_max_seconds": MAX_INITIAL_BASELINE_START_SECONDS,
            "active_runtime_started_at": (
                active_runtime_started_at.value.isoformat()
                if active_runtime_started_at is not None
                else None
            ),
            "active_runtime_ended_at": (
                active_runtime_ended_at.value.isoformat()
                if active_runtime_ended_at is not None
                else None
            ),
            "active_runtime_duration_seconds": measured_runtime_seconds,
            "active_runtime_duration_certified_lower_bound": active_runtime_certified,
            "active_runtime_duration_met_requested": requested_duration_met,
            "certified_30_minute_duration_met": _certified_duration_met(
                measured_runtime_seconds, certified=active_runtime_certified, minimum_seconds=1800
            ),
            "trade_freshness_pauses": (
                runner_result.trade_freshness_pauses if runner_result
                else freshness_counters.pauses if freshness_counters else None
            ),
            "trade_freshness_recoveries": (
                runner_result.trade_freshness_recoveries if runner_result
                else freshness_counters.recoveries if freshness_counters else None
            ),
            "trade_freshness_pause_events": (
                freshness_counters.pause_events if freshness_counters else None
            ),
            "maximum_duration_seconds": MAX_SHAKEDOWN_SECONDS,
            "maximum_runtime_records": MAX_RUN_RECORDS,
            "maximum_source_records": MAX_SOURCE_RECORDS,
            "maximum_reconnects": 0,
            "safety_source_refresh_interval_seconds": PAPER_SAFETY_REFRESH_SECONDS,
            "runner_stop_reason": runner_result.stop_reason if runner_result else None,
            "observed_generation_identity": observed_generation_identity,
            "generation_identity_matches_context": generation_matches_context,
            "runner_counters_available": runner_result is not None,
            "runner_counters_unavailable_reason": (
                None if runner_result is not None else "runner_did_not_return"
            ),
            "records_seen": runner_result.records_seen if runner_result else None,
            "market_observations_admitted": ingress_progress["market_observations_admitted"],
            "market_observations_processed": ingress_progress["market_observations_processed"],
            "runtime_items_admitted": ingress_progress["admitted_items"],
            "runtime_items_processed": ingress_progress["processed_items"],
            "runtime_items_pending": ingress_progress["pending_items"],
            "paper_dispatches": paper_dispatches,
            "paper_dispatch_attempts": dispatch_progress["dispatch_attempts"],
            "dispatch_lifecycles": dispatch_progress["lifecycle_counts"],
            "durable_start_confirmed": successful_start,
            "startup_risk_baseline_persisted": (projection.paper_initial_risk_baseline is not None),
            "recovered_phase": recovered.runtime_phase.value,
            "restart_frozen_no_replay_verified": recovery_ok,
        },
        "depth_recovery_diagnostics": list(depth_recovery_diagnostics),
        "failure": failure,
        "qualification_credit": False,
    }


def _initial_kline_history_evidence(history: _InitialKlineHistory) -> dict[str, object]:
    return {
        "source_identity": history.source_identity,
        "endpoint": history.endpoint,
        "symbol": history.symbol,
        "interval": history.interval,
        "request_started_at": history.request_started_at.value.isoformat(),
        "response_received_at": history.response_received_at.value.isoformat(),
        "request_duration_seconds": history.request_duration_seconds,
        "response_payload_sha256": history.response_payload_sha256,
        "response_payload": history.response_payload,
        "server_time_evidence": {
            "identity": history.server_time_evidence.identity,
            "endpoint": history.server_time_evidence.endpoint,
            "received_at": history.server_time_evidence.received_at.value.isoformat(),
            "server_time": history.server_time_evidence.server_time.value.isoformat(),
            "measured_clock_skew_seconds": (
                history.server_time_evidence.measured_clock_skew.total_seconds()
            ),
            "payload_sha256": history.server_time_evidence.payload_sha256,
            "raw_payload": history.server_time_evidence.raw_payload.decode("utf-8"),
        },
        "selected_candles": [
            {
                "source_event_key": candle.source_event_key,
                "source_sequence_scope": f"{history.symbol.lower()}@kline_1m:REST",
                "source_sequence": candle.source_sequence,
                "open_time_ms": candle.open_time_ms,
                "close_time_ms": candle.close_time_ms,
                "event_time": candle.event_time.value.isoformat(),
                "received_time": candle.received_time.value.isoformat(),
                "source_row_payload_sha256": row_hash,
                "source_row_payload": row_payload,
            }
            for candle, row_payload, row_hash in zip(
                history.candles,
                history.row_payloads,
                history.row_payload_sha256,
                strict=True,
            )
        ],
    }


def _startup_failure_report(
    *,
    attempt_identity: str,
    started_at: DomainTime,
    failed_at: DomainTime,
    failure_stage: str,
    failure: str,
    source_revision: str,
    source_identity: str,
    build_identity: str,
    operator_start_confirmed: bool,
    market_policy: BinanceAggregateTradeReconciliationPolicy,
    connector_config: BinancePublicMarketDataConfig,
    requested_duration_seconds: int,
    database_path: Path | None,
    initial_candle_history: _InitialKlineHistory | None,
) -> dict[str, object]:
    """Preserve a failed pre-runtime attempt without implying any Paper effects."""
    return {
        "schema_version": "engineering-paper-startup-failure/v2",
        "run_state": "STARTUP_ABORTED_BEFORE_RUNTIME",
        "launch_attempt_identity": attempt_identity,
        "started_at": started_at.value.isoformat(),
        "failed_at": failed_at.value.isoformat(),
        "failure_stage": failure_stage,
        "failure": failure,
        "profile_kind": "ENGINEERING_PAPER",
        "evidence_authority": "NON_QUALIFYING",
        "execution_mode": "PAPER_SIMULATED",
        "market_data_access": "PUBLIC_ONLY",
        "credentials_used": False,
        "private_account_feed_used": False,
        "real_orders_sent": False,
        "qualification_credit": False,
        "source": {
            "revision": source_revision,
            "source_identity": source_identity,
            "build_identity": build_identity,
        },
        "pair": {
            "symbol": PAPER_SYMBOL,
            "base_asset": PAPER_BASE_ASSET,
            "quote_asset": PAPER_QUOTE_ASSET,
        },
        "virtual_allocation_preset": {
            "maximum_quote_capital": str(SHAKEDOWN_CAPITAL.decimal),
            "initial_base_holdings": str(SHAKEDOWN_INITIAL_BASE.decimal),
            "initial_quote_holdings": str(SHAKEDOWN_QUOTE_ALLOCATION.decimal),
            "effects_committed": False,
        },
        "market": {
            "policy_identity": market_policy.identity,
            "policy": asdict(market_policy),
            "connector_config": asdict(connector_config),
            "source_limitation": (
                "REST-observed aggregate trades and sequence-validated bounded depth; "
                "not proof of complete raw-trade delivery"
            ),
            "initial_kline_history": (
                _initial_kline_history_evidence(initial_candle_history)
                if initial_candle_history is not None
                else None
            ),
        },
        "operation": {
            "requested_duration_seconds": requested_duration_seconds,
            "maximum_runtime_records": MAX_RUN_RECORDS,
            "maximum_source_records": MAX_SOURCE_RECORDS,
            "maximum_live_kline_handoff_seconds": MAX_LIVE_KLINE_HANDOFF_SECONDS,
            "maximum_reconnects": 0,
            "runtime_initialized": False,
            "operator_start_confirmed": operator_start_confirmed,
            "paper_dispatches": 0,
            "managed_orders": 0,
            "fills": 0,
            "database_path": str(database_path.resolve()) if database_path is not None else None,
        },
    }


def _snapshot_fee_totals(snapshot: PaperSimulationSnapshot) -> dict[str, str]:
    if not snapshot.state.fills:
        return {}
    if snapshot.fee_asset is None:
        raise ValueError("Engineering Paper fills require a declared fee asset")
    total = sum((fill.fee for fill in snapshot.state.fills), Decimal(0))
    return {snapshot.fee_asset: str(total)}


def _load_paper_snapshot(
    *,
    database_path: Path,
    profile: EngineeringPaperProfile,
    context: EngineeringPaperRunContext,
    generation_identity: str,
    execution_policy: EngineeringPaperExecutionPolicy,
) -> dict[str, object]:
    run_identity = profile.bind_run(
        run_id=context.run_id,
        market_data_generation_identity=generation_identity,
    )
    with sqlite3.connect(database_path) as connection:
        store = EngineeringPaperSnapshotStore(
            connection,
            profile=profile,
            run_context=context,
            run_identity=run_identity,
            market_data_generation_identity=generation_identity,
            execution_policy=execution_policy,
        )
        snapshot = store.load()
    if snapshot is None:
        return {"exists": False, "integrity_passed": False}
    engine = store.restore_engine(snapshot)
    integrity = engine.check_integrity()
    return {
        "exists": True,
        "snapshot_identity": integrity.snapshot_identity,
        "integrity_passed": True,
        "order_count": integrity.order_count,
        "open_order_count": integrity.open_order_count,
        "fill_count": integrity.fill_count,
        "base_holdings": str(integrity.base_holdings),
        "quote_holdings": str(integrity.quote_holdings),
        "fees_by_asset": _snapshot_fee_totals(snapshot),
        "frozen": integrity.frozen,
    }


def _sqlite_counts(
    database_path: Path,
) -> tuple[int, dict[str, int], dict[str, int]]:
    with sqlite3.connect(database_path) as connection:
        journal = connection.execute("SELECT COUNT(*) FROM runtime_journal").fetchone()[0]
        outbox = Counter(
            {
                str(state): int(count)
                for state, count in connection.execute(
                    "SELECT lifecycle, COUNT(*) FROM runtime_outbox GROUP BY lifecycle"
                )
            }
        )
        commands = Counter(
            {
                f"{kind}:{state}": int(count)
                for kind, state, count in connection.execute(
                    "SELECT kind, lifecycle, COUNT(*) FROM runtime_operator_commands GROUP BY kind, lifecycle"
                )
            }
        )
    return int(journal), dict(sorted(outbox.items())), dict(sorted(commands.items()))


def _ingress_kind_counts(database_path: Path) -> dict[str, int]:
    with sqlite3.connect(database_path) as connection:
        values = Counter(
            str(kind)
            for (payload,) in connection.execute("SELECT item_json FROM runtime_journal")
            if (kind := json.loads(payload).get("kind")) is not None
        )
    return dict(sorted(values.items()))


def _runtime_ingress_progress(database_path: Path) -> dict[str, object]:
    """Summarize durable ingress rows without relying on runner return counters."""
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """SELECT i.item_json, i.processed, i.source_generation_identity,
                      i.admitted_at, j.committed_at
               FROM runtime_ingress AS i
               LEFT JOIN runtime_journal AS j ON j.ingress_sequence = i.ingress_sequence
               ORDER BY i.ingress_sequence"""
        ).fetchall()

    admitted = len(rows)
    processed = sum(bool(row[1]) for row in rows)
    market_admitted = 0
    market_processed = 0
    generations: set[str] = set()
    aggregate_response_ages: list[float] = []
    aggregate_ingress_ages: list[float] = []
    aggregate_commit_ages: list[float] = []
    for payload, processed_flag, generation_identity, admitted_at, committed_at in rows:
        item = json.loads(payload)
        is_market_event = item.get("kind") == "MARKET_EVENT"
        if is_market_event:
            market_admitted += 1
            market_processed += bool(processed_flag)
        if isinstance(generation_identity, str) and generation_identity:
            generations.add(generation_identity)
        if is_market_event and item.get("aggregate_trade_observation") is not None:
            aggregate_trade = item["aggregate_trade_observation"].get("observation", {})
            response_time = aggregate_trade.get("response_received_at")
            trade = aggregate_trade.get("aggregate_trade", {})
            trade_time = trade.get("event_time")
            if not isinstance(trade_time, str):
                continue
            source_trade_time = datetime.fromisoformat(trade_time.replace("Z", "+00:00"))
            if isinstance(response_time, str):
                response = datetime.fromisoformat(response_time.replace("Z", "+00:00"))
                aggregate_response_ages.append((response - source_trade_time).total_seconds())
            if isinstance(admitted_at, str):
                admitted_instant = datetime.fromisoformat(admitted_at.replace("Z", "+00:00"))
                aggregate_ingress_ages.append(
                    (admitted_instant - source_trade_time).total_seconds()
                )
            if isinstance(committed_at, str):
                committed_instant = datetime.fromisoformat(committed_at.replace("Z", "+00:00"))
                aggregate_commit_ages.append(
                    (committed_instant - source_trade_time).total_seconds()
                )

    return {
        "admitted_items": admitted,
        "processed_items": processed,
        "pending_items": admitted - processed,
        "market_observations_admitted": market_admitted,
        "market_observations_processed": market_processed,
        "generation_identities": sorted(generations),
        "aggregate_trade_freshness": {
            "event_age_at_rest_response_seconds": _age_summary(aggregate_response_ages),
            "event_age_at_runtime_ingress_seconds": _age_summary(aggregate_ingress_ages),
            "event_age_at_journal_commit_seconds": _age_summary(aggregate_commit_ages),
        },
    }


def _age_summary(values: list[float]) -> dict[str, float | int] | None:
    if not values:
        return None
    ordered = sorted(values)
    p95_index = min(len(ordered) - 1, math.ceil(len(ordered) * 0.95) - 1)
    return {
        "count": len(ordered),
        "minimum_seconds": round(ordered[0], 6),
        "median_seconds": round(statistics.median(ordered), 6),
        "p95_seconds": round(ordered[p95_index], 6),
        "maximum_seconds": round(ordered[-1], 6),
    }


def _runtime_dispatch_progress(database_path: Path) -> dict[str, object]:
    """Return durable outbox attempts separately from runner success counters."""
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT lifecycle, dispatch_attempts FROM runtime_outbox"
        ).fetchall()
    lifecycle_counts = Counter(str(lifecycle) for lifecycle, _ in rows)
    return {
        "outbox_items": len(rows),
        "dispatch_attempts": sum(int(attempts) for _, attempts in rows),
        "lifecycle_counts": dict(sorted(lifecycle_counts.items())),
    }


def _transition_kind_counts(database_path: Path) -> dict[str, int]:
    with sqlite3.connect(database_path) as connection:
        values = Counter(
            str(kind)
            for (payload,) in connection.execute(
                "SELECT transition_json FROM runtime_journal WHERE transition_json IS NOT NULL"
            )
            if (kind := json.loads(payload).get("kind")) is not None
        )
    return dict(sorted(values.items()))


def _allocation_balances(allocation) -> list[dict[str, str]]:
    return [
        {
            "asset": balance.native_asset,
            "account": balance.account.value,
            "quantity": str(balance.quantity),
        }
        for balance in allocation.balances
        if balance.quantity != 0
    ]


def _allocation_fee_totals(allocation) -> dict[str, str]:
    fees: dict[str, Decimal] = defaultdict(Decimal)
    for fill in allocation.fills:
        fees[fill.fee_asset] += fill.fee_quantity
    return {key: str(value) for key, value in sorted(fees.items())}


def _repository_root(explicit: Path | None) -> Path:
    return explicit.resolve() if explicit is not None else Path(__file__).resolve().parents[4]


def _reproducible_revision(root: Path) -> str:
    revision = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if status:
        raise RuntimeError("reproducible Paper launch requires a clean committed source worktree")
    if len(revision) != 40:
        raise RuntimeError("could not establish the committed source revision")
    return revision


def _write_json_atomically(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _utc_now() -> DomainTime:
    return DomainTime(datetime.now(timezone.utc))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm-start",
        action="store_true",
        help="confirm a local BTCUSDT Paper run using only public Binance data",
    )
    parser.add_argument(
        "--duration-seconds",
        type=int,
        default=DEFAULT_SHAKEDOWN_SECONDS,
        help="bounded active runtime duration (60..1800 seconds; default 1800)",
    )
    parser.add_argument("--capture-directory", type=Path)
    arguments = parser.parse_args(argv)
    try:
        result = launch_local_engineering_paper(
            duration_seconds=arguments.duration_seconds,
            confirm_start=arguments.confirm_start,
            capture_directory=arguments.capture_directory,
        )
    except KeyboardInterrupt:
        print("Paper launch interrupted; runtime shutdown and frozen recovery were requested.")
        return 130
    except Exception as exc:
        print(f"Paper launch failed closed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "run_id": result.run_id,
                "run_state": result.evidence["run_state"],
                "database": str(result.database_path),
                "evidence": str(result.evidence_path),
                "paper_dispatches": result.runner_result.paper_dispatches,
                "stop_reason": result.runner_result.stop_reason,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
