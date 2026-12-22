"""Versioned identity and input boundary for paired engineering experiments."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

from gridlab.canonical._identity import content_identity
from gridlab.runtime.paired_replay_codec import decode_payload

MANIFEST_VERSION = "paired-experiment/v1"
ORIGINS = {"ENGINEERING_PAPER": "BINANCE_SPOT_PRODUCTION", "TESTNET": "BINANCE_SPOT_TESTNET"}
OPENING_FIELDS = frozenset({
    "base_holdings", "quote_holdings", "grid_allocation", "reservations",
    "open_orders", "inventory_lots",
})
GRID_FIELDS = OPENING_FIELDS | {
    "symbol", "grid_id", "epoch_id", "market_generation_id", "fees",
    "venue_filters", "precision", "strategy", "execution_assumptions", "random_seed",
}


def _utc(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() != timedelta(0):
        raise ValueError("experiment timestamps must use UTC")
    return timestamp


def _unique(values: list[str], name: str) -> None:
    if any(type(value) is not str or not value.strip() for value in values):
        raise ValueError(f"{name} must be nonempty strings")
    if len(set(values)) != len(values):
        raise ValueError(f"duplicate {name}")


def manifest_identity(manifest: dict[str, Any]) -> str:
    """Validate a v1 manifest and bind its complete JSON representation."""
    json.dumps(manifest, allow_nan=False)
    if manifest.get("schema_version") != MANIFEST_VERSION:
        raise ValueError("unsupported experiment manifest schema")
    if manifest.get("authority") != "NON_QUALIFYING":
        raise ValueError("paired engineering evidence requires NON_QUALIFYING authority")
    _unique([manifest.get("experiment_id")], "experiment ID")
    if _utc(manifest["starts_at"]) >= _utc(manifest["ends_at"]):
        raise ValueError("experiment window must have positive duration")
    runs = manifest["runs"]
    if set(runs) != set(ORIGINS):
        raise ValueError("experiment requires one Paper and one Testnet run")
    _unique([run["run_id"] for run in runs.values()], "run IDs")
    _unique([run["account_generation_id"] for run in runs.values()], "account generations")
    all_grids = []
    symbol_sets = {}
    for mode, run in runs.items():
        if run["origin"] != ORIGINS[mode]:
            raise ValueError("run origin conflicts with its mode")
        for field in ("build_digest", "dependency_digest"):
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", run[field]):
                raise ValueError(f"invalid {field}")
        if not run["policy_versions"] or not run["clock_source"]:
            raise ValueError("policy versions and clock source are required")
        uncertainty = run["clock_uncertainty_us"]
        if type(uncertainty) is not int or uncertainty < 0:
            raise ValueError("clock uncertainty must be nonnegative integer microseconds")
        grids = run["grids"]
        if not grids:
            raise ValueError("run requires at least one grid")
        for grid in grids:
            if not GRID_FIELDS <= grid.keys() or any(grid[k] is None for k in OPENING_FIELDS):
                raise ValueError("grid is missing required configuration or initial state")
        symbols = [grid["symbol"] for grid in grids]
        _unique(symbols, "symbols in run")
        symbol_sets[mode] = set(symbols)
        all_grids.extend(grids)
    for field in ("grid_id", "epoch_id", "market_generation_id"):
        _unique([grid[field] for grid in all_grids], field)
    mappings = manifest["symbol_pairs"]
    if any(len(pair) != 2 for pair in mappings):
        raise ValueError("symbol pairs require one symbol per origin")
    for index, mode in enumerate(ORIGINS):
        symbols = [pair[index] for pair in mappings]
        _unique(symbols, "mapped symbols")
        if set(symbols) != symbol_sets[mode]:
            raise ValueError("symbol mapping conflicts with run grids")
    return content_identity(MANIFEST_VERSION, manifest)


def validate_replay_segment(
    grid: dict[str, Any], opening: dict[str, Any], records: list[dict[str, Any]]
) -> None:
    """Check segment binding and durable order before any replay consumer runs."""
    if not OPENING_FIELDS <= opening.keys() or any(opening[k] is None for k in OPENING_FIELDS):
        raise ValueError("segment requires complete opening state")
    next_position = opening["journal_position"] + 1
    generations = {opening["market_generation_id"]}
    generation = opening["market_generation_id"]
    prior_offset = opening["monotonic_offset_us"]
    for record in records:
        if record["schema_version"] != "paired-replay-input/v1":
            raise ValueError("unsupported replay input schema")
        if record["grid_id"] != grid["grid_id"] or record["symbol"] != grid["symbol"]:
            raise ValueError("replay input conflicts with grid or symbol")
        if record["journal_position"] != next_position:
            raise ValueError("replay inputs are missing or out of durable order")
        if record["monotonic_offset_us"] < prior_offset:
            raise ValueError("replay receipt clock regressed")
        if record["kind"] == "generation_started":
            successor = record["market_generation_id"]
            if successor in generations or record["payload"]["predecessor"] != generation:
                raise ValueError("invalid market generation transition")
            generations.add(successor)
            generation = successor
        if record["market_generation_id"] != generation:
            raise ValueError("replay input conflicts with current market generation")
        if record["kind"] != "generation_started":
            body = decode_payload(record["kind"], record["payload"])
            if body.get("symbol", grid["symbol"]) != grid["symbol"]:
                raise ValueError("payload symbol conflicts with grid")
            if body.get("generation_identity", generation) != generation:
                raise ValueError("payload generation conflicts with segment")
        prior_offset = record["monotonic_offset_us"]
        next_position += 1
