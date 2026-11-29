"""Execution policy shared by evidence-producing research entry points."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


CONSERVATIVE_FILL_MODE = "conservative"


def require_conservative_fill_mode(mode: object | None = None) -> str:
    """Resolve the engine default explicitly and reject contradictory evidence."""
    value = getattr(mode, "value", mode)
    if value is None:
        return CONSERVATIVE_FILL_MODE
    if value != CONSERVATIVE_FILL_MODE:
        raise ValueError(
            "research evidence requires conservative fill mode; "
            f"received {value!r}"
        )
    return CONSERVATIVE_FILL_MODE


def conservative_execution_policy() -> dict[str, str]:
    """The causal policy fields recorded in evidence identities."""
    return {
        "fill_mode": CONSERVATIVE_FILL_MODE,
        "resting_order_eligibility": "first_later_candle",
        "bootstrap_acquisition": "separate_candle_zero_open_fill",
    }


def normalize_research_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Return a spec with its effective conservative fill mode made explicit."""
    normalized = deepcopy(spec)
    fill = normalized.get("fill")
    if fill is None:
        fill = {}
    if not isinstance(fill, dict):
        raise ValueError("research fill configuration must be an object")
    fill["mode"] = require_conservative_fill_mode(fill.get("mode"))
    normalized["fill"] = fill
    return normalized


def declared_fill_mode(mode: object) -> str:
    """Normalize a recorded path mode while preserving contradictory outcomes."""
    value = getattr(mode, "value", mode)
    if value not in {"conservative", "optimistic"}:
        raise ValueError(f"unknown fill mode {value!r}")
    return str(value)
