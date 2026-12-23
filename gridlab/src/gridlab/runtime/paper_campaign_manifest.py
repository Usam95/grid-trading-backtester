"""Bind actual Paper plans and caller-provided run facts to a paired manifest."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from gridlab.canonical._identity import identity_payload
from gridlab.runtime.paired_experiment import MANIFEST_VERSION, OPENING_FIELDS, manifest_identity
from gridlab.runtime.paper_campaign_plan import PaperGridPlan
from gridlab.runtime.paper_campaign_preflight import PaperCampaignPreflight


@dataclass(frozen=True, slots=True)
class PaperRunMetadata:
    run_id: str
    account_generation_id: str
    build_digest: str
    dependency_digest: str
    policy_versions: dict[str, str]
    clock_source: str
    clock_uncertainty_us: int


@dataclass(frozen=True, slots=True)
class PaperOpeningState:
    grid_id: str
    opening: dict[str, Any]
    random_seed: int


def _quantity(value: Any) -> Decimal:
    if type(value) not in (str, int, Decimal):
        raise ValueError("opening quantities must be exact decimals")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid opening quantity") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("invalid opening quantity")
    return amount


def _validate_metadata(run: dict[str, Any]) -> None:
    if not isinstance(run, dict):
        raise ValueError("paired run descriptor required")
    versions = run.get("policy_versions")
    if (
        not isinstance(run.get("clock_source"), str)
        or not run["clock_source"].strip()
        or type(run.get("clock_uncertainty_us")) is not int
        or run["clock_uncertainty_us"] < 0
        or not isinstance(versions, dict)
        or not versions
        or any(
            not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
            for k, v in versions.items()
        )
    ):
        raise ValueError("invalid paired run clock or policy metadata")


def build_paired_paper_manifest(
    *,
    experiment_id: str,
    starts_at: datetime,
    ends_at: datetime,
    preflight: PaperCampaignPreflight,
    plans: tuple[PaperGridPlan, ...],
    paper: PaperRunMetadata,
    openings: tuple[PaperOpeningState, ...],
    testnet_run: dict[str, Any],
    symbol_pairs: tuple[tuple[str, str], ...],
) -> tuple[dict[str, Any], str]:
    """Return a validated manifest and its digest. All opening state is supplied.

    The Testnet descriptor must come from the actual Testnet run. This function
    never derives Testnet facts from Paper settings.
    """
    if (
        starts_at.utcoffset() != timedelta(0)
        or ends_at.utcoffset() != timedelta(0)
        or starts_at >= ends_at
    ):
        raise ValueError("positive UTC experiment bounds required")
    by_id = {p.grid_id: p for p in plans}
    states = {state.grid_id: state for state in openings}
    if (
        len(by_id) != len(plans)
        or len(states) != len(openings)
        or set(by_id) != set(states)
        or set(by_id) != {g.grid_id for g in preflight.grids}
    ):
        raise ValueError("Paper plans and openings must uniquely cover preflight grids")
    grids = []
    reserve_required = Decimal(0)
    if preflight.unallocated + sum(g.allocation for g in preflight.grids) != preflight.capital:
        raise ValueError("Paper capital does not reconcile")
    for grid, rules in zip(preflight.grids, preflight.rules, strict=True):
        plan = by_id[grid.grid_id]
        state = states[grid.grid_id]
        epoch = plan.activation.epoch
        if (
            plan.symbol != grid.symbol
            or plan.configuration.symbol != grid.symbol
            or plan.configuration.base_asset != grid.base_asset
            or plan.configuration.quote_asset != grid.quote_asset
            or epoch is None
            or not plan.activation.ladder_placement_allowed
            or epoch.configuration != plan.configuration
            or epoch.venue_rules != rules
            or rules.environment != "production"
            or plan.configuration.execution_policy_id != plan.execution_policy.identity
            or plan.execution_policy.base_asset != grid.base_asset
            or plan.execution_policy.quote_asset != grid.quote_asset
        ):
            raise ValueError("Paper plan conflicts with preflight")
        if set(state.opening) != OPENING_FIELDS or any(v is None for v in state.opening.values()):
            raise ValueError("complete actual Paper opening state required")
        opening = state.opening
        if (
            _quantity(opening["base_holdings"]) != 0
            or _quantity(opening["quote_holdings"]) != grid.allocation
            or _quantity(opening["grid_allocation"]) != grid.allocation
            or any(
                type(opening[field]) is not list or opening[field]
                for field in ("reservations", "open_orders", "inventory_lots")
            )
        ):
            raise ValueError("opening state conflicts with fresh Paper allocation")
        assumptions = epoch.plan.allocation_assumptions
        reserve = plan.configuration.fee_reserve.decimal
        reserve_required += reserve
        if (
            assumptions.fee_reserve.decimal != reserve
            or assumptions.quote_allocation.decimal > grid.allocation
            or grid.allocation + reserve > plan.configuration.maximum_quote_capital.decimal
            or reserve_required > preflight.unallocated
        ):
            raise ValueError("Paper allocation cannot cover the derived plan")
        if type(state.random_seed) is not int:
            raise ValueError("explicit integer Paper random seed required")
        grids.append(
            {
                **deepcopy(state.opening),
                "symbol": grid.symbol,
                "grid_id": grid.grid_id,
                "epoch_id": epoch.epoch_id,
                "market_generation_id": plan.generation_identity,
                "fees": {
                    "maker": identity_payload(plan.configuration.maker_fee),
                    "taker": identity_payload(plan.configuration.taker_fee),
                    "reserve": identity_payload(plan.configuration.fee_reserve),
                },
                "venue_filters": identity_payload(rules),
                "precision": {
                    "tick_size": identity_payload(rules.tick_size),
                    "step_size": identity_payload(rules.step_size),
                },
                "strategy": identity_payload(plan.configuration),
                "execution_assumptions": identity_payload(plan.execution_policy),
                "random_seed": state.random_seed,
            }
        )
    paper_run = {
        "run_id": paper.run_id,
        "account_generation_id": paper.account_generation_id,
        "origin": "BINANCE_SPOT_PRODUCTION",
        "build_digest": paper.build_digest,
        "dependency_digest": paper.dependency_digest,
        "policy_versions": deepcopy(paper.policy_versions),
        "clock_source": paper.clock_source,
        "clock_uncertainty_us": paper.clock_uncertainty_us,
        "grids": grids,
    }
    _validate_metadata(paper_run)
    _validate_metadata(testnet_run)
    if any(len(pair) != 2 or pair[0] != pair[1] for pair in symbol_pairs):
        raise ValueError("Paper and Testnet mappings must name the same supported Spot symbol")
    manifest = {
        "schema_version": MANIFEST_VERSION,
        "authority": "NON_QUALIFYING",
        "experiment_id": experiment_id,
        "starts_at": starts_at.isoformat(),
        "ends_at": ends_at.isoformat(),
        "runs": {"ENGINEERING_PAPER": paper_run, "TESTNET": deepcopy(testnet_run)},
        "symbol_pairs": [list(pair) for pair in symbol_pairs],
    }
    return manifest, manifest_identity(manifest)


def prepare_paired_manifest(
    prepared, *, source_identity, build_identity, dependency_digest, experiment_id, testnet_run
):
    """Derive the fresh Paper side from the same seed inputs used when opening journals."""
    from gridlab.runtime.paper_campaign_runtime import _grid_options

    preview = prepared.preview
    contexts = {}
    openings = []
    for grant in preview.preflight.grids:
        _, _, context, _, _ = _grid_options(
            preview=preview, symbol=grant.symbol, source_identity=source_identity,
            build_identity=build_identity, now=preview.decision_time,
        )
        contexts[grant.symbol] = context
        # The deterministic simulator consumes no random draws.
        openings.append(PaperOpeningState(grant.grid_id, {
            "base_holdings": format(context.initial_base_holdings.decimal, "f"),
            "quote_holdings": format(context.initial_quote_holdings.decimal, "f"),
            "grid_allocation": format(context.quote_allocation_commitment.decimal, "f"),
            "reservations": [], "open_orders": [], "inventory_lots": [],
        }, 0))
    clock = prepared.clock
    manifest, _ = build_paired_paper_manifest(
        experiment_id=experiment_id,
        starts_at=preview.decision_time.value,
        ends_at=preview.decision_time.value + timedelta(milliseconds=preview.duration_ms),
        preflight=preview.preflight, plans=preview.plans, openings=tuple(openings),
        paper=PaperRunMetadata(
            preview.campaign, preview.digest, build_identity, dependency_digest,
            {plan.symbol: plan.execution_policy.identity for plan in preview.plans},
            clock.report()["source"], clock.uncertainty // timedelta(microseconds=1),
        ),
        testnet_run=testnet_run, symbol_pairs=tuple((s, s) for s in contexts),
    )
    run = manifest["runs"]["ENGINEERING_PAPER"]
    run.update(
        source_identity=source_identity, preview_digest=preview.digest,
        clock_samples=list(clock.sample_identities),
        capital=format(preview.preflight.capital, "f"),
        unallocated=format(preview.preflight.unallocated, "f"),
        reserved_outside_grids=format(sum(
            plan.configuration.fee_reserve.decimal for plan in preview.plans
        ), "f"),
    )
    for grid in run["grids"]:
        context = contexts[grid["symbol"]]
        grid["runtime_run_id"] = context.run_id
        grid["allocation_id"] = context.allocation_id
    return manifest, manifest_identity(manifest)
