"""Open one canonical Engineering Paper runtime per fixed campaign allocation."""

from dataclasses import dataclass
from contextlib import closing
from pathlib import Path
import sqlite3

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.engineering_context import EngineeringPaperRunContext
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.isolated import (
    SQLiteModeIsolatedRuntime,
    make_engineering_allocation_ingress_item,
)
from gridlab.runtime.paper import PaperModeAdapter
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.paper_launch import (
    _ingress_policy,
    _market_policy,
    _runtime_seed,
    _safety_source_policy,
)
from gridlab.runtime.paper_safety_inputs import PaperLiquidationCostPolicyV1


@dataclass(frozen=True)
class OpenPaperGridRuntime:
    runtime: SQLiteModeIsolatedRuntime
    context: EngineeringPaperRunContext
    profile: EngineeringPaperProfile
    adapter: PaperModeAdapter
    ingress: BinancePublicMarketDataRuntimeIngress
    seed: object
    options: dict
    plan: object


def _grid_options(
    *, preview, symbol: str, source_identity: str, build_identity: str, now: DomainTime
):
    matches = [
        (p, g, r)
        for p, g, r in zip(
            preview.plans, preview.preflight.grids, preview.preflight.rules, strict=True
        )
        if p.symbol == symbol and g.symbol == symbol
    ]
    if len(matches) != 1:
        raise ValueError("unknown or inconsistent Paper grid")
    plan, grid, rules = matches[0]
    epoch = plan.activation.epoch
    if epoch is None or epoch.plan.maximum_planned_inventory is None:
        raise ValueError("Paper grid lacks an admitted epoch")
    if now != preview.decision_time:
        raise ValueError("Paper grid opening requires the confirmed decision time")
    policy = plan.execution_policy
    market_policy = _market_policy()
    release = content_identity(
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
        release_identity=release,
        simulator_identity=policy.identity,
        market_data_policy_identity=market_policy.identity,
    )
    quote = ExactDecimal.parse(format(grid.allocation, "f"), kind="quote_quantity")
    base = ExactDecimal.parse("0", kind="base_quantity")
    source = content_identity(
        "engineering-paper-virtual-allocation-source/v1",
        {
            "campaign_preview": preview.digest,
            "grid_id": grid.grid_id,
            "symbol": symbol,
            "base_asset": grid.base_asset,
            "quote_asset": grid.quote_asset,
            "initial_base_holdings": base,
            "initial_quote_holdings": quote,
            "authority": "explicit-local-engineering-paper-virtual-allocation",
        },
    )
    run = content_identity(
        "engineering-paper-shakedown-run/v1",
        {
            "profile_identity": profile.profile_identity,
            "initial_epoch_identity": epoch.epoch_id,
            "initial_observation_identity": plan.activation.epoch.observation.observation_id,
            "market_generation_identity": plan.generation_identity,
            "allocation_source_identity": source,
        },
    )
    allocation = content_identity(
        "engineering-paper-allocation/v1",
        {
            "run_id": run,
            "allocation_source_identity": source,
        },
    )
    context = EngineeringPaperRunContext(
        run_id=run,
        profile_identity=profile.profile_identity,
        strategy_configuration_identity=plan.configuration.configuration_id,
        symbol=symbol,
        base_asset=grid.base_asset,
        quote_asset=grid.quote_asset,
        allocation_id=allocation,
        allocation_source_identity=source,
        base_allocation_commitment=base,
        quote_allocation_commitment=quote,
        initial_base_holdings=base,
        initial_quote_holdings=quote,
    )
    inventory = epoch.plan.maximum_planned_inventory
    capital = PaperCapitalSafetyPolicy(
        run_id=run,
        allocation_id=allocation,
        epoch_id=epoch.epoch_id,
        base_asset=grid.base_asset,
        quote_asset=grid.quote_asset,
        source_commitment_identity=source,
        source_commitment_value=quote,
        capital_envelope=plan.configuration.maximum_quote_capital,
        fee_reserve=plan.configuration.fee_reserve,
        projected_obligation_fees=ExactDecimal.parse("1", kind="quote_quantity"),
        projected_terminal_fees=ExactDecimal.parse("1", kind="quote_quantity"),
        proposed_maximum_inventory=inventory,
        maximum_planned_inventory=inventory,
        simulator_policy_identity=policy.identity,
        local_simulator_max_order_count=policy.max_open_orders,
    )
    seed = _runtime_seed(
        run_id=run,
        epoch=epoch,
        venue_rules=rules,
        decision_time=now,
        execution_policy=policy,
        capital_policy=capital,
    )
    options = dict(
        seed=seed,
        ingress_policy=_ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=policy,
        paper_capital_safety_policy=capital,
        engineering_safety_source_policy=_safety_source_policy(),
        paper_liquidation_cost_policy=_liquidation_policy(grid.quote_asset),
        paper_valuation_maximum_age=__import__("datetime").timedelta(seconds=5),
        market_data_generation_identity=plan.generation_identity,
        paper_market_freshness_policy=market_policy,
    )
    return plan, grid, context, profile, options


def _opened(runtime, plan, context, profile, options):
    return OpenPaperGridRuntime(
        runtime,
        context,
        profile,
        PaperModeAdapter(execution_policy=plan.execution_policy, profile=profile),
        BinancePublicMarketDataRuntimeIngress(
            runtime, policy_identity=options["paper_market_freshness_policy"].identity
        ),
        options["seed"],
        options,
        plan,
    )


def open_grid_runtime(
    path: Path, *, preview, symbol: str, source_identity: str, build_identity: str, now: DomainTime
) -> OpenPaperGridRuntime:
    """Create a fresh, funded, unstarted runtime after a durable campaign grant."""
    plan, grid, context, profile, options = _grid_options(
        preview=preview,
        symbol=symbol,
        source_identity=source_identity,
        build_identity=build_identity,
        now=now,
    )
    # Reserve the path exclusively before SQLite initializes its schema.
    with path.open("xb"):
        pass
    runtime = SQLiteModeIsolatedRuntime(path, **options)
    item = make_engineering_allocation_ingress_item(
        context=context, event_time=now, received_time=now
    )
    receipt = runtime.admit_transport_observation(item, committed_at=now)
    if not receipt.admitted or runtime.process_next(committed_at=now) is None:
        raise ValueError("Paper opening allocation was not admitted")
    projection = runtime.allocation_projection()
    if (
        projection.balance(grid.base_asset) != 0
        or projection.balance(grid.quote_asset) != grid.allocation
    ):
        raise ValueError("Paper opening allocation differs from grant")
    return _opened(runtime, plan, context, profile, options)


def recover_grid_runtime(
    path: Path,
    *,
    preview,
    symbol: str,
    source_identity: str,
    build_identity: str,
    recovered_at: DomainTime,
) -> OpenPaperGridRuntime:
    """Validate an existing journal and durably freeze it before returning.

    The coordinator must fence old writers first. Recovery never confirms START.
    """
    if not isinstance(recovered_at, DomainTime) or recovered_at.value < preview.decision_time.value:
        raise ValueError("Paper recovery time precedes opening")
    plan, grid, context, profile, options = _grid_options(
        preview=preview,
        symbol=symbol,
        source_identity=source_identity,
        build_identity=build_identity,
        now=preview.decision_time,
    )
    if not path.is_file():
        raise ValueError("Paper grid journal is missing")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT seed_id,run_id,environment,engineering_run_context_identity "
                "FROM runtime_metadata WHERE singleton=1"
            ).fetchone()
            allocation = db.execute(
                "SELECT run_id,allocation_id FROM allocation_metadata WHERE singleton=1"
            ).fetchone()
            projection = db.execute(
                "SELECT projection_fingerprint FROM runtime_projection WHERE singleton=1"
            ).fetchone()
    except sqlite3.Error as exc:
        raise ValueError("invalid Paper grid journal") from exc
    if (
        row != (options["seed"].seed_id, context.run_id, "ENGINEERING_PAPER", context.identity)
        or allocation != (context.run_id, context.allocation_id)
        or projection is None
    ):
        raise ValueError("Paper grid journal binding mismatch")
    runtime = SQLiteModeIsolatedRuntime(path, **options)
    runtime.recover(recovered_at=recovered_at)
    from gridlab.runtime.isolated import RuntimePhase

    current = runtime.projection()
    if (
        current.runtime_phase is not RuntimePhase.FROZEN_READY
        or not current.dispatch_interlock_active
    ):
        raise ValueError("Paper grid recovery did not establish frozen dispatch")
    return _opened(runtime, plan, context, profile, options)


def _liquidation_policy(quote_asset):

    values = dict(
        fee_asset=quote_asset,
        quote_fee_rate=ExactDecimal.parse("0.001", kind="rate"),
        price_impact_rate=ExactDecimal.parse("0.002", kind="rate"),
    )
    return PaperLiquidationCostPolicyV1(
        schema_version="engineering-paper-liquidation-cost-policy/v1",
        **values,
        policy_identity=content_identity("engineering-paper-liquidation-cost-policy/v1", values),
    )
