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
        if (
            plan.configuration.maximum_quote_capital.decimal < grid.allocation
            or epoch.plan.allocation_assumptions.quote_allocation.decimal
            + epoch.plan.allocation_assumptions.fee_reserve.decimal
            > grid.allocation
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
