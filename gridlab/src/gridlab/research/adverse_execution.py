"""Adverse-execution settings for Ticket 17, applied before the engine runs.

Each setting is a declared transform of the *execution configuration* or of the
*replay inputs*. Nothing here post-processes a baseline number: every stress
result comes from its own canonical engine run over transformed inputs.

A note on why this is not simply "add slippage": a grid trades with resting
limit orders, and ``SlippageConfig`` is applied to market and triggered-stop
fills only (see ``gridlab.config.models.SlippageConfig``). Configuring slippage
for a grid is therefore a silent no-op. Earlier revisions did exactly that and
produced three adverse settings whose results were byte-identical to the
baseline. Each setting below instead changes something a resting limit order
actually depends on — the fee charged, whether a touch counts as a fill,
whether favourable gap fills are granted, how much of a bar's volume one order
may take, or how much of a bar's range stays reachable — and every run is
verified to have actually changed the execution path.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Callable

STRESS_NAMES = ("fee", "aggressive_execution_cost", "participation_queue", "latency", "combined")

FEE_MULTIPLIER = 5.0
PARTICIPATION_FRACTION_OF_ORDER = 0.25
LATENCY_RANGE_RETAINED = 0.25
AGGRESSIVE_IMPACT_FRACTION = 0.0015
TRANSFORM_SCHEMA = "adverse-execution-transform/v1"

Records = list[dict[str, Any]]
Transform = Callable[[dict[str, Any], Records], tuple[dict[str, Any], Records]]


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _with(spec: dict[str, Any], field: str, values: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(spec)
    updated[field] = {**updated.get(field, {}), **values}
    return updated


def _elevated_fees(spec: dict[str, Any], records: Records) -> tuple[dict[str, Any], Records]:
    """Charge materially higher maker/taker fees on every fill."""
    fees = spec.get("fees") or {}
    maker = float(fees.get("maker", 0.0002)) * FEE_MULTIPLIER
    taker = float(fees.get("taker", 0.0005)) * FEE_MULTIPLIER
    return _with(spec, "fees", {"maker": maker, "taker": taker}), records


def _aggressive_execution(spec: dict[str, Any], records: Records) -> tuple[dict[str, Any], Records]:
    """Deny passive execution: pay up to trade, and lose the best fill assumptions.

    Two things change. ``fill_on_touch=False`` requires strict penetration
    rather than a touch and ``fill_gaps_at_open=False`` removes the
    better-than-limit price a gap open would otherwise grant — both only bite on
    datasets that actually contain touches and gaps. So the setting also charges
    the *maker* leg at an aggressive taker-plus-impact rate, because for a grid
    of resting limit orders this engine expresses execution cost exclusively
    through fees: ``SlippageConfig`` applies to market and triggered-stop fills
    only, and a limit order fills at its limit price by definition. Configuring
    slippage here would be a silent no-op, which is precisely the defect this
    replaces.
    """
    fees = spec.get("fees") or {}
    taker = float(fees.get("taker", 0.0005))
    aggressive_maker = taker + AGGRESSIVE_IMPACT_FRACTION
    stressed = _with(spec, "fees", {"maker": aggressive_maker})
    return _with(stressed, "fill", {"fill_on_touch": False, "fill_gaps_at_open": False}), records


def _participation_queue(spec: dict[str, Any], records: Records) -> tuple[dict[str, Any], Records]:
    """Cap per-bar fill size well below one order's size, forcing partial fills.

    ``FillConfig.participation`` is a *fraction of the bar's volume*, so a
    constant is meaningless without reference to order size: the cap only binds
    when ``fraction * bar_volume`` is smaller than the base quantity one order
    wants. The fraction is therefore derived from the dataset's median volume
    and the spec's own order size so the assumption binds on real data instead
    of silently doing nothing.
    """
    volumes = [float(row.get("volume", 0.0) or 0.0) for row in records]
    closes = [float(row.get("close", 0.0) or 0.0) for row in records]
    median_volume = _median(volumes)
    median_price = _median(closes)
    sizing = spec.get("sizing") or {}
    quote_size = float(sizing.get("value", 0.0) or 0.0)
    if median_volume <= 0 or median_price <= 0 or quote_size <= 0:
        return _with(spec, "fill", {"participation": PARTICIPATION_FRACTION_OF_ORDER}), records
    order_base = quote_size / median_price
    fraction = PARTICIPATION_FRACTION_OF_ORDER * order_base / median_volume
    return _with(spec, "fill", {"participation": max(fraction, 1e-9)}), records


def _compressed_range_records(records: Records) -> Records:
    """Remove the extremes of every bar's range.

    This is the replay-input form of reaction latency for a resting-order grid:
    by the time the order reacts, the wick has passed, so levels that were only
    touched at the extreme no longer fill. The transformed open is clamped into
    the compressed high/low range so it remains reachable in the replay input.
    Unlike lagging or shifting prices this changes *which levels are reachable*,
    which is what a grid depends on, and it uses no future information.
    """
    compressed: Records = []
    for row in records:
        item = dict(row)
        close = float(row.get("close", 0.0) or 0.0)
        high = float(row.get("high", close) or close)
        low = float(row.get("low", close) or close)
        item["high"] = close + (high - close) * LATENCY_RANGE_RETAINED
        item["low"] = close - (close - low) * LATENCY_RANGE_RETAINED
        original_open = float(row.get("open", close) if row.get("open") is not None else close)
        item["open"] = min(max(original_open, item["low"]), item["high"])
        compressed.append(item)
    return compressed


def _latency(spec: dict[str, Any], records: Records) -> tuple[dict[str, Any], Records]:
    return copy.deepcopy(spec), _compressed_range_records(records)


def _combined(spec: dict[str, Any], records: Records) -> tuple[dict[str, Any], Records]:
    """Every adverse assumption at once, over the compressed replay inputs."""
    stressed, adjusted = _latency(spec, records)
    stressed, adjusted = _elevated_fees(stressed, adjusted)
    stressed, adjusted = _aggressive_execution(stressed, adjusted)
    stressed, adjusted = _participation_queue(stressed, adjusted)
    return stressed, adjusted


TRANSFORMS: dict[str, Transform] = {
    "fee": _elevated_fees,
    "aggressive_execution_cost": _aggressive_execution,
    "participation_queue": _participation_queue,
    "latency": _latency,
    "combined": _combined,
}


def _content_identity(value: Any) -> str:
    payload = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def _assumption_from_transform(
    name: str,
    stressed: dict[str, Any],
    source_records: Records,
    stressed_records: Records,
) -> dict[str, Any]:
    source_identity = _content_identity(source_records)
    transformed_identity = _content_identity(stressed_records)
    execution_configuration = {key: value for key, value in stressed.items() if key != "data"}
    transform_identity = _content_identity(
        {
            "schema": TRANSFORM_SCHEMA,
            "name": name,
            "parameters": {
                "fee_multiplier": FEE_MULTIPLIER if name in {"fee", "combined"} else None,
                "participation_fraction_of_order": (
                    PARTICIPATION_FRACTION_OF_ORDER
                    if name in {"participation_queue", "combined"}
                    else None
                ),
                "latency_range_retained": (
                    LATENCY_RANGE_RETAINED if name in {"latency", "combined"} else None
                ),
                "aggressive_impact_fraction": (
                    AGGRESSIVE_IMPACT_FRACTION
                    if name in {"aggressive_execution_cost", "combined"}
                    else None
                ),
            },
            "source_records_identity": source_identity,
            "transformed_records_identity": transformed_identity,
            "transformed_execution_configuration": execution_configuration,
        }
    )
    return {
        "fees": stressed.get("fees", {}),
        "fill": stressed.get("fill", {}),
        "replay_inputs_transformed": stressed_records != source_records,
        "transform_schema": TRANSFORM_SCHEMA,
        "source_records_identity": source_identity,
        "transformed_records_identity": transformed_identity,
        "transform_identity": transform_identity,
        "description": {
            "fee": f"maker and taker fees multiplied by {FEE_MULTIPLIER}",
            "aggressive_execution_cost": (
                "strict penetration required, no favourable gap fills, and the maker leg "
                f"charged at the taker rate plus {AGGRESSIVE_IMPACT_FRACTION} impact"
            ),
            "participation_queue": (
                f"per-bar fill capped at {PARTICIPATION_FRACTION_OF_ORDER} of one order's "
                "base quantity"
            ),
            "latency": (
                f"only {LATENCY_RANGE_RETAINED} of each bar's range remains reachable; "
                "wick extremes are missed, and the transformed open is clamped into "
                "the compressed high/low range"
            ),
            "combined": "all adverse assumptions applied together",
        }[name],
    }


def assumption_of(name: str, spec: dict[str, Any], records: Records) -> dict[str, Any]:
    """Describe, in the artifact, exactly what the named setting changed."""
    stressed, stressed_records = TRANSFORMS[name](spec, records)
    return _assumption_from_transform(name, stressed, records, stressed_records)
