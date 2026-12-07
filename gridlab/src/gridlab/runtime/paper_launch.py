"""Explicit, bounded local launch for the non-qualifying Engineering Paper profile.

This composition uses public Binance Spot data and the existing SQLite runtime
and in-process Paper adapter. It has no authenticated venue transport.
"""

from __future__ import annotations

import argparse
import getpass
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
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterator, cast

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
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeReconciliationPolicy,
    BinanceConnectorIncident,
    BinanceDepthDerivedBBOObservationRecord,
    BinanceDepthSnapshotRecord,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    BinancePublicMarketDataConnector,
    BinancePublicMarketEvent,
)
from gridlab.runtime.binance_runner import BinancePublicRuntimeRunner, BinanceRunnerResult
from gridlab.runtime.binance_safety_source import (
    BinanceSafetySourceCollector,
    BinanceSafetySourcePolicyV1,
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
from gridlab.runtime.market_data import CaptureQuality, MarketDataGeneration, MarketKline
from gridlab.runtime.paper import PaperModeAdapter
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
MAX_WARMUP_RECORDS = 150_000
MAX_WARMUP_SECONDS = 10 * 60
MAX_BUFFERED_MARKET_FRAMES = 8192
MAX_BUFFERED_MARKET_BYTES = 2 * 1024 * 1024
ADAPTATION_CANDLE_COUNT = 5
SHAKEDOWN_CAPITAL = ExactDecimal.parse("500", kind="quote_quantity")
SHAKEDOWN_FEE_RESERVE = ExactDecimal.parse("25", kind="quote_quantity")
SHAKEDOWN_PRINCIPAL = ExactDecimal.parse("100", kind="quote_quantity")
SHAKEDOWN_FEE_RATE = Decimal("0.001")
SHAKEDOWN_INITIAL_BASE = ExactDecimal.parse("0", kind="base_quantity")
MAX_ENGINEERING_PAPER_CLOCK_SKEW = timedelta(milliseconds=1500)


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
        normal_width=ExactDecimal.parse("0.025", kind="ratio"),
        high_volatility_width=ExactDecimal.parse("0.03", kind="ratio"),
        maximum_width=ExactDecimal.parse("0.03", kind="ratio"),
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
    liquidation_values = {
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
    warmup_connector = BinancePublicMarketDataConnector(connector_config)
    safety_collector = BinanceSafetySourceCollector(
        transport=UrllibBinanceSafetyRestTransport(),
        policy=safety_policy,
    )
    stop_event = threading.Event()
    warmup_stop_event = threading.Event()
    warmup_records = iter(warmup_connector.records(stop_event=warmup_stop_event, max_reconnects=0))
    runtime: SQLiteModeIsolatedRuntime | None = None
    runtime_options: dict[str, object] | None = None
    runner_result: BinanceRunnerResult | None = None
    active_runtime_started_at: DomainTime | None = None
    active_runtime_ended_at: DomainTime | None = None
    active_runtime_seconds: float | None = None
    failure: str | None = None
    plan: EngineeringPaperShakedownPlan | None = None
    seed: RuntimeSeed | None = None
    profile: EngineeringPaperProfile | None = None
    context: EngineeringPaperRunContext | None = None
    capital_policy: PaperCapitalSafetyPolicy | None = None
    warmup_generation: MarketDataGeneration | None = None
    warmup_generation_close: BinanceGenerationClosed | None = None
    initial_kline_records: tuple[BinancePublicMarketEvent, ...] = ()
    active_generation_identity: str | None = None
    warmup_records_seen = 0
    warmup_non_kline_records_not_admitted = 0
    warmup_kline_records_discarded_after_plan = 0
    database_path: Path | None = None
    evidence_path: Path | None = None
    failure_stage = "public_warmup"
    startup_failure_path = (
        root
        / "analysis-reports"
        / "engineering-paper"
        / "reports"
        / f"ticket108-paper-startup-{launch_attempt_identity.removeprefix('sha256:')[:16]}.json"
    )

    try:
        (
            warmup_generation,
            initial_kline_records,
            warmup_records_seen,
            warmup_non_kline_records_not_admitted,
        ) = _await_initial_generation_and_candles(
            warmup_records,
            stop_event=warmup_stop_event,
        )
        (
            warmup_generation_close,
            handoff_records_seen,
            warmup_kline_records_discarded_after_plan,
            handoff_non_kline_records_not_admitted,
        ) = _finish_warmup_generation(
            warmup_records,
            expected_generation=warmup_generation,
            stop_event=warmup_stop_event,
        )
        warmup_records_seen += handoff_records_seen
        warmup_non_kline_records_not_admitted += handoff_non_kline_records_not_admitted
        failure_stage = "public_safety_and_plan"
        safety_collector.collect_server_time()
        exchange_info = safety_collector.collect_exchange_info(symbol=PAPER_SYMBOL)
        venue_rules = production_venue_rules_from_exchange_info(exchange_info)
        plan = build_engineering_paper_shakedown_plan(
            candles=tuple(record.closed_kline for record in initial_kline_records),
            decision_time=_utc_now(),
            generation_identity=warmup_generation.source_identity,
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
                "warmup_generation_identity": warmup_generation.source_identity,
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
                "initial_quote_holdings": SHAKEDOWN_CAPITAL,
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
            quote_allocation_commitment=SHAKEDOWN_CAPITAL,
            initial_base_holdings=SHAKEDOWN_INITIAL_BASE,
            initial_quote_holdings=SHAKEDOWN_CAPITAL,
        )
        capital_policy = PaperCapitalSafetyPolicy(
            run_id=run_id,
            allocation_id=allocation_id,
            epoch_id=epoch.epoch_id,
            base_asset=PAPER_BASE_ASSET,
            quote_asset=PAPER_QUOTE_ASSET,
            source_commitment_identity=allocation_source_identity,
            source_commitment_value=SHAKEDOWN_CAPITAL,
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
            decision_time=_utc_now(),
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
            event_time=_utc_now(),
            received_time=_utc_now(),
        )
        allocation_receipt = runtime.admit_transport_observation(
            allocation_item,
            committed_at=_utc_now(),
        )
        if not allocation_receipt.admitted:
            raise RuntimeError("explicit simulated allocation could not be durably admitted")
        if runtime.process_next(committed_at=_utc_now()) is None:
            raise RuntimeError("simulated allocation ingress was not processed")
        allocation = runtime.allocation_projection()
        if (
            allocation.balance(PAPER_BASE_ASSET) != Decimal("0")
            or allocation.balance(PAPER_QUOTE_ASSET) != SHAKEDOWN_CAPITAL.decimal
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
            assert runtime is not None and seed is not None
            request_id = uuid.uuid4().hex
            request_time = at
            receipt = runtime.admit_operator_command(
                OperatorCommandRequest(
                    schema_version="operator-command-request/v1",
                    kind=OperatorCommandKind.START,
                    operator_id=f"local-cli:{getpass.getuser()}",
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
                confirmed_at=_utc_now(),
            )
            if (
                not confirmed.admitted
                or runtime.projection().runtime_phase is not RuntimePhase.OPERATING
            ):
                raise RuntimeError(
                    "durable operator START confirmation did not enter OPERATING: "
                    f"{confirmed.refusal_reason or 'confirmation_not_applied'}"
                )

        assert active_generation_identity is not None
        active_connector = BinancePublicMarketDataConnector(
            connector_config,
            generation_identity_factory=lambda: active_generation_identity,
        )
        runner = BinancePublicRuntimeRunner(
            connector=active_connector,
            ingress=ingress,
            runtime=runtime,
            clock=_utc_now,
            paper_adapter=paper_adapter,
            safety_source_collector=safety_collector,
            safety_source_refresh_interval=timedelta(seconds=30),
        )
        failure_stage = "active_runtime"
        active_runtime_started_at = _utc_now()
        active_runtime_monotonic_started_at = time.monotonic()
        try:
            runner_result = runner.run(
                operator_start_confirmed=True,
                stop_event=stop_event,
                max_records=MAX_RUN_RECORDS,
                max_seconds=duration,
                start_after_initial_baseline=confirm_start_after_baseline,
            )
        finally:
            active_runtime_ended_at = _utc_now()
            active_runtime_seconds = max(
                0.0, time.monotonic() - active_runtime_monotonic_started_at
            )
    except Exception as exc:
        failure = f"{type(exc).__name__}: {exc}"
        stop_event.set()
        warmup_stop_event.set()
        if warmup_generation_close is None:
            try:
                _close_failed_warmup_records(
                    warmup_records,
                    stop_event=warmup_stop_event,
                )
            except Exception as close_exc:
                failure += f"; warmup close failed: {type(close_exc).__name__}: {close_exc}"
        if runtime is not None:
            try:
                runtime.recover(recovered_at=_utc_now())
            except Exception as recover_exc:
                failure += f"; recovery failed: {type(recover_exc).__name__}: {recover_exc}"
        if runtime is None:
            startup_failure = _startup_failure_report(
                attempt_identity=launch_attempt_identity,
                started_at=launch_started_at,
                failed_at=_utc_now(),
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
                warmup_generation=warmup_generation,
                warmup_generation_close=warmup_generation_close,
            )
            _write_json_atomically(startup_failure_path, startup_failure)
            raise RuntimeError(
                f"Paper launch aborted before runtime start; startup evidence saved to "
                f"{startup_failure_path}: {failure}"
            ) from exc
    finally:
        stop_event.set()
        warmup_stop_event.set()
        if warmup_generation_close is None:
            try:
                _close_failed_warmup_records(
                    warmup_records,
                    stop_event=warmup_stop_event,
                )
            except Exception:
                pass

    if (
        runtime is None
        or runtime_options is None
        or seed is None
        or profile is None
        or context is None
        or capital_policy is None
        or warmup_generation is None
        or active_generation_identity is None
        or database_path is None
        or evidence_path is None
        or plan is None
    ):
        raise RuntimeError(f"Paper launch did not reach runtime initialization: {failure}")

    evidence = _collect_run_evidence(
        runtime=runtime,
        runtime_options=runtime_options,
        database_path=database_path,
        profile=profile,
        context=context,
        market_data_generation_identity=active_generation_identity,
        warmup_generation=warmup_generation,
        warmup_generation_close=warmup_generation_close,
        initial_kline_records=initial_kline_records,
        execution_policy=plan.execution_policy,
        runner_result=runner_result,
        active_runtime_started_at=active_runtime_started_at,
        active_runtime_ended_at=active_runtime_ended_at,
        active_runtime_seconds=active_runtime_seconds,
        plan=plan,
        requested_duration_seconds=duration,
        failure=failure,
        warmup_records_seen=warmup_records_seen,
        warmup_non_kline_records_not_admitted=warmup_non_kline_records_not_admitted,
        warmup_kline_records_discarded_after_plan=warmup_kline_records_discarded_after_plan,
    )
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
        max_aggregate_event_age_seconds=3.0,
        max_websocket_receive_age_seconds=3.0,
        max_rest_response_duration_seconds=3.0,
        max_rest_latest_trade_age_seconds=3.0,
        max_last_reconciled_aggregate_age_seconds=3.0,
        reconciliation_deadline_seconds=5.0,
        max_depth_event_age_seconds=3.0,
        max_depth_receive_age_seconds=3.0,
        max_aggregate_depth_event_skew_seconds=1.0,
        max_exchange_future_skew_seconds=MAX_ENGINEERING_PAPER_CLOCK_SKEW.total_seconds(),
        rest_poll_interval_seconds=1.0,
        rest_weight_budget_per_minute=240,
        max_pending_aggregate_events=256,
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
        max_buffered_bytes=MAX_BUFFERED_MARKET_BYTES,
        max_dedupe_entries=4096,
        max_event_age_seconds=3.0,
        max_exchange_event_age_seconds=3.0,
        max_exchange_future_skew_seconds=policy.max_exchange_future_skew_seconds,
        depth_bridge_timeout_seconds=5.0,
        max_snapshot_attempts=3,
        max_reconnects=0,
        connection_timeout_seconds=10.0,
        receive_poll_seconds=0.25,
        close_timeout_seconds=5.0,
        websocket_internal_queue_frames=1,
        kline_1m_enabled=True,
    )


def _await_initial_generation_and_candles(
    records: Iterator[object],
    *,
    stop_event: threading.Event,
) -> tuple[MarketDataGeneration, tuple[BinancePublicMarketEvent, ...], int, int]:
    started = time.monotonic()
    generation: MarketDataGeneration | None = None
    candle_records: list[BinancePublicMarketEvent] = []
    last_sequence: int | None = None
    warmup_records_seen = 0
    warmup_non_kline_records_not_admitted = 0
    for _ in range(MAX_WARMUP_RECORDS):
        if stop_event.is_set():
            raise RuntimeError("operator stopped Paper startup warmup")
        if time.monotonic() - started > MAX_WARMUP_SECONDS:
            raise TimeoutError(
                "five contiguous Binance one-minute candles did not arrive in 10 minutes"
            )
        try:
            record = next(records)
        except StopIteration as exc:
            raise RuntimeError("Binance public connector ended during startup warmup") from exc
        if isinstance(record, BinanceConnectorIncident):
            raise RuntimeError(
                f"Binance connector incident during startup: {record.incident.kind}: "
                f"{record.incident.detail} (generation={record.generation_identity})"
            )
        if isinstance(record, BinanceGenerationStarted):
            if generation is not None:
                raise RuntimeError("startup warmup observed more than one generation")
            generation = record.generation
            if generation.source_name != "binance-public" or generation.ended_at is not None:
                raise ValueError("startup generation is not an open Binance public generation")
            continue
        if generation is None:
            raise RuntimeError("Binance source record arrived before the initial generation")
        if isinstance(record, BinanceGenerationClosed):
            raise RuntimeError("Binance public generation closed during startup warmup")
        record_generation_identity = _warmup_record_generation_identity(record)
        if (
            record_generation_identity is not None
            and record_generation_identity != generation.source_identity
        ):
            raise ValueError("startup source record is not bound to the initial generation")
        warmup_records_seen += 1
        if isinstance(record, BinancePublicMarketEvent):
            if record.closed_kline is None:
                warmup_non_kline_records_not_admitted += 1
                continue
        elif isinstance(
            record,
            (
                BinanceDepthSnapshotRecord,
                BinanceAggregateTradeObservationRecord,
                BinanceDepthDerivedBBOObservationRecord,
            ),
        ):
            warmup_non_kline_records_not_admitted += 1
            continue
        else:
            raise TypeError("startup connector emitted an unsupported record type")
        candle = record.closed_kline
        if candle.symbol != PAPER_SYMBOL or candle.interval != "1m":
            continue
        if last_sequence is not None and candle.candle_bar.sequence != last_sequence + 1:
            candle_records.clear()
        candle_records.append(record)
        candle_records[:] = candle_records[-ADAPTATION_CANDLE_COUNT:]
        last_sequence = candle.candle_bar.sequence
        if generation is not None and len(candle_records) == ADAPTATION_CANDLE_COUNT:
            return (
                generation,
                tuple(candle_records),
                warmup_records_seen,
                warmup_non_kline_records_not_admitted,
            )
    raise RuntimeError("startup warmup exceeded its bounded record limit")


def _finish_warmup_generation(
    records: Iterator[object],
    *,
    expected_generation: MarketDataGeneration | None,
    stop_event: threading.Event,
) -> tuple[BinanceGenerationClosed, int, int, int]:
    """Stop and drain the pre-run feed before slow runtime initialization begins."""
    stop_event.set()
    records_seen = 0
    kline_records_discarded = 0
    non_kline_records_not_admitted = 0
    for _ in range(MAX_WARMUP_RECORDS):
        try:
            record = next(records)
        except StopIteration:
            break
        if isinstance(record, BinanceConnectorIncident):
            raise RuntimeError(
                f"Binance connector incident while closing warmup: {record.incident.kind}: "
                f"{record.incident.detail}"
            )
        if isinstance(record, BinanceGenerationClosed):
            if expected_generation is not None and (
                record.generation.source_identity != expected_generation.source_identity
            ):
                raise ValueError("warmup close record belongs to a different generation")
            if record.generation.closure_reason != "STOP_REQUESTED":
                raise RuntimeError(
                    "warmup generation did not close on the requested boundary: "
                    f"{record.generation.closure_reason}"
                )
            if record.quality is not CaptureQuality.HEALTHY:
                raise RuntimeError(
                    "warmup generation closed without healthy capture quality: "
                    f"{record.quality.value}"
                )
            return (
                record,
                records_seen,
                kline_records_discarded,
                non_kline_records_not_admitted,
            )
        if isinstance(record, BinanceGenerationStarted):
            raise RuntimeError("warmup source started a second generation before handoff")
        if expected_generation is not None:
            record_generation_identity = _warmup_record_generation_identity(record)
            if (
                record_generation_identity is not None
                and record_generation_identity != expected_generation.source_identity
            ):
                raise ValueError("warmup buffered record belongs to a different generation")
        records_seen += 1
        if isinstance(record, BinancePublicMarketEvent) and record.closed_kline is not None:
            kline_records_discarded += 1
        else:
            non_kline_records_not_admitted += 1
    raise RuntimeError("warmup generation did not close cleanly within its record bound")


def _close_failed_warmup_records(
    records: Iterator[object],
    *,
    stop_event: threading.Event,
) -> None:
    """Cancel an errored connector without draining more buffered market events."""
    stop_event.set()
    close = getattr(records, "close", None)
    if callable(close):
        close()


def _warmup_record_generation_identity(record: object) -> str | None:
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
        initial_equity=SHAKEDOWN_CAPITAL,
        risk_day_baseline=SHAKEDOWN_CAPITAL,
        run_high_water_mark=SHAKEDOWN_CAPITAL,
        conservative_liquidation_equity=SHAKEDOWN_CAPITAL,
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
            base_asset=PAPER_BASE_ASSET,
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


def _collect_run_evidence(
    *,
    runtime: SQLiteModeIsolatedRuntime,
    runtime_options: dict[str, object],
    database_path: Path,
    profile: EngineeringPaperProfile,
    context: EngineeringPaperRunContext,
    market_data_generation_identity: str,
    warmup_generation: MarketDataGeneration,
    warmup_generation_close: BinanceGenerationClosed | None,
    initial_kline_records: tuple[BinancePublicMarketEvent, ...],
    execution_policy: EngineeringPaperExecutionPolicy,
    runner_result: BinanceRunnerResult | None,
    active_runtime_started_at: DomainTime | None,
    active_runtime_ended_at: DomainTime | None,
    active_runtime_seconds: float | None,
    plan: EngineeringPaperShakedownPlan,
    requested_duration_seconds: int,
    failure: str | None,
    warmup_records_seen: int,
    warmup_non_kline_records_not_admitted: int,
    warmup_kline_records_discarded_after_plan: int,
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
    recovered = reopened.recover(recovered_at=_utc_now())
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
        reopened.process_next(committed_at=_utc_now()) is None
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
    startup_warmup_seconds = (
        max(
            0.0,
            (
                warmup_generation_close.generation.ended_at.value
                - warmup_generation.started_at.value
            ).total_seconds(),
        )
        if warmup_generation_close is not None
        and warmup_generation_close.generation.ended_at is not None
        else None
    )
    integrity = bool(paper_after["integrity_passed"])
    recovery_ok = (
        recovered.runtime_phase is RuntimePhase.FROZEN_READY
        and allocation_after_recovery.fingerprint == allocation_before_recovery.fingerprint
        and paper_after["snapshot_identity"] == paper_before["snapshot_identity"]
        and no_automatic_replay
        and no_pending_input
    )
    bounded_completion = (
        failure is None
        and runner_result is not None
        and runner_result.stop_reason in {"time_budget", "record_budget", "operator_stop"}
        and runner_started
        and generation_matches_context
        and paper_dispatches is not None
        and paper_dispatches > 0
        and measured_runtime_seconds is not None
        and measured_runtime_seconds >= requested_duration_seconds - 1.0
        and integrity
        and recovery_ok
    )
    run_state = "BOUNDED_PAPER_RUN_COMPLETED" if bounded_completion else "PAPER_RUN_REQUIRES_REVIEW"
    return {
        "schema_version": "engineering-paper-shakedown-report/v1",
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
                observed_generation.subscriptions
                if observed_generation is not None
                else _market_data_config(plan.market_policy).stream_names
            ),
            "warmup_generation": {
                "identity": warmup_generation.source_identity,
                "started_at": warmup_generation.started_at.value.isoformat(),
                "closure_reason": (
                    warmup_generation_close.generation.closure_reason
                    if warmup_generation_close is not None
                    else None
                ),
                "ended_at": (
                    warmup_generation_close.generation.ended_at.value.isoformat()
                    if warmup_generation_close is not None
                    and warmup_generation_close.generation.ended_at is not None
                    else None
                ),
                "quality": (
                    warmup_generation_close.quality.value
                    if warmup_generation_close is not None
                    else None
                ),
                "depth_decision": (
                    warmup_generation_close.depth_decision.value
                    if warmup_generation_close is not None
                    else None
                ),
                "metrics": (
                    asdict(warmup_generation_close.metrics)
                    if warmup_generation_close is not None
                    else None
                ),
            },
            "initial_adaptation_candles": [
                {
                    "generation_identity": record.generation_identity,
                    "source_event_key": record.source_event_key,
                    "source_sequence_scope": record.source_sequence_scope,
                    "source_sequence": record.source_sequence,
                    "event_time": record.closed_kline.event_time.value.isoformat(),
                    "received_time": record.closed_kline.received_time.value.isoformat(),
                    "source_payload_sha256": record.source_payload_sha256,
                    "source_payload": record.source_payload,
                }
                for record in initial_kline_records
                if record.closed_kline is not None
            ],
            "warmup_records_seen_before_runtime": warmup_records_seen,
            "warmup_non_kline_records_not_admitted": (warmup_non_kline_records_not_admitted),
            "warmup_kline_records_discarded_after_plan": (
                warmup_kline_records_discarded_after_plan
            ),
            "warmup_scope": (
                "a separate pre-run public generation supplies the five exact closed Klines "
                "for the initial adaptation observation, then closes before runtime setup; "
                "the active Paper run opens a fresh generation after runtime setup"
            ),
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
            "startup_warmup_duration_seconds": startup_warmup_seconds,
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
            "active_runtime_duration_met_requested": (
                measured_runtime_seconds is not None
                and measured_runtime_seconds >= requested_duration_seconds - 1.0
            ),
            "maximum_duration_seconds": MAX_SHAKEDOWN_SECONDS,
            "maximum_runtime_records": MAX_RUN_RECORDS,
            "maximum_warmup_seconds": MAX_WARMUP_SECONDS,
            "maximum_warmup_records": MAX_WARMUP_RECORDS,
            "maximum_reconnects": 0,
            "safety_source_refresh_interval_seconds": 30,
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
        "failure": failure,
        "qualification_credit": False,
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
    warmup_generation: MarketDataGeneration | None,
    warmup_generation_close: BinanceGenerationClosed | None,
) -> dict[str, object]:
    """Preserve a failed pre-runtime attempt without implying any Paper effects."""
    return {
        "schema_version": "engineering-paper-startup-failure/v1",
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
            "initial_quote_holdings": str(SHAKEDOWN_CAPITAL.decimal),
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
            "warmup_generation_identity": (
                warmup_generation.source_identity if warmup_generation is not None else None
            ),
            "warmup_generation_close": (
                {
                    "generation_identity": (warmup_generation_close.generation.source_identity),
                    "closure_reason": warmup_generation_close.generation.closure_reason,
                    "quality": warmup_generation_close.quality.value,
                    "metrics": asdict(warmup_generation_close.metrics),
                }
                if warmup_generation_close is not None
                else None
            ),
        },
        "operation": {
            "requested_duration_seconds": requested_duration_seconds,
            "maximum_runtime_records": MAX_RUN_RECORDS,
            "maximum_warmup_seconds": MAX_WARMUP_SECONDS,
            "maximum_warmup_records": MAX_WARMUP_RECORDS,
            "maximum_reconnects": 0,
            "runtime_initialized": False,
            "operator_start_confirmed": operator_start_confirmed,
            "paper_dispatches": 0,
            "managed_orders": 0,
            "fills": 0,
            "database_path": str(database_path.resolve()) if database_path is not None else None,
        },
    }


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
    fees: dict[str, Decimal] = defaultdict(Decimal)
    for fill in snapshot.state.fills:
        fees[fill.fee_asset] += fill.fee_quantity
    return {
        "exists": True,
        "snapshot_identity": integrity.snapshot_identity,
        "integrity_passed": True,
        "order_count": integrity.order_count,
        "open_order_count": integrity.open_order_count,
        "fill_count": integrity.fill_count,
        "base_holdings": str(integrity.base_holdings),
        "quote_holdings": str(integrity.quote_holdings),
        "fees_by_asset": {key: str(value) for key, value in sorted(fees.items())},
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
    arguments = parser.parse_args(argv)
    try:
        result = launch_local_engineering_paper(
            duration_seconds=arguments.duration_seconds,
            confirm_start=arguments.confirm_start,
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
