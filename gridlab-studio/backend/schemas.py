"""Pydantic request/response schemas for the studio API.

Every nested config block mirrors a gridlab config object but keeps all fields
optional. We dump with ``exclude_none=True`` before handing the dict to gridlab,
so the engine remains the single source of default values and validation — the
API never silently disagrees with the engine about what a default is.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Annotated, Any, Generic, Literal, Optional, TypeVar, Union, cast

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictStr,
    model_validator,
)

from gridlab.canonical._identity import content_identity
from gridlab.research.regime_evidence import (
    INDICATOR_SERIES_SCHEMA_VERSION,
    INDICATOR_SNAPSHOT_FIELDS,
    REGIME_EVIDENCE_SCHEMA_VERSION,
    build_indicator_series_payload,
)
from gridlab.research.qualification_policy import QUALIFICATION_POLICY_ID


ApiDecimal = Annotated[
    Decimal,
    PlainSerializer(float, return_type=float, when_used="json"),
]


class _Block(BaseModel):
    model_config = ConfigDict(extra="ignore")


class GridSpec(_Block):
    levels: Optional[int] = Field(default=None, ge=2, le=500)
    lower: Optional[float] = None
    upper: Optional[float] = None
    spacing: Optional[Literal["arithmetic", "geometric", "atr"]] = None
    direction: Optional[Literal["neutral", "long", "short"]] = None
    adaptive: Optional[bool] = None
    adaptation_mode: Optional[
        Literal["fixed", "legacy_price_drift", "regime_aware"]
    ] = None
    range_policy: Optional[Literal["rolling", "atr"]] = None
    lookback: Optional[int] = Field(default=None, ge=2)
    atr_period: Optional[int] = Field(default=None, ge=2)
    atr_mult: Optional[float] = Field(default=None, gt=0)
    recenter_drift_frac: Optional[float] = Field(default=None, ge=0)
    regime: Optional["RegimeSpec"] = None
    take_profit_frac: Optional[float] = Field(default=None, ge=0)
    stop_loss_frac: Optional[float] = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _validate_adaptation_combination(self) -> "GridSpec":
        explicit_mode = self.adaptation_mode is not None
        if self.adaptation_mode is None and self.regime is not None:
            raise ValueError(
                "regime configuration requires adaptation_mode='regime_aware'"
            )
        if self.adaptation_mode == "fixed":
            if self.adaptive:
                raise ValueError(
                    "adaptation_mode='fixed' cannot be combined with adaptive=True"
                )
            if self.regime is not None:
                raise ValueError(
                    "adaptation_mode='fixed' cannot include regime configuration"
                )
            if (
                any(
                    value is not None
                    for value in (self.range_policy, self.lookback, self.atr_period)
                )
                or self.atr_mult not in (None, 2.0)
                or self.recenter_drift_frac
                not in (
                    None,
                    0.0,
                )
            ):
                raise ValueError(
                    "adaptation_mode='fixed' cannot be combined with legacy adaptive fields"
                )
        elif self.adaptation_mode == "legacy_price_drift":
            if self.regime is not None:
                raise ValueError(
                    "adaptation_mode='legacy_price_drift' cannot include regime configuration"
                )
            if self.adaptive is False:
                raise ValueError(
                    "adaptation_mode='legacy_price_drift' requires adaptive=True"
                )
            lookback = self.lookback if self.lookback is not None else 100
            atr_period = self.atr_period if self.atr_period is not None else 14
            if atr_period >= lookback:
                raise ValueError(
                    "adaptive grids require atr_period to be less than lookback "
                    f"(got atr_period={atr_period}, lookback={lookback})"
                )
        elif self.adaptation_mode == "regime_aware":
            if self.adaptive:
                raise ValueError(
                    "adaptation_mode='regime_aware' cannot be combined with adaptive=True"
                )
            if self.regime is None:
                raise ValueError(
                    "adaptation_mode='regime_aware' requires regime configuration"
                )
            if (
                any(
                    value is not None
                    for value in (self.range_policy, self.lookback, self.atr_period)
                )
                or self.atr_mult not in (None, 2.0)
                or self.recenter_drift_frac
                not in (
                    None,
                    0.0,
                )
            ):
                raise ValueError(
                    "adaptation_mode='regime_aware' cannot include legacy adaptive fields"
                )
        elif explicit_mode:
            raise ValueError(
                "adaptation_mode must be fixed|legacy_price_drift|regime_aware"
            )
        elif self.adaptive:
            lookback = self.lookback if self.lookback is not None else 100
            atr_period = self.atr_period if self.atr_period is not None else 14
            if atr_period >= lookback:
                raise ValueError(
                    "adaptive grids require atr_period to be less than lookback "
                    f"(got atr_period={atr_period}, lookback={lookback})"
                )
        return self


class RegimeIndicatorSpec(_Block):
    schema_version: Optional[Literal["regime-indicators/v2"]] = None
    fast_ema_period: Optional[int] = Field(default=None, ge=2)
    slow_ema_period: Optional[int] = Field(default=None, ge=2)
    ema_slope_lookback: Optional[int] = Field(default=None, ge=1)
    rsi_period: Optional[int] = Field(default=None, ge=2)
    rsi_trend_up_threshold: Optional[float] = Field(default=None, ge=0, le=100)
    rsi_trend_down_threshold: Optional[float] = Field(default=None, ge=0, le=100)
    adx_period: Optional[int] = Field(default=None, ge=2)
    adx_trend_enter_threshold: Optional[float] = Field(default=None, ge=0)
    adx_trend_exit_threshold: Optional[float] = Field(default=None, ge=0)
    atr_period: Optional[int] = Field(default=None, ge=2)
    volatility_window: Optional[int] = Field(default=None, ge=2)
    high_volatility_enter_percentile: Optional[float] = Field(default=None, ge=0, le=1)
    high_volatility_exit_percentile: Optional[float] = Field(default=None, ge=0, le=1)
    high_volatility_atr_pct_threshold: Optional[float] = Field(default=None, ge=0)


class RegimeGateSpec(_Block):
    schema_version: Optional[Literal["regime-gates/v3"]] = None
    persistence_bars: Optional[int] = Field(default=None, ge=1)
    minimum_epoch_age_bars: Optional[int] = Field(default=None, ge=0)
    cooldown_bars: Optional[int] = Field(default=None, ge=0)
    minimum_center_shift_atr: Optional[float] = Field(default=None, gt=0)
    minimum_range_width_change_fraction: Optional[float] = Field(default=None, gt=0)


class RegimeActionPolicySpec(_Block):
    schema_version: Optional[Literal["regime-action-policy/v1"]] = None
    range_normal_allowed_actions: Optional[list[str]] = None
    range_high_volatility_allowed_actions: Optional[list[str]] = None
    trend_up_allowed_actions: Optional[list[str]] = None
    trend_down_allowed_actions: Optional[list[str]] = None
    uncertain_allowed_actions: Optional[list[str]] = None

    @model_validator(mode="after")
    def _reject_unknown_actions(self) -> "RegimeActionPolicySpec":
        # Fail visibly on an unknown action token rather than silently
        # filtering it out: an operator (or a stale frontend build) sending
        # a value outside the canonical vocabulary must see an explicit
        # error, not have the value quietly disappear from the submission.
        from gridlab.config.regime import _VALID_ACTIONS

        for field_name in (
            "range_normal_allowed_actions",
            "range_high_volatility_allowed_actions",
            "trend_up_allowed_actions",
            "trend_down_allowed_actions",
            "uncertain_allowed_actions",
        ):
            actions = getattr(self, field_name)
            if actions is None:
                continue
            unknown = [action for action in actions if action not in _VALID_ACTIONS]
            if unknown:
                raise ValueError(
                    f"{field_name} contains unsupported actions: {', '.join(unknown)}"
                )
        return self


class RegimeSpec(_Block):
    schema_version: Optional[Literal["regime-adaptation-config/v2"]] = None
    range_policy: Optional[Literal["rolling", "atr"]] = None
    range_lookback_bars: Optional[int] = Field(default=None, ge=1)
    range_atr_multiplier: Optional[float] = Field(default=None, gt=0)
    spacing_atr_multiplier: Optional[float] = Field(default=None, gt=0)
    indicators: Optional[RegimeIndicatorSpec] = None
    gates: Optional[RegimeGateSpec] = None
    action_policy: Optional[RegimeActionPolicySpec] = None


class RegimeIndicatorPresentation(_Block):
    schema_version: str
    fast_ema_period: int
    slow_ema_period: int
    ema_slope_lookback: int
    rsi_period: int
    rsi_trend_up_threshold: float
    rsi_trend_down_threshold: float
    adx_period: int
    adx_trend_enter_threshold: float
    adx_trend_exit_threshold: float
    atr_period: int
    volatility_window: int
    high_volatility_enter_percentile: float
    high_volatility_exit_percentile: float
    high_volatility_atr_pct_threshold: Optional[float]


class RegimeGatePresentation(_Block):
    schema_version: str
    persistence_bars: int
    minimum_epoch_age_bars: int
    cooldown_bars: int
    minimum_center_shift_atr: float
    minimum_range_width_change_fraction: float


class RegimeActionPolicyPresentation(_Block):
    schema_version: str
    range_normal_allowed_actions: list[str]
    range_high_volatility_allowed_actions: list[str]
    trend_up_allowed_actions: list[str]
    trend_down_allowed_actions: list[str]
    uncertain_allowed_actions: list[str]


class RegimeConfigurationPresentation(_Block):
    schema_version: str
    adaptation_mode: Literal["regime_aware"]
    range_policy: Literal["rolling", "atr"]
    range_lookback_bars: int
    range_atr_multiplier: float
    spacing_atr_multiplier: float
    indicators: RegimeIndicatorPresentation
    gates: RegimeGatePresentation
    action_policy: RegimeActionPolicyPresentation
    fingerprint: str


class SizingSpec(_Block):
    mode: Optional[
        Literal["fixed_quote", "fixed_base", "percent_equity", "martingale"]
    ] = None
    value: Optional[float] = Field(default=None, gt=0)
    martingale_factor: Optional[float] = Field(default=None, ge=1)
    max_martingale_steps: Optional[int] = Field(default=None, ge=0)


class FeesSpec(_Block):
    maker: Optional[float] = Field(default=None, ge=0, le=0.05)
    taker: Optional[float] = Field(default=None, ge=0, le=0.05)
    buy_fee_asset: Optional[Literal["quote", "base"]] = None


class SlippageSpec(_Block):
    spread_frac: Optional[float] = Field(default=None, ge=0, le=0.1)
    impact_frac: Optional[float] = Field(default=None, ge=0, le=0.1)


class FillSpec(_Block):
    mode: Optional[Literal["optimistic", "conservative"]] = None
    fill_on_touch: Optional[bool] = None
    fill_gaps_at_open: Optional[bool] = None
    participation: Optional[float] = Field(default=None, gt=0)


class MarginSpec(_Block):
    leverage: Optional[float] = Field(default=None, ge=1)
    maintenance_margin_frac: Optional[float] = Field(default=None, ge=0, lt=1)
    liquidation_fee_frac: Optional[float] = Field(default=None, ge=0)
    allow_short: Optional[bool] = None


class BootstrapSpec(_Block):
    base_fraction: Optional[float] = Field(default=None, ge=0, le=1)
    side: Optional[Literal["LONG", "SHORT"]] = None


class ConstraintsSpec(_Block):
    max_base_inventory: Optional[float] = Field(default=None, ge=0)
    max_gross_exposure_frac: Optional[float] = Field(default=None, ge=0)
    max_open_orders: Optional[int] = Field(default=None, ge=1)
    min_order_qty: Optional[float] = Field(default=None, ge=0)
    min_notional: Optional[float] = Field(default=None, ge=0)
    allow_negative_cash: Optional[bool] = None


class DataSpec(_Block):
    kind: Optional[
        Literal["synthetic", "dataframe", "binance", "csv", "manifested_parquet"]
    ] = None
    dataset_id: Optional[str] = None
    # synthetic
    n: Optional[int] = Field(default=None, ge=50, le=200_000)
    start_price: Optional[float] = Field(default=None, gt=0)
    seed: Optional[int] = None
    sigma: Optional[float] = Field(default=None, gt=0, le=1)
    regime: Optional[Literal["range", "trend", "random"]] = None
    interval_minutes: Optional[int] = Field(default=None, ge=1)
    records: Optional[list[dict[str, Any]]] = None
    # real data (binance / csv)
    symbol: Optional[str] = None
    interval: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None
    max_candles: Optional[int] = Field(default=None, ge=50, le=200_000)
    path: Optional[str] = None


class ExchangeRulesSpec(_Block):
    enabled: Optional[bool] = None
    tick_size: Optional[float] = Field(default=None, ge=0)
    step_size: Optional[float] = Field(default=None, ge=0)
    min_qty: Optional[float] = Field(default=None, ge=0)
    min_notional: Optional[float] = Field(default=None, ge=0)


class FilterSpec(_Block):
    kind: Optional[Literal["none", "trend", "regime", "rsi"]] = None
    adx_threshold: Optional[float] = Field(default=None, ge=0, le=100)
    oversold: Optional[float] = Field(default=None, ge=0, le=100)
    overbought: Optional[float] = Field(default=None, ge=0, le=100)


class BacktestRequest(_Block):
    """A full declarative backtest spec accepted by the API."""

    symbol: str = "BTCUSDT"
    base_asset: Optional[str] = None
    quote_asset: str = "USDT"
    market_type: Literal["spot", "futures"] = "spot"
    venue: Optional[str] = None  # "binance" | "ibkr" cost+filter preset
    initial_cash: float = Field(default=10_000.0, gt=0)
    grid: GridSpec = Field(default_factory=GridSpec)
    sizing: SizingSpec = Field(default_factory=SizingSpec)
    fees: FeesSpec = Field(default_factory=FeesSpec)
    slippage: SlippageSpec = Field(default_factory=SlippageSpec)
    fill: FillSpec = Field(default_factory=FillSpec)
    margin: MarginSpec = Field(default_factory=MarginSpec)
    bootstrap: BootstrapSpec = Field(default_factory=BootstrapSpec)
    constraints: ConstraintsSpec = Field(default_factory=ConstraintsSpec)
    exchange_rules: ExchangeRulesSpec = Field(default_factory=ExchangeRulesSpec)
    data: DataSpec = Field(default_factory=DataSpec)
    filter: FilterSpec = Field(default_factory=FilterSpec)
    n_trials: int = Field(default=1, ge=1)
    periods_per_year: Optional[float] = None

    def to_spec(self) -> dict:
        """Collapse to the plain dict gridlab's facade expects (no None leaves)."""
        raw = self.model_dump(exclude_none=True)
        # Drop empty nested blocks so gridlab falls back to its own defaults.
        return {k: v for k, v in raw.items() if not (isinstance(v, dict) and not v)}


class BacktestOptions(_Block):
    with_report: bool = False
    include_trades: bool = True


class RunBacktestBody(_Block):
    spec: BacktestRequest = Field(default_factory=BacktestRequest)
    options: BacktestOptions = Field(default_factory=BacktestOptions)


class StudioMetrics(_Block):
    model_config = ConfigDict(extra="allow")

    total_return: float
    max_drawdown: float
    n_trades: float
    win_rate: Optional[float]


class StudioVerdict(_Block):
    label: str
    tone: Literal["good", "warn", "bad"]
    score: int
    max_score: int


class StudioBacktestResult(_Block):
    model_config = ConfigDict(extra="allow")

    symbol: str
    bars: int
    initial_cash: float
    final_equity: float
    fees_paid: float
    metrics: StudioMetrics
    verdict: StudioVerdict
    trades: list[dict[str, Any]]
    simulation: "StudioSimulationPresentation"


class StudioSimulationPresentation(_Block):
    mode: Literal["candle"]
    canonical_core: bool
    venue_execution_proof: bool
    limitations: list[str]


class StudioPrimaryResult(_Block):
    net_return: float
    final_equity: float
    max_drawdown: float
    completed_trades: int
    fees_paid: float
    verdict: str


class ProductionDatasetProvenance(_Block):
    dataset_id: str
    manifest_identity: str
    source_provider: str
    history_environment: Literal["production"]
    testnet_history_used: Literal[False]
    symbol: str
    interval: Literal["1m"]
    requested_start: datetime
    requested_end: datetime
    retrieved_at: datetime
    source_urls: list[str]
    normalized_sha256: str
    candle_sequence_sha256: str
    backtest_fingerprint: str
    candle_count: int
    coverage: dict[str, datetime]
    partition_identities: list[str]
    catalog_identity: Optional[str] = None
    quote_asset: Optional[str] = None


class StudioBacktestRun(_Block):
    id: str
    status: Literal["completed"]
    created_at: datetime
    specification: dict[str, Any]
    primary_result: StudioPrimaryResult
    result: StudioBacktestResult
    provenance: Optional[ProductionDatasetProvenance] = None


class ResearchJobRequest(_Block):
    """A durable local adaptive research command owned by the backend."""

    spec: BacktestRequest
    dataset_identity: str = Field(min_length=1)
    venue_rules_identity: str = Field(min_length=1)
    fee_identity: str = Field(min_length=1)
    execution_model_identity: str = Field(min_length=1)
    schema_identity: str = Field(min_length=1)
    seed: int


class ResearchJobIdentity(_Block):
    code: str
    configuration: str
    dataset: str
    venue_rules: str
    fees: str
    execution_model: str
    schema: str  # type: ignore[assignment]
    seed: str
    job: str


class ResearchJobGate(_Block):
    name: str
    outcome: Literal["PASSED", "FAILED", "NOT_EVALUATED"]
    reason: str
    blocking: bool


class ResearchJobEvent(_Block):
    event_id: str
    kind: str
    timestamp: datetime
    label: str
    epoch_id: Optional[str] = None
    causal_event_ids: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class ResearchJobVisualization(_Block):
    price: list[dict[str, Any]]
    overlays: list[ResearchJobEvent]
    selected_event_id: Optional[str] = None


class ResearchJobResult(_Block):
    net_return: float
    final_equity: float
    max_drawdown: float
    fees_paid: float
    completed_cycles: int
    gates: list[ResearchJobGate]
    visualization: ResearchJobVisualization
    inventory_basis: str
    capital_note: str


class StudioJobCapacity(_Block):
    """Backend-owned admission facts for one durable Studio job."""

    job_id: str
    family: str
    capacity_class: Literal["HEAVY", "SMALL"]
    state: Literal["QUEUED", "RUNNING", "INTERRUPTED", "RELEASED", "CANCELLED"]
    queue_position: Optional[int] = Field(default=None, ge=1)
    blocking_job_id: Optional[str] = None
    admission_sequence: Optional[int] = Field(default=None, ge=1)
    lease_expires_at: Optional[datetime] = None


class ResearchJob(_Block):
    id: str
    status: Literal[
        "QUEUED", "RUNNING", "RESUMABLE", "COMPLETED", "CANCELLED", "FAILED"
    ]
    created_at: datetime
    updated_at: datetime
    progress: int = Field(ge=0, le=100)
    phase: str
    checkpoint: Optional[str] = None
    worker_history: list[dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None
    request: ResearchJobRequest
    identity: ResearchJobIdentity
    result: Optional[ResearchJobResult] = None
    capacity: Optional[StudioJobCapacity] = None


# --- Research project spine (Ticket 52) -------------------------------------

# The backend owns the canonical lifecycle. These are the only states the
# Studio may render and the only steps it may resume at. The browser may cache
# the last opened project id, but never invents identity, revision, or state.
ResearchProjectLifecycleState = Literal[
    "draft", "ready", "running", "completed", "candidate_selected", "handed_off"
]
ResearchProjectStep = Literal["data", "research", "results", "candidates"]


class ResearchProjectReferences(_Block):
    """Typed optional links to the immutable identities a project orchestrates.

    A project is an orchestration record. Each field, when present, is the
    stable identity of a record owned elsewhere (a dataset selection, a
    configuration, a benchmark result, a search job, a results set, a candidate
    decision). The project never embeds or replaces those records.
    """

    data: Optional[str] = None
    configuration: Optional[str] = None
    benchmark: Optional[str] = None
    search: Optional[str] = None
    results: Optional[str] = None
    candidate: Optional[str] = None


class ResearchProject(_Block):
    """The durable container connecting one operator's research workflow."""

    id: str
    name: str = Field(min_length=1, max_length=200)
    revision: int = Field(ge=1)
    lifecycle_state: ResearchProjectLifecycleState
    resume_step: ResearchProjectStep
    created_at: datetime
    updated_at: datetime
    references: ResearchProjectReferences = Field(
        default_factory=ResearchProjectReferences
    )


class ResearchProjectCreateRequest(_Block):
    """Explicit typed create command; only a human-facing name is required."""

    name: str = Field(min_length=1, max_length=200)


class ResearchProjectUpdateRequest(_Block):
    """Explicit typed mutation guarded by an optimistic concurrency token.

    ``expected_revision`` must match the project's current revision or the
    mutation is rejected as stale, so two out-of-date browser views cannot
    silently overwrite newer project state (last-write-wins is refused).
    """

    expected_revision: int = Field(ge=1)
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    lifecycle_state: Optional[ResearchProjectLifecycleState] = None
    resume_step: Optional[ResearchProjectStep] = None
    references: Optional[ResearchProjectReferences] = None

    @model_validator(mode="after")
    def at_least_one_change(self) -> "ResearchProjectUpdateRequest":
        if (
            self.name is None
            and self.lifecycle_state is None
            and self.resume_step is None
            and self.references is None
        ):
            raise ValueError(
                "update request must change at least one of name, "
                "lifecycle_state, resume_step, or references"
            )
        return self


class ResearchProjectResumeStepRequest(_Block):
    """Update the workflow resume cursor without revising project inputs."""

    resume_step: ResearchProjectStep


# --- Research data selection binding (Ticket 53) ----------------------------

# A project role for a bound range. Descriptive-only ranges may be analysed but
# are never admitted to executable replay; only a backend-verified strict range
# may be attached to the project as research data.
ResearchDataSelectionRole = Literal["descriptive", "strict_replay"]


class ResearchDataSelection(_Block):
    """A durable, backend-owned record of one project's bound market data.

    This is a retrievable record, not a transient hash: refreshing the project
    resolves the same selection and identities. Every field is a backend fact
    captured at bind time; the browser never invents identity, readiness, or
    findings.
    """

    selection_id: str
    project_id: str
    project_revision: int = Field(ge=1)
    archive_id: str
    dataset_id: str
    dataset_identity: str
    symbol: str
    quote_asset: str
    base_asset: Optional[str] = None
    interval: str
    role: ResearchDataSelectionRole
    requested_start: datetime
    requested_end: datetime
    range_identity: str
    activation_price: Optional[str] = None
    activation_timestamp: Optional[AwareDatetime] = None
    partition_identities: list[str]
    analysis_readiness: Literal["ready", "partial", "blocked", "unavailable"]
    strict_replay_readiness: Literal["ready", "pending", "blocked", "unavailable"]
    blocking_reasons: list[str]
    findings: list[str]
    staled_dependencies: dict[str, str] = Field(default_factory=dict)
    created_at: datetime

    @model_validator(mode="after")
    def activation_observation_is_complete(self) -> "ResearchDataSelection":
        if (self.activation_price is None) != (self.activation_timestamp is None):
            raise ValueError(
                "activation price and timestamp must be recorded together"
            )
        if self.activation_timestamp is not None and not (
            self.requested_start
            <= self.activation_timestamp
            < self.requested_end
        ):
            raise ValueError(
                "activation observation must fall within the selected range"
            )
        return self


class ResearchDataSelectionBindRequest(_Block):
    """Explicit typed command to attach one resolved range to a project.

    ``expected_revision`` guards the bind atomically: a stale token is refused
    without creating or binding any record. ``dataset_identity`` and
    ``range_identity`` echo exactly what the operator saw so the backend never
    silently re-resolves a different range under the same command.
    """

    expected_revision: int = Field(ge=1)
    symbol: str = Field(min_length=5, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    start: AwareDatetime
    end: AwareDatetime
    role: ResearchDataSelectionRole
    dataset_identity: str = Field(
        min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )
    range_identity: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def end_after_start(self) -> "ResearchDataSelectionBindRequest":
        if self.end <= self.start:
            raise ValueError(
                f"end ({self.end.isoformat()}) must be strictly after "
                f"start ({self.start.isoformat()})"
            )
        return self


class ResearchDataSelectionBindResponse(_Block):
    """The atomic result of a successful bind: the new project and its record."""

    project: ResearchProject
    selection: ResearchDataSelection
    staled_dependencies: list[str]


# --- Research regime-aware configuration (Ticket 54) ----------------------

ResearchConfigurationGroupName = Literal[
    "Core grid",
    "Range adaptation",
    "Regime classifier",
    "Transition policy",
    "State action policy",
    "Sizing and bootstrap",
    "Costs and execution",
    "Risk and constraints",
    "Venue rules",
]


class ResearchConfigurationActivationRule(_Block):
    """A backend-owned predicate controlling whether a catalogue field applies."""

    path: str
    operator: Literal["equals"] = "equals"
    values: list[Any]


class ResearchConfigurationField(_Block):
    """One backend-owned entry in the complete strategy field catalogue."""

    path: str
    canonical_path: str
    name: str
    canonical_name: str
    group: ResearchConfigurationGroupName
    purpose: str
    unit: str
    legal_range: str
    value_type: Literal["integer", "number", "boolean", "enum", "action_set"] = "number"
    supported_units: list[str] = Field(default_factory=list)
    supported_scales: list[Literal["linear", "log"]] = Field(
        default_factory=lambda: cast(list[Literal["linear", "log"]], ["linear"])
    )
    supported_resolutions: list[Literal["values", "step", "count"]] = Field(
        default_factory=lambda: cast(
            list[Literal["values", "step", "count"]], ["values"]
        )
    )
    supported_mappings: list[str] = Field(default_factory=lambda: ["identity"])
    nullable: bool = False
    allowed_values: list[Any] = Field(default_factory=list)
    default_value: Any = None
    default_source: str
    default_version: str
    fixed: bool = False
    search_eligible: bool = False
    interactions: list[str] = Field(default_factory=list)
    active_when: list[ResearchConfigurationActivationRule] = Field(default_factory=list)
    inactive_reason: Optional[str] = None
    increase_consequence: Optional[str] = None
    decrease_consequence: Optional[str] = None


class ResearchConfigurationGroup(_Block):
    name: ResearchConfigurationGroupName
    fields: list[ResearchConfigurationField]


class ResearchConfigurationExclusion(_Block):
    path: str
    reason: str


class ResearchConfigurationCatalogue(_Block):
    schema_version: str
    strategy_family: Literal["regime_aware"]
    groups: list[ResearchConfigurationGroup]
    fields: list[ResearchConfigurationField]
    exclusions: list[ResearchConfigurationExclusion] = Field(default_factory=list)


class ResearchConfigurationPreviewRequest(_Block):
    """Draft values plus the project revision used by a save operation.

    ``values`` is the preferred shape. ``configuration`` and ``spec`` are
    accepted as compatibility aliases for API consumers that already submit a
    full Grid Lab-style object.
    """

    expected_revision: Optional[int] = Field(default=None, ge=1)
    values: dict[str, Any] = Field(default_factory=dict)
    configuration: Optional[dict[str, Any]] = None
    spec: Optional[dict[str, Any]] = None
    grid: Optional[dict[str, Any]] = None
    sizing: Optional[dict[str, Any]] = None
    bootstrap: Optional[dict[str, Any]] = None
    fees: Optional[dict[str, Any]] = None
    slippage: Optional[dict[str, Any]] = None
    fill: Optional[dict[str, Any]] = None
    constraints: Optional[dict[str, Any]] = None
    exchange_rules: Optional[dict[str, Any]] = None
    initial_cash: Optional[float] = Field(default=None, gt=0)


class ResearchConfigurationSaveRequest(ResearchConfigurationPreviewRequest):
    expected_revision: int = Field(ge=1)


class ResearchConfigurationError(_Block):
    field: str
    message: str
    action: str


class ResearchConfigurationReview(_Block):
    valid: bool
    requested: dict[str, Any]
    effective: dict[str, Any]
    derived: dict[str, Any] = Field(default_factory=dict)
    dataset_interval: Optional[str] = None
    bound_dataset_identity: Optional[str] = None
    bound_range_identity: Optional[str] = None
    warmup_bars: int = Field(ge=0)
    warmup_duration_seconds: Optional[int] = None
    estimated_eligible_replay_start: Optional[datetime] = None
    active_fields: list[str] = Field(default_factory=list)
    ignored_fields: list[str] = Field(default_factory=list)
    errors: list[ResearchConfigurationError] = Field(default_factory=list)
    configuration_identity: Optional[str] = None


class ResearchConfigurationRecord(_Block):
    configuration_id: str
    project_id: str
    project_revision: int = Field(ge=1)
    schema_version: str
    strategy_family: Literal["regime_aware"]
    requested: dict[str, Any]
    effective: dict[str, Any]
    review: ResearchConfigurationReview
    staled_dependencies: dict[str, str] = Field(default_factory=dict)
    created_at: datetime


class ResearchConfigurationSaveResponse(_Block):
    project: ResearchProject
    configuration: ResearchConfigurationRecord
    staled_dependencies: list[str] = Field(default_factory=list)


# --- Durable Research Studio execution/search (Ticket 56) ------------------

ResearchExecutionMode = Literal["selected_configuration", "parameter_search"]
ResearchSearchStage = Literal[
    "STATIC_ADMISSION",
    "BROAD_EXPLORATION",
    "NEIGHBORHOOD_SELECTION",
    "LOCAL_REFINEMENT",
    "FINALIST_REPLAY",
]
ResearchSearchEvidenceLevel = Literal[
    "admission", "discovery", "refinement", "finalist"
]


class ResearchSearchDomain(_Block):
    """A browser-declared domain that the backend normalises and validates.

    ``values`` is used for discrete/enum domains. Numeric domains may use an
    explicit ``start``/``stop``/``step`` (or ``resolution``) definition. The
    browser never expands a domain; expansion and legality are backend facts.
    """

    path: str = Field(min_length=1)
    values: list[Any] = Field(default_factory=list)
    start: Any = None
    stop: Any = None
    step: Any = None
    resolution: Optional[int] = Field(default=None, ge=2, le=256)
    scale: Literal["linear", "log"] = "linear"
    unit: Optional[str] = None
    mapping: Optional[str] = None


class ResearchSearchRequest(_Block):
    expected_revision: int = Field(ge=1)
    execution_mode: ResearchExecutionMode
    allow_unqualified_backtest: Optional[bool] = None
    domains: list[ResearchSearchDomain] = Field(default_factory=list)
    trial_budget: int = Field(default=32, ge=1, le=512)
    # The budget is the declared broad-exploration budget.  Refinement and
    # finalist limits are policy inputs, not an unbounded multiplier.
    stage_budgets: dict[str, int] = Field(default_factory=dict)
    seed: Optional[int] = Field(default=None, ge=0, le=2**31 - 1)
    # The preview's family identity is the operator's reviewed-plan proof. It
    # is optional for compatibility with pre-Ticket-64 clients; when supplied
    # the backend must prove it still matches the rebuilt immutable plan.
    reviewed_plan_identity: Optional[str] = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def validate_stage_budgets(self) -> "ResearchSearchRequest":
        allowed = {
            "static_admission",
            "broad_exploration",
            "neighborhood_selection",
            "local_refinement",
            "finalist_replay",
        }
        unknown = sorted(set(self.stage_budgets) - allowed)
        if unknown:
            raise ValueError(
                "stage_budgets contains unsupported stages: " + ", ".join(unknown)
            )
        negative = sorted(
            stage for stage, budget in self.stage_budgets.items() if budget < 0
        )
        if negative:
            raise ValueError(
                "stage_budgets must be non-negative: " + ", ".join(negative)
            )
        return self


class ResearchCapacityLimit(_Block):
    """One measured capacity claim exposed by the backend plan contract."""

    workload_id: str = Field(min_length=1)
    status: Literal[
        "PROVEN", "MISSED", "BOUNDED", "ENVIRONMENT_SPECIFIC", "UNQUALIFIED"
    ]
    observed: Optional[float] = Field(default=None, ge=0)
    budget: Optional[float] = Field(default=None, ge=0)
    unit: str = Field(min_length=1)
    samples: int = Field(default=0, ge=0)
    median: Optional[float] = Field(default=None, ge=0)
    spread: Optional[float] = Field(default=None, ge=0)
    evidence_ref: Optional[str] = None


class ResearchCapacityCalibration(_Block):
    """The latest workstation-bound qualification available to a plan."""

    schema_version: Literal["research-capacity-calibration/v1"] = (
        "research-capacity-calibration/v1"
    )
    workload_version: str = Field(min_length=1)
    report_identity: Optional[str] = None
    workstation_identity: Optional[str] = None
    source_revision: Optional[str] = None
    status: Literal[
        "QUALIFIED",
        "PARTIALLY_QUALIFIED",
        "BOUNDED",
        "ENVIRONMENT_SPECIFIC",
        "UNQUALIFIED",
    ]
    estimated_runtime_seconds: Optional[int] = Field(default=None, ge=0)
    eta_confidence: Literal["not_available", "low", "medium", "high"] = "not_available"
    eta_model: dict[str, float] = Field(default_factory=dict)
    limits: list[ResearchCapacityLimit] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ResearchBuildProvenance(_Block):
    """Exact source/build/execution identity for reusable evidence."""

    schema_version: Literal["research-build-provenance/v1"] = (
        "research-build-provenance/v1"
    )
    build_identity: str
    source_revision: Optional[str] = None
    source_status: Literal["clean", "dirty", "unavailable"] = "unavailable"
    source_tree_identity: Optional[str] = None
    dependency_lock_identity: Optional[str] = None
    evidence_schema_identity: str
    execution_identity: Optional[str] = None
    execution: dict[str, Any] = Field(default_factory=dict)
    portable_reuse: bool = False
    limitations: list[str] = Field(default_factory=list)


class ResearchSearchPreview(_Block):
    """Immutable, backend-owned execution plan shown before submission."""

    valid: bool
    project_id: str
    project_revision: int = Field(ge=1)
    execution_mode: ResearchExecutionMode
    engine_identity: str
    build_identity: str
    build_provenance: Optional[ResearchBuildProvenance] = None
    dataset_identity: str
    range_identity: str
    configuration_identity: str
    evidence_scope: Literal[
        "exploratory_only", "finalist_stage_reachable"
    ] = "exploratory_only"
    finalist_stage_reachable: bool = Field(
        default=False,
        description=(
            "Whether the declared stages and planned neighborhoods make finalist "
            "replay structurally possible; this does not predict execution outcomes."
        ),
    )
    finalist_stage_reachability_reasons: list[str] = Field(
        default_factory=list,
        description="Reasons the submitted plan cannot structurally reach finalist replay.",
    )
    benchmark_identity: Optional[str] = None
    family_identity: Optional[str] = None
    effective: dict[str, Any] = Field(default_factory=dict)
    fixed_parameters: dict[str, Any] = Field(default_factory=dict)
    search_parameters: dict[str, Any] = Field(default_factory=dict)
    normalized_domains: list[ResearchSearchDomain] = Field(default_factory=list)
    raw_combination_count: int = Field(ge=0)
    evaluated_trial_budget: int = Field(ge=0)
    generated_trial_count: int = Field(ge=0)
    rejected_trials: int = Field(default=0, ge=0)
    rejected_trial_reasons: dict[str, int] = Field(default_factory=dict)
    deterministic_policy: Literal[
        "lexicographic_bounded_enumeration/v1", "deterministic_staged_search/v1"
    ] = "deterministic_staged_search/v1"
    validation_plan: dict[str, Any] = Field(default_factory=dict)
    seed: Optional[int] = None
    holdout_exposed: Literal[False] = False
    stage_policy: dict[str, Any] = Field(default_factory=dict)
    stage_budgets: dict[str, int] = Field(default_factory=dict)
    estimated_work: str = "small"
    estimated_runtime_seconds: Optional[int] = Field(default=None, ge=0)
    storage_estimate_bytes: Optional[int] = Field(default=None, ge=0)
    capacity_calibration: Optional[ResearchCapacityCalibration] = None
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class ResearchStaticFeasibility(_Block):
    """Replay-free admission evidence for one selected/search trial."""

    checked: bool
    feasible: bool
    category: Optional[
        Literal[
            "invalid_input",
            "insufficient_declared_principal",
            "venue_invalid_plan",
            "economically_non_positive_adjacent_cycle",
            "inactive_fixed_range",
            "unavailable_range",
            "unsupported_execution_combination",
        ]
    ] = None
    reasons: list[str] = Field(default_factory=list)
    required_quote: str = "0"
    available_quote: str = "0"
    required_base: str = "0"
    available_base: str = "0"
    planned_order_count: int = Field(default=0, ge=0)
    available_order_capacity: Optional[int] = Field(default=None, ge=0)
    deferred_reason: Optional[str] = None


ResearchApiErrorCode = Literal[
    "stale_project_revision",
    "project_not_found",
    "invalid_search_plan",
    "research_temporarily_unavailable",
    "search_job_retryable_failure",
    "search_job_not_found",
    "search_execution_failed",
    "search_retry_budget_exhausted",
    "trial_execution_failed",
    "benchmark_execution_failed",
    "invalid_result_range",
    "result_not_found",
    "candidate_not_found",
    "result_identity_mismatch",
    "stale_result",
    "result_integrity_failure",
]


class ResearchApiErrorDetail(_Block):
    """Stable, safe error fields returned by selected Research API routes."""

    code: ResearchApiErrorCode
    message: str = Field(min_length=1)
    retryable: bool
    guidance: str = Field(min_length=1)


class ResearchApiErrorResponse(_Block):
    detail: ResearchApiErrorDetail


class ResearchSearchTrial(_Block):
    ordinal: int = Field(ge=0)
    parameters: dict[str, Any] = Field(default_factory=dict)
    configuration_identity: str
    planned_engine_configuration_identity: Optional[str] = None
    engine_configuration_identity: Optional[str] = None
    planned_build_identity: Optional[str] = None
    planned_execution_identity: Optional[str] = None
    execution_identity: Optional[str] = None
    status: Literal[
        "PENDING",
        "RUNNING",
        "COMPLETED",
        "CANCELLED",
        "FAILED",
        "INVALID",
        "DUPLICATE",
        "REJECTED",
    ]
    stage: ResearchSearchStage = "BROAD_EXPLORATION"
    evidence_level: ResearchSearchEvidenceLevel = "discovery"
    compact_outcome: dict[str, Any] = Field(default_factory=dict)
    neighborhood_id: Optional[str] = None
    neighborhood_decision: Optional[str] = None
    hard_gate_state: Literal["PASSED", "FAILED", "NOT_EVALUATED"] = "NOT_EVALUATED"
    ranking_eligible: bool = False
    finalist: bool = False
    finalist_rationale: Optional[str] = None
    evidence_stage_identity: Optional[str] = None
    finalist_source_ordinal: Optional[int] = Field(default=None, ge=0)
    execution_state: Literal[
        "not_attempted",
        "executed",
        "reused",
        "rejected",
        "failed",
        "duplicate",
        "invalid",
        "cancelled",
    ] = "not_attempted"
    trial_cache_key: Optional[str] = None
    reused_from_job_id: Optional[str] = None
    reused_from_trial_ordinal: Optional[int] = Field(default=None, ge=0)
    static_feasibility: Optional[ResearchStaticFeasibility] = None
    rejection_reasons: list[str] = Field(default_factory=list)
    result: Optional[dict[str, Any]] = None
    # Ticket 73 stores terminal evidence outside the durable job payload.  The
    # following fields are deliberately compact and remain in the trial
    # ledger so catalogue/status reads never need to open an artifact.
    result_id: Optional[str] = None
    artifact_id: Optional[str] = None
    artifact_digest: Optional[str] = None
    artifact_byte_length: Optional[int] = Field(default=None, ge=0)
    artifact_sections: list[str] = Field(default_factory=list)
    result_summary: dict[str, Any] = Field(default_factory=dict)
    # Operational timings are durable status diagnostics, never evidence.
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None
    failure: Optional[ResearchApiErrorDetail] = None


class ResearchSearchIdentity(_Block):
    code: str
    engine_identity: str
    build_identity: str
    build_provenance: Optional[ResearchBuildProvenance] = None
    project: str
    configuration: str
    dataset: str
    range: str
    benchmark: Optional[str] = None
    family: str
    request: str
    cache_key: str


ResearchSearchFailureKind = Literal["permanent", "transient"]
RESEARCH_SEARCH_MAX_ATTEMPTS = 3


class ResearchSearchJob(_Block):
    id: str
    status: Literal[
        "QUEUED",
        "RUNNING",
        "RESUMABLE",
        "CANCELLING",
        "COMPLETED",
        "CANCELLED",
        "FAILED",
    ]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    elapsed_seconds: int = Field(default=0, ge=0)
    last_activity_at: Optional[datetime] = None
    activity_state: Literal[
        "QUEUED", "ACTIVE", "SLOW", "STALE", "RESUMABLE", "TERMINAL"
    ] = "QUEUED"
    work_completed: int = Field(default=0, ge=0)
    work_total: int = Field(default=0, ge=0)
    work_unit: Optional[str] = None
    work_rate_per_second: Optional[float] = Field(default=None, ge=0)
    estimated_remaining_seconds: Optional[int] = Field(default=None, ge=0)
    progress: int = Field(ge=0, le=100)
    phase: str
    checkpoint: Optional[str] = None
    stage: ResearchSearchStage = "STATIC_ADMISSION"
    stage_index: int = Field(default=0, ge=0, le=4)
    stage_progress: int = Field(default=0, ge=0, le=100)
    stage_budget: int = Field(default=0, ge=0)
    stage_consumed: int = Field(default=0, ge=0)
    stage_remaining: int = Field(default=0, ge=0)
    consumed_budget: int = Field(default=0, ge=0)
    remaining_budget: int = Field(default=0, ge=0)
    eta_confidence: Literal["not_available", "low", "medium", "high"] = "not_available"
    neighborhood_decisions: list[dict[str, Any]] = Field(default_factory=list)
    finalist_ordinals: list[int] = Field(default_factory=list)
    finalist_identities: list[str] = Field(default_factory=list)
    finalist_rationale: list[str] = Field(default_factory=list)
    holdout_exposed: Literal[False] = False
    worker_history: list[dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None
    failure: Optional[ResearchApiErrorDetail] = None
    project_id: str
    request: ResearchSearchRequest
    preview: ResearchSearchPreview
    identity: ResearchSearchIdentity
    trials: list[ResearchSearchTrial] = Field(default_factory=list)
    result_storage: Literal["embedded", "artifacts"] = "embedded"
    attempted_trials: int = Field(default=0, ge=0)
    completed_trials: int = Field(default=0, ge=0)
    failed_trials: int = Field(default=0, ge=0)
    planned_trials: int = Field(default=0, ge=0)
    invalid_trials: int = Field(default=0, ge=0)
    duplicate_trials: int = Field(default=0, ge=0)
    rejected_trials: int = Field(default=0, ge=0)
    executed_trials: int = Field(default=0, ge=0)
    reused_trials: int = Field(default=0, ge=0)
    cache_diagnostics: dict[str, int] = Field(default_factory=dict)
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    configured_workers: int = Field(default=1, ge=1)
    active_workers: int = Field(default=0, ge=0)
    queued_trials: int = Field(default=0, ge=0)
    completed_throughput_per_second: Optional[float] = Field(default=None, ge=0)
    parallel_efficiency: Optional[float] = Field(default=None, ge=0)
    cpu_utilization_percent: Optional[float] = Field(default=None, ge=0)
    memory_high_water_bytes: int = Field(default=0, ge=0)
    process_message_bytes: int = Field(default=0, ge=0)
    cache_hit: bool = False
    cached_from_job_id: Optional[str] = None
    winner_eligible: bool = False
    # A short-lived durable lease prevents a second worker or startup hook
    # from executing the same job concurrently. An absent lease denotes a
    # legacy row and is reclaimable by the first worker that atomically claims
    # it.
    worker_id: Optional[str] = None
    claimed_at: Optional[datetime] = None
    attempt_count: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=RESEARCH_SEARCH_MAX_ATTEMPTS, ge=1)
    failure_kind: Optional[ResearchSearchFailureKind] = None
    capacity: Optional[StudioJobCapacity] = None


class ResearchSearchWorkerHistoryEntry(_Block):
    """One validated lifecycle checkpoint owned by the durable worker."""

    phase: str
    checkpoint: Optional[str] = None


class ResearchSearchTerminalSummary(_Block):
    """The compact, immutable facts retained when a search job terminates."""

    status: Literal["COMPLETED", "CANCELLED", "FAILED"]
    phase: str
    checkpoint: Optional[str] = None
    attempted_trials: int = Field(default=0, ge=0)
    completed_trials: int = Field(default=0, ge=0)
    failed_trials: int = Field(default=0, ge=0)
    planned_trials: int = Field(default=0, ge=0)
    invalid_trials: int = Field(default=0, ge=0)
    duplicate_trials: int = Field(default=0, ge=0)
    rejected_trials: int = Field(default=0, ge=0)
    winner_eligible: bool = False


class ResearchSearchJobLifecycle(_Block):
    """Compact durable lifecycle state for one search job.

    This is an internal persistence/read-model contract.  It intentionally
    contains no trial parameters or immutable result bodies.  The bounded
    metadata projection is used to reconstruct operator status without opening
    the trial summary; trial outcomes and artifact references remain available
    through ordinal-scoped reads.
    """

    schema_version: Literal["research-search-lifecycle/v1"] = (
        "research-search-lifecycle/v1"
    )
    id: str
    project_id: str
    status: Literal[
        "QUEUED",
        "RUNNING",
        "RESUMABLE",
        "CANCELLING",
        "COMPLETED",
        "CANCELLED",
        "FAILED",
    ]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    elapsed_seconds: int = Field(default=0, ge=0)
    last_activity_at: Optional[datetime] = None
    activity_state: Literal[
        "QUEUED", "ACTIVE", "SLOW", "STALE", "RESUMABLE", "TERMINAL"
    ] = "QUEUED"
    work_completed: int = Field(default=0, ge=0)
    work_total: int = Field(default=0, ge=0)
    work_unit: Optional[str] = None
    work_rate_per_second: Optional[float] = Field(default=None, ge=0)
    estimated_remaining_seconds: Optional[int] = Field(default=None, ge=0)
    progress: int = Field(default=0, ge=0, le=100)
    phase: str
    checkpoint: Optional[str] = None
    worker_history: list[ResearchSearchWorkerHistoryEntry] = Field(default_factory=list)
    error: Optional[str] = None
    attempted_trials: int = Field(default=0, ge=0)
    completed_trials: int = Field(default=0, ge=0)
    failed_trials: int = Field(default=0, ge=0)
    planned_trials: int = Field(default=0, ge=0)
    invalid_trials: int = Field(default=0, ge=0)
    duplicate_trials: int = Field(default=0, ge=0)
    rejected_trials: int = Field(default=0, ge=0)
    configured_workers: int = Field(default=1, ge=1)
    active_workers: int = Field(default=0, ge=0)
    queued_trials: int = Field(default=0, ge=0)
    completed_throughput_per_second: Optional[float] = Field(default=None, ge=0)
    parallel_efficiency: Optional[float] = Field(default=None, ge=0)
    cpu_utilization_percent: Optional[float] = Field(default=None, ge=0)
    memory_high_water_bytes: int = Field(default=0, ge=0)
    process_message_bytes: int = Field(default=0, ge=0)
    cancellation_requested: bool = False
    cache_hit: bool = False
    cached_from_job_id: Optional[str] = None
    winner_eligible: bool = False
    worker_id: Optional[str] = None
    claimed_at: Optional[datetime] = None
    attempt_count: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=RESEARCH_SEARCH_MAX_ATTEMPTS, ge=1)
    failure_kind: Optional[ResearchSearchFailureKind] = None
    terminal_summary: Optional[ResearchSearchTerminalSummary] = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# --- Research benchmark registry (Ticket 55) -------------------------------

ResearchBenchmarkKind = Literal["buy_and_hold", "fixed_grid", "legacy_price_drift"]
ResearchBenchmarkStatus = Literal["COMPLETED", "HISTORICAL", "UNVERIFIED", "FAILED"]


class ResearchBenchmarkDefinition(_Block):
    """One backend-supported comparison benchmark."""

    kind: ResearchBenchmarkKind
    label: str
    purpose: str
    limitations: list[str] = Field(default_factory=list)
    available: bool = True


class ResearchBenchmarkIdentity(_Block):
    """Every material input to an identified benchmark artifact."""

    kind: ResearchBenchmarkKind
    dataset: str
    range: str
    evaluation: str
    configuration: str
    allocation: str
    starting_holdings: str
    costs: str
    execution: str
    venue: str
    engine: str
    build: str
    schema_identity: str
    seed: Optional[str] = None
    cache_key: str


class _ResearchBenchmarkRecord(_Block):
    """Typed benchmark records with a dict-compatible read surface.

    Benchmark requests were historically persisted as nested dictionaries.
    Keeping ``get``/``[]`` compatibility lets older callers read the durable
    JSON shape while the required economic fields are now validated by
    Pydantic at the backend boundary.  Extra keys remain available as
    forward-compatible, identity-bearing extensions.
    """

    model_config = ConfigDict(extra="allow")

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError as exc:
            raise KeyError(key) from exc

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def items(self):
        return self.model_dump(exclude_none=True).items()


class ResearchBenchmarkAllocation(_ResearchBenchmarkRecord):
    """The common quote allocation used by the primary run and benchmarks."""

    quote: ApiDecimal = Field(gt=0)
    quote_asset: str = Field(min_length=1)
    base: ApiDecimal = Field(default=Decimal("0"), ge=0)
    base_asset: Optional[str] = None


class ResearchBenchmarkHoldings(_ResearchBenchmarkRecord):
    """Exact starting base/quote holdings and their bootstrap policy."""

    base: ApiDecimal = Field(default=Decimal("0"), ge=0)
    quote: ApiDecimal = Field(default=Decimal("0"), ge=0)
    base_asset: Optional[str] = None
    quote_asset: Optional[str] = None
    bootstrap: dict[str, Any] = Field(default_factory=dict)


# The longer name is useful to API clients while the shorter name mirrors the
# domain vocabulary used by the rest of the Studio backend.
ResearchBenchmarkStartingHoldings = ResearchBenchmarkHoldings


class ResearchBenchmarkCosts(_ResearchBenchmarkRecord):
    """Declared fee rates, including optional side-specific overrides."""

    maker: ApiDecimal = Field(default=Decimal("0"), ge=0)
    taker: ApiDecimal = Field(default=Decimal("0.0005"), ge=0)
    acquisition_fee_rate: Optional[ApiDecimal] = Field(default=None, ge=0)
    disposal_fee_rate: Optional[ApiDecimal] = Field(default=None, ge=0)


class ResearchBenchmarkSlippage(_ResearchBenchmarkRecord):
    """Execution-price adjustments for acquisition and terminal disposal."""

    spread_frac: Optional[ApiDecimal] = Field(default=None, ge=0)
    impact_frac: Optional[ApiDecimal] = Field(default=None, ge=0)
    acquisition_frac: Optional[ApiDecimal] = Field(default=None, ge=0)
    disposal_frac: Optional[ApiDecimal] = Field(default=None, ge=0)
    acquisition_slippage_frac: Optional[ApiDecimal] = Field(default=None, ge=0)
    disposal_slippage_frac: Optional[ApiDecimal] = Field(default=None, ge=0)
    terminal_disposal_slippage_frac: Optional[ApiDecimal] = Field(default=None, ge=0)


class ResearchBenchmarkExecution(_ResearchBenchmarkRecord):
    """Fill and slippage assumptions applied by the benchmark worker."""

    fill: Any = Field(default_factory=dict)
    slippage: ResearchBenchmarkSlippage = Field(
        default_factory=ResearchBenchmarkSlippage
    )


class ResearchBenchmarkVenue(_ResearchBenchmarkRecord):
    """Venue/rule facts that can change admissible execution economics."""

    name: Optional[str] = None
    venue: Optional[str] = None
    market: Optional[str] = None
    rules_identity: Optional[str] = None
    enabled: Optional[bool] = None
    tick_size: Optional[float] = Field(default=None, gt=0)
    step_size: Optional[float] = Field(default=None, gt=0)
    min_qty: Optional[float] = Field(default=None, gt=0)
    min_notional: Optional[float] = Field(default=None, gt=0)


class ResearchBenchmarkTerminalDisposal(_ResearchBenchmarkRecord):
    """Sealed terminal base-to-quote conversion for a benchmark result."""

    status: Literal["DISPOSED"]
    base_quantity: ApiDecimal = Field(ge=0)
    market_price: ApiDecimal = Field(gt=0)
    execution_price: ApiDecimal = Field(gt=0)
    gross_quote_proceeds: ApiDecimal = Field(ge=0)
    fee_quote: ApiDecimal = Field(ge=0)
    net_quote_proceeds: ApiDecimal = Field(ge=0)


class ResearchBenchmarkMetrics(_ResearchBenchmarkRecord):
    """Typed headline and terminal accounting metrics."""

    total_return: Optional[ApiDecimal] = None
    final_equity: Optional[ApiDecimal] = None
    max_drawdown: Optional[ApiDecimal] = None
    fees_paid: Optional[ApiDecimal] = Field(default=None, ge=0)
    acquisition_fee_quote: Optional[ApiDecimal] = Field(default=None, ge=0)
    terminal_disposal_fee_quote: Optional[ApiDecimal] = Field(default=None, ge=0)
    base_holdings: Optional[ApiDecimal] = Field(default=None, ge=0)
    final_base_holdings: Optional[ApiDecimal] = Field(default=None, ge=0)
    final_quote_holdings: Optional[ApiDecimal] = Field(default=None, ge=0)
    acquisition_market_price: Optional[ApiDecimal] = Field(default=None, gt=0)
    acquisition_price: Optional[ApiDecimal] = Field(default=None, gt=0)
    acquisition_slippage_frac: Optional[ApiDecimal] = Field(default=None, ge=0)
    acquisition_fee_rate: Optional[ApiDecimal] = Field(default=None, ge=0)
    terminal_disposal_market_price: Optional[ApiDecimal] = Field(default=None, gt=0)
    terminal_disposal_price: Optional[ApiDecimal] = Field(default=None, gt=0)
    terminal_disposal_slippage_frac: Optional[ApiDecimal] = Field(default=None, ge=0)
    terminal_disposal_fee_rate: Optional[ApiDecimal] = Field(default=None, ge=0)
    terminal_disposal_gross_quote_proceeds: Optional[ApiDecimal] = Field(
        default=None, ge=0
    )
    terminal_disposal_quote_proceeds: Optional[ApiDecimal] = Field(default=None, ge=0)
    quote_asset: Optional[str] = None
    equity_curve: list[ApiDecimal] = Field(default_factory=list)
    terminal_disposal: Optional[ResearchBenchmarkTerminalDisposal] = None


class ResearchBenchmarkProvenance(_ResearchBenchmarkRecord):
    """Evidence status needed before a benchmark can enter comparison."""

    computed: bool = False
    source: str = "unknown"
    unverified_sections: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    job_id: Optional[str] = None


class ResearchBenchmarkChoice(_Block):
    """The only benchmark input accepted from the Research browser."""

    model_config = ConfigDict(extra="forbid")

    kind: ResearchBenchmarkKind
    parameters: dict[str, Any] = Field(default_factory=dict)


class ResearchBenchmarkRequest(ResearchBenchmarkChoice):
    """Backend-resolved immutable request persisted with a benchmark job."""

    data_selection_id: str
    dataset_identity: str
    range_identity: str
    configuration_identity: str
    allocation: ResearchBenchmarkAllocation
    starting_holdings: ResearchBenchmarkHoldings = Field(
        default_factory=ResearchBenchmarkHoldings
    )
    costs: ResearchBenchmarkCosts = Field(default_factory=ResearchBenchmarkCosts)
    execution: ResearchBenchmarkExecution = Field(
        default_factory=ResearchBenchmarkExecution
    )
    venue: ResearchBenchmarkVenue = Field(default_factory=ResearchBenchmarkVenue)
    # ``configuration_identity`` is project-scoped.  This optional economic
    # identity lets identical effective configurations be reused across
    # projects without putting project ownership into the cache key.
    configuration_economic_identity: Optional[str] = None
    engine_identity: str
    build_identity: str
    schema_identity: str
    seed: Optional[int] = None
    project_id: str
    project_revision: Optional[int] = Field(default=None, ge=1)
    presentation: dict[str, Any] = Field(default_factory=dict)


class ResearchBenchmarkArtifact(_Block):
    """Immutable benchmark evidence, reusable only under exact identity."""

    artifact_id: str
    benchmark_kind: ResearchBenchmarkKind
    identity: ResearchBenchmarkIdentity
    status: ResearchBenchmarkStatus
    metrics: ResearchBenchmarkMetrics = Field(default_factory=ResearchBenchmarkMetrics)
    provenance: ResearchBenchmarkProvenance = Field(
        default_factory=ResearchBenchmarkProvenance
    )
    request: Optional[ResearchBenchmarkRequest] = None
    created_at: datetime
    historical: bool = False
    eligible_for_comparison: bool = True
    cache_hit: bool = False
    cached_from_artifact_id: Optional[str] = None


class ResearchBenchmarkJob(_Block):
    """Durable benchmark execution state using the shared Studio job lifecycle."""

    id: str
    status: Literal[
        "QUEUED",
        "RUNNING",
        "RESUMABLE",
        "CANCELLING",
        "COMPLETED",
        "CANCELLED",
        "FAILED",
    ]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    elapsed_seconds: int = Field(default=0, ge=0)
    progress: int = Field(ge=0, le=100)
    phase: str
    checkpoint: Optional[str] = None
    worker_history: list[dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None
    request: ResearchBenchmarkRequest
    identity: ResearchBenchmarkIdentity
    cache_hit: bool = False
    cached_from_job_id: Optional[str] = None
    artifact: Optional[ResearchBenchmarkArtifact] = None
    capacity: Optional[StudioJobCapacity] = None


ResearchDurableJobFamily = Literal["benchmark", "search"]
ResearchDurableJobState = Literal[
    "QUEUED",
    "RUNNING",
    "RESUMABLE",
    "CANCELLING",
    "FAILED",
    "COMPLETED",
    "CANCELLED",
    "INTERRUPTED",
]


class ResearchDurableJobSummary(_Block):
    """Bounded cross-navigation projection for one project-owned research job.

    This is deliberately separate from the full benchmark/search job models:
    the header needs lifecycle and identity facts, never trial ledgers or
    result artifacts.
    """

    schema_version: Literal["research-durable-job-summary/v1"] = (
        "research-durable-job-summary/v1"
    )
    id: str
    project_id: str
    family: ResearchDurableJobFamily
    state: ResearchDurableJobState
    lifecycle_status: Literal[
        "QUEUED",
        "RUNNING",
        "RESUMABLE",
        "CANCELLING",
        "COMPLETED",
        "CANCELLED",
        "FAILED",
    ]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    elapsed_seconds: int = Field(default=0, ge=0)
    progress: int = Field(default=0, ge=0, le=100)
    phase: str
    checkpoint: Optional[str] = None
    reason: str
    failure: Optional[ResearchApiErrorDetail] = None
    work_completed: Optional[int] = Field(default=None, ge=0)
    work_total: Optional[int] = Field(default=None, ge=0)
    work_unit: Optional[str] = None
    benchmark_kind: Optional[ResearchBenchmarkKind] = None
    artifact_id: Optional[str] = None


class ResearchDurableJobSummaryResponse(_Block):
    """Project-scoped, bounded durable-job visibility for the V2 shell."""

    schema_version: Literal["research-durable-job-summary/v1"] = (
        "research-durable-job-summary/v1"
    )
    project_id: str
    generated_at: datetime
    jobs: list[ResearchDurableJobSummary] = Field(default_factory=list)
    total: int = Field(default=0, ge=0)
    truncated: bool = False


class ResearchBenchmarkBindRequest(_Block):
    """Bind one or more benchmark kinds atomically to a project revision."""

    expected_revision: int = Field(ge=1)
    benchmarks: list[ResearchBenchmarkChoice] = Field(min_length=1)


class ResearchBenchmarkSelection(_Block):
    """Project-owned immutable set of selected benchmark artifacts."""

    selection_id: str
    project_id: str
    project_revision: int = Field(ge=1)
    artifact_ids: list[str] = Field(min_length=1)
    created_at: datetime


class ResearchBenchmarkCatalogue(_Block):
    project: ResearchProject
    definitions: list[ResearchBenchmarkDefinition]
    selection: Optional[ResearchBenchmarkSelection] = None
    artifacts: list[ResearchBenchmarkArtifact] = Field(default_factory=list)
    historical_artifacts: list[ResearchBenchmarkArtifact] = Field(default_factory=list)


class ResearchBenchmarkBindResponse(_Block):
    project: ResearchProject
    selection: ResearchBenchmarkSelection
    jobs: list[ResearchBenchmarkJob] = Field(default_factory=list)
    artifacts: list[ResearchBenchmarkArtifact] = Field(default_factory=list)


# --- Unified Research results workspace (Ticket 57) ------------------------

ResearchResultLifecycle = Literal[
    "running", "completed", "failed", "cancelled", "interrupted", "partial", "stale"
]
ResearchResultJobType = Literal[
    "selected_configuration_run", "parameter_search_family", "benchmark"
]
ResearchResultType = Literal[
    "search_candidate", "search_family", "benchmark_artifact", "none"
]
ResearchResultSectionKey = Literal[
    "overview",
    "grid_and_trades",
    "performance",
    "regimes_and_adaptation",
    "robustness",
    "evidence_and_audit",
    "compare",
]
ResearchGenericResultSectionKey = Literal[
    "overview",
    "performance",
    "regimes_and_adaptation",
    "robustness",
    "evidence_and_audit",
    "compare",
]


class ResearchResultLinks(_Block):
    project: str
    detail: str
    result: Optional[str] = None


class ResearchResultIdentities(_Block):
    project: str
    job: str
    family: Optional[str] = None
    candidate: Optional[str] = None
    result: Optional[str] = None
    configuration: Optional[str] = None
    dataset: Optional[str] = None
    range: Optional[str] = None
    benchmark: Optional[str] = None
    engine: Optional[str] = None
    build: Optional[str] = None
    schema_identity: Optional[str] = None
    source_revision: Optional[str] = None
    source_status: Optional[Literal["clean", "dirty", "unavailable"]] = None
    source_tree_identity: Optional[str] = None
    dependency_lock_identity: Optional[str] = None
    execution: Optional[str] = None
    execution_identity: Optional[str] = None
    portable_reuse: Optional[bool] = None


class ResearchResultProvenance(_Block):
    computed: bool = False
    source: str = "unknown"
    schema_identity: Optional[str] = None
    required_sections: list[str] = Field(default_factory=list)
    unverified_sections: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    build_identity: Optional[str] = None
    source_revision: Optional[str] = None
    source_status: Optional[Literal["clean", "dirty", "unavailable"]] = None
    source_tree_identity: Optional[str] = None
    dependency_lock_identity: Optional[str] = None
    evidence_schema_identity: Optional[str] = None
    execution_identity: Optional[str] = None
    portable_reuse: Optional[bool] = None


class ResearchResultGateState(_Block):
    outcome: Literal["PASSED", "FAILED", "NOT_EVALUATED"]
    reason: str
    blocking: bool


class ResearchResultCandidateSummary(_Block):
    ordinal: int = Field(ge=0)
    configuration_identity: str
    result_id: Optional[str] = None
    lifecycle: ResearchResultLifecycle
    eligibility_state: Literal["ELIGIBLE", "INELIGIBLE", "NOT_EVALUATED"]
    eligibility_reason: str
    execution_state: Literal[
        "not_attempted",
        "executed",
        "reused",
        "rejected",
        "failed",
        "duplicate",
        "invalid",
        "cancelled",
    ] = "not_attempted"
    stage: ResearchSearchStage = "BROAD_EXPLORATION"
    evidence_level: ResearchSearchEvidenceLevel = "discovery"
    hard_gate_state: Literal["PASSED", "FAILED", "NOT_EVALUATED"] = "NOT_EVALUATED"
    ranking_eligible: bool = False
    finalist: bool = False
    finalist_rationale: Optional[str] = None
    evidence_stage_identity: Optional[str] = None
    finalist_source_ordinal: Optional[int] = Field(default=None, ge=0)
    net_return: Optional[ApiDecimal] = None
    max_drawdown: Optional[ApiDecimal] = None
    links: ResearchResultLinks


class ResearchResultSearchSummary(_Block):
    execution_mode: Literal["selected_configuration", "parameter_search"]
    fixed_assumptions: dict[str, Any]
    benchmark_identity: Optional[str] = None
    candidate_ordering: Literal[
        "trial_ordinal_no_ranking",
        "staged_hard_gated_ranking/v1",
        "staged_hard_gated_ranking/v2",
    ] = "trial_ordinal_no_ranking"
    selection_metric_identity: Optional[str] = Field(
        default=None,
        description=(
            "Versioned metric used to rank parameter-search trials. Missing for "
            "legacy Search families and selected-configuration runs."
        ),
    )
    planned_trials: int = Field(ge=0)
    evaluated_trials: int = Field(ge=0)
    completed_trials: int = Field(ge=0)
    failed_trials: int = Field(ge=0)
    executed_trials: int = Field(default=0, ge=0)
    reused_trials: int = Field(default=0, ge=0)
    rejected_trials: int = Field(default=0, ge=0)
    duplicate_trials: int = Field(default=0, ge=0)
    invalid_trials: int = Field(default=0, ge=0)
    stage_summary: dict[str, Any] = Field(default_factory=dict)
    finalist_count: int = Field(default=0, ge=0)
    finalist_identities: list[str] = Field(default_factory=list)
    finalist_rationale: list[str] = Field(default_factory=list)
    holdout_exposed: Literal[False] = False


class ResearchResultCatalogueItem(_Block):
    job_id: str
    job_type: ResearchResultJobType
    result_type: ResearchResultType
    lifecycle: ResearchResultLifecycle
    source_status: str
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    progress: int = Field(ge=0, le=100)
    phase: str
    failure_reason: Optional[str] = None
    identities: ResearchResultIdentities
    provenance: ResearchResultProvenance
    search_summary: Optional[ResearchResultSearchSummary] = None
    candidates: list[ResearchResultCandidateSummary] = Field(default_factory=list)
    links: ResearchResultLinks


class ResearchResultsCatalogue(_Block):
    project_id: str
    project_revision: int = Field(ge=1)
    generated_at: datetime
    items: list[ResearchResultCatalogueItem] = Field(default_factory=list)
    supported_job_families: list[ResearchResultJobType] = Field(default_factory=list)
    unsupported_job_families: list[str] = Field(default_factory=list)
    lifecycle_values: list[ResearchResultLifecycle] = Field(default_factory=list)
    sort_fields: list[Literal["updated_at", "created_at", "job_type", "lifecycle"]] = (
        Field(default_factory=list)
    )


class ResearchResultTerminalResult(_Block):
    status: str
    final_base_holdings: Optional[ApiDecimal] = None
    final_base_holdings_status: Optional[str] = None
    terminal_disposal_wave_id: Optional[str] = None
    disposed_base_quantity: Optional[ApiDecimal] = None
    disposal_quote_proceeds: Optional[ApiDecimal] = None


class ResearchResultInventoryContext(_Block):
    quote_asset: Optional[str] = None
    base_asset: Optional[str] = None
    initial_quote_allocation: Optional[ApiDecimal] = None
    final_base_holdings: Optional[ApiDecimal] = None
    final_quote_equity: Optional[ApiDecimal] = None
    accounting_basis: str


class ResearchResultOverview(_Block):
    net_return: Optional[ApiDecimal] = None
    final_equity: Optional[ApiDecimal] = None
    max_drawdown: Optional[ApiDecimal] = None
    fees_paid: Optional[ApiDecimal] = None
    completed_paired_cycles: Optional[int] = Field(default=None, ge=0)
    terminal_result: ResearchResultTerminalResult
    inventory: ResearchResultInventoryContext
    hard_gate_state: ResearchResultGateState
    display: dict[str, str] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)


class ResearchResultBenchmarkDifference(_Block):
    benchmark_artifact_id: str
    benchmark_kind: ResearchBenchmarkKind
    benchmark_net_return: ApiDecimal
    candidate_net_return: ApiDecimal
    net_return_difference: ApiDecimal
    display_difference: str


class ResearchResultBenchmarkComparison(_Block):
    compatible: bool
    policy: Literal["diagnostic_only_no_ranking"] = "diagnostic_only_no_ranking"
    mismatches: dict[str, list[str]] = Field(default_factory=dict)
    differences: list[ResearchResultBenchmarkDifference] = Field(default_factory=list)
    reason: str


class ResearchResultSectionState(_Block):
    key: ResearchResultSectionKey
    label: str
    status: Literal["available", "summary_only", "unavailable"]
    reason: str


class ResearchSelectedResult(_Block):
    result_id: str
    project_id: str
    job_id: str
    job_type: ResearchResultJobType
    source_status: str
    lifecycle: ResearchResultLifecycle
    candidate_ordinal: Optional[int] = Field(default=None, ge=0)
    evidence_level: Optional[ResearchSearchEvidenceLevel] = None
    finalist: bool = False
    evidence_stage_identity: Optional[str] = None
    finalist_source_ordinal: Optional[int] = Field(default=None, ge=0)
    hard_gate_state: Literal["PASSED", "FAILED", "NOT_EVALUATED"] = "NOT_EVALUATED"
    eligibility_state: Literal["ELIGIBLE", "INELIGIBLE", "NOT_EVALUATED"] = "NOT_EVALUATED"
    eligibility_reason: str = "Backend admissibility has not been evaluated."
    ranking_eligible: bool = False
    identities: ResearchResultIdentities
    search_parameters: dict[str, Any] = Field(default_factory=dict)
    fixed_assumptions: dict[str, Any] = Field(default_factory=dict)
    configuration_summary: dict[str, str] = Field(default_factory=dict)
    overview: ResearchResultOverview
    benchmark_comparison: ResearchResultBenchmarkComparison
    provenance: ResearchResultProvenance
    sections: list[ResearchResultSectionKey]
    section_states: list[ResearchResultSectionState]
    limitations: list[str] = Field(default_factory=list)
    links: ResearchResultLinks


class ResearchCandidateComparisonReference(_Block):
    """Exact immutable reference to one project-owned Search trial result."""

    job_id: str = Field(min_length=1)
    candidate_ordinal: int = Field(ge=0)
    result_id: str = Field(min_length=1)


class ResearchCandidateComparisonRequest(_Block):
    """Bounded set of exact Search results for backend compatibility analysis."""

    candidates: list[ResearchCandidateComparisonReference] = Field(
        min_length=2, max_length=8
    )

    @model_validator(mode="after")
    def candidate_references_are_unique(self) -> "ResearchCandidateComparisonRequest":
        references = [
            (item.job_id, item.candidate_ordinal, item.result_id)
            for item in self.candidates
        ]
        if len(references) != len(set(references)):
            raise ValueError("candidate references must be unique")
        return self


class ResearchCandidateComparisonDimensions(_Block):
    """Exact backend compatibility identities; no browser policy is implied."""

    dataset_identity: Optional[str] = None
    range_identity: Optional[str] = None
    execution_identity: Optional[str] = None
    allocation_identity: Optional[str] = None
    fee_identity: Optional[str] = None
    benchmark_identity: Optional[str] = None
    evidence_identity: Optional[str] = None


class ResearchCandidateComparisonRow(_Block):
    """Backend-projected metrics for one compatible candidate, without ranking."""

    candidate: ResearchCandidateComparisonReference
    identities: ResearchResultIdentities
    evidence_kind: str
    hard_gate_state: Literal["PASSED", "FAILED", "NOT_EVALUATED"]
    eligibility_state: Literal["ELIGIBLE", "INELIGIBLE", "NOT_EVALUATED"]
    eligibility_reason: str
    ranking_eligible: bool
    net_return: Optional[ApiDecimal] = None
    max_drawdown: Optional[ApiDecimal] = None
    fees_paid: Optional[ApiDecimal] = None
    completed_paired_cycles: Optional[int] = Field(default=None, ge=0)


class ResearchCandidateComparisonGroup(_Block):
    """One exact identity cohort that may be rendered in aligned columns."""

    dimensions: ResearchCandidateComparisonDimensions
    candidates: list[ResearchCandidateComparisonRow] = Field(min_length=2)


class ResearchCandidateComparisonExclusion(_Block):
    """A requested result excluded from every compatible comparison cohort."""

    candidate: ResearchCandidateComparisonReference
    dimensions: ResearchCandidateComparisonDimensions = Field(
        default_factory=ResearchCandidateComparisonDimensions
    )
    reasons: list[str] = Field(min_length=1)


class ResearchCandidateComparison(_Block):
    """Project-scoped compatibility result; this contract never ranks candidates."""

    project_id: str
    policy: Literal["diagnostic_only_no_ranking"] = "diagnostic_only_no_ranking"
    groups: list[ResearchCandidateComparisonGroup] = Field(default_factory=list)
    exclusions: list[ResearchCandidateComparisonExclusion] = Field(
        default_factory=list
    )
    reason: str


class ResearchResultSectionResponse(_Block):
    """One integrity-checked lazy partition of an immutable result."""

    result_id: str
    project_id: str
    job_id: str
    candidate_ordinal: Optional[int] = Field(default=None, ge=0)
    section: ResearchGenericResultSectionKey
    artifact_id: Optional[str] = None
    artifact_digest: Optional[str] = None
    artifact_byte_length: Optional[int] = Field(default=None, ge=0)
    payload: dict[str, Any] = Field(default_factory=dict)


ResearchCandidateRobustnessStatus = Literal[
    "unavailable",
    "not_submitted",
    "queued",
    "running",
    "resumable",
    "completed",
    "stale",
    "failed",
    "cancelled",
]


class ResearchCandidateGate(_Block):
    """One backend-evaluated hard gate. Gates never offset each other."""

    name: str
    label: str
    status: Literal["PASSED", "FAILED", "MISSING"]
    path: str
    reason: str
    gate_id: Optional[str] = None


class ResearchCandidateConcentrationCell(_Block):
    cell: str
    net_pnl: float
    source_execution_ids: list[str] = Field(default_factory=list)


class ResearchCandidateConcentrationDiagnostics(_Block):
    max_symbol_share: Optional[float] = None
    max_interval_share: Optional[float] = None
    contributing_symbols: Optional[int] = Field(default=None, ge=0)
    contributing_intervals: Optional[int] = Field(default=None, ge=0)


class ResearchCandidateConcentrationUnits(_Block):
    net_result: str
    share: Literal["fraction"]


if TYPE_CHECKING:
    ConcentrationLimit = float
else:
    ConcentrationLimit = Literal.__getitem__(0.7)


class ResearchCandidateConcentrationEvidence(_Block):
    """Ticket 134 positive regime-cell net-result concentration gate."""

    gate_id: str
    scope: Literal["development_rolling_primary_test_folds"]
    metric: Literal["positive_regime_cell_net_pnl_share"]
    units: ResearchCandidateConcentrationUnits
    numerator: Optional[float] = None
    denominator: Optional[float] = None
    share: Optional[float] = None
    accepted_limit: ConcentrationLimit
    status: Literal["PASSED", "FAILED", "INSUFFICIENT_POSITIVE_RESULT"]
    passed: bool
    source_execution_ids: list[str] = Field(default_factory=list)
    positive_cell_results: list[ResearchCandidateConcentrationCell] = Field(
        default_factory=list
    )
    reason: str
    diagnostics: ResearchCandidateConcentrationDiagnostics = Field(
        default_factory=ResearchCandidateConcentrationDiagnostics
    )


class ResearchEvidenceAuditRecord(_Block):
    """Navigable projection of one exact summary's sealed upstream record."""

    key: str
    label: str
    artifact_identity: Optional[str] = None
    artifact_path: str
    upstream_identities: dict[str, Optional[str]] = Field(default_factory=dict)
    evidence_kind: Optional[str] = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    dimensions: dict[str, Any] = Field(default_factory=dict)
    summary: dict[str, Any] = Field(default_factory=dict)
    freshness: Literal["current", "stale", "unknown"] = "unknown"
    computation_status: Literal["computed", "unverified", "failed"]
    gates: list[ResearchCandidateGate] = Field(default_factory=list)
    failure_reasons: list[str] = Field(default_factory=list)


class PanelRobustnessCalendarSymbolReadiness(_Block):
    """One symbol's metadata-only coverage decision for a candidate calendar."""

    symbol: str
    dataset_id: Optional[str] = None
    status: Literal["covered", "insufficient_coverage", "unavailable"]
    analysis_ranges: list[dict[str, str]] = Field(default_factory=list)
    failure_reasons: list[str] = Field(default_factory=list)


class PanelRobustnessCalendarReadiness(_Block):
    """Archive-derived Ticket 17 calendar readiness without holdout values."""

    status: Literal["ready", "blocked"]
    calendar_identity: str
    calendar_start: Optional[datetime] = None
    calendar_end_exclusive: Optional[datetime] = None
    development_start: Optional[datetime] = None
    development_end_exclusive: Optional[datetime] = None
    locked_holdout_start: Optional[datetime] = None
    locked_holdout_end_exclusive: Optional[datetime] = None
    development_months: int = Field(ge=1)
    locked_holdout_months: int = Field(ge=1)
    training_months: int = Field(ge=1)
    rolling_test_folds: int = Field(ge=1)
    test_months: int = Field(ge=1)
    required_panel_members: int = Field(ge=1)
    canonical_panel_symbols: list[str] = Field(default_factory=list)
    proposed_symbol: str
    eligible_symbols: list[str] = Field(default_factory=list)
    search_range_start: datetime
    search_range_end_exclusive: datetime
    search_range_in_development: bool
    symbols: list[PanelRobustnessCalendarSymbolReadiness] = Field(
        default_factory=list
    )
    locked_holdout_status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    holdout_values_exposed: Literal[False] = False
    reason: str


class ResearchCandidateRobustnessEvidence(_Block):
    """Ticket 17 robustness evidence bound to one exact Search candidate."""

    status: ResearchCandidateRobustnessStatus
    reason: str
    freshness: Literal["current", "stale", "unknown"] = "unknown"
    qualification_track: Optional[
        Literal["symbol_specific", "cross_symbol_generalization"]
    ] = None
    qualification_policy_id: Optional[str] = None
    failure_reasons: list[str] = Field(default_factory=list)
    job_id: Optional[str] = None
    job_status: Optional[str] = None
    progress: Optional[int] = Field(default=None, ge=0, le=100)
    phase: Optional[str] = None
    error: Optional[str] = None
    submitted_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    cache_hit: bool = False
    computed: Optional[bool] = None
    provenance_kind: Optional[str] = None
    required_sections: list[str] = Field(default_factory=list)
    unverified_sections: list[str] = Field(default_factory=list)
    populated_cells: Optional[int] = Field(default=None, ge=0)
    total_cells: Optional[int] = Field(default=None, ge=0)
    coverage_complete: Optional[bool] = None
    calendar_coverage_complete: Optional[bool] = None
    evidence_scope: dict[str, Any] = Field(default_factory=dict)
    regime_coverage: dict[str, Any] = Field(default_factory=dict)
    diagnostic_whole_development_replay: dict[str, Any] = Field(default_factory=dict)
    regime_cells: list[dict[str, Any]] = Field(default_factory=list)
    adaptation_states: list[dict[str, Any]] = Field(default_factory=list)
    walk_forward: Optional[dict[str, Any]] = None
    methodology: dict[str, Any] = Field(default_factory=dict)
    attribution: dict[str, Any] = Field(default_factory=dict)
    gates: list[ResearchCandidateGate] = Field(default_factory=list)
    gate_outcome: Optional[Literal["PASSED", "FAILED", "NOT_EVALUATED"]] = None
    concentration: Optional[ResearchCandidateConcentrationEvidence] = None
    stress: dict[str, Any] = Field(default_factory=dict)
    invariants: dict[str, Any] = Field(default_factory=dict)
    panel_symbols: list[dict[str, Any]] = Field(default_factory=list)
    identities: dict[str, Optional[str]] = Field(default_factory=dict)
    audit_records: list[ResearchEvidenceAuditRecord] = Field(default_factory=list)


class ResearchCandidateEvidence(_Block):
    """Composed Results evidence for one selected Search candidate."""

    result_id: str
    project_id: str
    job_id: str
    candidate_ordinal: int = Field(ge=0)
    binding_status: Literal["bound", "unavailable"]
    binding_reason: str
    binding: Optional[PanelRobustnessCandidateBinding] = None
    panel_cache_key: Optional[str] = None
    calendar_readiness: Optional[PanelRobustnessCalendarReadiness] = None
    robustness: ResearchCandidateRobustnessEvidence


class ResearchCandidateDecisionReference(_Block):
    job_id: str
    candidate_ordinal: int = Field(ge=0)
    result_id: str


class ResearchCandidateDecisionGate(_Block):
    id: str
    label: str
    state: Literal["passed", "failed", "unavailable"]
    reason: str


class ResearchCandidateDecisionAlternative(_Block):
    candidate: ResearchCandidateDecisionReference
    eligibility: Literal["eligible", "rejected"]
    reasons: list[str]


class ResearchCandidateDsrEvidence(_Block):
    status: Literal["EVALUATED", "NOT_EVALUATED"] = "NOT_EVALUATED"
    eligible: bool = False
    dsr_probability: Optional[float] = Field(default=None, ge=0, le=1)
    threshold: Optional[float] = Field(default=None, ge=0, le=1)
    nonduplicated_trial_count: int = Field(default=0, ge=0)
    family_trial_count: int = Field(default=0, ge=0)
    exposure_snapshot_identity: Optional[str] = None
    semantics: str = ""
    blockers: list[str] = Field(default_factory=list)


class ResearchCandidateDecisionCandidate(ResearchCandidateDecisionAlternative):
    symbol: str
    configuration_identity: str
    eligibility_reasons: list[str]
    gates: list[ResearchCandidateDecisionGate]
    evidence_identities: dict[str, str]
    fixed_assumptions: list[dict[str, str]]
    practical_equivalence: Optional[dict[str, str]] = None
    plateau: Optional[dict[str, str]] = None
    dsr: ResearchCandidateDsrEvidence = Field(default_factory=ResearchCandidateDsrEvidence)


class ResearchCandidateSelectionRecord(_Block):
    id: str
    candidate: ResearchCandidateDecisionReference
    rationale: str
    recorded_at: AwareDatetime
    qualification_track: Optional[
        Literal["symbol_specific", "cross_symbol_generalization"]
    ] = None
    qualification_policy_id: Optional[str] = None
    ranking_policy_identity: str
    evidence_identities: dict[str, str]
    alternatives: list[ResearchCandidateDecisionAlternative]


class ResearchCandidateHandoffManifest(_Block):
    id: str
    content_identity: str
    prepared_at: AwareDatetime
    selection_id: str
    immutable: Literal[True] = True


class ResearchCandidateHandoffState(_Block):
    eligible: bool
    blocking_reasons: list[str]
    manifest: Optional[ResearchCandidateHandoffManifest] = None


class ResearchCandidateDecisionView(_Block):
    project_id: str
    project_revision: int = Field(ge=1)
    search_family_identity: str
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific"
    qualification_policy_id: str = QUALIFICATION_POLICY_ID
    ranking_policy: dict[str, str]
    evidence_identities: dict[str, str]
    candidates: list[ResearchCandidateDecisionCandidate]
    selection: Optional[ResearchCandidateSelectionRecord] = None
    handoff: ResearchCandidateHandoffState


class ResearchCandidateDecisionRequest(_Block):
    expected_revision: int = Field(ge=1)
    candidate: ResearchCandidateDecisionReference
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific"
    qualification_policy_id: Literal[
        "candidate-qualification-policy/v1"
    ] = QUALIFICATION_POLICY_ID
    rationale: str = Field(min_length=1, max_length=4000)


class ResearchCandidateHandoffRequest(_Block):
    expected_revision: int = Field(ge=1)
    selection_id: str


class ResearchGridTradeSectionResponse(_Block):
    """The typed Ticket 58 section envelope; the payload is never an untyped dict."""

    result_id: str
    project_id: str
    job_id: str
    candidate_ordinal: Optional[int] = Field(default=None, ge=0)
    section: Literal["grid_and_trades"]
    artifact_id: Optional[str] = None
    artifact_digest: Optional[str] = None
    artifact_byte_length: Optional[int] = Field(default=None, ge=0)
    payload: GridTradeSectionPayload


ResearchResultSectionAnyResponse = Annotated[
    Union[ResearchGridTradeSectionResponse, ResearchResultSectionResponse],
    Field(discriminator="section"),
]


class ExperimentsJobRequest(_Block):
    """A durable local Experiments run command owned by the backend."""

    run_kind: Literal["synthetic", "manifested", "production_archive"]
    synthetic: Optional[RunBacktestBody] = None
    manifested: Optional[ManifestedBacktestBody] = None
    production_archive: Optional[ProductionArchiveBacktestBody] = None

    @model_validator(mode="after")
    def exactly_one_matching_payload(self) -> ExperimentsJobRequest:
        payloads = {
            "synthetic": self.synthetic,
            "manifested": self.manifested,
            "production_archive": self.production_archive,
        }
        selected = payloads[self.run_kind]
        if selected is None:
            raise ValueError(f"{self.run_kind} payload is required")
        if any(
            payload is not None
            for kind, payload in payloads.items()
            if kind != self.run_kind
        ):
            raise ValueError("only the payload matching run_kind may be provided")
        return self


class ExperimentsJobIdentity(_Block):
    code: str
    run_kind: Literal["synthetic", "manifested", "production_archive"]
    configuration: str
    options: str
    dataset: str
    request: str
    cache_key: str


class ExperimentsPerformanceBudget(_Block):
    requested_candles: int = Field(ge=0)
    requested_range_days: float = Field(ge=0)


class ExperimentsJob(_Block):
    id: str
    status: Literal[
        "QUEUED", "RUNNING", "RESUMABLE", "COMPLETED", "CANCELLED", "FAILED"
    ]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    elapsed_seconds: int = Field(default=0, ge=0)
    progress: int = Field(ge=0, le=100)
    phase: str
    checkpoint: Optional[str] = None
    worker_history: list[dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None
    run_kind: Literal["synthetic", "manifested", "production_archive"]
    request: ExperimentsJobRequest
    identity: ExperimentsJobIdentity
    performance_budget: ExperimentsPerformanceBudget
    cache_hit: bool = False
    cached_from_job_id: Optional[str] = None
    result: Optional[StudioBacktestRun] = None
    capacity: Optional[StudioJobCapacity] = None


class PanelRobustnessFoldSelectionContract(_Block):
    """Immutable, pre-outcome candidate pool for Ticket 113 fold selection."""

    # ``schema`` is also a Pydantic BaseModel method, so keep the Python field
    # name distinct while preserving its public JSON/OpenAPI name.
    model_config = ConfigDict(
        extra="ignore", populate_by_name=True, serialize_by_alias=True
    )
    schema_version: Literal["ticket113-fold-selection-contract/v1"] = Field(
        default="ticket113-fold-selection-contract/v1", alias="schema"
    )
    search_family_identity: str = Field(min_length=1)
    search_request_identity: str = Field(min_length=1)
    search_dataset_identity: str = Field(min_length=1)
    search_range_identity: str = Field(min_length=1)
    search_range_start: datetime
    search_range_end_exclusive: datetime
    parameter_space: dict[str, list[Any]]
    parameter_space_identity: str = Field(min_length=1)
    candidate_configurations: list[dict[str, Any]]
    candidate_configurations_identity: str = Field(min_length=1)
    candidate_configuration_identity: str = Field(min_length=1)
    selection_policy: dict[str, Any]
    selection_policy_identity: str = Field(min_length=1)
    candidate_pool_source: Literal[
        "normalized_search_parameter_space/v1", "frozen_configuration/v1"
    ] = "normalized_search_parameter_space/v1"
    candidate_pool_result_independent: bool = True

    @model_validator(mode="after")
    def range_is_valid(self) -> "PanelRobustnessFoldSelectionContract":
        if self.search_range_end_exclusive <= self.search_range_start:
            raise ValueError("Search range must be a non-empty half-open interval")
        if self.candidate_pool_result_independent and len(self.candidate_configurations) < 2:
            raise ValueError("fold-local selection requires at least two candidates")
        return self


class PanelRobustnessCandidateBinding(_Block):
    """Backend-assigned attribution of one Ticket 17 job to one exact Search trial.

    Only the Results backend may set this block. It is part of the job request
    identity, so a job can be reused only for the same candidate, execution,
    dataset/range, and producer identities.
    """

    project_id: str = Field(min_length=1)
    job_id: str = Field(min_length=1)
    candidate_ordinal: int = Field(ge=0)
    result_id: str = Field(min_length=1)
    candidate_configuration_identity: str = Field(min_length=1)
    engine_configuration_identity: str = Field(min_length=1)
    panel_execution_identity: str = Field(min_length=1)
    calendar_identity: str = Field(min_length=1)
    dataset_identity: str = Field(min_length=1)
    range_identity: str = Field(min_length=1)
    producer_identity: str = Field(min_length=1)
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific"
    qualification_policy_id: Literal[
        "candidate-qualification-policy/v1"
    ] = QUALIFICATION_POLICY_ID
    # Optional only for old durable requests. New candidate-bound jobs require
    # this block before they can qualify as independent fold-local evidence.
    fold_selection: Optional[PanelRobustnessFoldSelectionContract] = None


class PanelRobustnessJobRequest(_Block):
    """Backend-owned durable Ticket 17 production evidence command."""

    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific"
    qualification_policy_id: Literal[
        "candidate-qualification-policy/v1"
    ] = QUALIFICATION_POLICY_ID
    base: BacktestRequest = Field(default_factory=BacktestRequest)
    dataset_id: str = Field(min_length=1)
    start: datetime
    end: datetime
    analysis_interval: Literal["1d"] = "1d"
    candidate_binding: Optional[PanelRobustnessCandidateBinding] = None

    @model_validator(mode="after")
    def end_after_start(self) -> "PanelRobustnessJobRequest":
        if self.end <= self.start:
            raise ValueError(
                f"end ({self.end.isoformat()}) must be strictly after "
                f"start ({self.start.isoformat()})"
            )
        return self


class PanelRobustnessJobIdentity(_Block):
    code: str
    configuration: str
    contract: str
    request: str
    proposed_dataset: str
    cache_key: str


class PanelRobustnessJob(_Block):
    id: str
    status: Literal[
        "QUEUED", "RUNNING", "RESUMABLE", "COMPLETED", "CANCELLED", "FAILED"
    ]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    elapsed_seconds: int = Field(default=0, ge=0)
    progress: int = Field(ge=0, le=100)
    phase: str
    checkpoint: Optional[str] = None
    worker_history: list[dict[str, Any]] = Field(default_factory=list)
    attempt_count: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=3, ge=1)
    error: Optional[str] = None
    request: PanelRobustnessJobRequest
    identity: PanelRobustnessJobIdentity
    cache_hit: bool = False
    cached_from_job_id: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    capacity: Optional[StudioJobCapacity] = None

    @model_validator(mode="before")
    @classmethod
    def _default_legacy_attempt_budget(cls, value: Any) -> Any:
        """Treat a legacy unfinished panel job as having spent one attempt."""
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        if "attempt_count" not in payload:
            payload["attempt_count"] = (
                0 if payload.get("status") == "QUEUED" else 1
            )
        payload.setdefault("max_attempts", 3)
        return payload


class Ticket16CandidateEvidenceRequest(_Block):
    """Exact project and Search candidate binding for standalone Ticket 16."""

    project_id: str = Field(min_length=1)
    search_job_id: str = Field(min_length=1)
    candidate_ordinal: int = Field(ge=0)
    result_id: str = Field(min_length=1)
    selection_id: str = Field(min_length=1)
    search_family_identity: str = Field(min_length=1)
    candidate_configuration_identity: str = Field(min_length=1)
    engine_configuration_identity: str = Field(min_length=1)
    source_dataset_identity: str = Field(min_length=1)
    source_range_identity: str = Field(min_length=1)


class Ticket16CandidateEvidenceIdentity(_Block):
    project_id: str
    search_job_id: str
    candidate_ordinal: int
    result_id: str
    selection_id: str
    search_family_identity: str
    candidate_configuration_identity: str
    engine_configuration_identity: str
    source_dataset_identity: str
    source_range_identity: str
    request_digest: str
    cache_key: str


class Ticket16CandidateEvidenceJob(_Block):
    """Durable lifecycle for producing one exact candidate's Ticket 16 evidence."""

    id: str
    status: Literal["QUEUED", "RUNNING", "RESUMABLE", "COMPLETED", "FAILED", "CANCELLED"]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    elapsed_seconds: int = Field(default=0, ge=0)
    progress: int = Field(default=0, ge=0, le=100)
    phase: str = "queued"
    checkpoint: Optional[str] = None
    error: Optional[str] = None
    cancellation_requested: bool = False
    request: Ticket16CandidateEvidenceRequest
    identity: Ticket16CandidateEvidenceIdentity
    artifact_id: Optional[str] = None
    capacity: Optional[StudioJobCapacity] = None

    @model_validator(mode="after")
    def request_matches_identity(self) -> "Ticket16CandidateEvidenceJob":
        for field_name in (
            "project_id",
            "search_job_id",
            "candidate_ordinal",
            "result_id",
            "selection_id",
            "search_family_identity",
            "candidate_configuration_identity",
            "engine_configuration_identity",
            "source_dataset_identity",
            "source_range_identity",
        ):
            if getattr(self.request, field_name) != getattr(self.identity, field_name):
                raise ValueError(f"request and identity disagree on {field_name}")
        return self


class ArchiveSyncJob(_Block):
    """A durable archive acquisition job independent of the browser page."""

    id: str
    status: Literal[
        "QUEUED", "RUNNING", "CANCELLING", "CANCELLED", "COMPLETED", "FAILED"
    ]
    scope: Literal["all", "symbol"]
    symbol: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    total_partitions: int = Field(ge=0)
    completed_partitions: int = Field(ge=0)
    failed_partitions: int = Field(ge=0)
    progress: int = Field(ge=0, le=100)
    phase: str
    error: Optional[str] = None
    capacity: Optional[StudioJobCapacity] = None


class GridLabActionOption(_Block):
    """One entry in the backend-owned canonical action vocabulary.

    Mirrors ``gridlab.config.regime.ACTION_OPTIONS`` exactly: stable key,
    deterministic display order (list order), operator-facing label and
    description, and a consequence category. The browser renders action
    checkboxes from this list instead of hardcoding its own token set/order.
    """

    key: str
    label: str
    description: str
    category: Literal["hold_preserve", "exposure_increase", "exposure_reduction"]


class StudioConfiguration(_Block):
    default_spec: BacktestRequest
    adaptation_modes: list[Literal["fixed", "legacy_price_drift", "regime_aware"]]
    spacing: list[Literal["geometric", "arithmetic"]]
    data_regimes: list[Literal["range", "trend", "random"]]
    regime_defaults: RegimeConfigurationPresentation
    action_options: list[GridLabActionOption] = Field(default_factory=list)


class CanonicalAdaptiveRequest(_Block):
    symbol: str = Field(
        default="BTCEUR", min_length=4, max_length=20, pattern=r"^[A-Z0-9]+EUR$"
    )
    decision_time: AwareDatetime
    trend: StrictStr = Field(default="0.0000", pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")
    volatility: StrictStr = Field(default="0.0100", pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    reference_price: StrictStr = Field(
        default="100.00", pattern=r"^[0-9]+(?:\.[0-9]+)?$"
    )
    activation_price: StrictStr = Field(
        default="100.00", pattern=r"^[0-9]+(?:\.[0-9]+)?$"
    )
    event_time: Optional[AwareDatetime] = None
    observed_count: int = Field(default=24, ge=0, le=100_000)
    sequence_end: int = Field(default=24, ge=0, le=100_000)
    spacing: Literal["GEOMETRIC", "ARITHMETIC"] = "GEOMETRIC"
    venue_environment: Literal["production", "testnet"] = "production"
    tick_size: StrictStr = Field(default="0.01", pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    step_size: StrictStr = Field(default="0.00001", pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    minimum_price: StrictStr = Field(default="0.01", pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    maximum_price: Optional[StrictStr] = Field(
        default=None, pattern=r"^[0-9]+(?:\.[0-9]+)?$"
    )
    minimum_quantity: StrictStr = Field(
        default="0.00010", pattern=r"^[0-9]+(?:\.[0-9]+)?$"
    )
    maximum_quantity: Optional[StrictStr] = Field(
        default=None, pattern=r"^[0-9]+(?:\.[0-9]+)?$"
    )
    minimum_notional: StrictStr = Field(
        default="5.00", pattern=r"^[0-9]+(?:\.[0-9]+)?$"
    )
    maximum_notional: Optional[StrictStr] = Field(
        default=None, pattern=r"^[0-9]+(?:\.[0-9]+)?$"
    )
    max_open_orders: Optional[int] = Field(default=None, ge=1, le=10_000)
    foreign_open_orders: int = Field(default=0, ge=0, le=10_000)
    symbol_status: Literal[
        "TRADING", "SUSPENDED", "MAINTENANCE", "DELISTING", "UNKNOWN"
    ] = "TRADING"
    spot_trading_allowed: bool = True
    limit_maker_supported: bool = True
    contradictory_rules: bool = False
    bootstrap_complete: bool = False
    bootstrap_confirmed_base: StrictStr = Field(
        default="0", pattern=r"^[0-9]+(?:\.[0-9]+)?$"
    )
    bootstrap_evidence_id: Optional[str] = None
    complete: bool = True
    evidence_quality: Literal[
        "ADMITTED",
        "INCOMPLETE",
        "STALE",
        "GAPPED",
        "CONTRADICTORY",
        "AMBIGUOUS",
    ] = "ADMITTED"


class ExactValuePresentation(_Block):
    kind: str
    value: str


class CanonicalConfigurationPresentation(_Block):
    schema_version: str
    configuration_id: str
    policy_id: str
    symbol: str
    base_asset: str
    quote_asset: str
    rung_count: int
    spacing: Literal["ARITHMETIC", "GEOMETRIC"]
    execution_policy_id: str
    risk_profile_id: str
    operator_inputs: dict[str, ExactValuePresentation]


class CanonicalObservationPresentation(_Block):
    schema_version: str
    observation_id: str
    event_id: str
    source_system: str
    source_stream: str
    event_time: datetime
    decision_time: datetime
    complete: bool
    quality: str
    confirmation_ids: list[str]
    prior_decision_id: Optional[str]
    trend: ExactValuePresentation
    volatility: ExactValuePresentation
    reference_price: ExactValuePresentation


class CanonicalDecisionPresentation(_Block):
    decision_id: str
    adaptation_state: Literal[
        "RANGE_NORMAL",
        "RANGE_HIGH_VOLATILITY",
        "TREND_UP",
        "TREND_DOWN",
        "UNCERTAIN",
    ]
    intent: Literal["SYMMETRIC", "WIDEN", "SHIFT_UP", "REDUCE_ONLY", "FROZEN"]
    reason: str
    permits_exposure_increasing_buy: bool
    requested_bound_shift: Optional[ExactValuePresentation]


class CanonicalRungPresentation(_Block):
    index: int
    price: ExactValuePresentation
    role: Literal["BUY", "SELL", "INACTIVE"]


class CanonicalObligationPresentation(_Block):
    rung_index: int
    role: Literal["BUY", "SELL"]
    fixed_quote_principal: ExactValuePresentation
    base_quantity: Optional[ExactValuePresentation]


class CanonicalAllocationPresentation(_Block):
    quote_allocation: ExactValuePresentation
    base_allocation: ExactValuePresentation
    fee_reserve: ExactValuePresentation


class CanonicalDerivedPlanPresentation(_Block):
    schema_version: str
    epoch_id: str
    predecessor_epoch_id: Optional[str]
    derivation_causation_id: str
    derivation_semantics: str
    venue_rule_evidence_id: str
    lower: ExactValuePresentation
    upper: ExactValuePresentation
    reference_price: ExactValuePresentation
    activation_price: ExactValuePresentation
    unquantized_rungs: list[ExactValuePresentation]
    quantized_rungs: list[CanonicalRungPresentation]
    obligations: list[CanonicalObligationPresentation]
    allocation_assumptions: CanonicalAllocationPresentation
    maximum_planned_inventory: Optional[ExactValuePresentation]
    bootstrap_obligation: Optional["CanonicalBootstrapObligationPresentation"]


class CanonicalBootstrapObligationPresentation(_Block):
    net_base_required: ExactValuePresentation
    gross_base_required: ExactValuePresentation
    fee_base_coverage: ExactValuePresentation


class CanonicalActivationGatePresentation(_Block):
    name: str
    outcome: Literal["PASSED", "FAILED", "BLOCKED"]
    reason: str


class CanonicalBootstrapEvidencePresentation(_Block):
    complete: bool
    net_base_confirmed: ExactValuePresentation
    evidence_id: Optional[str]


class CanonicalAdmissionContextPresentation(_Block):
    still_effective_quote_commitment: ExactValuePresentation
    still_effective_inventory_commitment: ExactValuePresentation
    still_effective_order_count: int


class CanonicalAdmissionAssessmentPresentation(_Block):
    capital_envelope: ExactValuePresentation
    still_effective_quote_commitment: ExactValuePresentation
    proposed_quote_commitment: ExactValuePresentation
    bootstrap_quote_commitment: ExactValuePresentation
    total_quote_commitment: ExactValuePresentation
    fee_reserve: ExactValuePresentation
    still_effective_inventory_commitment: ExactValuePresentation
    additional_bootstrap_inventory: ExactValuePresentation
    maximum_planned_inventory: ExactValuePresentation
    total_worst_case_inventory: ExactValuePresentation
    still_effective_order_count: int
    proposed_order_count: int
    total_order_count: int
    venue_order_capacity: Optional[int]
    foreign_open_orders: int


class CanonicalAdjacentCyclePresentation(_Block):
    buy_rung_index: int
    sell_rung_index: int
    buy_price: ExactValuePresentation
    sell_price: ExactValuePresentation
    cycle_quantity: ExactValuePresentation
    net_margin: ExactValuePresentation
    positive: bool
    reason: str


class CanonicalPrincipalFeasibilityPointPresentation(_Block):
    principal: ExactValuePresentation
    feasible: bool
    reasons: list[str]


class CanonicalPrincipalFeasibilityPresentation(_Block):
    schema_version: str
    points: list[CanonicalPrincipalFeasibilityPointPresentation]


class CanonicalPostOnlyRetryPolicyPresentation(_Block):
    schema_version: str
    order_type: Literal["LIMIT_MAKER"]
    max_attempts: int
    retry_delays: list[ExactValuePresentation]
    max_price_displacement_ratio: ExactValuePresentation
    max_adjacent_gap_fraction: ExactValuePresentation
    exhaustion_posture: Literal["REDUCE_ONLY"]


class CanonicalRuleFeeContractPresentation(_Block):
    schema_version: str
    contract_id: str
    venue_rule_evidence_id: str
    maker_fee: ExactValuePresentation
    taker_fee: ExactValuePresentation


class CanonicalInitialActivationPresentation(_Block):
    schema_version: str
    lifecycle: Literal["REJECTED", "BOOTSTRAPPING", "ACTIVE"]
    replay_fingerprint: str
    ladder_placement_allowed: bool
    activation_pending: bool
    automatically_armed: bool
    derived_width: Optional[ExactValuePresentation]
    gates: list[CanonicalActivationGatePresentation]
    bootstrap_evidence: CanonicalBootstrapEvidencePresentation
    admission_context: CanonicalAdmissionContextPresentation
    admission_assessment: Optional[CanonicalAdmissionAssessmentPresentation]
    adjacent_cycle_economics: list[CanonicalAdjacentCyclePresentation]
    principal_feasibility: CanonicalPrincipalFeasibilityPresentation
    post_only_retry_policy: CanonicalPostOnlyRetryPolicyPresentation
    rule_fee_contract: CanonicalRuleFeeContractPresentation


class LegacyComparisonPresentation(_Block):
    bounded_bars: int
    legacy_adaptive: bool
    legacy_spacing: str
    effective_atr_multiplier: str
    cancelled_orders: int
    semantic_differences: list[str]


class CanonicalAdaptivePresentation(_Block):
    configuration: CanonicalConfigurationPresentation
    observation: CanonicalObservationPresentation
    decision: CanonicalDecisionPresentation
    activation: CanonicalInitialActivationPresentation
    derived_plan: Optional[CanonicalDerivedPlanPresentation]
    legacy_comparison: LegacyComparisonPresentation


class SafetyCapitalPresentation(_Block):
    allocation_fingerprint: str
    epoch_id: str
    capital_envelope: ExactValuePresentation
    committed_principal: ExactValuePresentation
    fee_reserve: ExactValuePresentation
    maximum_planned_inventory: ExactValuePresentation


class SafetyLifecyclePresentation(_Block):
    grid_lifecycle: str
    adaptation_state: Literal[
        "RANGE_NORMAL",
        "RANGE_HIGH_VOLATILITY",
        "TREND_UP",
        "TREND_DOWN",
        "UNCERTAIN",
    ]
    epoch_transition_state: str
    runtime_lifecycle: str
    reconciliation_state: str


class SafetyFactPresentation(_Block):
    posture: Literal[
        "NORMAL", "REDUCE_ONLY", "TERMINAL_LIQUIDATION", "FROZEN", "CLOSED"
    ]
    reason_codes: list[str]
    loss_warning: bool
    daily_loss_latched: bool
    run_drawdown_latched: bool
    global_stop_latched: bool
    allowed_command_classes: list[
        Literal[
            "EXPOSURE_INCREASING",
            "INVENTORY_REDUCING",
            "PLACEMENT",
            "REPLACEMENT",
            "CANCELLATION",
            "RECONCILIATION",
            "EVIDENCE_GATHERING",
        ]
    ]
    placement_allowed: bool
    replacement_allowed: bool
    downward_bound_shift_allowed: bool
    fixed_quote_sizing_increase_allowed: bool
    clock_offset: ExactValuePresentation
    scheduling_delay: ExactValuePresentation
    round_trip_latency: ExactValuePresentation


class SafetyFreshnessPresentation(_Block):
    evidence_class: Literal[
        "VALUATION", "STRATEGY_INPUT", "PRIVATE_STREAM", "CONTROL_PATH", "CLOCK"
    ]
    condition: Literal[
        "HEALTHY",
        "MISSING",
        "STALE",
        "GAPPED",
        "DISCONNECTED",
        "UNAVAILABLE",
        "REJECTED",
    ]
    observed_at: Optional[datetime]
    evidence_id: str


class SafetyVenuePresentation(_Block):
    condition: Literal["TRADING", "SUSPENDED", "MAINTENANCE", "DELISTING"]
    evidence_id: str
    source: str
    wind_down_deadline: Optional[datetime]


class SafetyPosturePresentation(_Block):
    schema_version: Literal["safety-posture-presentation/v1"]
    decision_time: datetime
    fingerprint: str
    capital: SafetyCapitalPresentation
    lifecycle: SafetyLifecyclePresentation
    safety: SafetyFactPresentation
    freshness: list[SafetyFreshnessPresentation]
    venue: SafetyVenuePresentation


class OperatorProjectionPresentation(_Block):
    active_epoch_id: str
    proposed_epoch_id: Optional[str]
    transition_state: str
    posture: Literal[
        "NORMAL", "REDUCE_ONLY", "TERMINAL_LIQUIDATION", "FROZEN", "CLOSED"
    ]


class AuthoritativeInventoryBasisPresentation(_Block):
    basis_id: str
    source: str
    base_asset: str
    quantity: ExactValuePresentation
    authoritative: bool
    reconciled_at: Optional[datetime]


class OperatorPreviewGatePresentation(_Block):
    name: str
    outcome: Literal["PASSED", "FAILED"]
    reason: str


class OperatorCommandPreviewPresentation(_Block):
    action: Literal["PAUSE", "RESUME", "OPERATOR_STOP", "EMERGENCY_STOP"]
    availability: Literal["IMMEDIATE", "PREVIEW_REQUIRED", "BLOCKED", "LATCHED"]
    confirmation_required: bool
    environment_bound: bool
    idempotent: bool
    preempts_pending_activation: bool
    blocks_new_epoch_placement: bool
    admission_order_preserved: bool
    active_epoch_id: str
    proposed_epoch_id: Optional[str]
    transition_state: str
    posture: Literal[
        "NORMAL", "REDUCE_ONLY", "TERMINAL_LIQUIDATION", "FROZEN", "CLOSED"
    ]
    inventory_basis_id: str
    cancel_obligation_ids: list[str]
    retained_obligation_ids: list[str]
    late_fill_ids: list[str]
    gates: list[OperatorPreviewGatePresentation]
    reason_codes: list[str]
    available_dispositions: list[Literal["RETAIN_HOLDING", "DISPOSE"]]
    selected_disposition: Optional[Literal["RETAIN_HOLDING", "DISPOSE"]]


class TerminalDisposalWavePresentation(_Block):
    wave: int
    order_type: Literal["IOC"]
    quantity_limit: ExactValuePresentation
    notional_limit: ExactValuePresentation
    max_depth_age: ExactValuePresentation
    price_band_bps: ExactValuePresentation
    attempt_limit: int
    elapsed_time_limit: ExactValuePresentation
    outcome: Literal[
        "PARTIAL", "REJECTED", "UNKNOWN", "EXHAUSTED", "RESIDUAL_RETAINED", "COMPLETED"
    ]
    reconciled_before_next_wave: bool
    authoritative_inventory_after_wave: ExactValuePresentation


class TerminalGoldenReplayPresentation(_Block):
    case_name: Literal[
        "GAP_THROUGH",
        "PARTIAL_DISPOSAL",
        "REJECTION",
        "UNKNOWN_OUTCOME",
        "ATTEMPT_EXHAUSTION",
        "RESIDUAL_HOLDINGS",
    ]
    outcome: str
    replay_fingerprint: str


class TerminalDisposalPresentation(_Block):
    trigger: Literal["NONE", "OPERATOR_EMERGENCY", "TERMINAL_LOSS"]
    state: Literal[
        "NONE",
        "AWAITING_AUTHORITATIVE_INVENTORY",
        "DISPOSING",
        "DISPOSED",
        "RETAINED",
    ]
    global_stop_latched: bool
    operator_emergency_latched: bool
    automatic_liquidation: bool
    preempts_pending_activation: bool
    admission_order_preserved: bool
    active_epoch_id: str
    proposed_epoch_id: Optional[str]
    transition_state: str
    posture: Literal[
        "NORMAL", "REDUCE_ONLY", "TERMINAL_LIQUIDATION", "FROZEN", "CLOSED"
    ]
    inventory_basis_id: str
    waves: list[TerminalDisposalWavePresentation]
    golden_replay_cases: list[TerminalGoldenReplayPresentation]


class OperatorControlsPresentation(_Block):
    schema_version: Literal["operator-controls-presentation/v1"]
    decision_time: datetime
    fingerprint: str
    projection: OperatorProjectionPresentation
    inventory_basis: AuthoritativeInventoryBasisPresentation
    pause: OperatorCommandPreviewPresentation
    resume: OperatorCommandPreviewPresentation
    operator_stop: OperatorCommandPreviewPresentation
    emergency_stop: OperatorCommandPreviewPresentation
    terminal: TerminalDisposalPresentation


class EpochTransitionEvidencePresentation(_Block):
    observation_id: str
    decision_id: str
    adaptation_state: Literal[
        "RANGE_NORMAL",
        "RANGE_HIGH_VOLATILITY",
        "TREND_UP",
        "TREND_DOWN",
        "UNCERTAIN",
    ]
    intent: Literal["SYMMETRIC", "WIDEN", "SHIFT_UP", "REDUCE_ONLY", "FROZEN"]
    reason: str


class EpochTransitionGatePresentation(_Block):
    name: str
    outcome: Literal["PASSED", "FAILED", "NOT_APPLICABLE"]
    reason: str


class EpochTransitionProgressPresentation(_Block):
    phase: Literal[
        "CHANGE_CONFIRMED",
        "TRANSITION_REQUESTED",
        "OLD_EXPOSURE_BLOCKED",
        "CANCELLING",
        "RECONCILING",
        "DERIVING",
        "VALIDATING",
        "BOOTSTRAPPING",
        "ACTIVATING",
        "ACTIVE",
    ]
    status: Literal["PENDING", "CURRENT", "COMPLETED", "SKIPPED", "FAILED"]
    reason: str


class EpochTransitionPermissionsPresentation(_Block):
    placement_allowed: bool
    replacement_allowed: bool
    cancellation_allowed: bool
    reconciliation_allowed: bool
    inventory_reduction_allowed: bool


class EpochTransitionOrderPresentation(_Block):
    order_id: str
    epoch_id: str
    side: Literal["BUY", "SELL"]
    state: Literal["OPEN", "CANCEL_PENDING", "CANCELLED", "FILLED", "UNKNOWN"]
    exposure_increasing: bool
    inventory_reducing: bool
    terminal_proven: bool
    outcome_unknown: bool


class EpochTransitionLateFillPresentation(_Block):
    fill_id: str
    order_id: str
    original_epoch_id: str
    posting_epoch_id: str


class EpochTransitionAdmissionAssessmentPresentation(_Block):
    capital_envelope: ExactValuePresentation
    total_quote_commitment: ExactValuePresentation
    bootstrap_quote_commitment: ExactValuePresentation
    fee_reserve: ExactValuePresentation
    maximum_planned_inventory: ExactValuePresentation
    total_worst_case_inventory: ExactValuePresentation
    total_order_count: int
    venue_order_capacity: Optional[int]


class EpochTransitionActivationPresentation(_Block):
    lifecycle: Literal["REJECTED", "BOOTSTRAPPING", "ACTIVE"]
    replay_fingerprint: str
    ladder_placement_allowed: bool
    bootstrap_required: bool
    admission_context: CanonicalAdmissionContextPresentation
    admission_assessment: Optional[EpochTransitionAdmissionAssessmentPresentation]
    gates: list[CanonicalActivationGatePresentation]


class EpochTransitionPresentation(_Block):
    schema_version: Literal["epoch-transition-evaluation/v1"]
    decision_time: datetime
    fingerprint: str
    active_epoch_id: str
    proposed_epoch_id: Optional[str]
    phase: Literal[
        "ACTIVE",
        "CHANGE_CONFIRMED",
        "TRANSITION_REQUESTED",
        "OLD_EXPOSURE_BLOCKED",
        "CANCELLING",
        "RECONCILING",
        "DERIVING",
        "VALIDATING",
        "BOOTSTRAPPING",
        "ACTIVATING",
    ]
    posture: Literal[
        "NORMAL", "REDUCE_ONLY", "TERMINAL_LIQUIDATION", "FROZEN", "CLOSED"
    ]
    evidence: EpochTransitionEvidencePresentation
    refusal_reason: Optional[str]
    crash_safe: bool
    restart_boundaries: list[
        Literal[
            "CHANGE_CONFIRMED",
            "TRANSITION_REQUESTED",
            "OLD_EXPOSURE_BLOCKED",
            "CANCELLING",
            "RECONCILING",
            "DERIVING",
            "VALIDATING",
            "BOOTSTRAPPING",
            "ACTIVATING",
            "ACTIVE",
        ]
    ]
    gates: list[EpochTransitionGatePresentation]
    progress: list[EpochTransitionProgressPresentation]
    permissions: EpochTransitionPermissionsPresentation
    inventory_basis: AuthoritativeInventoryBasisPresentation
    old_orders: list[EpochTransitionOrderPresentation]
    late_fill_postings: list[EpochTransitionLateFillPresentation]
    replacement_activation: Optional[EpochTransitionActivationPresentation]


class BinanceDatasetRequest(_Block):
    catalog_id: Optional[str] = Field(
        default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )
    symbol: str = Field(min_length=5, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    interval: Literal["1m"] = "1m"
    start: datetime
    end: datetime


class ArchiveSourcePreview(_Block):
    date: str
    url: str
    checksum_url: str
    expected_sha256: str
    estimated_bytes: int


class AcquisitionLimitsPreview(_Block):
    max_days: int
    max_objects: int
    max_bytes: int


class BinanceDatasetPreview(_Block):
    preview_id: str
    venue: Literal["binance"]
    market: Literal["spot-production-archive"]
    symbol: str
    interval: Literal["1m"]
    start: datetime
    end: datetime
    estimated_bytes: int
    sources: list[ArchiveSourcePreview]
    limits: AcquisitionLimitsPreview
    catalog_identity: Optional[str] = None
    symbol_metadata: Optional[dict[str, Any]] = None


class CatalogSourceEvidence(_Block):
    environment: Literal["production", "testnet"]
    url: str
    server_time: datetime


class ArchiveCoverageEvidence(_Block):
    first_date: date
    last_date: date
    intervals: list[str]
    known_gap_dates: list[date]
    evidence_urls: list[str]


class LiquiditySelectionEvidence(_Block):
    observed_days: int
    observed_start_date: date
    observed_end_date: date
    observed_at: datetime
    kline_source_url: str
    kline_payload_sha256: str
    ticker_source_url: str
    ticker_payload_sha256: str
    median_daily_quote_volume: Decimal
    median_daily_trade_count: Decimal
    annualized_realized_volatility: Decimal
    current_spread_bps: Decimal
    current_trade_count: int


class EurCatalogSymbolEvidence(_Block):
    symbol: str
    base_asset: str
    quote_asset: Literal["EUR"]
    status: Literal["TRADING"]
    exchange_filters: dict[str, dict[str, Any]]
    coverage: ArchiveCoverageEvidence
    liquidity: LiquiditySelectionEvidence
    liquidity_rank: int


class BinanceEurResearchCatalog(_Block):
    catalog_id: str
    retrieved_at: datetime
    quote_asset: Literal["EUR"]
    filters: list[str]
    sources: list[CatalogSourceEvidence]
    symbols: list[EurCatalogSymbolEvidence]


class ProductionPanelSourceEvidence(_Block):
    kind: str
    url: str
    observed_at: datetime
    identity: str


class ArchiveSyncPlanEvidence(_Block):
    month: str
    source_kind: Literal["monthly_archive", "daily_archives_current_month"]
    reason: str
    coverage_start: datetime
    coverage_end: datetime
    expected_rows: int
    estimated_download_bytes: int
    estimated_storage_bytes: int
    missing_source_objects: int
    source_labels: list[str]


class ArchiveSyncPreviewSymbolEvidence(_Block):
    symbol: str
    dataset_id: str
    first_available_date: date
    last_available_date: date
    pending_partitions: int
    missing_source_objects: int
    estimated_download_bytes: int
    estimated_storage_bytes: int
    plans: list[ArchiveSyncPlanEvidence]


class ArchiveSyncPreviewEvidence(_Block):
    preview_id: str
    source_objects: int
    estimated_download_bytes: int
    estimated_storage_bytes: int
    pending_partitions: int
    verified_partitions: int
    symbols: list[ArchiveSyncPreviewSymbolEvidence]


class ProductionArchivePartitionEvidence(_Block):
    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    schema_version: str
    archive_id: str
    dataset_id: str
    symbol: str
    quote_asset: Literal["EUR"]
    interval: Literal["1m"]
    month: str
    coverage_start: datetime
    coverage_end: datetime
    source_kind: Literal["monthly_archive", "daily_archives_current_month"]
    row_count: int
    ordering: list[str]
    normalization_identity: str
    normalized_sha256: str
    source_urls: list[str]
    source_checksums: list[str]
    timestamp_units: list[str]
    source_evidence: list[dict[str, Any]]
    quality: DatasetQuality
    parquet_schema: list[ParquetField] = Field(
        alias="schema", serialization_alias="schema"
    )
    verification_status: Literal["verified"]
    active: bool
    gap_findings: list[str]
    correction_findings: list[str]
    invalid_open_times: list[datetime] = Field(default_factory=list)
    sequence_sha256: str
    partition_id: str
    path: str
    manifest_path: str
    byte_size: int
    manifest_identity: str


class VerifiedRangeEvidence(_Block):
    start: datetime
    end: datetime
    start_open_price: str
    end_close_price: str


class SynchronizedProductionDatasetEvidence(_Block):
    symbol: str
    dataset_id: str
    quote_asset: Literal["EUR"]
    base_asset: Optional[str] = None
    display_order: int
    coverage: ArchiveCoverageEvidence
    verified_ranges: list[VerifiedRangeEvidence]
    analysis_ranges: list[VerifiedRangeEvidence]
    total_rows: int
    stored_bytes: int
    estimated_download_bytes: int
    estimated_additional_storage_bytes: int
    partitions: list[ProductionArchivePartitionEvidence]
    pending_partition_months: list[str]


class FrozenProductionPanel(_Block):
    archive_id: str
    status: Literal["pending", "ready", "blocked"]
    retrieved_at: datetime
    quote_asset: Literal["EUR"]
    interval: Literal["1m"]
    symbols: list[str]
    sources: list[ProductionPanelSourceEvidence]
    preview: ArchiveSyncPreviewEvidence
    datasets: list[SynchronizedProductionDatasetEvidence]
    blocking_reasons: list[str]


class RegimeOverlaySegment(_Block):
    start: datetime
    end: datetime
    label: str
    trend_measurement: float
    volatility_measurement: float
    confidence: Optional[float] = None
    classifier_identity: str
    artifact_identity: str


class StudioVerifiedRange(_Block):
    start: datetime
    end: datetime
    start_open_price: Optional[str] = None
    end_close_price: Optional[str] = None
    identity: str


class DatasetAnalysisRequest(_Block):
    start: AwareDatetime
    end: AwareDatetime
    range_identity: Optional[str] = Field(default=None, min_length=1)
    profile: Literal["descriptive.v1"] = "descriptive.v1"
    max_points: int = Field(default=2000, ge=2, le=2000)


class DatasetValidationSummary(_Block):
    status: Literal["verified", "partial", "blocked", "not_downloaded"]
    rows: int
    gaps: int
    duplicates: int
    out_of_order: int
    invalid_records: int
    verified_partitions: int
    blocked_partitions: int
    total_partitions: int
    checks: list[str]


class StudioDatasetBrowserEntry(_Block):
    symbol: str
    dataset_id: str
    quote_asset: str
    base_asset: Optional[str] = None
    interval: str
    coverage: ArchiveCoverageEvidence
    local_coverage: Optional[ArchiveCoverageEvidence]
    total_rows: int
    stored_bytes: int
    estimated_download_bytes: int
    estimated_additional_storage_bytes: int
    partition_count: int
    partition_identities: list[str]
    partition_checksums: list[str] = Field(default_factory=list)
    pending_partition_months: list[str]
    analysis_ranges: list[StudioVerifiedRange]
    verified_ranges: list[StudioVerifiedRange]
    quality_findings: list[str]
    validation: DatasetValidationSummary
    readiness: Literal["ready", "partial", "blocked"]
    blocking_reasons: list[str]
    archive_id: str
    freshness: datetime


class DatasetBrowserResponse(_Block):
    archive_id: str
    status: Literal["pending", "ready", "blocked"]
    retrieved_at: datetime
    symbols: list[str]
    blocking_reasons: list[str]
    datasets: list[StudioDatasetBrowserEntry]


class ProductionArchiveInventoryRange(_Block):
    start: Optional[str] = None
    end: Optional[str] = None
    identity: Optional[str] = None


class ProductionArchiveInventorySourceCoverage(_Block):
    first_date: Optional[date] = None
    last_date: Optional[date] = None
    intervals: list[str] = Field(default_factory=list)
    known_gap_dates: list[date] = Field(default_factory=list)
    evidence_urls: list[str] = Field(default_factory=list)


class ProductionArchiveRepairPlanItem(_Block):
    symbol: str
    month: str
    source_kind: Optional[str] = None
    reason: str
    operation: str
    coverage_start: Optional[str] = None
    coverage_end: Optional[str] = None
    expected_rows: Optional[int] = None
    estimated_download_bytes: int = 0
    estimated_storage_bytes: int = 0
    source_labels: list[str] = Field(default_factory=list)
    preserves_admitted_partition: bool = False


class ProductionArchiveInventoryDataset(_Block):
    symbol: str
    quote_asset: Optional[str] = None
    interval: str
    source_coverage: ProductionArchiveInventorySourceCoverage
    source_duration_seconds: int
    local_coverage: ProductionArchiveInventoryRange
    local_duration_seconds: int
    local_ranges: list[ProductionArchiveInventoryRange]
    verified_coverage: ProductionArchiveInventoryRange
    verified_duration_seconds: int
    verified_ranges: list[ProductionArchiveInventoryRange]
    actual_admitted_bytes: int
    estimated_pending_download_bytes: int
    estimated_pending_storage_bytes: int
    pending_partitions: list[str]
    quality_findings: list[str]
    analysis_readiness: Literal["ready", "unavailable"]
    strict_replay_readiness: Literal["ready", "partial", "pending", "blocked", "unavailable"]
    strict_replay_blockers: list[str]
    metadata_state: Literal["current", "stale", "conflicting"]
    dataset_identity: str
    partition_identities: list[str]
    partition_checksums: list[str]
    manifest_identities: list[str]
    source_identities: list[str]
    partition_source_identities: list[str]
    preview_identity: Optional[str] = None
    repair_plan: list[ProductionArchiveRepairPlanItem] = Field(default_factory=list)


class ProductionArchiveInventoryResponse(_Block):
    """Read-only per-symbol archive readiness and metadata repair plan."""

    archive_id: str
    metadata_identity: str
    retrieved_at: AwareDatetime
    observed_at: AwareDatetime
    metadata_state: Literal["current", "stale", "conflicting"]
    metadata_findings: list[str]
    inventory_identity: str
    datasets: list[ProductionArchiveInventoryDataset]


class ProductionArchiveRepairRequest(_Block):
    """Explicit execution of a reviewed, identity-bound archive repair plan."""

    inventory_identity: str = Field(
        min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )
    symbol: str = Field(min_length=5, max_length=20, pattern=r"^[A-Za-z0-9]+$")


class GridLabDatasetSelectionRequest(_Block):
    catalog_id: Optional[str] = Field(
        default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )
    symbol: str = Field(min_length=5, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    start: AwareDatetime
    end: AwareDatetime
    strict_replay: bool = False
    dataset_identity: Optional[str] = Field(
        default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )
    range_identity: Optional[str] = Field(
        default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )

    @model_validator(mode="after")
    def end_after_start(self) -> "GridLabDatasetSelectionRequest":
        if self.end <= self.start:
            raise ValueError(
                f"end ({self.end.isoformat()}) must be strictly after "
                f"start ({self.start.isoformat()})"
            )
        return self


class GridLabArchiveSyncGuidance(_Block):
    list_jobs_path: str
    create_job_path: str
    create_symbol_job_path: Optional[str] = None


class GridLabDatasetSelectionResponse(_Block):
    browser: DatasetBrowserResponse
    dataset: Optional[SynchronizedProductionDatasetEvidence] = None
    selected_range: Optional[StudioVerifiedRange] = None
    dataset_identity: str
    range_identity: str
    readiness: Literal["ready", "pending", "blocked", "unavailable"]
    analysis_readiness: Literal["ready", "partial", "blocked", "unavailable"]
    strict_replay_readiness: Literal["ready", "pending", "blocked", "unavailable"]
    strict_replay: bool
    actual_admitted_bytes: int
    estimated_pending_download_bytes: int
    estimated_pending_storage_bytes: int
    blocking_reasons: list[str]
    archive_sync: GridLabArchiveSyncGuidance


class ResearchDataWorkspaceSymbol(_Block):
    """One backend-listed symbol with its single, backend-owned text state."""

    symbol: str
    quote_asset: str
    interval: str
    analysis_readiness: Literal["ready", "partial", "blocked", "unavailable"]
    strict_replay_readiness: Literal["ready", "pending", "blocked", "unavailable"]
    state: Literal[
        "available_locally", "partially_downloaded", "not_downloaded", "blocked"
    ]
    pending_partition_months: list[str]


class ResearchReplayRangeSuggestion(_Block):
    symbol: str
    kind: Literal["recent", "longest"]
    verified_range_identity: str
    start: datetime
    end_exclusive: datetime
    bars: int


class ResearchDataWorkspace(_Block):
    """Project-scoped composition backing the Research Studio V2 Data screen.

    It composes existing backend authority — the production-archive inventory,
    durable acquisition jobs, and the project's bound selection — without
    creating any new browser-side data authority or a second job store.
    """

    project: ResearchProject
    archive_id: str
    archive_status: Literal["pending", "ready", "blocked"]
    retrieved_at: datetime
    symbols: list[ResearchDataWorkspaceSymbol]
    datasets: list[StudioDatasetBrowserEntry]
    acquisitions: list[ArchiveSyncJob]
    selection: Optional[ResearchDataSelection] = None
    blocking_reasons: list[str]
    replay_range_suggestions: list[ResearchReplayRangeSuggestion] = Field(default_factory=list)
    selected_replay_bar_limit: Optional[int] = None
    parameter_search_bar_limit: Optional[int] = None


class GridLabRunSubmissionSpec(_Block):
    grid: GridSpec = Field(default_factory=GridSpec)
    initial_cash: Optional[float] = Field(default=None, gt=0)
    sizing: Optional[SizingSpec] = None
    fees: Optional[FeesSpec] = None
    slippage: Optional[SlippageSpec] = None
    fill: Optional[FillSpec] = None
    bootstrap: Optional[BootstrapSpec] = None
    constraints: Optional[ConstraintsSpec] = None
    exchange_rules: Optional[ExchangeRulesSpec] = None


class GridLabRunRequest(_Block):
    dataset_identity: str = Field(min_length=1)
    range_identity: str = Field(min_length=1)
    # The selected range can be a strict sub-range of a verified archive
    # interval. Persisting its UTC bounds lets the canonical resolver verify
    # the range identity instead of silently falling back to the full archive
    # interval.
    start: Optional[AwareDatetime] = None
    end: Optional[AwareDatetime] = None
    strict_replay: bool = True
    spec: GridLabRunSubmissionSpec = Field(default_factory=GridLabRunSubmissionSpec)

    @model_validator(mode="after")
    def range_bounds_are_complete(self) -> "GridLabRunRequest":
        if (self.start is None) != (self.end is None):
            raise ValueError("start and end must be supplied together")
        if self.start is not None and self.end is not None and self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class GridLabEvidenceProvenance(_Block):
    computed: bool
    unverified_sections: list[str] = Field(default_factory=list)
    required_sections: list[str] = Field(default_factory=list)
    build_identity: Optional[str] = None
    source_revision: Optional[str] = None
    source_status: Optional[Literal["clean", "dirty", "unavailable"]] = None
    source_tree_identity: Optional[str] = None
    dependency_lock_identity: Optional[str] = None
    evidence_schema_identity: Optional[str] = None
    execution_identity: Optional[str] = None
    portable_reuse: Optional[bool] = None


class GridLabRunConfigurationEvidence(_Block):
    submitted: dict[str, Any]
    effective: dict[str, Any]
    submitted_identity: str
    effective_identity: str
    # Fields whose value actually influences execution/identity for this
    # submission (e.g. range_lookback_bars only when range_policy=rolling).
    active_fields: list[str] = Field(default_factory=list)
    # Fields present in the effective configuration but inert for this
    # submission (e.g. range_atr_multiplier when range_policy=rolling).
    # Ignored fields are normalized to backend defaults before identity
    # calculation so an ignored value can never change execution or cache
    # identity.
    ignored_fields: list[str] = Field(default_factory=list)
    # Backend-prepared human-readable summary of the economically important
    # effective values. The browser renders this directly; it never
    # recomputes or interprets these values itself. Values that are not part
    # of the current configuration are the literal string "Not configured"
    # rather than an invented default.
    summary: dict[str, str] = Field(default_factory=dict)


class GridLabRunDatasetEvidence(_Block):
    selection: GridLabDatasetSelectionResponse
    snapshot: dict[str, Any]


class GridLabIndicatorSnapshotEvidence(_Block):
    schema_version: str
    classifier_version: str
    bar_index: int
    timestamp: Optional[datetime] = None
    close: Optional[float] = None
    fast_ema: Optional[float] = None
    slow_ema: Optional[float] = None
    ema_relationship: Optional[str] = None
    ema_slope: Optional[float] = None
    rsi: Optional[float] = None
    adx: Optional[float] = None
    atr: Optional[float] = None
    atr_pct: Optional[float] = None
    volatility_percentile: Optional[float] = None
    warmup: bool
    missing_values: bool
    state: Literal[
        "RANGE_NORMAL",
        "RANGE_HIGH_VOLATILITY",
        "TREND_UP",
        "TREND_DOWN",
        "UNCERTAIN",
    ]
    reason: str


class GridLabIndicatorSnapshotChunk(_Block):
    """One bounded columnar chunk of causal indicator evidence."""

    first_bar_index: int = Field(ge=0)
    last_bar_index: int = Field(ge=0)
    columns: dict[str, list[Any]]
    constant_columns: dict[str, Any] = Field(default_factory=dict)

    def snapshot_count(self) -> int:
        bar_indices = self.columns.get("bar_index")
        return len(bar_indices) if bar_indices is not None else 1

    @model_validator(mode="after")
    def validate_columns(self) -> "GridLabIndicatorSnapshotChunk":
        if set(self.columns) & set(self.constant_columns):
            raise ValueError("indicator chunk columns cannot overlap constants")
        if set(self.columns) | set(self.constant_columns) != set(INDICATOR_SNAPSHOT_FIELDS):
            raise ValueError(
                "indicator chunk columns must match the snapshot evidence fields"
            )
        lengths = {len(values) for values in self.columns.values()}
        if len(lengths) != 1 or not lengths or not next(iter(lengths)):
            if self.columns:
                raise ValueError("indicator chunk columns must have one non-empty length")
        bar_indices = self.columns.get("bar_index")
        if bar_indices is None:
            if self.columns:
                raise ValueError(
                    "indicator chunk bar_index must be a column for multiple rows"
                )
            constant_bar_index = self.constant_columns.get("bar_index")
            if not isinstance(constant_bar_index, int):
                raise ValueError("indicator chunk bar_index must be a column")
            bar_indices = [constant_bar_index]
        if bar_indices[0] != self.first_bar_index or bar_indices[-1] != self.last_bar_index:
            raise ValueError("indicator chunk bar bounds disagree with its columns")
        if any(
            not isinstance(index, int) or index < 0
            for index in bar_indices
        ):
            raise ValueError("indicator chunk bar indexes must be non-negative integers")
        if any(left >= right for left, right in zip(bar_indices, bar_indices[1:])):
            raise ValueError("indicator chunk bar indexes must be increasing")
        def values_for(field: str) -> list[Any]:
            values = self.columns.get(field)
            if values is not None:
                return values
            return [self.constant_columns[field]]

        numeric_fields = {
            "close",
            "fast_ema",
            "slow_ema",
            "ema_slope",
            "rsi",
            "adx",
            "atr",
            "atr_pct",
            "volatility_percentile",
        }
        for field in numeric_fields:
            if any(
                value is not None
                and (isinstance(value, bool) or not isinstance(value, (int, float)))
                for value in values_for(field)
            ):
                raise ValueError(f"indicator chunk {field} values must be numeric")
        for field in ("schema_version", "classifier_version", "state", "reason"):
            if any(not isinstance(value, str) for value in values_for(field)):
                raise ValueError(f"indicator chunk {field} values must be strings")
        if any(
            value is not None and not isinstance(value, str)
            for value in values_for("ema_relationship")
        ):
            raise ValueError("indicator chunk ema_relationship values must be strings")
        for field in ("warmup", "missing_values"):
            if any(not isinstance(value, bool) for value in values_for(field)):
                raise ValueError(f"indicator chunk {field} values must be booleans")
        if any(
            state not in {
                "RANGE_NORMAL",
                "RANGE_HIGH_VOLATILITY",
                "TREND_UP",
                "TREND_DOWN",
                "UNCERTAIN",
            }
            for state in values_for("state")
        ):
            raise ValueError("indicator chunk state value is not supported")
        return self


class GridLabIndicatorSnapshotSeries(_Block):
    """Lazy, deterministic reconstruction of chunked indicator evidence.

    The serialized form contains bounded chunk objects rather than one
    Pydantic object per replay bar.  ``series[index]`` and iteration retain the
    old read contract for callers that need an individual snapshot.
    """

    schema_version: Literal["gridlab-indicator-snapshot-chunks/v1"] = (
        INDICATOR_SERIES_SCHEMA_VERSION
    )
    evidence_id: str
    source_count: int = Field(ge=0)
    chunk_size: int = Field(ge=1)
    chunks: list[GridLabIndicatorSnapshotChunk] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_series(self) -> "GridLabIndicatorSnapshotSeries":
        count = sum(
            chunk.snapshot_count()
            for chunk in self.chunks
        )
        if count != self.source_count:
            raise ValueError("indicator series source_count disagrees with chunks")
        if self.source_count == 0 and self.chunks:
            raise ValueError("an empty indicator series cannot contain chunks")
        if self.chunks and any(
            chunk.snapshot_count() > self.chunk_size
            for chunk in self.chunks
        ):
            raise ValueError("indicator series chunk exceeds its declared chunk size")
        previous_last: int | None = None
        for chunk in self.chunks:
            if previous_last is not None and chunk.first_bar_index <= previous_last:
                raise ValueError("indicator series chunks must be ordered by bar")
            previous_last = chunk.last_bar_index
        identity_payload = {
            "schema_version": self.schema_version,
            "source_count": self.source_count,
            "chunk_size": self.chunk_size,
            "chunks": [chunk.model_dump(mode="python") for chunk in self.chunks],
        }
        expected = content_identity(self.schema_version, identity_payload)
        if self.evidence_id != expected:
            raise ValueError("indicator series evidence_id does not match its content")
        return self

    @classmethod
    def empty(cls) -> "GridLabIndicatorSnapshotSeries":
        payload = build_indicator_series_payload(())
        return cls.model_validate(payload)

    @classmethod
    def from_legacy(
        cls, snapshots: list[dict[str, Any]] | list[GridLabIndicatorSnapshotEvidence]
    ) -> "GridLabIndicatorSnapshotSeries":
        return cls.model_validate(build_indicator_series_payload(snapshots))

    def __len__(self) -> int:
        return self.source_count

    def _snapshot_at(self, index: int) -> GridLabIndicatorSnapshotEvidence:
        if index < 0:
            index += self.source_count
        if index < 0 or index >= self.source_count:
            raise IndexError(index)
        offset = 0
        for chunk in self.chunks:
            size = chunk.snapshot_count()
            if index < offset + size:
                local = index - offset
                values = {
                    field: (
                        chunk.columns[field][local]
                        if field in chunk.columns
                        else chunk.constant_columns[field]
                    )
                    for field in INDICATOR_SNAPSHOT_FIELDS
                }
                return GridLabIndicatorSnapshotEvidence.model_validate(values)
            offset += size
        raise IndexError(index)

    def __getitem__(
        self, index: int | slice
    ) -> GridLabIndicatorSnapshotEvidence | list[GridLabIndicatorSnapshotEvidence]:
        if isinstance(index, slice):
            return [self._snapshot_at(position) for position in range(*index.indices(self.source_count))]
        return self._snapshot_at(index)

    def __iter__(self):
        for index in range(self.source_count):
            yield self._snapshot_at(index)


class GridLabRunEngineEvidence(_Block):
    symbol: str
    bars: int
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    initial_cash: float
    final_equity: float
    fees_paid: float
    metrics: dict[str, Any]
    benchmarks: dict[str, Any]
    execution_provenance: dict[str, Any] = Field(default_factory=dict)
    equity_curve: list[float]
    price_curve: list[float]
    indicator_snapshots: GridLabIndicatorSnapshotSeries | list[GridLabIndicatorSnapshotEvidence] = Field(
        default_factory=GridLabIndicatorSnapshotSeries.empty
    )
    rejections: dict[str, int]
    trades: list[dict[str, Any]]
    liquidated: bool

    @model_validator(mode="before")
    @classmethod
    def contract_legacy_indicator_snapshots(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        snapshots = value.get("indicator_snapshots")
        if isinstance(snapshots, list):
            value = dict(value)
            value["indicator_snapshots"] = GridLabIndicatorSnapshotSeries.from_legacy(
                snapshots
            )
        return value


class GridLabTurnoverEvidence(_Block):
    """Absolute executed fill notional, fees excluded, over quote allocation."""

    definition: Literal["executed_quote_notional_divided_by_initial_quote_allocation"]
    quote_asset: str
    initial_quote_allocation: float
    executed_quote_notional: float
    bootstrap_executed_quote_notional: float
    strategy_or_other_executed_quote_notional: float
    flatten_or_margin_liquidation_executed_quote_notional: float
    turnover_ratio: Optional[float] = None


class GridLabAttributedFeeEvidence(_Block):
    asset: str
    quantity: str


class GridLabCompletedPairedCycleEvidence(_Block):
    """A verbatim presentation of one Ticket-08 completed paired rung cycle."""

    cycle_id: str
    pair_obligation_id: str
    origin_epoch_id: str
    lot_id: str
    acquisition_quote_quantity: str
    proceeds_quote_quantity: str
    attributable_fees: list[GridLabAttributedFeeEvidence] = Field(default_factory=list)
    realized_quote_result: str
    replacement_order_id: str
    fixed_quote_principal: str


class GridLabPairedCycleEvidence(_Block):
    """Availability is explicit so zero cycles is never rendered as missing evidence."""

    status: Literal["computed", "unavailable"]
    available: bool
    unavailable_reason: Optional[str] = None
    completed_cycle_count: Optional[int] = Field(default=None, ge=0)
    completed_cycles: Optional[list[GridLabCompletedPairedCycleEvidence]] = None

    @model_validator(mode="after")
    def enforce_availability_state(self) -> "GridLabPairedCycleEvidence":
        if self.status == "computed":
            if not self.available:
                raise ValueError("computed paired cycles must be available")
            if self.unavailable_reason is not None:
                raise ValueError(
                    "computed paired cycles cannot have an unavailable reason"
                )
            if self.completed_cycle_count is None or self.completed_cycles is None:
                raise ValueError(
                    "computed paired cycles require a count and cycle list"
                )
            if self.completed_cycle_count != len(self.completed_cycles):
                raise ValueError(
                    "paired cycle count must match the completed cycle list"
                )
        else:
            if self.available:
                raise ValueError("unavailable paired cycles cannot be available")
            if not self.unavailable_reason or not self.unavailable_reason.strip():
                raise ValueError("unavailable paired cycles require a reason")
            if (
                self.completed_cycle_count is not None
                or self.completed_cycles is not None
            ):
                raise ValueError(
                    "unavailable paired cycles cannot claim computed results"
                )
        return self


class GridLabTerminalDispositionEvidence(_Block):
    """Current Grid Lab records terminal holdings, not a Ticket-10 disposal wave."""

    terminal_disposal_status: Literal[
        "not_triggered",
        "not_applicable",
        "disposed",
        "partially_disposed",
        "unavailable",
    ]
    final_base_holdings: StrictStr
    final_base_holdings_status: Literal[
        "retained_base_holdings", "no_remaining_base_holdings"
    ]
    # These are deliberately optional.  Current Grid Lab runs do not initiate
    # a Ticket-10 terminal-disposal wave; a later canonical wave can populate
    # them without changing the evidence envelope.
    terminal_disposal_wave_id: Optional[str] = None
    disposed_base_quantity: Optional[StrictStr] = None
    disposal_quote_proceeds: Optional[StrictStr] = None

    @model_validator(mode="after")
    def enforce_terminal_disposal_state(self) -> "GridLabTerminalDispositionEvidence":
        try:
            final_base_holdings = Decimal(self.final_base_holdings)
        except InvalidOperation as exc:
            raise ValueError(
                "final base holdings must be an exact decimal string"
            ) from exc
        if not final_base_holdings.is_finite():
            raise ValueError("final base holdings must be finite")
        has_remaining_holdings = final_base_holdings != Decimal("0")
        if (
            self.final_base_holdings_status == "retained_base_holdings"
        ) != has_remaining_holdings:
            raise ValueError("final base holdings status contradicts the quantity")
        wave_values = (
            self.terminal_disposal_wave_id,
            self.disposed_base_quantity,
            self.disposal_quote_proceeds,
        )
        if self.terminal_disposal_status in {
            "not_triggered",
            "not_applicable",
            "unavailable",
        }:
            if any(value is not None for value in wave_values):
                raise ValueError(
                    "a non-disposal terminal status cannot claim disposal-wave evidence"
                )
        else:
            try:
                disposed_base_quantity = Decimal(self.disposed_base_quantity or "")
                disposal_quote_proceeds = Decimal(self.disposal_quote_proceeds or "")
            except InvalidOperation as exc:
                raise ValueError(
                    "terminal disposal quantities must be exact decimal strings"
                ) from exc
            if (
                not self.terminal_disposal_wave_id
                or not disposed_base_quantity.is_finite()
                or disposed_base_quantity <= Decimal("0")
                or not disposal_quote_proceeds.is_finite()
                or disposal_quote_proceeds < Decimal("0")
            ):
                raise ValueError(
                    "a disposal status requires a wave, positive quantity, and proceeds"
                )
            expected_holdings_status = (
                "no_remaining_base_holdings"
                if self.terminal_disposal_status == "disposed"
                else "retained_base_holdings"
            )
            if self.final_base_holdings_status != expected_holdings_status:
                raise ValueError(
                    "terminal disposal status contradicts final base holdings"
                )
        return self


class GridLabGateEvidence(_Block):
    name: str
    passed: bool
    observed: Any
    threshold: Any
    reason: str


class GridLabEpochEvidence(_Block):
    grid_plan_epoch_id: Optional[str] = None
    epoch_index: int
    previous_epoch_index: Optional[int] = None
    bar_index: Optional[int] = None
    timestamp: Optional[datetime] = None
    reason: Optional[str] = None
    lower: Optional[float] = None
    upper: Optional[float] = None
    levels: Optional[int] = None
    previous_lower: Optional[float] = None
    previous_upper: Optional[float] = None
    cancelled_order_tags: list[str] = Field(default_factory=list)
    active: Optional[bool] = None
    status: Optional[Literal["blocked", "pending_cancel", "activated", "failed"]] = None
    decision_outcome: Optional[
        Literal["HOLD", "BLOCK_EXPOSURE", "REQUEST_TRANSITION"]
    ] = None
    confirmed_state: Optional[
        Literal[
            "RANGE_NORMAL",
            "RANGE_HIGH_VOLATILITY",
            "TREND_UP",
            "TREND_DOWN",
            "UNCERTAIN",
        ]
    ] = None
    candidate_state: Optional[
        Literal[
            "RANGE_NORMAL",
            "RANGE_HIGH_VOLATILITY",
            "TREND_UP",
            "TREND_DOWN",
            "UNCERTAIN",
        ]
    ] = None
    candidate_persistence_count: Optional[int] = None
    previous_confirmed_state: Optional[
        Literal[
            "RANGE_NORMAL",
            "RANGE_HIGH_VOLATILITY",
            "TREND_UP",
            "TREND_DOWN",
            "UNCERTAIN",
        ]
    ] = None
    raw_state: Optional[
        Literal[
            "RANGE_NORMAL",
            "RANGE_HIGH_VOLATILITY",
            "TREND_UP",
            "TREND_DOWN",
            "UNCERTAIN",
        ]
    ] = None
    raw_state_streak: Optional[int] = None
    persistence_bars_required: Optional[int] = None
    requested_action: Optional[
        Literal[
            "hold",
            "exposure_increasing_buy",
            "exposure_increasing_sell",
            "reduce_only_sell",
        ]
    ] = None
    gates: list[GridLabGateEvidence] = Field(default_factory=list)
    current_lower: Optional[float] = None
    current_upper: Optional[float] = None
    current_center: Optional[float] = None
    proposed_lower: Optional[float] = None
    proposed_upper: Optional[float] = None
    proposed_center: Optional[float] = None
    reconciled_base_inventory: Optional[float] = None
    reconciled_quote_holdings: Optional[float] = None
    late_fill_order_ids: list[str] = Field(default_factory=list)
    late_fill_client_tags: list[str] = Field(default_factory=list)
    reconciled_base_inventory_at_activation: Optional[float] = None
    reconciled_quote_holdings_at_activation: Optional[float] = None
    late_fill_order_ids_during_cancellation: list[str] = Field(default_factory=list)
    late_fill_client_tags_during_cancellation: list[str] = Field(default_factory=list)
    had_late_fill_during_cancellation: Optional[bool] = None
    candidate_signature: Optional[list[Any]] = None
    activation_bar_index: Optional[int] = None
    activation_timestamp: Optional[datetime] = None
    validation_passed: Optional[bool] = None
    validation_reason: Optional[str] = None
    validation_details: Optional[dict[str, Any]] = None
    transition_from_epoch_index: Optional[int] = None
    transition_record_index: Optional[int] = None
    regime_state: Optional[
        Literal[
            "RANGE_NORMAL",
            "RANGE_HIGH_VOLATILITY",
            "TREND_UP",
            "TREND_DOWN",
            "UNCERTAIN",
        ]
    ] = None
    activated_epoch_index: Optional[int] = None
    replacement_order_tags: list[str] = Field(default_factory=list)
    failure_reason: Optional[str] = None


class GridLabPostureExit(_Block):
    kind: Literal["transition_record", "grid_plan_epoch", "replay_end"]
    source_record_index: Optional[int] = None
    bar_index: Optional[int] = None
    timestamp: Optional[datetime] = None
    status: Optional[str] = None
    reason: Optional[str] = None


class GridLabPostureReasonChange(_Block):
    source_record_index: int
    bar_index: Optional[int] = None
    timestamp: Optional[datetime] = None
    record: GridLabEpochEvidence


class GridLabBlockedPostureInterval(_Block):
    posture: Literal["BLOCK_EXPOSURE"]
    first_record_index: int
    last_record_index: int
    first_bar_index: Optional[int] = None
    last_bar_index: Optional[int] = None
    first_timestamp: Optional[datetime] = None
    last_timestamp: Optional[datetime] = None
    duration_bars: int
    occurrence_count: int
    effective_reason: str
    entry_record: GridLabEpochEvidence
    material_reason_changes: list[GridLabPostureReasonChange] = Field(
        default_factory=list
    )
    exit: GridLabPostureExit


class GridLabTransitionPostureEvidence(_Block):
    schema_version: Literal["gridlab-transition-posture-evidence/v1"]
    evidence_id: str
    source_record_count: int
    compacted_record_count: int
    blocked_postures: list[GridLabBlockedPostureInterval] = Field(default_factory=list)


class GridLabRegimeEvent(_Block):
    """An ordered reference to one exact event or one posture interval."""

    kind: Literal["grid_plan_epoch", "transition", "blocked_posture"]
    source_record_index: int = Field(ge=0)
    last_source_record_index: Optional[int] = Field(default=None, ge=0)
    first_bar_index: Optional[int] = Field(default=None, ge=0)
    last_bar_index: Optional[int] = Field(default=None, ge=0)
    timestamp: Optional[datetime] = None
    last_timestamp: Optional[datetime] = None
    reference_index: int = Field(ge=0)
    status: Optional[str] = None
    reason: Optional[str] = None


class GridLabRegimeEvidence(_Block):
    """Identity-bearing index over exact events and compact intervals."""

    schema_version: Literal["gridlab-regime-evidence/v1"] = (
        REGIME_EVIDENCE_SCHEMA_VERSION
    )
    evidence_id: str
    detail_evidence_id: str
    source_bar_count: int = Field(ge=0)
    source_indicator_count: int = Field(ge=0)
    source_record_count: int = Field(ge=0)
    retained_event_count: int = Field(ge=0)
    indicator_evidence_id: str
    ordered_events: list[GridLabRegimeEvent] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_event_order(self) -> "GridLabRegimeEvidence":
        source_indexes = [event.source_record_index for event in self.ordered_events]
        if source_indexes != sorted(source_indexes):
            raise ValueError("regime evidence events must be source ordered")
        if len(set(source_indexes)) != len(source_indexes):
            raise ValueError("regime evidence event source indexes must be unique")
        for event in self.ordered_events:
            if event.last_source_record_index is not None and (
                event.last_source_record_index < event.source_record_index
            ):
                raise ValueError("regime evidence event source bounds are inverted")
            if event.last_bar_index is not None and event.first_bar_index is not None and (
                event.last_bar_index < event.first_bar_index
            ):
                raise ValueError("regime evidence event bar bounds are inverted")
        identity_payload = {
            "schema_version": self.schema_version,
            "source_bar_count": self.source_bar_count,
            "source_indicator_count": self.source_indicator_count,
            "source_record_count": self.source_record_count,
            "retained_event_count": self.retained_event_count,
            "indicator_evidence_id": self.indicator_evidence_id,
            "detail_evidence_id": self.detail_evidence_id,
            "ordered_events": [event.model_dump(mode="python") for event in self.ordered_events],
        }
        if self.evidence_id != content_identity(self.schema_version, identity_payload):
            raise ValueError("regime evidence evidence_id does not match its content")
        return self


GRID_TRADE_EVIDENCE_SCHEMA_VERSION: Literal["grid-trade-evidence/v1"] = (
    "grid-trade-evidence/v1"
)
GRID_TRADE_SAMPLING_POLICY = "event-anchored-ohlcv-buckets/v1"
GridTradeReasonCode = Literal[
    "legacy_artifact_without_grid_trade_trace",
    "run_incomplete_trace",
    "accounting_projection_unavailable",
    "not_recorded_by_canonical_source",
    "fill_not_bound_to_allocation_projection",
    "fee_source_mismatch",
    "order_not_managed_by_grid_projection",
    "per_bar_balance_checkpoints_not_recorded",
    "event_budget_exceeded",
    "serialization_budget_exceeded",
    "source_identity_mismatch",
    "fee_asset_not_recorded_by_canonical_source",
    "non_quote_fee_asset_not_supported_by_canonical_engine",
    "exact_source_budget_exceeded",
    "exact_source_storage_budget_exceeded",
]
GridTradeItemT = TypeVar("GridTradeItemT", bound="_Block")


class GridTradeUnavailable(_Block):
    """Explicit absence of one evidence dimension, never an empty stand-in."""

    status: Literal["unavailable"] = "unavailable"
    reason_code: GridTradeReasonCode
    detail: str
    source_identity: Optional[str] = None


class GridTradeComputed(_Block, Generic[GridTradeItemT]):
    status: Literal["computed"] = "computed"
    source_identity: str
    coverage: Literal["complete", "partial"] = "complete"
    detail: Optional[str] = None
    items: list[GridTradeItemT] = Field(default_factory=list)


class GridTradeCandlePoint(_Block):
    point_id: str
    kind: Literal["exact", "aggregate"]
    start_bar_index: int = Field(ge=0)
    end_bar_index: int = Field(ge=0)
    bar_count: int = Field(ge=1)
    start_timestamp: datetime
    end_timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    equity_at_end: float
    event_anchor_ids: list[str] = Field(default_factory=list)


class GridTradeEpochRecord(_Block):
    epoch_record_id: str
    # Empty on historical records that retained only the level count.
    planned_prices: list[str] = Field(default_factory=list, exclude_if=lambda prices: not prices)
    grid_plan_epoch_id: str
    epoch_index: int
    previous_epoch_index: Optional[int] = None
    status: Optional[str] = None
    bar_index: Optional[int] = None
    timestamp: Optional[datetime] = None
    reason: Optional[str] = None
    lower: Optional[float] = None
    upper: Optional[float] = None
    levels: Optional[int] = None


class GridTradeRung(_Block):
    rung_id: str
    grid_plan_epoch_id: str
    side: str
    paired_rung_id: str
    placed_prices: list[str] = Field(default_factory=list)
    requested_base_quantities: list[str] = Field(default_factory=list)
    fixed_quote_principals: list[str] = Field(default_factory=list)
    managed_order_ids: list[str] = Field(default_factory=list)


class GridTradeOrder(_Block):
    order_id: str
    managed: bool
    grid_plan_epoch_id: Optional[str] = None
    rung_id: Optional[str] = None
    paired_rung_id: Optional[str] = None
    side: str
    price: str
    quantity: str
    placed_event_id: str
    placed_bar_index: int = Field(ge=0)
    placed_timestamp: datetime
    final_state: Optional[str] = None
    cancelled_event_id: Optional[str] = None
    cancelled_bar_index: Optional[int] = Field(default=None, ge=0)
    cancel_reason: Optional[str] = None
    fill_event_ids: list[str] = Field(default_factory=list)
    paired_obligation_id: Optional[str] = None
    lot_id: Optional[str] = None


class GridTradeFeeComputed(_Block):
    status: Literal["computed"] = "computed"
    asset: str
    amount: str


class GridTradeFeeUnavailable(_Block):
    status: Literal["unavailable"] = "unavailable"
    reason_code: GridTradeReasonCode
    detail: str


GridTradeFee = Annotated[
    Union[GridTradeFeeComputed, GridTradeFeeUnavailable],
    Field(discriminator="status"),
]


class GridTradeExactBar(_Block):
    bar_index: int = Field(ge=0)
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    equity_at_end: float
    event_anchor_ids: list[str] = Field(default_factory=list)


class GridTradeExactChunkDescriptor(_Block):
    chunk_index: int = Field(ge=0)
    start_bar_index: int = Field(ge=0)
    end_bar_index: int = Field(ge=0)
    bar_count: int = Field(ge=1)
    content_digest: str
    content_byte_length: int = Field(ge=0)
    payload_digest: str
    payload_byte_length: int = Field(ge=0)


class GridTradeExactSourceComputed(_Block):
    status: Literal["computed"] = "computed"
    bar_count: int = Field(ge=0)
    max_bars_per_request: int = Field(ge=1)
    chunk_size_bars: Optional[int] = Field(default=None, ge=1)
    manifest_identity: Optional[str] = None
    chunks: list[GridTradeExactChunkDescriptor] = Field(default_factory=list)


GridTradeExactSourceDimension = Annotated[
    Union[GridTradeExactSourceComputed, GridTradeUnavailable],
    Field(discriminator="status"),
]


class GridTradeFill(_Block):
    fill_event_id: str
    order_id: str
    sequence_in_order: int = Field(ge=1)
    bar_index: int = Field(ge=0)
    timestamp: datetime
    side: str
    price: str
    base_quantity: str
    quote_quantity: str
    fill_kind: Literal["partial", "complete", "unknown"]
    reason: str
    grid_plan_epoch_id: Optional[str] = None
    rung_id: Optional[str] = None
    lot_id: Optional[str] = None
    ledger_entry_id: Optional[str] = None
    paired_obligation_id: Optional[str] = None
    fee: GridTradeFee


class GridTradeAmount(_Block):
    asset: str
    amount: str


class GridTradeCycle(_Block):
    cycle_id: str
    pair_obligation_id: str
    origin_epoch_id: str
    origin_order_id: Optional[str] = None
    replacement_order_id: str
    lot_id: str
    origin_fill_event_ids: list[str] = Field(default_factory=list)
    closing_fill_event_ids: list[str] = Field(default_factory=list)
    acquisition_quote_quantity: str
    proceeds_quote_quantity: str
    realized_quote_result: str
    fixed_quote_principal: str
    attributable_fees: list[GridTradeAmount] = Field(default_factory=list)


class GridTradeObligation(_Block):
    obligation_id: str
    origin_order_id: str
    origin_epoch_id: str
    origin_rung_id: str
    paired_rung_id: str
    paired_order_id: str
    lot_id: str
    fixed_quote_principal: str
    paired_base_quantity: str
    cumulative_net_base_quantity: str
    cumulative_sold_base_quantity: str
    residual_base_quantity: str
    acquisition_quote_quantity: str
    proceeds_quote_quantity: str
    attributable_fees: list[GridTradeAmount] = Field(default_factory=list)


class GridTradeTerminalDisposal(_Block):
    status: Literal["triggered", "not_triggered"]
    triggering_event_ids: list[str] = Field(default_factory=list)
    final_base_holdings: str
    final_base_holdings_status: str
    residual_classifications: Optional[list[str]] = None


class GridTradeBalance(_Block):
    native_asset: str
    account: str
    quantity: str


class GridTradeInventoryCheckpoint(_Block):
    checkpoint_id: str
    bar_index: int = Field(ge=0)
    timestamp: datetime
    balances: list[GridTradeBalance] = Field(default_factory=list)


class GridTradeAccountingCheckpoint(_Block):
    checkpoint_id: str
    bar_index: int = Field(ge=0)
    timestamp: datetime
    processing_position: int = Field(ge=0)
    replay_fingerprint: str


class GridTradeAdaptationState(_Block):
    epoch_record_id: str
    bar_index: Optional[int] = None
    timestamp: Optional[datetime] = None
    regime_state: Optional[str] = None
    confirmed_state: Optional[str] = None
    candidate_state: Optional[str] = None
    decision_outcome: Optional[str] = None
    requested_action: Optional[str] = None
    status: Optional[str] = None


class GridTradeTransition(_Block):
    transition_id: str
    bar_index: Optional[int] = None
    timestamp: Optional[datetime] = None
    from_epoch_index: Optional[int] = None
    to_epoch_index: Optional[int] = None
    decision_outcome: Optional[str] = None
    status: Optional[str] = None
    reason: Optional[str] = None
    regime_state: Optional[str] = None
    validation_passed: Optional[bool] = None


class GridTradeSafetyEvent(_Block):
    event_id: str
    kind: Literal["liquidation", "blocked_exposure_interval", "late_fill_during_cancellation"]
    bar_index: Optional[int] = None
    last_bar_index: Optional[int] = None
    timestamp: Optional[datetime] = None
    reason: Optional[str] = None
    source_reference: str


class GridTradePerformanceLink(_Block):
    linked_section: Literal["performance"]
    series_channel: Literal["equity_at_end"]
    bar_count: int = Field(ge=0)
    final_equity: str


class GridTradeSampling(_Block):
    policy: Literal["event-anchored-ohlcv-buckets/v1"]
    point_budget: int = Field(ge=1)
    source_bar_count: int = Field(ge=0)
    retained_point_count: int = Field(ge=0)
    exact_point_count: int = Field(ge=0)
    aggregate_point_count: int = Field(ge=0)
    event_anchor_bar_count: int = Field(ge=0)
    bucket_size_bars: int = Field(ge=1)
    aggregation: str


class GridTradeIdentity(_Block):
    symbol: str
    base_asset: str
    quote_asset: str
    dataset_identity: str
    range_identity: str
    execution_identity: str
    admitted_start: Optional[datetime] = None
    admitted_end: Optional[datetime] = None
    source_trace_identity: str


GridTradeCandlesDimension = Annotated[
    Union[GridTradeComputed[GridTradeCandlePoint], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeEpochsDimension = Annotated[
    Union[GridTradeComputed[GridTradeEpochRecord], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeRungsDimension = Annotated[
    Union[GridTradeComputed[GridTradeRung], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeOrdersDimension = Annotated[
    Union[GridTradeComputed[GridTradeOrder], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeFillsDimension = Annotated[
    Union[GridTradeComputed[GridTradeFill], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeCyclesDimension = Annotated[
    Union[GridTradeComputed[GridTradeCycle], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeObligationsDimension = Annotated[
    Union[GridTradeComputed[GridTradeObligation], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeTerminalDisposalDimension = Annotated[
    Union[GridTradeComputed[GridTradeTerminalDisposal], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeInventoryDimension = Annotated[
    Union[GridTradeComputed[GridTradeInventoryCheckpoint], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeAccountingDimension = Annotated[
    Union[GridTradeComputed[GridTradeAccountingCheckpoint], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeAdaptationDimension = Annotated[
    Union[GridTradeComputed[GridTradeAdaptationState], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeTransitionDimension = Annotated[
    Union[GridTradeComputed[GridTradeTransition], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradeSafetyDimension = Annotated[
    Union[GridTradeComputed[GridTradeSafetyEvent], GridTradeUnavailable],
    Field(discriminator="status"),
]
GridTradePerformanceDimension = Annotated[
    Union[GridTradeComputed[GridTradePerformanceLink], GridTradeUnavailable],
    Field(discriminator="status"),
]


class GridTradeEvidenceSection(_Block):
    """Computed Ticket 58 evidence; every dimension is computed or explicitly unavailable."""

    status: Literal["computed"] = "computed"
    schema_version: Literal["grid-trade-evidence/v1"] = GRID_TRADE_EVIDENCE_SCHEMA_VERSION
    identity: GridTradeIdentity
    sampling: GridTradeSampling
    candles: GridTradeCandlesDimension
    epochs: GridTradeEpochsDimension
    rungs: GridTradeRungsDimension
    orders: GridTradeOrdersDimension
    fills: GridTradeFillsDimension
    cycles: GridTradeCyclesDimension
    obligations: GridTradeObligationsDimension
    terminal_disposal: GridTradeTerminalDisposalDimension
    inventory_checkpoints: GridTradeInventoryDimension
    accounting_checkpoints: GridTradeAccountingDimension
    adaptation_states: GridTradeAdaptationDimension
    adaptation_transitions: GridTradeTransitionDimension
    safety_events: GridTradeSafetyDimension
    performance: GridTradePerformanceDimension
    exact_source: GridTradeExactSourceDimension
    # Exact source bars live in the immutable partition and are returned only through
    # the bounded bar-range route; the initial section response omits them.
    exact_bars: list[GridTradeExactBar] = Field(default_factory=list)


class ResearchGridTradeBarsComputed(_Block):
    """A bounded, verified range of exact source bars from an immutable result."""

    result_id: str
    project_id: str
    job_id: str
    candidate_ordinal: int = Field(ge=0)
    section: Literal["grid_and_trades"]
    artifact_id: str
    artifact_digest: str
    dataset_identity: str
    range_identity: str
    execution_identity: str
    source_trace_identity: str
    manifest_identity: Optional[str] = None
    status: Literal["computed"] = "computed"
    requested_start_bar_index: int = Field(ge=0)
    requested_end_bar_index: int = Field(ge=0)
    start_bar_index: int = Field(ge=0)
    end_bar_index: int = Field(ge=0)
    max_bars_per_request: int = Field(ge=1)
    bars: list[GridTradeExactBar]


class ResearchGridTradeBarsUnavailable(_Block):
    """Exact source bars could not be returned for the declared request."""

    result_id: str
    project_id: str
    job_id: str
    candidate_ordinal: int = Field(ge=0)
    section: Literal["grid_and_trades"]
    status: Literal["unavailable"] = "unavailable"
    reason_code: GridTradeReasonCode
    detail: str
    requested_start_bar_index: int = Field(ge=0)
    requested_end_bar_index: int = Field(ge=0)
    max_bars_per_request: int = Field(ge=1)


ResearchGridTradeBarsResponse = Annotated[
    Union[ResearchGridTradeBarsComputed, ResearchGridTradeBarsUnavailable],
    Field(discriminator="status"),
]


class GridTradeSectionUnavailable(_Block):
    """Section-wide unavailability, for example legacy artifacts or exceeded budgets."""

    status: Literal["unavailable"] = "unavailable"
    schema_version: Literal["grid-trade-evidence/v1"] = GRID_TRADE_EVIDENCE_SCHEMA_VERSION
    reason_code: GridTradeReasonCode
    detail: str


GridTradeSectionPayload = Annotated[
    Union[GridTradeEvidenceSection, GridTradeSectionUnavailable],
    Field(discriminator="status"),
]


class GridLabRunEvidence(_Block):
    schema_version: str
    provenance: GridLabEvidenceProvenance
    submitted_configuration: GridLabRunConfigurationEvidence
    dataset: GridLabRunDatasetEvidence
    engine: GridLabRunEngineEvidence
    epochs: list[GridLabEpochEvidence]
    transition_evidence: Optional[list[GridLabEpochEvidence]] = None
    posture_evidence: Optional[GridLabTransitionPostureEvidence] = None
    regime_evidence: Optional[GridLabRegimeEvidence] = None
    # Optional for cached evidence serialized before Ticket 48.  A present
    # paired_cycles block distinguishes unavailable accounting from a computed
    # zero-cycle result.
    turnover: Optional[GridLabTurnoverEvidence] = None
    paired_cycles: Optional[GridLabPairedCycleEvidence] = None
    terminal_disposal: Optional[GridLabTerminalDispositionEvidence] = None
    warnings: list[str] = Field(default_factory=list)
    # Absent in evidence serialized before Ticket 58; the projection never
    # reconstructs missing trace records from equity or price curves.
    grid_trade_evidence: Optional[GridTradeSectionPayload] = None


class GridLabRunJobIdentity(_Block):
    code: str
    configuration: str
    dataset: str
    request: str
    cache_key: str


class GridLabRunJob(_Block):
    id: str
    status: Literal[
        "QUEUED", "RUNNING", "RESUMABLE", "COMPLETED", "CANCELLED", "FAILED"
    ]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    elapsed_seconds: int = Field(default=0, ge=0)
    progress: int = Field(ge=0, le=100)
    phase: str
    checkpoint: Optional[str] = None
    worker_history: list[dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None
    request: GridLabRunRequest
    identity: GridLabRunJobIdentity
    cache_hit: bool = False
    cached_from_job_id: Optional[str] = None
    result: Optional[GridLabRunEvidence] = None
    capacity: Optional[StudioJobCapacity] = None


class DatasetAnalysisResponse(_Block):
    dataset: StudioDatasetBrowserEntry
    range: StudioVerifiedRange
    artifact_id: Optional[str]
    report_id: Optional[str]
    profile: Literal["descriptive.v1"]
    freshness: datetime
    source_interval: Literal["1m"]
    source_rows: int
    returned_points: int
    downsampled: bool
    downsampling_method: Literal["none", "time_extrema.v1"]
    status: Literal["pending", "ready", "blocked"]
    quality: Optional[DatasetQuality]
    coverage: Optional["DatasetAnalysisCoverage"]
    failure_reasons: list[str]
    analysis: Optional["DatasetAnalysisDimensions"] = None


class DatasetAnalysisPoint(_Block):
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    normalized_performance: float
    return_: float = Field(alias="return")
    drawdown: float
    rolling_volatility: float
    high_low_range: float


class DatasetAnalysisDimensions(_Block):
    series: list[DatasetAnalysisPoint]
    statistics: "DatasetAnalysisStatistics"
    buy_and_hold: "DatasetBuyAndHold"
    regime_overlays: Optional[list[RegimeOverlaySegment]] = None


class DatasetAnalysisCoverage(_Block):
    start: datetime
    end: datetime


class DatasetAnalysisStatistics(_Block):
    observations: int
    mean_return: float
    return_std: float
    high: float
    low: float
    close: float


class DatasetBuyAndHold(_Block):
    total_return: float
    base_appreciation: float


class ImportDatasetBody(_Block):
    preview_id: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class DatasetQuality(_Block):
    rows: int
    gaps: int
    duplicates: int
    out_of_order: Optional[int]
    invalid_records: int


DatasetAnalysisResponse.model_rebuild()


class ParquetField(_Block):
    name: str
    type: str
    nullable: bool


class DatasetNormalization(_Block):
    identity: str
    format: Literal["parquet"]
    path: str
    sha256: str
    rows: int
    parquet_schema: list[ParquetField] = Field(
        alias="schema", serialization_alias="schema"
    )
    candle_sequence_sha256: str
    ordering: list[str]
    parent_dataset_id: Optional[str]
    resampling_rule: Optional[str]


class DatasetManifest(_Block):
    dataset_id: str
    manifest_sha256: str
    schema_version: str
    identity: dict[str, Any]
    venue: Literal["binance"]
    market: Literal["spot"]
    history_environment: Literal["production"]
    source_provider: str
    catalog_identity: Optional[str] = None
    symbol_metadata: Optional[dict[str, Any]] = None
    symbol: str
    event_kind: Literal["kline"]
    interval: Literal["1m"]
    requested_range: dict[str, datetime]
    coverage: dict[str, datetime]
    retrieved_at: datetime
    sources: list[dict[str, Any]]
    timestamp: dict[str, Any]
    quality: DatasetQuality
    normalization: DatasetNormalization
    venue_rule_snapshot_id: Optional[str]
    fee_snapshot_id: Optional[str]


class ManifestedBacktestBody(_Block):
    dataset_id: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    spec: BacktestRequest
    options: BacktestOptions = Field(default_factory=BacktestOptions)

    @model_validator(mode="after")
    def enforce_static_neutral_spot(self) -> ManifestedBacktestBody:
        grid = self.spec.grid
        margin = self.spec.margin
        if (
            self.spec.market_type != "spot"
            or grid.direction not in (None, "neutral")
            or grid.adaptive is True
            or grid.spacing == "atr"
            or (margin.leverage is not None and margin.leverage != 1)
            or margin.allow_short is True
            or self.spec.bootstrap.side == "SHORT"
        ):
            raise ValueError(
                "manifested production backtests accept only static neutral Spot "
                "without leverage or short exposure"
            )
        return self


class ProductionArchiveBacktestBody(_Block):
    dataset_id: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    start: AwareDatetime
    end: AwareDatetime
    spec: BacktestRequest
    options: BacktestOptions = Field(default_factory=BacktestOptions)

    @model_validator(mode="after")
    def enforce_neutral_spot(self) -> ProductionArchiveBacktestBody:
        grid = self.spec.grid
        margin = self.spec.margin
        if (
            self.spec.market_type != "spot"
            or grid.direction not in (None, "neutral")
            or grid.spacing == "atr"
            or (margin.leverage is not None and margin.leverage != 1)
            or margin.allow_short is True
            or self.spec.bootstrap.side == "SHORT"
            or self.end <= self.start
        ):
            raise ValueError(
                "synchronized production-archive backtests accept only neutral Spot "
                "without leverage or short exposure, over a non-empty UTC range"
            )
        return self


class GridPreviewBody(_Block):
    """Lightweight request to compute grid rung prices for the live preview."""

    spec: BacktestRequest = Field(default_factory=BacktestRequest)


ExperimentsJobRequest.model_rebuild()


class GridSearchBody(_Block):
    base: BacktestRequest = Field(default_factory=BacktestRequest)
    space: dict[str, list[Any]] = Field(default_factory=dict)
    objective: str = "deflated_sharpe"
    maximize: bool = True
    top_k: Optional[int] = Field(default=None, ge=1)


class WalkForwardBody(_Block):
    base: BacktestRequest = Field(default_factory=BacktestRequest)
    space: dict[str, list[Any]] = Field(default_factory=dict)
    n_splits: int = Field(default=4, ge=2, le=20)
    objective: str = "deflated_sharpe"


class WalkForwardEvidenceBody(_Block):
    """Strict Ticket 16 calendar walk-forward evidence request."""

    base: BacktestRequest = Field(default_factory=BacktestRequest)
    space: dict[str, list[Any]] = Field(default_factory=dict)
    objective: str = "deflated_sharpe"


class PanelRobustnessEvidenceBody(_Block):
    """Typed Ticket 17 panel/regime/adverse-execution evidence request."""

    base: BacktestRequest = Field(default_factory=BacktestRequest)
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific"
    qualification_policy_id: Literal[
        "candidate-qualification-policy/v1"
    ] = QUALIFICATION_POLICY_ID


class CandidateSelectionBody(_Block):
    """Typed, development-only Ticket 18 candidate-selection request."""

    base: BacktestRequest = Field(default_factory=BacktestRequest)
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific"
    qualification_policy_id: Literal[
        "candidate-qualification-policy/v1"
    ] = QUALIFICATION_POLICY_ID
    search_space: dict[str, list[Any]] = Field(default_factory=dict)
    seed: int = 18018
    trial_budget: int = Field(default=32, ge=1, le=512)
    ticket16_artifact: dict[str, Any] = Field(default_factory=dict)
    ticket17_artifact: dict[str, Any] = Field(default_factory=dict)
    dataset_identities: list[str] = Field(default_factory=list)
    fixed_assumptions: dict[str, Any] = Field(default_factory=dict)


class CandidateSelectionArtifact(_Block):
    """Stable serialized Ticket 18 report; nested trial details stay backend-owned."""

    schema: Literal["candidate-selection-artifact/v1"]  # type: ignore[assignment]
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ]
    qualification_policy_id: Literal[
        "candidate-qualification-policy/v1"
    ]
    status: Literal["ELIGIBLE_FOR_TICKET_20_HANDOFF", "NO_ELIGIBLE_CANDIDATE"]
    development_only: bool
    holdout_exposed: bool
    data_window_contract: dict[str, Any]
    promotion_allowed: Literal[False]
    selection_profile_identity: str
    trial_family_identity: str
    seed: int
    trial_budget: int
    fixed_assumptions: dict[str, Any]
    searchable_parameters: list[str]
    bounds: dict[str, Any]
    dataset_identities: list[str]
    dsr: dict[str, Any]
    upstream: dict[str, Optional[str]]
    trials: list[dict[str, Any]]
    recommended_candidate: Optional[dict[str, Any]]
    rejected_candidates: list[dict[str, Any]]
    finalist_rationale: Optional[str]
    methodology: Optional[dict[str, Any]] = None
    ticket20_handoff_eligible: bool
    identity: dict[str, str]


class MonteCarloBody(_Block):
    base: BacktestRequest = Field(default_factory=BacktestRequest)
    method: Literal["trades", "returns"] = "trades"
    n_sims: int = Field(default=2000, ge=100, le=20000)
    seed: int = 0


class RobustnessBody(_Block):
    base: BacktestRequest = Field(default_factory=BacktestRequest)
    space: dict[str, list[Any]] = Field(default_factory=dict)
    n_splits: int = Field(default=3, ge=2, le=12)
    mc_sims: int = Field(default=800, ge=100, le=10000)
