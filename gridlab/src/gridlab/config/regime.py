"""Regime-aware configuration blocks for adaptive grid experiments."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from gridlab.canonical._identity import content_identity

_VALID_RANGE_POLICIES = frozenset(("rolling", "atr"))

# Canonical, backend-owned action vocabulary. This is the single source of
# truth for the regime action policy: stable key, deterministic display
# order (tuple order below), operator-facing label/description, and a
# consequence category used to group actions by economic effect. The Studio
# API exposes this list (see ``backend.gridlab_runs.build_gridlab_studio_configuration``)
# so the browser never hardcodes or reorders the action vocabulary.
#
# The raw rows below are a literal tuple-of-tuples of immutable primitives
# (str fields only) so this module carries no mutable process-global state.
# ``ACTION_OPTIONS`` and ``_ACTION_ORDER`` are derived from it via the
# ``tuple(...)``/``frozenset(...)`` "freeze a generator" idiom used elsewhere
# in this module (see ``_VALID_ACTIONS`` below), which never rebinds a
# mutable dict/list/comprehension directly at module scope.
_ACTION_FIELDS: tuple[str, str, str, str] = ("key", "label", "description", "category")
_ACTION_ROWS: tuple[tuple[str, str, str, str], ...] = (
    (
        "hold",
        "Hold",
        "No new orders. Preserves existing obligations without changing exposure.",
        "hold_preserve",
    ),
    (
        "exposure_increasing_buy",
        "Exposure-increasing buy",
        "Places buy orders that increase base-asset exposure.",
        "exposure_increase",
    ),
    (
        "exposure_increasing_sell",
        "Exposure-increasing sell",
        "Places sell orders that increase exposure on the sell side of the ladder.",
        "exposure_increase",
    ),
    (
        "reduce_only_sell",
        "Reduce-only sell",
        "Sell-only orders that reduce exposure; never rebuilds or extends the grid plan.",
        "exposure_reduction",
    ),
)
ACTION_OPTIONS: tuple[dict[str, str], ...] = tuple(
    dict(zip(_ACTION_FIELDS, row)) for row in _ACTION_ROWS
)
_VALID_ACTIONS = frozenset(option["key"] for option in ACTION_OPTIONS)
_ACTION_ORDER: tuple[str, ...] = tuple(option["key"] for option in ACTION_OPTIONS)


def canonicalize_actions(actions: "tuple[str, ...] | list[str]") -> tuple[str, ...]:
    """Deduplicate and order an action collection by the canonical vocabulary order.

    Semantically equivalent selections (same set of actions, any input
    order, with or without duplicates) always canonicalize to the same
    tuple, so configuration identity/fingerprint hashing never depends on
    the order actions were submitted or clicked in.
    """

    def _rank(action: str) -> int:
        try:
            return _ACTION_ORDER.index(action)
        except ValueError:
            return len(_ACTION_ORDER)

    return tuple(sorted(set(actions), key=_rank))


def _coerce_block(value: Any, cls: type[Any], field_name: str) -> Any:
    if value is None or isinstance(value, cls):
        return value
    if isinstance(value, dict):
        return cls(**value)
    raise TypeError(f"{field_name} must be a {cls.__name__} or mapping")


@dataclass(frozen=True, slots=True)
class RegimeIndicatorConfig:
    schema_version: str = "regime-indicators/v2"
    fast_ema_period: int = 21
    slow_ema_period: int = 42
    ema_slope_lookback: int = 5
    rsi_period: int = 14
    rsi_trend_up_threshold: float = 60.0
    rsi_trend_down_threshold: float = 40.0
    adx_period: int = 14
    adx_trend_enter_threshold: float = 25.0
    adx_trend_exit_threshold: float = 20.0
    atr_period: int = 14
    volatility_window: int = 20
    high_volatility_enter_percentile: float = 0.8
    high_volatility_exit_percentile: float = 0.65
    high_volatility_atr_pct_threshold: float | None = 0.01

    def __post_init__(self) -> None:
        for field_name in (
            "fast_ema_period",
            "slow_ema_period",
            "rsi_period",
            "adx_period",
            "atr_period",
            "volatility_window",
        ):
            if getattr(self, field_name) < 2:
                raise ValueError(f"{field_name} must be >= 2")
        if self.ema_slope_lookback < 1:
            raise ValueError("ema_slope_lookback must be >= 1")
        if self.ema_slope_lookback >= self.fast_ema_period:
            raise ValueError("ema_slope_lookback must be less than fast_ema_period")
        if self.fast_ema_period >= self.slow_ema_period:
            raise ValueError("fast_ema_period must be less than slow_ema_period")
        if not 0 <= self.rsi_trend_down_threshold < self.rsi_trend_up_threshold <= 100:
            raise ValueError(
                "rsi_trend_down_threshold must be >= 0 and less than rsi_trend_up_threshold <= 100"
            )
        if self.adx_trend_exit_threshold >= self.adx_trend_enter_threshold:
            raise ValueError("adx_trend_exit_threshold must be less than adx_trend_enter_threshold")
        if (
            not 0
            <= self.high_volatility_exit_percentile
            < self.high_volatility_enter_percentile
            <= 1
        ):
            raise ValueError(
                "high_volatility_exit_percentile must be >= 0 and less than high_volatility_enter_percentile <= 1"
            )
        if (
            self.high_volatility_atr_pct_threshold is not None
            and self.high_volatility_atr_pct_threshold < 0
        ):
            raise ValueError("high_volatility_atr_pct_threshold must be >= 0")


@dataclass(frozen=True, slots=True)
class RegimeGateConfig:
    schema_version: str = "regime-gates/v3"
    persistence_bars: int = 5
    minimum_epoch_age_bars: int = 120
    cooldown_bars: int = 120
    minimum_center_shift_atr: float = 0.5
    minimum_range_width_change_fraction: float = 0.1

    def __post_init__(self) -> None:
        if self.persistence_bars < 1:
            raise ValueError("persistence_bars must be >= 1")
        if self.minimum_epoch_age_bars < 0:
            raise ValueError("minimum_epoch_age_bars must be >= 0")
        if self.cooldown_bars < 0:
            raise ValueError("cooldown_bars must be >= 0")
        if self.minimum_center_shift_atr <= 0:
            raise ValueError("minimum_center_shift_atr must be > 0")
        if self.minimum_range_width_change_fraction <= 0:
            raise ValueError("minimum_range_width_change_fraction must be > 0")


@dataclass(frozen=True, slots=True)
class RegimeActionPolicyConfig:
    schema_version: str = "regime-action-policy/v1"
    range_normal_allowed_actions: tuple[str, ...] = (
        "hold",
        "exposure_increasing_buy",
        "exposure_increasing_sell",
    )
    range_high_volatility_allowed_actions: tuple[str, ...] = (
        "hold",
        "exposure_increasing_buy",
        "exposure_increasing_sell",
    )
    trend_up_allowed_actions: tuple[str, ...] = (
        "hold",
        "exposure_increasing_buy",
        "reduce_only_sell",
    )
    trend_down_allowed_actions: tuple[str, ...] = ("hold", "reduce_only_sell")
    uncertain_allowed_actions: tuple[str, ...] = ("hold",)

    def __post_init__(self) -> None:
        for field_name in (
            "range_normal_allowed_actions",
            "range_high_volatility_allowed_actions",
            "trend_up_allowed_actions",
            "trend_down_allowed_actions",
            "uncertain_allowed_actions",
        ):
            actions = tuple(getattr(self, field_name))
            if not actions:
                raise ValueError(f"{field_name} must not be empty")
            invalid = [action for action in actions if action not in _VALID_ACTIONS]
            if invalid:
                raise ValueError(f"{field_name} contains unsupported actions: {', '.join(invalid)}")
            # Canonicalize (dedupe + canonical order) so that semantically
            # equivalent action sets always produce the same identity,
            # regardless of the order they were submitted/clicked in.
            object.__setattr__(self, field_name, canonicalize_actions(actions))


@dataclass(frozen=True, slots=True)
class RegimeAdaptationConfig:
    schema_version: str = "regime-adaptation-config/v2"
    range_policy: str = "rolling"
    range_lookback_bars: int = 100
    range_atr_multiplier: float = 2.0
    spacing_atr_multiplier: float = 1.0
    indicators: RegimeIndicatorConfig = field(default_factory=RegimeIndicatorConfig)
    gates: RegimeGateConfig = field(default_factory=RegimeGateConfig)
    action_policy: RegimeActionPolicyConfig = field(default_factory=RegimeActionPolicyConfig)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "indicators", _coerce_block(self.indicators, RegimeIndicatorConfig, "indicators")
        )
        object.__setattr__(self, "gates", _coerce_block(self.gates, RegimeGateConfig, "gates"))
        object.__setattr__(
            self,
            "action_policy",
            _coerce_block(self.action_policy, RegimeActionPolicyConfig, "action_policy"),
        )
        if self.range_policy not in _VALID_RANGE_POLICIES:
            raise ValueError("range_policy must be rolling|atr")
        if self.range_lookback_bars != int(self.range_lookback_bars):
            raise ValueError("range_lookback_bars must be a whole number")
        if self.range_lookback_bars < 1:
            raise ValueError("range_lookback_bars must be >= 1")
        if self.range_atr_multiplier <= 0:
            raise ValueError("range_atr_multiplier must be > 0")
        if self.spacing_atr_multiplier <= 0:
            raise ValueError("spacing_atr_multiplier must be > 0")

    @property
    def fingerprint(self) -> str:
        return content_identity(self.schema_version, self)
