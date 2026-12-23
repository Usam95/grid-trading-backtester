"""Bounded local application configuration for Binance Spot Testnet runs."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
from concurrent.futures import Future
from dataclasses import dataclass, field, fields, is_dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from hashlib import sha256
import json
import os
from pathlib import Path
import queue
import re
import shutil
import threading
import time
from functools import partial
from typing import TYPE_CHECKING, Callable, TypedDict, TypeVar, Mapping, Protocol, Sequence
import uuid

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinanceHttpResponse,
    BinancePublicKlineRestTransport,
    BinancePublicMarketDataConfig,
    BinancePublicMarketDataEnvironment,
    BinancePublicMarketEvent,
    UrllibBinancePublicKlineRestTransport,
    parse_binance_public_klines_rest_page,
)
from gridlab.runtime.clock_ports import ClockCalibration, PlacementClock
from gridlab.runtime.contracts import (
    TESTNET_FILL_OBSERVATION_CANDIDATES,
    TESTNET_FILL_OBSERVATION_MAX_INTENTS,
    TESTNET_FILL_OBSERVATION_PROFILE,
)
from gridlab.runtime.contracts import (
    MAX_TESTNET_STRATEGY_MANAGED_CAPITAL_QUOTE,
    validate_testnet_active_duration_seconds,
)
from gridlab.runtime.testnet_active_monitor import TestnetActiveRunMonitor
from gridlab.runtime.testnet_clock_policy import TESTNET_CLOCK_POLICY
from gridlab.runtime.testnet_readiness import (
    TestnetReadinessDeadline,
    TestnetReadinessTrace,
    refusal_site,
)

if TYPE_CHECKING:
    from gridlab.canonical.configuration import StrategyConfiguration
    from gridlab.canonical.initial_epoch import (
        InitialEpochActivation,
        InitialEpochEconomicDiagnostic,
    )
    from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
    from gridlab.canonical.safety import ClockEvidence, SafetyEvaluation
    from gridlab.canonical.values import ExactDecimal
    from gridlab.runtime.binance_public import (
        BinanceGenerationStarted,
        BinancePublicMarketDataConnector,
    )
    from gridlab.runtime.contracts import (
        ManagedCommandIntent,
        RuntimeSeed,
        TestnetAccountState,
        TestnetExecution,
        TestnetOrderUpdate,
        TestnetDiagnosticQuoteEvidenceV1,
        TestnetDiagnosticReadinessV1,
        TestnetRuntimeContextV1,
        TestnetSafetyAccountingSnapshotV1,
    )
    from gridlab.runtime.isolated import IngressCapacityPolicy, SQLiteModeIsolatedRuntime
    from gridlab.runtime.market_data import BestBidOffer, MarketDataGeneration, MarketKline
    from gridlab.runtime.testnet import (
        BinanceTestnetAdapter,
        BinanceTestnetCredential,
        TestnetPlanPreview,
    )
    from gridlab.runtime.testnet_clock import BinanceSpotTestnetClock, TestnetClockCheck
    from gridlab.runtime.testnet_identity import TestnetAccountMarker, TestnetGeneration
    from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi, TestnetRestEvidence
    from gridlab.runtime.testnet_reconciliation import TestnetRestOverlapEvidence
    from gridlab.runtime.testnet_rules import TestnetVenueDiscoveryEvidence
    from gridlab.runtime.testnet_transport import TestnetRestTransport
    from gridlab.runtime.testnet_user_stream import (
        BinanceSpotTestnetUserDataStreamClient,
        TestnetUserDataStreamConnection,
        TestnetUserDataStreamSupervisor,
    )

    class _ModeCeilings(TypedDict, total=False):
        max_open_managed_orders: int
        max_new_placement_intents: int
        max_cumulative_submitted_notional_usdt: Decimal
        max_managed_capital_usdt: Decimal

    class _ConnectorOptions(TypedDict, total=False):
        wall_clock: Callable[[], DomainTime]
        monotonic_clock: Callable[[], float]
        diagnostic_observer: Callable[[Mapping[str, int | str]], None]

    class _Incident(TypedDict, total=False):
        count: int
        last_at: str
        last_reason: str
        details: Mapping[str, object]

    class _RestOptions(TypedDict, total=False):
        transport_factory: Callable[[], TestnetRestTransport]
        readiness_trace: TestnetReadinessTrace

    class _BootstrapOptions(TypedDict, total=False):
        readiness_trace: TestnetReadinessTrace
        receipt_clock: Callable[[], DomainTime]

    class _SessionOptions(TypedDict, total=False):
        cancel_only: bool
        monitor_trace: TestnetReadinessTrace

    class _RunnerOptions(TypedDict, total=False):
        checkpoint_after_first_reconciled_order: bool
        monitor_evidence_file: Path


@dataclass(frozen=True)
class _PersistedActivation:
    epoch: GridPlanEpoch | None


@dataclass(frozen=True)
class _ClockObservation:
    server_time_response: TestnetRestEvidence


_T = TypeVar("_T")


def _required(value: _T | None, name: str) -> _T:
    if value is None:
        raise RuntimeError(f"missing Testnet {name}")
    return value


TESTNET_CAPITAL_ACCOUNTING_DEFINITION = (
    "Quote available and reserved plus base inventory/backing inventory valued at the "
    "conservative current Testnet best bid, plus only explicitly allocated third-asset fee "
    "reserve quantities valued at fresh Testnet best bids. Count reservations and "
    "outcome-unknown submissions once; exclude unrelated whole-account balances."
)

_MAX_ORDER_NOTIONAL_USDT = Decimal("25")
_MAX_READINESS_SECONDS = 300
_MAX_ACTIVE_SECONDS = 300
_MAX_SMOKE_CUMULATIVE_NOTIONAL_USDT = Decimal("50")
_MAX_SMOKE_MANAGED_CAPITAL_USDT = Decimal("55")
_DEFAULT_STRATEGY_MANAGED_CAPITAL_USDT = Decimal("100")
_MIN_FEE_HEADROOM_USDT = Decimal("5")
_DEFAULT_GRID_PRINCIPAL_USDT = Decimal("10")
_MAX_MARKETABLE_DEVIATION_BPS = 50
_INITIAL_KLINE_BARS = 120
_REST_TIMEOUT_SECONDS = 10.0
_MAX_KLINE_RESPONSE_BYTES = 1024 * 1024
_MAX_TESTNET_BBO_AGE_SECONDS = 5
_TESTNET_KLINE_QUEUE_AGE_SECONDS = 15.0
_TESTNET_MARKET_SOURCE = "binance-testnet-public"
_TESTNET_APPLICATION_SOURCE_SHA256 = sha256(Path(__file__).read_bytes()).hexdigest()


def _testnet_quote_age(event: BinancePublicMarketEvent, at: DomainTime) -> timedelta:
    quote = event.best_bid_offer
    if quote is None:
        raise ValueError("Testnet quote age requires typed BBO evidence")
    if quote.received_time.value > at.value:
        return at.value - quote.received_time.value
    return at.value - quote.event_time.value


def _testnet_quote_identity(event: BinancePublicMarketEvent) -> str:
    if event.rest_depth_quote is not None:
        return event.source_event_key
    return event.source_payload_sha256


class TestnetMode(str, Enum):
    __test__ = False

    ORDER_SMOKE = "order-smoke"
    STRATEGY = "strategy"


@dataclass(frozen=True, slots=True)
class TestnetFeeReserveConfig:
    """One explicitly allocated third-asset fee reserve in native units."""

    __test__ = False

    asset: str
    quantity: Decimal

    def __post_init__(self) -> None:
        if (
            not isinstance(self.asset, str)
            or not self.asset.isascii()
            or not self.asset.isalnum()
            or self.asset != self.asset.upper()
            or len(self.asset) > 20
        ):
            raise ValueError("fee reserve asset must be an uppercase asset code")
        if type(self.quantity) is not Decimal or (
            not self.quantity.is_finite() or self.quantity <= 0
        ):
            raise ValueError("fee reserve quantity must be an exact positive decimal")


@dataclass(frozen=True, slots=True, repr=False)
class TestnetCredentialMaterial:
    """Credential material with a redacted representation for local integrations."""

    __test__ = False

    api_key: str = field(repr=False, compare=False)
    api_secret: str = field(repr=False, compare=False)
    credential_version: str = "local-env-v1"

    def __post_init__(self) -> None:
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise ValueError("a local Testnet API key is required")
        if not isinstance(self.api_secret, str) or not self.api_secret.strip():
            raise ValueError("a local Testnet API secret is required")
        if not isinstance(self.credential_version, str) or not self.credential_version.strip():
            raise ValueError("a non-secret local credential version is required")

    def __repr__(self) -> str:
        return (
            "TestnetCredentialMaterial(environment='testnet', "
            f"credential_version={self.credential_version!r}, secrets='[REDACTED]')"
        )

    def for_adapter(self):
        """Create the existing Testnet adapter credential at the use boundary."""
        from gridlab.runtime.testnet import BinanceTestnetCredential

        return BinanceTestnetCredential(
            api_key=self.api_key,
            api_secret=self.api_secret,
            key_vault_version=self.credential_version,
            environment="testnet",
            rest_base_url="https://testnet.binance.vision",
        )


class TestnetCredentialProvider(Protocol):
    def load(self, environ: Mapping[str, str] | None = None) -> TestnetCredentialMaterial: ...


class EnvironmentTestnetCredentialProvider:
    """Resolve local Testnet variables lazily, with process values taking precedence.

    The ignored `.env.testnet.local` file is read only when a caller explicitly
    requests credentials. Values are parsed in memory and never copied to the
    process environment or included in an error message.
    """

    api_key_variable = "GRIDLAB_TESTNET_API_KEY"
    api_secret_variable = "GRIDLAB_TESTNET_API_SECRET"
    version_variable = "GRIDLAB_TESTNET_CREDENTIAL_VERSION"

    def __init__(self, local_env_file: Path | None = None) -> None:
        self._local_env_file = local_env_file

    def _read_local_values(self) -> dict[str, str]:
        path = (
            self._local_env_file.expanduser()
            if self._local_env_file is not None
            else Path(__file__).resolve().parents[4] / ".env.testnet.local"
        )
        if not path.is_file():
            return {}
        values: dict[str, str] = {}
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            raise RuntimeError("could not read the local Testnet credential file") from exc
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if "=" not in stripped:
                raise RuntimeError("local Testnet credential file contains an invalid entry")
            name, value = stripped.split("=", 1)
            name = name.strip()
            if name not in {self.api_key_variable, self.api_secret_variable, self.version_variable}:
                continue
            if name in values:
                raise RuntimeError(
                    "local Testnet credential file contains a duplicate credential entry"
                )
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            values[name] = value
        return values

    def load(self, environ: Mapping[str, str] | None = None) -> TestnetCredentialMaterial:
        process_values = os.environ if environ is None else environ
        required_names = (self.api_key_variable, self.api_secret_variable)
        merged = self._read_local_values()
        # Explicit process entries, including empty strings, override the
        # file so a deliberate blank cannot silently fall back to a key.
        for name in (*required_names, self.version_variable):
            if name in process_values:
                merged[name] = process_values[name]
        values = merged
        api_key = values.get(self.api_key_variable)
        api_secret = values.get(self.api_secret_variable)
        if not api_key or not api_secret:
            raise RuntimeError(
                "local Testnet credentials are not configured; set the Testnet API key and secret in the process environment or ignored local credential file"
            )
        version = values.get(self.version_variable, "local-env-v1")
        return TestnetCredentialMaterial(
            api_key=api_key,
            api_secret=api_secret,
            credential_version=version,
        )


@dataclass(frozen=True, slots=True)
class TestnetApplicationIdentity:
    """Opaque, non-secret identifiers stable for one configured Testnet run."""

    __test__ = False

    run_id: str
    account_scope_id: str
    generation_id: str
    allocation_id: str

    def __post_init__(self) -> None:
        values = (self.run_id, self.account_scope_id, self.generation_id, self.allocation_id)
        if any(
            not isinstance(value, str)
            or len(value) != 71
            or not value.startswith("sha256:")
            or any(character not in "0123456789abcdef" for character in value[7:])
            for value in values
        ):
            raise ValueError("Testnet application identities must be opaque SHA-256 identities")
        if len(set(values)) != len(values):
            raise ValueError(
                "Testnet run, account, generation, and allocation identities must differ"
            )


@dataclass(frozen=True, slots=True)
class TestnetApplicationConfig:
    """Testnet-only settings that map into the runtime's persisted run limits."""

    __test__ = False

    mode: TestnetMode = TestnetMode.STRATEGY
    database_path: Path = Path(".studio/testnet/spot-runtime.sqlite3")
    symbol: str = "BTCUSDT"
    base_asset: str = "BTC"
    quote_asset: str = "USDT"
    readiness_deadline_seconds: int = _MAX_READINESS_SECONDS
    active_duration_seconds: int | None = None
    max_open_managed_orders: int | None = None
    max_new_placement_intents: int | None = None
    max_order_notional_usdt: Decimal = _MAX_ORDER_NOTIONAL_USDT
    max_cumulative_submitted_notional_usdt: Decimal | None = None
    max_managed_capital_usdt: Decimal | None = None
    fee_headroom_usdt: Decimal = _MIN_FEE_HEADROOM_USDT
    grid_quote_principal_usdt: Decimal | None = None
    initial_quote_allocation_usdt: Decimal | None = None
    initial_base_allocation: Decimal = Decimal("0")
    fee_reserves: tuple[TestnetFeeReserveConfig, ...] = ()
    marketable_limit_deviation_bps: int = _MAX_MARKETABLE_DEVIATION_BPS
    account_scope_label: str = "local-testnet-account"
    allocation_label: str = "grid-1"
    run_label: str = "run-1"
    fill_observation_candidate: str | None = None
    credential_provider: TestnetCredentialProvider = field(
        default_factory=EnvironmentTestnetCredentialProvider,
        repr=False,
        compare=False,
    )
    environment: str = field(default="testnet", init=False)
    initial_kline_bars: int = field(default=_INITIAL_KLINE_BARS, init=False)
    kline_response_timeout_seconds: float = field(default=_REST_TIMEOUT_SECONDS, init=False)
    max_kline_response_bytes: int = field(default=_MAX_KLINE_RESPONSE_BYTES, init=False)

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> TestnetApplicationConfig:
        """Load non-secret application settings without resolving credentials."""
        values = os.environ if environ is None else environ
        try:
            mode = TestnetMode(values.get("GRIDLAB_TESTNET_MODE", TestnetMode.STRATEGY.value))
        except ValueError as exc:
            raise ValueError("Testnet mode must be order-smoke or strategy") from exc
        return cls(
            mode=mode,
            fill_observation_candidate=values.get("GRIDLAB_TESTNET_FILL_CANDIDATE"),
            database_path=Path(
                values.get(
                    "GRIDLAB_TESTNET_DATABASE",
                    ".studio/testnet/spot-runtime.sqlite3",
                )
            ),
            symbol=values.get("GRIDLAB_TESTNET_SYMBOL", "BTCUSDT"),
            base_asset=values.get("GRIDLAB_TESTNET_BASE_ASSET", "BTC"),
            quote_asset=values.get("GRIDLAB_TESTNET_QUOTE_ASSET", "USDT"),
            readiness_deadline_seconds=_int_setting(
                values, "GRIDLAB_TESTNET_READINESS_SECONDS", _MAX_READINESS_SECONDS
            ),
            active_duration_seconds=_optional_int_setting(values, "GRIDLAB_TESTNET_ACTIVE_SECONDS"),
            max_open_managed_orders=_optional_int_setting(
                values, "GRIDLAB_TESTNET_MAX_OPEN_ORDERS"
            ),
            max_new_placement_intents=_optional_int_setting(
                values, "GRIDLAB_TESTNET_MAX_PLACEMENT_INTENTS"
            ),
            max_order_notional_usdt=_decimal_setting(
                values, "GRIDLAB_TESTNET_MAX_ORDER_USDT", _MAX_ORDER_NOTIONAL_USDT
            ),
            max_cumulative_submitted_notional_usdt=_optional_decimal_setting(
                values, "GRIDLAB_TESTNET_MAX_CUMULATIVE_SUBMITTED_USDT"
            ),
            max_managed_capital_usdt=_optional_decimal_setting(
                values, "GRIDLAB_TESTNET_MAX_MANAGED_CAPITAL_USDT"
            ),
            fee_headroom_usdt=_decimal_setting(
                values, "GRIDLAB_TESTNET_FEE_HEADROOM_USDT", _MIN_FEE_HEADROOM_USDT
            ),
            grid_quote_principal_usdt=_optional_decimal_setting(
                values,
                "GRIDLAB_TESTNET_GRID_PRINCIPAL_USDT",
            ),
            initial_quote_allocation_usdt=_optional_decimal_setting(
                values, "GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT"
            ),
            initial_base_allocation=_decimal_setting(
                values, "GRIDLAB_TESTNET_INITIAL_BASE_ALLOCATION", Decimal("0")
            ),
            fee_reserves=_fee_reserves_setting(values, "GRIDLAB_TESTNET_FEE_RESERVES"),
            marketable_limit_deviation_bps=_int_setting(
                values,
                "GRIDLAB_TESTNET_MARKETABLE_DEVIATION_BPS",
                _MAX_MARKETABLE_DEVIATION_BPS,
            ),
            account_scope_label=values.get(
                "GRIDLAB_TESTNET_ACCOUNT_SCOPE", "local-testnet-account"
            ),
            allocation_label=values.get("GRIDLAB_TESTNET_ALLOCATION", "grid-1"),
            run_label=values.get("GRIDLAB_TESTNET_RUN_LABEL", "run-1"),
        )

    def __post_init__(self) -> None:
        if isinstance(self.mode, str):
            try:
                object.__setattr__(self, "mode", TestnetMode(self.mode))
            except ValueError as exc:
                raise ValueError("Testnet mode must be order-smoke or strategy") from exc
        if not isinstance(self.mode, TestnetMode):
            raise TypeError("mode must be a TestnetMode")
        if not isinstance(self.database_path, Path):
            object.__setattr__(self, "database_path", Path(self.database_path))
        if not str(self.database_path).strip():
            raise ValueError("a separate Testnet runtime database path is required")
        if (
            not isinstance(self.symbol, str)
            or not self.symbol.isascii()
            or not self.symbol.isalnum()
        ):
            raise ValueError("symbol must be an uppercase Binance Spot symbol")
        if self.symbol != self.symbol.upper() or len(self.symbol) > 20:
            raise ValueError("symbol must be an uppercase Binance Spot symbol")
        for field_name in ("base_asset", "quote_asset"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.isascii() or not value.isalnum():
                raise ValueError(f"{field_name} must be a non-empty asset code")
            if value != value.upper() or len(value) > 20:
                raise ValueError(f"{field_name} must be an uppercase asset code")
        if self.quote_asset != "USDT" or self.symbol != f"{self.base_asset}USDT":
            raise ValueError(
                "Testnet limits are denominated in USDT; symbol must be the configured base asset plus USDT"
            )
        if type(self.fee_reserves) is not tuple or any(
            type(item) is not TestnetFeeReserveConfig for item in self.fee_reserves
        ):
            raise TypeError(
                "fee_reserves must be a tuple of explicit typed native-quantity reserves"
            )
        reserve_assets = tuple(item.asset for item in self.fee_reserves)
        if len(set(reserve_assets)) != len(reserve_assets):
            raise ValueError("each third-asset fee reserve may be configured only once")
        if any(asset in {self.base_asset, self.quote_asset} for asset in reserve_assets):
            raise ValueError("third-asset fee reserves must not reuse the grid base or quote asset")
        for field_name in (
            "account_scope_label",
            "allocation_label",
            "run_label",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip() or len(value) > 80:
                raise ValueError(
                    f"{field_name} must be a non-empty local label of at most 80 characters"
                )
        if type(self.readiness_deadline_seconds) is not int or not (
            1 <= self.readiness_deadline_seconds <= _MAX_READINESS_SECONDS
        ):
            raise ValueError("readiness deadline must be between 1 and 300 seconds")
        if self.fill_observation_candidate is not None and (
            self.fill_observation_candidate not in TESTNET_FILL_OBSERVATION_CANDIDATES
            or self.mode is not TestnetMode.STRATEGY
            or self.symbol != "ETHUSDT"
            or self.active_duration_seconds != 21_600
            or self.grid_quote_principal_usdt != Decimal("15")
            or self.initial_quote_allocation_usdt != Decimal("150")
            or self.initial_base_allocation != 0
            or self.fee_headroom_usdt != Decimal("5")
            or self.fee_reserves
        ):
            raise ValueError(
                "the fill-observation candidate requires the ETHUSDT 15/150 zero-base six-hour profile"
            )

        if self.mode is TestnetMode.ORDER_SMOKE:
            defaults = {
                "active_duration_seconds": _MAX_ACTIVE_SECONDS,
                "max_open_managed_orders": 1,
                "max_new_placement_intents": 2,
                "max_cumulative_submitted_notional_usdt": _MAX_SMOKE_CUMULATIVE_NOTIONAL_USDT,
                "max_managed_capital_usdt": _MAX_SMOKE_MANAGED_CAPITAL_USDT,
            }
            ceilings: _ModeCeilings = {
                "max_open_managed_orders": 1,
                "max_new_placement_intents": 2,
                "max_cumulative_submitted_notional_usdt": _MAX_SMOKE_CUMULATIVE_NOTIONAL_USDT,
                "max_managed_capital_usdt": _MAX_SMOKE_MANAGED_CAPITAL_USDT,
            }
        else:
            defaults = {
                "active_duration_seconds": _MAX_ACTIVE_SECONDS,
                "max_open_managed_orders": 4,
                "max_new_placement_intents": 8,
                "max_cumulative_submitted_notional_usdt": None,
                "max_managed_capital_usdt": _DEFAULT_STRATEGY_MANAGED_CAPITAL_USDT,
            }
            ceilings = {
                "max_open_managed_orders": 4,
                "max_new_placement_intents": (
                    TESTNET_FILL_OBSERVATION_MAX_INTENTS if self.fill_observation_candidate else 8
                ),
                "max_managed_capital_usdt": Decimal(MAX_TESTNET_STRATEGY_MANAGED_CAPITAL_QUOTE),
            }
        for field_name, default in defaults.items():
            if getattr(self, field_name) is None:
                object.__setattr__(self, field_name, default)

        validate_testnet_active_duration_seconds(
            "order_lifecycle_smoke" if self.mode is TestnetMode.ORDER_SMOKE else "strategy_run",
            self.active_duration_seconds,
        )
        for limit_name in ("max_open_managed_orders", "max_new_placement_intents"):
            value = getattr(self, limit_name)
            ceiling = ceilings[limit_name]
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError(f"{limit_name} cannot exceed the {ceiling} limit")

        if type(self.max_order_notional_usdt) is not Decimal or (
            not self.max_order_notional_usdt.is_finite()
            or not Decimal(0) < self.max_order_notional_usdt <= _MAX_ORDER_NOTIONAL_USDT
        ):
            raise ValueError("per-order notional must be positive and no greater than 25 USDT")
        if self.grid_quote_principal_usdt is None:
            object.__setattr__(
                self,
                "grid_quote_principal_usdt",
                min(_DEFAULT_GRID_PRINCIPAL_USDT, self.max_order_notional_usdt),
            )
        if type(self.fee_headroom_usdt) is not Decimal or (
            not self.fee_headroom_usdt.is_finite()
            or self.fee_headroom_usdt < _MIN_FEE_HEADROOM_USDT
        ):
            raise ValueError("fee headroom must reserve at least 5 USDT")
        if type(self.max_managed_capital_usdt) is not Decimal or (
            not self.max_managed_capital_usdt.is_finite()
            or self.max_managed_capital_usdt < self.fee_headroom_usdt
        ):
            raise ValueError("managed capital must include the configured fee headroom")
        managed_capital_ceiling = ceilings["max_managed_capital_usdt"]
        if self.max_managed_capital_usdt > managed_capital_ceiling:
            raise ValueError(
                f"managed capital cannot exceed the mode's fixed maximum of {managed_capital_ceiling} USDT"
            )
        if type(self.grid_quote_principal_usdt) is not Decimal or (
            not self.grid_quote_principal_usdt.is_finite()
            or not Decimal(0) < self.grid_quote_principal_usdt <= self.max_order_notional_usdt
        ):
            raise ValueError(
                "grid quote principal must be positive and no greater than the per-order cap"
            )
        if type(self.initial_base_allocation) is not Decimal or (
            not self.initial_base_allocation.is_finite() or self.initial_base_allocation < 0
        ):
            raise ValueError("initial base allocation must be a non-negative Decimal")
        quote_ceiling = self.max_managed_capital_usdt - self.fee_headroom_usdt
        if quote_ceiling <= self.grid_quote_principal_usdt:
            raise ValueError(
                "managed capital must cover fee headroom and the configured grid principal"
            )
        if self.mode is TestnetMode.ORDER_SMOKE:
            quote_ceiling -= self.grid_quote_principal_usdt
        if self.initial_quote_allocation_usdt is not None and (
            type(self.initial_quote_allocation_usdt) is not Decimal
            or not self.initial_quote_allocation_usdt.is_finite()
            or self.initial_quote_allocation_usdt <= 0
            or self.initial_quote_allocation_usdt > quote_ceiling
        ):
            raise ValueError(
                "initial quote allocation must be positive and fit the mode's managed-capital budget"
            )
        cumulative = self.max_cumulative_submitted_notional_usdt
        if cumulative is not None:
            if type(cumulative) is not Decimal or not cumulative.is_finite() or cumulative <= 0:
                raise ValueError("cumulative submitted notional must be a positive Decimal")
            if self.mode is TestnetMode.ORDER_SMOKE and cumulative > (
                _MAX_SMOKE_CUMULATIVE_NOTIONAL_USDT
            ):
                raise ValueError("smoke cumulative submitted notional cannot exceed 50 USDT")
            if self.mode is TestnetMode.STRATEGY:
                raise ValueError(
                    "strategy mode uses the managed-capital bound, not a cumulative cap"
                )
        if (
            type(self.marketable_limit_deviation_bps) is not int
            or not 0 <= self.marketable_limit_deviation_bps <= _MAX_MARKETABLE_DEVIATION_BPS
        ):
            raise ValueError("marketable-limit deviation cannot exceed 50 basis points")
        if not callable(getattr(self.credential_provider, "load", None)):
            raise TypeError("credential_provider must implement a local load method")

    def market_data_config(self) -> BinancePublicMarketDataConfig:
        return BinancePublicMarketDataConfig(
            symbol=self.symbol,
            additional_bbo_symbols=tuple(f"{reserve.asset}USDT" for reserve in self.fee_reserves),
            aggregate_trade_stream_enabled=False,
            raw_trade_stream_enabled=False,
            kline_1m_enabled=self.mode is TestnetMode.STRATEGY,
            testnet_kline_queue_age_seconds=(
                _TESTNET_KLINE_QUEUE_AGE_SECONDS if self.mode is TestnetMode.STRATEGY else None
            ),
            # The Testnet depth stream is event-driven; a quiet book can take
            # longer than the Paper 5 s default to emit the bridging update.
            depth_bridge_timeout_seconds=30.0,
            max_kline_response_bytes=self.max_kline_response_bytes,
            market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        )

    @property
    def required_bbo_symbols(self) -> frozenset[str]:
        return frozenset((self.symbol, *(f"{reserve.asset}USDT" for reserve in self.fee_reserves)))

    def runtime_identity(self, *, account_generation_id: str) -> TestnetApplicationIdentity:
        """Bind deterministic app scopes to an authenticated Testnet generation."""
        from gridlab.canonical._identity import content_identity

        if (
            not isinstance(account_generation_id, str)
            or len(account_generation_id) != 71
            or not account_generation_id.startswith("sha256:")
            or any(character not in "0123456789abcdef" for character in account_generation_id[7:])
        ):
            raise ValueError("account generation identity must come from Testnet marker evidence")
        database_scope = str(self.database_path.expanduser().resolve())
        account_scope_id = content_identity(
            "binance-spot-testnet-account-scope/v1",
            {
                "database_scope": database_scope,
                "account_label": self.account_scope_label,
                "symbol": self.symbol,
            },
        )
        generation_id = account_generation_id
        allocation_id = content_identity(
            "binance-spot-testnet-allocation/v1",
            {
                "account_scope_id": account_scope_id,
                "generation_id": generation_id,
                "allocation_label": self.allocation_label,
                "symbol": self.symbol,
                "base_allocation": str(self.initial_base_allocation),
                "fee_reserves": self.fee_reserves,
                "quote_allocation": (
                    str(self.initial_quote_allocation_usdt)
                    if self.initial_quote_allocation_usdt is not None
                    else None
                ),
            },
        )
        run_id = content_identity(
            "binance-spot-testnet-run/v1",
            {
                "allocation_id": allocation_id,
                "run_label": self.run_label,
                "mode": self.mode.value,
                "limits": self.runtime_limits(),
                "grid_quote_principal_usdt": str(self.grid_quote_principal_usdt),
                "marketable_limit_deviation_bps": self.marketable_limit_deviation_bps,
            },
        )
        return TestnetApplicationIdentity(
            run_id=run_id,
            account_scope_id=account_scope_id,
            generation_id=generation_id,
            allocation_id=allocation_id,
        )

    def runtime_limits(self):
        """Map launcher settings into the runtime's persisted, typed limits."""
        from gridlab.canonical.values import ExactDecimal
        from gridlab.runtime.contracts import TestnetRunLimitsV1

        purpose = (
            "order_lifecycle_smoke" if self.mode is TestnetMode.ORDER_SMOKE else "strategy_run"
        )
        cumulative = self.max_cumulative_submitted_notional_usdt
        return TestnetRunLimitsV1(
            schema_version="testnet-run-limits/v1",
            purpose=purpose,
            max_open_managed_orders=self.max_open_managed_orders,
            max_new_placement_intents=self.max_new_placement_intents,
            max_order_quote_notional=ExactDecimal.parse(
                str(self.max_order_notional_usdt), kind="quote_quantity"
            ),
            max_cumulative_quote_notional=(
                ExactDecimal.parse(str(cumulative), kind="quote_quantity")
                if cumulative is not None
                else None
            ),
            max_managed_capital_quote_equivalent=ExactDecimal.parse(
                str(self.max_managed_capital_usdt), kind="quote_quantity"
            ),
            fee_headroom_quote_equivalent=ExactDecimal.parse(
                str(self.fee_headroom_usdt), kind="quote_quantity"
            ),
            readiness_deadline_seconds=self.readiness_deadline_seconds,
            active_duration_seconds=self.active_duration_seconds,
            fill_observation_candidate=self.fill_observation_candidate,
        )

    @property
    def strategy_rung_count(self) -> int:
        """Use the canonical two-bound minimum for the passive smoke bootstrap."""
        if self.fill_observation_candidate is not None:
            return TESTNET_FILL_OBSERVATION_CANDIDATES[self.fill_observation_candidate][0]
        return 2 if self.mode is TestnetMode.ORDER_SMOKE else 3

    @property
    def strategy_geometry(self) -> tuple[str, str, str, str]:
        if self.fill_observation_candidate is None:
            from gridlab.runtime.testnet_bootstrap_policy import DEFAULT_TESTNET_GEOMETRY

            return DEFAULT_TESTNET_GEOMETRY
        _, normal, high = TESTNET_FILL_OBSERVATION_CANDIDATES[self.fill_observation_candidate]
        return normal, high, high, "0"

    @property
    def capital_accounting_definition(self) -> str:
        return TESTNET_CAPITAL_ACCOUNTING_DEFINITION


@dataclass(frozen=True, slots=True)
class TestnetSeedBuildResult:
    """The typed initial seed and immutable run context for one new Testnet run."""

    __test__ = False

    seed: RuntimeSeed
    context: TestnetRuntimeContextV1
    initial_quote_allocation_usdt: Decimal
    initial_base_allocation: ExactDecimal
    strategy_configuration: StrategyConfiguration | None
    activation: InitialEpochActivation | None
    market_data_generation: MarketDataGeneration | None
    market_data_generation_identity: str | None
    account_generation: TestnetGeneration
    account_origin_marker: TestnetAccountMarker
    initial_account_state: TestnetAccountState
    economic_diagnostic: InitialEpochEconomicDiagnostic | None = None


class TestnetMarketStartupIncident(RuntimeError):
    """A fatal public-market incident ended startup; carries only redacted bounded detail."""

    def __init__(
        self, *, kind: str, application_phase: str, rendered: str, incident: object
    ) -> None:
        self.kind = kind
        self.application_phase = application_phase
        self.rendered = rendered
        self.incident_detail = str(getattr(incident, "detail", ""))
        self.event_identity = getattr(incident, "event_identity", None)
        super().__init__("Testnet market connector reported fatal incident " + rendered)


def _startup_incident_report(
    config: "TestnetApplicationConfig", error: TestnetMarketStartupIncident
) -> dict[str, object]:
    fields: dict[str, str] = {}
    for part in error.incident_detail.split("; "):
        key, separator, value = part.partition("=")
        if separator:
            fields[key] = value
    frames_at_return = fields.get("reader_frames_observed_at_snapshot_return")
    return {
        "schema_version": "ticket-164-m3-startup-incident/v1",
        "outcome": "PREVIEW BLOCKED",
        "environment": "testnet",
        "symbol": config.symbol,
        "database": str(config.database_path),
        "startup_phase": error.application_phase,
        "failed_condition": error.kind,
        "event_identity": error.event_identity,
        "connector_detail_fields": fields,
        "reader_received_frames_during_snapshot": (
            int(frames_at_return) > 0
            if frames_at_return is not None and frames_at_return.isdigit()
            else None
        ),
        "order_actions": "none",
    }


def _retain_testnet_refusal_clock(
    error: Exception, clock_discipline: ClockCalibration | None
) -> None:
    from gridlab.runtime.testnet import TestnetStartRefusal

    if isinstance(error, TestnetStartRefusal) and clock_discipline is not None:
        error.details.setdefault("clock_sync", clock_discipline.report())


def _start_refusal_from(
    error: Exception,
    *,
    action: str,
    dispatch_started: bool,
):
    """Map a pre-dispatch START failure to a structured, fail-closed refusal."""
    from gridlab.runtime.testnet import TestnetStartRefusal

    if isinstance(error, TestnetStartRefusal):
        return error
    if action in {"start", "restart"} and not dispatch_started and isinstance(error, ValueError):
        return TestnetStartRefusal(
            "START_PRECONDITION_FAILED",
            str(error),
            details={"exception_type": type(error).__name__},
        )
    return None


class TestnetCanonicalPlanRejected(ValueError):
    """A canonical strategy plan was refused with its non-actionable operands."""

    def __init__(
        self,
        *,
        activation: InitialEpochActivation,
        economic_diagnostic: InitialEpochEconomicDiagnostic | None,
    ) -> None:
        self.activation = activation
        self.economic_diagnostic = economic_diagnostic
        failed_gates = tuple(
            f"{gate.name}={gate.reason}"
            for gate in getattr(activation, "gates", ())
            if getattr(getattr(gate, "outcome", None), "value", None) != "PASSED"
        )
        reasons = "; ".join(failed_gates) or "canonical Testnet plan was refused"
        super().__init__(f"canonical Testnet strategy plan was refused: {reasons}")


@dataclass(frozen=True, slots=True)
class TestnetStartupReadinessEvidence:
    """Current readiness facts collected before creating a new Testnet run."""

    __test__ = False

    clock_evidence: ClockEvidence
    private_stream_subscribed_at: DomainTime
    private_stream_subscription_id: int
    control_path_observed_at: DomainTime
    private_stream_observed_at: DomainTime | None = None

    def __post_init__(self) -> None:
        from gridlab.canonical.safety import ClockEvidence

        if type(self.clock_evidence) is not ClockEvidence:
            raise TypeError("Testnet startup requires typed observed clock evidence")
        if not isinstance(self.private_stream_subscribed_at, DomainTime):
            raise TypeError("Testnet startup requires authenticated private-stream receipt time")
        if (
            type(self.private_stream_subscription_id) is not int
            or self.private_stream_subscription_id < 0
        ):
            raise ValueError("Testnet private-stream subscription ID must be non-negative")
        if not isinstance(self.control_path_observed_at, DomainTime):
            raise TypeError("Testnet startup requires an observed local confirmation time")
        if self.private_stream_observed_at is not None and not isinstance(
            self.private_stream_observed_at, DomainTime
        ):
            raise TypeError("Testnet private-stream liveness must be a DomainTime value")


@dataclass(slots=True, repr=False)
class TestnetApplicationStartupSession:
    """Live Testnet startup resources retained for the bounded active session."""

    __test__ = False

    runtime: SQLiteModeIsolatedRuntime
    config: TestnetApplicationConfig
    credential: BinanceTestnetCredential = field(repr=False)
    rest_api: BinanceSpotTestnetRestApi = field(repr=False)
    market_pump: _TestnetMarketRecordPump | None = field(repr=False)
    private_client: BinanceSpotTestnetUserDataStreamClient | None = field(repr=False)
    private_connection: TestnetUserDataStreamConnection | None = field(repr=False)
    market_ingress: TestnetMarketDataRuntimeIngress | None = field(repr=False)
    active_market_generation: MarketDataGeneration | None
    latest_closed_klines: tuple[BinancePublicMarketEvent, ...]
    venue_rules: VenueRuleEvidence
    private_supervisor: TestnetUserDataStreamSupervisor | None = field(default=None, repr=False)
    private_stream_client: _InitialConnectionTestnetStreamClient | None = field(
        default=None, repr=False
    )
    private_frame_pump: _PrivateTestnetFramePump | None = field(default=None, repr=False)
    private_gap_open: threading.Event = field(default_factory=threading.Event, repr=False)
    market_gap_open: bool = False
    market_reconciled_symbols: set[str] = field(default_factory=set, repr=False)
    seed: RuntimeSeed | None = field(default=None, repr=False)
    rest_overlap_evidence: TestnetRestOverlapEvidence | None = field(default=None, repr=False)
    clock_evidence: ClockEvidence | None = field(default=None, repr=False)
    private_stream_subscribed_at: DomainTime | None = None
    private_stream_last_received_at: DomainTime | None = None
    current_best_bid_event: BinancePublicMarketEvent | None = field(default=None, repr=False)
    fee_reserve_best_bid_events: tuple[BinancePublicMarketEvent, ...] = field(
        default=(), repr=False
    )
    clock_discipline: ClockCalibration | None = field(default=None, repr=False)
    diagnostic_quote_evidence: TestnetDiagnosticQuoteEvidenceV1 | None = field(
        default=None, repr=False
    )
    economic_diagnostic: InitialEpochEconomicDiagnostic | None = field(default=None, repr=False)
    refresh_strategy_readiness: Callable[[], None] | None = field(default=None, repr=False)
    active_trace: TestnetReadinessTrace | None = field(default=None, repr=False)
    order_disabled: bool = False
    observation_incidents: dict[str, _Incident] = field(default_factory=dict)
    private_frames_processed: int = 0
    active_depth_snapshot_count: int = 0
    latest_active_depth_snapshot: dict[str, object] | None = None
    unsupported_active_market_record: dict[str, str] | None = None
    strategy_checks: int = 0
    latest_strategy_state: str | None = None
    latest_strategy_reason: str | None = None

    def start_quote_grid_preview(self, variant: str, *, bootstrap: bool = False):
        """Create a decision-only stream from admitted history, without START authority."""
        from gridlab.canonical.quote_grid import GridBudget
        from gridlab.runtime.testnet_quote_grid import QuoteGridSession

        config, rules = self.config, self.venue_rules
        allocation = config.initial_quote_allocation_usdt
        if (
            config.mode is not TestnetMode.STRATEGY
            or config.initial_base_allocation != 0
            or allocation is None
            or config.max_managed_capital_usdt is None
            or config.max_open_managed_orders is None
            or config.max_order_notional_usdt is None
            or config.grid_quote_principal_usdt is None
            or allocation > config.max_managed_capital_usdt
            or self.market_gap_open
            or self.private_gap_open.is_set()
            or rules.environment != "testnet"
            or rules.contradictory
            or rules.foreign_open_orders
            or rules.symbol_status != "TRADING"
            or not rules.spot_trading_allowed
        ):
            raise ValueError("quote grid needs uninterrupted, quote-only Testnet inputs")
        slots = min(
            8,
            config.max_open_managed_orders,
            rules.max_open_orders if rules.max_open_orders is not None else 8,
        )
        budget = GridBudget(
            allocation=allocation,
            reserve=max(config.fee_headroom_usdt, allocation * Decimal("0.20")),
            target=min(config.max_order_notional_usdt, config.grid_quote_principal_usdt),
            slots=slots,
            active_buys=min(3, slots),
            bootstrap=bootstrap,
            tick=rules.tick_size.decimal,
            step=rules.step_size.decimal,
            minimum=rules.minimum_notional.decimal,
        )
        history = self.runtime.testnet_latest_closed_klines(limit=60)
        if len(history) != 60:
            raise ValueError("quote grid needs sixty admitted minutes")
        session = QuoteGridSession(
            variant,
            history[0].open_time_ms,
            budget,
            symbol=config.symbol,
            quote_asset=config.quote_asset,
        )
        for candle in history:
            session.candle(candle)
        return session

    def current_safety_evaluation(
        self, *, control_path_observed_at: DomainTime
    ) -> SafetyEvaluation:
        """Evaluate current safety from the retained, typed Testnet evidence."""
        if getattr(getattr(self.seed, "active_epoch", None), "epoch_id", None) is None:
            raise RuntimeError(
                "epoch-free diagnostic Testnet runs use diagnostic readiness, not strategy safety"
            )
        return _derive_testnet_session_safety_evaluation(
            self,
            control_path_observed_at=control_path_observed_at,
        )

    def require_strategy_still_eligible(self, *, at: DomainTime) -> None:
        """Refuse START when current closed-Kline evidence no longer supports the preview.

        The persisted epoch stays the immutable reviewed input. This only re-runs
        the canonical adaptation classification on the session's current closed
        Klines (the same 120-bar basis as the preview) and never substitutes orders.
        """
        from dataclasses import replace as dataclass_replace

        from gridlab.canonical.adaptation import decide_adaptation
        from gridlab.canonical.candle_simulation import build_observation_from_closed_candles
        from gridlab.canonical.events import EventSource
        from gridlab.runtime.testnet import TestnetStartRefusal

        epoch = getattr(self.seed, "active_epoch", None)
        if epoch is None:
            raise RuntimeError("strategy eligibility requires a strategy epoch")
        candles = tuple(
            event.closed_kline.candle_bar
            for event in self.latest_closed_klines
            if event.closed_kline is not None
        )
        if len(candles) != len(self.latest_closed_klines) or not candles:
            raise ValueError("current closed Kline evidence is unavailable for START revalidation")
        if any(
            current.sequence != previous.sequence + 1
            for previous, current in zip(candles, candles[1:])
        ):
            raise ValueError("current closed Kline evidence is not continuous")
        policy = epoch.configuration.adaptation_policy
        observation = build_observation_from_closed_candles(
            policy=policy,
            candles=candles,
            decision_time=at,
            source=EventSource(
                system=_TESTNET_MARKET_SOURCE,
                stream="kline_1m:start-revalidation",
            ),
        )
        current = decide_adaptation(policy, dataclass_replace(observation, prior_decision=None), at)
        self.strategy_checks += 1
        self.latest_strategy_state = current.state.value
        self.latest_strategy_reason = current.reason
        details = {
            "previewed_state": epoch.decision.state.value,
            "current_state": current.state.value,
            "current_reason": current.reason,
            "latest_closed_kline_close": candles[-1].closed_at.value.isoformat(),
        }
        if current.state.value == "UNCERTAIN":
            raise TestnetStartRefusal(
                "CLASSIFICATION_UNCONFIRMED",
                "current market classification is unconfirmed: " + current.reason,
                details=details,
            )
        if current.state is not epoch.decision.state or not current.permits_exposure_increasing_buy:
            raise TestnetStartRefusal(
                "STRATEGY_ELIGIBILITY_CHANGED",
                "market classification changed after preview; the approved plan is obsolete",
                details=details,
            )

    def current_diagnostic_readiness(self, *, control_path_observed_at: DomainTime) -> object:
        """Refresh exact REST evidence for one quote-only diagnostic decision boundary."""
        if getattr(getattr(self.seed, "active_epoch", None), "epoch_id", None) is not None:
            raise RuntimeError("strategy Testnet runs do not accept diagnostic readiness")
        return _refresh_testnet_diagnostic_readiness(
            self,
            control_path_observed_at=control_path_observed_at,
        )

    def close(self) -> None:
        failures: list[Exception] = []
        for resource in (
            self.private_frame_pump,
            self.private_stream_client,
            self.private_connection,
            self.market_pump,
        ):
            if resource is None:
                continue
            try:
                resource.close()
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise RuntimeError(
                "Testnet application session resources did not close cleanly"
            ) from failures[0]


def build_testnet_runtime_seed(
    *,
    config: TestnetApplicationConfig,
    market_data_generation: MarketDataGeneration,
    account_generation: TestnetGeneration,
    account_origin_marker: TestnetAccountMarker,
    closed_kline_events: tuple[BinancePublicMarketEvent, ...],
    current_best_bid_event: BinancePublicMarketEvent,
    fee_reserve_best_bid_events: tuple[BinancePublicMarketEvent, ...] = (),
    fee_reserve_venue_rules: Mapping[str, VenueRuleEvidence] | None = None,
    venue_rules: VenueRuleEvidence,
    rest_evidence: TestnetRestOverlapEvidence,
    safety_evaluation: SafetyEvaluation | None = None,
    startup_readiness: TestnetStartupReadinessEvidence | None = None,
    decision_time: DomainTime,
) -> TestnetSeedBuildResult:
    """Build a new-run seed only from current, typed Binance Spot Testnet evidence.

    This function is deliberately a pure composition boundary: callers collect
    public/private Testnet evidence through their explicit transports and pass
    the typed evidence here. It never resolves credentials or performs I/O.
    Restart must reopen the original seed snapshot stored by the runtime.
    """
    from gridlab.canonical._identity import content_identity
    from gridlab.canonical.candle_simulation import build_observation_from_closed_candles
    from gridlab.canonical.configuration import Spacing, StrategyConfiguration
    from gridlab.canonical.events import EventSource
    from gridlab.canonical.initial_epoch import (
        BootstrapEvidence,
        PlanAdmissionContext,
        derive_initial_epoch_with_economic_diagnostic,
    )
    from gridlab.canonical.operator_controls import InventoryBasis
    from gridlab.canonical.plan import VenueRuleEvidence
    from gridlab.canonical.safety import (
        EvidenceClass,
        EvidenceCondition,
        SafetyEvaluation,
        SafetyPosture,
    )
    from gridlab.canonical.values import ExactDecimal
    from gridlab.runtime.testnet_bootstrap_policy import default_testnet_bootstrap_policy
    from gridlab.runtime.contracts import (
        RuntimeSeed,
        TestnetAccountState,
        TestnetRunLimitsV1,
        TestnetRuntimeContextV1,
    )
    from gridlab.runtime.market_data import MarketDataGeneration
    from gridlab.runtime.testnet import (
        TestnetAccountMarker,
        TestnetGeneration,
        TestnetStartRefusal,
    )
    from gridlab.runtime.testnet_reconciliation import TestnetRestOverlapEvidence

    if not isinstance(config, TestnetApplicationConfig):
        raise TypeError("Testnet seed factory requires Testnet application config")
    if not isinstance(decision_time, DomainTime):
        raise TypeError("Testnet seed factory requires a typed decision time")
    if type(market_data_generation) is not MarketDataGeneration:
        raise TypeError("Testnet seed factory requires a typed market-data generation")
    if type(account_generation) is not TestnetGeneration:
        raise TypeError("Testnet seed factory requires authenticated account generation evidence")
    if type(account_origin_marker) is not TestnetAccountMarker:
        raise TypeError("Testnet seed factory requires the generation's origin account marker")
    if (
        account_generation.origin_marker_id != account_origin_marker.marker_id
        or account_generation.closure_reason is not None
        or account_generation.established_at.value > decision_time.value
    ):
        raise ValueError("Testnet account generation is not bound to its origin marker")
    if account_origin_marker.update_time_ms > int(decision_time.value.timestamp() * 1000):
        raise ValueError("Testnet account origin marker is from the future")
    market_config = config.market_data_config()
    if (
        market_data_generation.source_name != _TESTNET_MARKET_SOURCE
        or market_data_generation.endpoint != market_config.websocket_endpoint
        or market_data_generation.continuity != "new"
        or market_data_generation.predecessor_identity is not None
        or market_data_generation.ended_at is not None
    ):
        raise ValueError("a new run requires its initial open Testnet public market generation")
    if market_data_generation.started_at.value > decision_time.value:
        raise ValueError("Testnet market generation cannot start after the seed decision time")

    if (
        type(closed_kline_events) is not tuple
        or len(closed_kline_events) != config.initial_kline_bars
    ):
        raise ValueError("new Testnet strategy seed requires exactly 120 closed Kline events")
    candles = []
    for event in closed_kline_events:
        if (
            type(event) is not BinancePublicMarketEvent
            or event.kind.value != "KLINE"
            or event.generation_identity != market_data_generation.source_identity
            or event.symbol != config.symbol
            or event.canonical_event is None
            or event.canonical_event.source.system != _TESTNET_MARKET_SOURCE
            or event.closed_kline is None
            or event.closed_kline.symbol != config.symbol
            or event.closed_kline.interval != "1m"
        ):
            raise ValueError("seed candles must be closed Testnet Klines from the run generation")
        candles.append(event.closed_kline.candle_bar)
    for previous, current in zip(candles, candles[1:]):
        if current.sequence != previous.sequence + 1:
            raise ValueError("Testnet seed Klines must be continuous one-minute candles")
    if candles[-1].closed_at.value > decision_time.value:
        raise ValueError("Testnet Kline history cannot extend past the seed decision time")

    if (
        type(current_best_bid_event) is not BinancePublicMarketEvent
        or current_best_bid_event.kind.value != "BBO"
        or current_best_bid_event.generation_identity != market_data_generation.source_identity
        or current_best_bid_event.symbol != config.symbol
        or current_best_bid_event.best_bid_offer is None
    ):
        raise ValueError("Testnet allocation requires a same-generation public best-bid event")
    bbo_age = _testnet_quote_age(current_best_bid_event, decision_time)
    if bbo_age < timedelta(0) or bbo_age > timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS):
        raise ValueError("Testnet best bid is missing or stale for allocation valuation")
    try:
        best_bid = Decimal(current_best_bid_event.best_bid_offer.bid_price)
        best_ask = Decimal(current_best_bid_event.best_bid_offer.ask_price)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("Testnet best bid and ask must be exact decimal strings") from exc
    if not best_bid.is_finite() or not best_ask.is_finite() or best_bid <= 0 or best_ask < best_bid:
        raise ValueError("Testnet best bid/ask is not a valid executable market observation")

    if type(venue_rules) is not VenueRuleEvidence:
        raise TypeError("Testnet seed requires typed venue-rule evidence")
    if (
        venue_rules.environment != "testnet"
        or venue_rules.observed_at.value > decision_time.value
        or decision_time.value - venue_rules.observed_at.value > timedelta(minutes=15)
        or venue_rules.symbol_status != "TRADING"
        or not venue_rules.spot_trading_allowed
        or not venue_rules.limit_maker_supported
        or venue_rules.contradictory
        or venue_rules.foreign_open_orders != 0
    ):
        raise ValueError("current Testnet venue rules do not admit a clean Spot seed")

    if type(rest_evidence) is not TestnetRestOverlapEvidence:
        raise TypeError("Testnet seed requires current typed REST overlap evidence")
    account_state = rest_evidence.account_state
    if type(account_state) is not TestnetAccountState:
        raise TypeError("Testnet seed requires a complete REST account snapshot")
    from gridlab.runtime.testnet import (
        decode_testnet_account_state,
        testnet_account_marker_from_rest_snapshot,
    )

    import hashlib

    try:
        account_raw_body = json.loads(rest_evidence.account_evidence.raw_payload)
        open_orders_raw_body = json.loads(rest_evidence.open_orders_evidence.raw_payload)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(
            "Testnet account marker requires parseable exact REST response bodies"
        ) from exc
    raw_update_time = (
        account_raw_body.get("updateTime") if isinstance(account_raw_body, Mapping) else None
    )

    if (
        rest_evidence.account_evidence.status_code != 200
        or rest_evidence.account_evidence.method != "GET"
        or rest_evidence.account_evidence.path != "/api/v3/account"
        or rest_evidence.open_orders_evidence.status_code != 200
        or rest_evidence.open_orders_evidence.method != "GET"
        or rest_evidence.open_orders_evidence.path != "/api/v3/openOrders"
        or not isinstance(rest_evidence.account_evidence.body, Mapping)
        or type(rest_evidence.open_orders_evidence.body) is not list
        or rest_evidence.open_orders_evidence.body != []
        or account_raw_body != rest_evidence.account_evidence.body
        or open_orders_raw_body != rest_evidence.open_orders_evidence.body
        or hashlib.sha256(rest_evidence.account_evidence.raw_payload.encode("utf-8")).hexdigest()
        != account_state.source_payload_sha256.removeprefix("sha256:")
        or account_state.received_time != rest_evidence.account_evidence.received_at
        or type(raw_update_time) is not int
        or int(account_state.exchange_update_time.value.timestamp() * 1000) != raw_update_time
    ):
        raise ValueError(
            "Testnet origin marker requires exact successful REST account/openOrders evidence"
        )
    decoded_account_state = decode_testnet_account_state(
        account_raw_body,
        account_scope_id=account_state.account_scope_id,
        generation_id=account_state.generation_id,
        received_at=rest_evidence.account_evidence.received_at,
        source_channel="binance-testnet-rest-account-snapshot",
        source_payload=rest_evidence.account_evidence.raw_payload,
    )
    if decoded_account_state != account_state:
        raise ValueError("typed Testnet account state differs from its exact REST response body")
    observed_origin_marker = testnet_account_marker_from_rest_snapshot(
        rest_evidence.account_evidence.body,
        rest_evidence.open_orders,
    )
    if observed_origin_marker != account_origin_marker:
        raise ValueError("Testnet account generation origin marker differs from its REST snapshot")
    identity = config.runtime_identity(account_generation_id=account_generation.generation_id)
    if (
        account_state.environment != "testnet"
        or account_state.observation_kind != "account_snapshot"
        or account_state.account_scope_id != identity.account_scope_id
        or account_state.generation_id != identity.generation_id
        or account_state.source_channel != "binance-testnet-rest-account-snapshot"
        or rest_evidence.open_orders
        or not rest_evidence.trade_history_complete
    ):
        raise ValueError(
            "new Testnet run requires reconciled, scoped account evidence and no open orders"
        )
    for evidence, expected_path in (
        (rest_evidence.account_evidence, "/api/v3/account"),
        (rest_evidence.open_orders_evidence, "/api/v3/openOrders"),
    ):
        if (
            evidence.method != "GET"
            or evidence.path != expected_path
            or evidence.status_code != 200
            or evidence.received_at.value > decision_time.value
            or decision_time.value - evidence.received_at.value
            > timedelta(seconds=config.readiness_deadline_seconds)
        ):
            raise ValueError("current Testnet REST account/open-order evidence is required")
    if (
        account_state.received_time.value > decision_time.value
        or decision_time.value - account_state.received_time.value
        > timedelta(seconds=config.readiness_deadline_seconds)
        or rest_evidence.account_evidence.received_at != account_state.received_time
    ):
        raise ValueError("Testnet account snapshot is outside the readiness deadline")

    balances = {item.asset: item for item in account_state.balances}
    quote_balance = balances.get(config.quote_asset)
    base_balance = balances.get(config.base_asset)
    quote_free = quote_balance.free.decimal if quote_balance is not None else Decimal("0")
    base_free = base_balance.free.decimal if base_balance is not None else Decimal("0")
    base_allocation_decimal = config.initial_base_allocation
    if base_allocation_decimal > base_free:
        raise ValueError("configured base allocation exceeds free Testnet account balance")
    base_value_quote = base_allocation_decimal * best_bid
    reserve_marks: dict[str, Decimal] = {}
    reserve_symbols = {f"{item.asset}USDT": item for item in config.fee_reserves}
    fee_rules = dict(fee_reserve_venue_rules or {})
    if set(fee_rules) != set(reserve_symbols):
        raise ValueError(
            "each configured third-asset reserve requires current Testnet symbol rules"
        )
    if any(
        getattr(rules, "environment", None) != "testnet"
        or getattr(rules, "symbol_status", None) != "TRADING"
        or getattr(rules, "spot_trading_allowed", None) is not True
        or getattr(rules, "symbol", symbol) != symbol
        for symbol, rules in fee_rules.items()
    ):
        raise ValueError("fee reserve conversion symbols must be tradable on Spot Testnet")
    if len(fee_reserve_best_bid_events) != len(config.fee_reserves):
        raise ValueError("each configured third-asset fee reserve requires a current Testnet BBO")
    for event in fee_reserve_best_bid_events:
        if (
            type(event) is not BinancePublicMarketEvent
            or event.kind.value != "BBO"
            or event.generation_identity != market_data_generation.source_identity
            or event.symbol not in reserve_symbols
            or event.best_bid_offer is None
        ):
            raise ValueError(
                "fee reserve valuation requires its BBO from the active Testnet generation"
            )
        age = _testnet_quote_age(event, decision_time)
        if age < timedelta(0) or age > timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS):
            raise ValueError("fee reserve best bid is stale or future-dated")
        if event.symbol in reserve_marks:
            raise ValueError("fee reserve valuation contains a duplicate public BBO")
        reserve_marks[event.symbol] = Decimal(event.best_bid_offer.bid_price)
    if set(reserve_marks) != set(reserve_symbols):
        raise ValueError("fee reserve valuation is incomplete for the configured native assets")
    fee_reserve_quote_equivalent = Decimal("0")
    for symbol, reserve in reserve_symbols.items():
        balance = balances.get(reserve.asset)
        available = balance.free.decimal if balance is not None else Decimal("0")
        if available < reserve.quantity:
            raise ValueError("configured third-asset fee reserve exceeds its free Testnet balance")
        fee_reserve_quote_equivalent += reserve.quantity * reserve_marks[symbol]
    assert config.max_managed_capital_usdt is not None
    quote_allocation_ceiling = (
        config.max_managed_capital_usdt
        - config.fee_headroom_usdt
        - base_value_quote
        - fee_reserve_quote_equivalent
    )
    if quote_allocation_ceiling <= 0:
        raise ValueError(
            "Testnet allocation leaves no quote capital after inventory and fee headroom"
        )
    quote_allocation = config.initial_quote_allocation_usdt
    if quote_allocation is None:
        raise ValueError(
            "new Testnet runs require an explicit initial quote allocation; "
            "the launcher will not allocate the account's free balance automatically"
        )
    if quote_allocation > quote_allocation_ceiling:
        raise ValueError("initial quote allocation exceeds the Testnet managed-capital bound")
    if quote_allocation > quote_free:
        raise ValueError("configured quote allocation exceeds free Testnet account balance")
    if (
        quote_allocation
        + base_value_quote
        + config.fee_headroom_usdt
        + fee_reserve_quote_equivalent
        > config.max_managed_capital_usdt
    ):
        raise ValueError("allocated quote, base inventory, and fee headroom exceed Testnet capital")

    inventory_quantity = ExactDecimal.parse(
        format(base_allocation_decimal, "f"), kind="base_quantity"
    )
    inventory_basis = InventoryBasis(
        basis_id=content_identity(
            "binance-spot-testnet-inventory-basis/v1",
            {
                "account_state_identity": account_state.state_identity,
                "allocation_id": identity.allocation_id,
                "quantity": inventory_quantity,
            },
        ),
        source=f"binance-testnet-rest-account-snapshot:{account_state.state_identity}",
        base_asset=config.base_asset,
        quantity=inventory_quantity,
        authoritative=True,
        reconciled_at=account_state.received_time,
    )
    bootstrap_evidence = BootstrapEvidence(
        schema_version="bootstrap-evidence/v1",
        complete=True,
        net_base_confirmed=inventory_quantity,
        evidence_id=content_identity(
            "binance-spot-testnet-bootstrap-evidence/v1",
            {
                "account_state_identity": account_state.state_identity,
                "allocation_id": identity.allocation_id,
                "inventory_basis_id": inventory_basis.basis_id,
            },
        ),
    )

    reference_price = ExactDecimal.parse(candles[-1].close.source, kind="price")
    bootstrap_policy = default_testnet_bootstrap_policy(config.strategy_geometry)
    policy = bootstrap_policy.adaptation_policy
    if quote_allocation <= config.fee_headroom_usdt:
        raise ValueError(
            "explicit Testnet quote allocation must cover fee headroom and grid obligations"
        )
    # The canonical quote envelope represents only explicitly allocated quote
    # assets. Base inventory and third-asset fee reserves remain separately
    # valued in the managed-capital check above.
    strategy_capital_ceiling = quote_allocation

    strategy_configuration = StrategyConfiguration(
        schema_version="strategy-configuration/v1",
        symbol=config.symbol,
        base_asset=config.base_asset,
        quote_asset=config.quote_asset,
        adaptation_policy=policy,
        rung_count=config.strategy_rung_count,
        spacing=Spacing.GEOMETRIC,
        fixed_quote_principal=ExactDecimal.parse(
            format(config.grid_quote_principal_usdt, "f"), kind="quote_quantity"
        ),
        maker_fee=bootstrap_policy.maker_fee,
        taker_fee=bootstrap_policy.taker_fee,
        maximum_quote_capital=ExactDecimal.parse(
            format(strategy_capital_ceiling, "f"), kind="quote_quantity"
        ),
        fee_reserve=ExactDecimal.parse(
            format(config.fee_headroom_usdt, "f"), kind="quote_quantity"
        ),
        stop_price=ExactDecimal.parse(
            format(reference_price.decimal * bootstrap_policy.stop_price_ratio.decimal, "f"),
            kind="price",
        ),
        lower_bound_limit=ExactDecimal.parse(
            format(reference_price.decimal * bootstrap_policy.lower_bound_ratio.decimal, "f"),
            kind="price",
        ),
        upper_bound_limit=ExactDecimal.parse(
            format(reference_price.decimal * bootstrap_policy.upper_bound_ratio.decimal, "f"),
            kind="price",
        ),
        execution_policy_id=content_identity(
            "binance-spot-testnet-limit-maker-policy/v1",
            {
                "max_order_quote_notional": config.max_order_notional_usdt,
                "marketable_limit_deviation_bps": config.marketable_limit_deviation_bps,
            },
        ),
        risk_profile_id=content_identity(
            "binance-spot-testnet-bounded-risk-profile/v1",
            {
                "managed_capital_usdt": config.max_managed_capital_usdt,
                "fee_headroom_usdt": config.fee_headroom_usdt,
                "grid_quote_principal_usdt": config.grid_quote_principal_usdt,
                "quote_allocation_usdt": quote_allocation,
                "base_allocation": inventory_quantity,
                "fee_reserves": config.fee_reserves,
                "fee_reserve_marks_usdt": {
                    symbol: str(price) for symbol, price in sorted(reserve_marks.items())
                },
                "fee_reserve_venue_rule_ids": {
                    symbol: getattr(rules, "evidence_id")
                    for symbol, rules in sorted(fee_rules.items())
                },
            },
        ),
    )
    observation = build_observation_from_closed_candles(
        policy=policy,
        candles=tuple(candles),
        decision_time=decision_time,
        source=EventSource(
            system=_TESTNET_MARKET_SOURCE,
            stream=f"kline_1m:{market_data_generation.source_identity}",
        ),
    )
    # Ticket 164 starts from the supported buy-side bootstrap. Paired sell
    # orders are created by canonical follow-on decisions after authenticated
    # fills establish their rung provenance.
    initial_roles = ("BUY",)
    activation, economic_diagnostic = derive_initial_epoch_with_economic_diagnostic(
        configuration=strategy_configuration,
        observation=observation,
        decision_time=decision_time,
        activation_price=observation.reference_price,
        derivation_causation_id=observation.observation_id,
        venue_rules=venue_rules,
        bootstrap_evidence=bootstrap_evidence,
        admission_context=PlanAdmissionContext.initial(),
        initial_roles=initial_roles,
    )
    if activation.epoch is None or not activation.ladder_placement_allowed:
        raise TestnetCanonicalPlanRejected(
            activation=activation,
            economic_diagnostic=economic_diagnostic,
        )
    planned_quote = activation.epoch.plan.allocation_assumptions.quote_allocation.decimal
    planned_fee_reserve = activation.epoch.plan.allocation_assumptions.fee_reserve.decimal
    if planned_quote + planned_fee_reserve > quote_allocation:
        raise ValueError(
            "canonical Testnet plan and fee reserve exceed the explicitly allocated quote budget"
        )

    if safety_evaluation is None:
        if not isinstance(startup_readiness, TestnetStartupReadinessEvidence):
            raise TypeError(
                "new Testnet seed requires either a current safety evaluation or collected startup readiness evidence"
            )
        safety_evaluation = _derive_testnet_startup_safety_evaluation(
            config=config,
            activation=activation,
            venue_rules=venue_rules,
            rest_evidence=rest_evidence,
            closed_kline_events=closed_kline_events,
            current_best_bid_event=current_best_bid_event,
            fee_reserve_quote_equivalent=fee_reserve_quote_equivalent,
            startup_readiness=startup_readiness,
            decision_time=decision_time,
        )
    if type(safety_evaluation) is not SafetyEvaluation:
        raise TypeError("Testnet seed requires a typed current safety evaluation")
    expected_evidence = {item.value for item in EvidenceClass}
    freshness_by_class = {item.evidence_class.value: item for item in safety_evaluation.freshness}
    if (
        safety_evaluation.decision_time != decision_time
        or safety_evaluation.venue_evidence_id != venue_rules.evidence_id
        or safety_evaluation.posture is not SafetyPosture.NORMAL
        or not safety_evaluation.placement_allowed
        or safety_evaluation.global_stop_latched
        or safety_evaluation.daily_loss_latched
        or safety_evaluation.run_drawdown_latched
        or set(freshness_by_class) != expected_evidence
        or any(
            item.condition is not EvidenceCondition.HEALTHY
            or item.observed_at is None
            or item.observed_at.value > decision_time.value
            or decision_time.value - item.observed_at.value
            > timedelta(seconds=config.readiness_deadline_seconds)
            for item in freshness_by_class.values()
        )
    ):
        raise TestnetStartRefusal(
            "SAFETY_POSTURE_REFUSED",
            "current Testnet safety evaluation is incomplete or does not permit placement: "
            f"posture={safety_evaluation.posture.value}; "
            f"placement_allowed={safety_evaluation.placement_allowed}; "
            f"reason_codes={','.join(safety_evaluation.reason_codes) or 'none'}; "
            "evidence="
            + ",".join(
                f"{key}:{item.condition.value}:"
                f"age_s={(decision_time.value - item.observed_at.value).total_seconds() if item.observed_at else 'none'}"
                for key, item in sorted(freshness_by_class.items())
            ),
            details={
                "posture": safety_evaluation.posture.value,
                "placement_allowed": safety_evaluation.placement_allowed,
                "safety_reason_codes": list(safety_evaluation.reason_codes),
                "evidence": {
                    key: {
                        "condition": item.condition.value,
                        "age_seconds": (
                            None
                            if item.observed_at is None
                            else (decision_time.value - item.observed_at.value).total_seconds()
                        ),
                    }
                    for key, item in sorted(freshness_by_class.items())
                },
            },
        )

    limits = config.runtime_limits()
    if type(limits) is not TestnetRunLimitsV1:
        raise TypeError("Testnet run limits must use the persisted runtime contract")
    from gridlab.runtime.contracts import TestnetFeeReserveV1

    runtime_fee_reserves = tuple(
        TestnetFeeReserveV1(
            asset=item.asset,
            quantity=ExactDecimal.parse(format(item.quantity, "f"), kind="native_asset_quantity"),
        )
        for item in config.fee_reserves
    )
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id=identity.account_scope_id,
        generation_id=identity.generation_id,
        allocation_id=identity.allocation_id,
        base_asset=config.base_asset,
        quote_asset=config.quote_asset,
        limits=limits,
        testnet_generation=account_generation,
        origin_account_marker=account_origin_marker,
        fee_reserves=runtime_fee_reserves,
    )
    seed = RuntimeSeed(
        schema_version="mode-isolated-runtime-seed/v1",
        run_id=identity.run_id,
        environment="testnet",
        active_epoch=activation.epoch,
        active_epoch_started_at=decision_time,
        last_transition_completed_at=None,
        transitions_in_current_day=0,
        venue_rules=venue_rules,
        bootstrap_evidence=bootstrap_evidence,
        admission_context=activation.admission_context,
        safety=safety_evaluation,
        inventory_basis=inventory_basis,
        old_orders=(),
        late_fill_postings=(),
        request_submitted=False,
        cancellation_submitted=False,
        reconciliation_complete=False,
        activation_committed=False,
        replacement_order_ids=(),
        grid_lifecycle="ACTIVE",
    )
    return TestnetSeedBuildResult(
        seed=seed,
        context=context,
        initial_quote_allocation_usdt=quote_allocation,
        initial_base_allocation=inventory_quantity,
        strategy_configuration=strategy_configuration,
        activation=activation,
        market_data_generation=market_data_generation,
        market_data_generation_identity=market_data_generation.source_identity,
        account_generation=account_generation,
        account_origin_marker=account_origin_marker,
        initial_account_state=account_state,
        economic_diagnostic=economic_diagnostic,
    )


def build_testnet_diagnostic_runtime_seed(
    *,
    config: TestnetApplicationConfig,
    account_generation: TestnetGeneration,
    account_origin_marker: TestnetAccountMarker,
    venue_discovery: TestnetVenueDiscoveryEvidence,
    rest_evidence: TestnetRestOverlapEvidence,
    quote_evidence: TestnetDiagnosticQuoteEvidenceV1,
    clock_evidence: ClockEvidence,
    decision_time: DomainTime,
) -> TestnetSeedBuildResult:
    """Build the M2 order-smoke seed without constructing a strategy epoch.

    This deliberately supports only a USDT allocation and one quote-funded BUY.
    It does not consume Klines, regime observations, or public-stream generation
    continuity as strategy evidence.
    """
    from gridlab.canonical._identity import content_identity
    from gridlab.canonical.operator_controls import InventoryBasis
    from gridlab.canonical.plan import VenueRuleEvidence
    from gridlab.canonical.safety import ClockEvidence, EvidenceCondition
    from gridlab.canonical.values import ExactDecimal
    from gridlab.runtime.contracts import (
        RuntimeSeed,
        TestnetAccountState,
        TestnetDiagnosticQuoteEvidenceV1,
        TestnetFeeReserveV1,
        TestnetRuntimeContextV1,
    )
    from gridlab.runtime.testnet import (
        TestnetAccountMarker,
        TestnetGeneration,
        testnet_account_marker_from_rest_snapshot,
    )
    from gridlab.runtime.testnet_rules import TestnetVenueDiscoveryEvidence
    from gridlab.runtime.testnet_reconciliation import TestnetRestOverlapEvidence

    if config.mode is not TestnetMode.ORDER_SMOKE:
        raise ValueError("diagnostic runtime seeds are restricted to order-smoke mode")
    if config.initial_base_allocation != Decimal("0") or config.fee_reserves:
        raise ValueError(
            "the independent M2 diagnostic scope supports quote-only allocation without third-asset fee reserves"
        )
    if type(account_generation) is not TestnetGeneration:
        raise TypeError(
            "diagnostic seed requires authenticated Testnet account generation evidence"
        )
    if type(account_origin_marker) is not TestnetAccountMarker:
        raise TypeError("diagnostic seed requires its authenticated origin account marker")
    if type(venue_discovery) is not TestnetVenueDiscoveryEvidence:
        raise TypeError("diagnostic seed requires typed Testnet venue discovery evidence")
    if venue_discovery.symbol != config.symbol or config.symbol not in venue_discovery.symbols:
        raise ValueError("diagnostic venue-rule evidence is not scoped to the configured symbol")
    venue_rules = venue_discovery.venue_rules
    if type(venue_rules) is not VenueRuleEvidence:
        raise TypeError("diagnostic seed requires typed venue-rule evidence")
    if type(rest_evidence) is not TestnetRestOverlapEvidence:
        raise TypeError("diagnostic seed requires complete authenticated REST overlap")
    if type(quote_evidence) is not TestnetDiagnosticQuoteEvidenceV1:
        raise TypeError("diagnostic seed requires typed public REST quote provenance")
    if type(clock_evidence) is not ClockEvidence:
        raise TypeError("diagnostic seed requires typed calibrated clock evidence")
    if clock_evidence.condition is not EvidenceCondition.HEALTHY:
        raise ValueError("diagnostic seed requires a healthy calibrated Testnet clock")
    if not isinstance(decision_time, DomainTime):
        raise TypeError("diagnostic seed requires a typed decision time")
    if (
        account_generation.origin_marker_id != account_origin_marker.marker_id
        or account_generation.closure_reason is not None
        or account_generation.established_at.value > decision_time.value
        or account_origin_marker.update_time_ms > int(decision_time.value.timestamp() * 1000)
    ):
        raise ValueError("diagnostic account generation is not bound to its origin marker")
    if (
        venue_rules.environment != "testnet"
        or venue_rules.observed_at.value > decision_time.value
        or decision_time.value - venue_rules.observed_at.value > timedelta(minutes=15)
        or venue_rules.symbol_status != "TRADING"
        or not venue_rules.spot_trading_allowed
        or not venue_rules.limit_maker_supported
        or venue_rules.contradictory
        or venue_rules.foreign_open_orders != 0
    ):
        raise ValueError("current Testnet rules do not admit an isolated passive diagnostic order")
    if (
        quote_evidence.symbol != config.symbol
        or quote_evidence.response_received_at.value > decision_time.value
        or decision_time.value - quote_evidence.response_received_at.value
        > timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS)
    ):
        raise ValueError("diagnostic Testnet quote is stale or scoped to another symbol")
    if (
        not rest_evidence.trade_history_complete
        or rest_evidence.open_orders
        or rest_evidence.open_orders_evidence.body != []
        or rest_evidence.open_orders_evidence.path != "/api/v3/openOrders"
        or rest_evidence.open_orders_evidence.status_code != 200
        or rest_evidence.account_evidence.path != "/api/v3/account"
        or rest_evidence.account_evidence.status_code != 200
        or not isinstance(rest_evidence.account_evidence.body, Mapping)
        or rest_evidence.account_state.observation_kind != "account_snapshot"
    ):
        raise ValueError(
            "diagnostic seed requires a clean authenticated account/order/trade overlap"
        )
    account_state = rest_evidence.account_state
    if type(account_state) is not TestnetAccountState:
        raise TypeError("diagnostic seed requires a typed authenticated account snapshot")
    identity = config.runtime_identity(account_generation_id=account_generation.generation_id)
    if (
        account_state.environment != "testnet"
        or account_state.account_scope_id != identity.account_scope_id
        or account_state.generation_id != identity.generation_id
        or account_state.received_time != rest_evidence.account_evidence.received_at
        or account_state.received_time.value > decision_time.value
        or decision_time.value - account_state.received_time.value > timedelta(seconds=5)
        or testnet_account_marker_from_rest_snapshot(
            rest_evidence.account_evidence.body, rest_evidence.open_orders
        )
        != account_origin_marker
    ):
        raise ValueError(
            "diagnostic account snapshot is not fresh or does not match the origin marker"
        )
    if config.initial_quote_allocation_usdt is None:
        raise ValueError("diagnostic Testnet startup requires an explicit quote allocation")
    quote_free = next(
        (item.free.decimal for item in account_state.balances if item.asset == config.quote_asset),
        Decimal("0"),
    )
    if config.initial_quote_allocation_usdt > quote_free:
        raise ValueError("diagnostic quote allocation exceeds the fresh free Testnet balance")
    assert (
        config.max_managed_capital_usdt is not None and config.grid_quote_principal_usdt is not None
    )
    if (
        config.initial_quote_allocation_usdt
        + config.fee_headroom_usdt
        + config.grid_quote_principal_usdt
        > config.max_managed_capital_usdt
    ):
        raise ValueError(
            "diagnostic allocation, principal, and fee headroom exceed the smoke capital cap"
        )

    zero_inventory = ExactDecimal.parse("0", kind="base_quantity")
    basis = InventoryBasis(
        basis_id=content_identity(
            "binance-spot-testnet-diagnostic-inventory-basis/v1",
            {
                "account_state_identity": account_state.state_identity,
                "allocation_id": identity.allocation_id,
            },
        ),
        source=f"binance-testnet-rest-account-snapshot:{account_state.state_identity}",
        base_asset=config.base_asset,
        quantity=zero_inventory,
        authoritative=True,
        reconciled_at=account_state.received_time,
    )
    reserves = tuple(
        TestnetFeeReserveV1(
            asset=item.asset,
            quantity=ExactDecimal.parse(format(item.quantity, "f"), kind="native_asset_quantity"),
        )
        for item in config.fee_reserves
    )
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id=identity.account_scope_id,
        generation_id=identity.generation_id,
        allocation_id=identity.allocation_id,
        base_asset=config.base_asset,
        quote_asset=config.quote_asset,
        limits=config.runtime_limits(),
        testnet_generation=account_generation,
        origin_account_marker=account_origin_marker,
        fee_reserves=reserves,
    )
    seed = RuntimeSeed(
        schema_version="mode-isolated-runtime-seed/v1",
        run_id=identity.run_id,
        environment="testnet",
        active_epoch=None,
        active_epoch_started_at=decision_time,
        last_transition_completed_at=None,
        transitions_in_current_day=0,
        venue_rules=venue_rules,
        bootstrap_evidence=None,
        admission_context=None,
        safety=None,
        inventory_basis=basis,
        old_orders=(),
        late_fill_postings=(),
        request_submitted=False,
        cancellation_submitted=False,
        reconciliation_complete=True,
        activation_committed=False,
        replacement_order_ids=(),
        grid_lifecycle="DIAGNOSTIC_ORDER_SMOKE",
        diagnostic_quote_evidence=quote_evidence,
    )
    return TestnetSeedBuildResult(
        seed=seed,
        context=context,
        initial_quote_allocation_usdt=config.initial_quote_allocation_usdt,
        initial_base_allocation=zero_inventory,
        strategy_configuration=None,
        activation=None,
        market_data_generation=None,
        market_data_generation_identity=None,
        account_generation=account_generation,
        account_origin_marker=account_origin_marker,
        initial_account_state=account_state,
    )


def _derive_testnet_startup_safety_evaluation(
    *,
    config: TestnetApplicationConfig,
    activation: InitialEpochActivation | _PersistedActivation,
    venue_rules: VenueRuleEvidence,
    rest_evidence: TestnetRestOverlapEvidence,
    closed_kline_events: tuple[BinancePublicMarketEvent, ...],
    current_best_bid_event: BinancePublicMarketEvent,
    fee_reserve_quote_equivalent: Decimal,
    startup_readiness: TestnetStartupReadinessEvidence,
    decision_time: DomainTime,
    safety_accounting_snapshot: TestnetSafetyAccountingSnapshotV1 | None = None,
    runtime_lifecycle: str = "READY_TO_START",
    effective_managed_orders: int = 0,
) -> SafetyEvaluation:
    """Evaluate startup safety from the exact initial plan and current evidence."""
    from gridlab.canonical._identity import content_identity
    from gridlab.canonical.safety import (
        CapitalCommitmentFacts,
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

    epoch = getattr(activation, "epoch", None)
    plan = getattr(epoch, "plan", None)
    if epoch is None or plan is None or plan.maximum_planned_inventory is None:
        raise ValueError("Testnet startup safety requires the exact obligation-backed initial plan")
    if venue_rules.max_open_orders is None or venue_rules.max_open_orders <= 0:
        raise ValueError("Testnet startup safety requires an authenticated venue open-order limit")
    initial_roles = (
        ("BUY",)
        if plan.bootstrap_obligation is not None
        else tuple(
            role
            for role in ("BUY", "SELL")
            if any(obligation.role == role for obligation in plan.obligations)
        )
    )
    initial_order_count = sum(obligation.role in initial_roles for obligation in plan.obligations)
    if initial_order_count == 0:
        raise ValueError("initial Testnet plan has no obligation for its canonical initial roles")
    # The plan retains future paired obligations for conservative capital and
    # inventory accounting. Only the canonical initial roles are admitted now;
    # follow-on placements are checked again against the persisted live-order cap.
    if initial_order_count > config.runtime_limits().max_open_managed_orders:
        raise ValueError("initial Testnet plan exceeds the persisted managed-order limit")
    if initial_order_count > venue_rules.max_open_orders:
        raise ValueError("initial Testnet plan exceeds the current venue open-order limit")
    if type(effective_managed_orders) is not int or effective_managed_orders < 0:
        raise ValueError("current Testnet managed-order count must be non-negative")
    if effective_managed_orders > config.runtime_limits().max_open_managed_orders:
        raise ValueError("current Testnet managed orders exceed the persisted run limit")
    if effective_managed_orders > venue_rules.max_open_orders:
        raise ValueError("current Testnet managed orders exceed the authenticated venue limit")
    if effective_managed_orders != len(rest_evidence.open_orders):
        raise ValueError("current Testnet open orders do not match durable managed-order count")
    if rest_evidence.open_orders and safety_accounting_snapshot is None:
        raise ValueError("initial Testnet safety requires a reconciled empty symbol open-order set")

    quote = _required(current_best_bid_event.best_bid_offer, "startup BBO")
    best_bid = Decimal(quote.bid_price)
    allocation = plan.allocation_assumptions
    base_inventory = allocation.base_allocation
    quote_allocation = allocation.quote_allocation
    equity_decimal = quote_allocation.decimal + base_inventory.decimal * best_bid
    if not equity_decimal.is_finite() or equity_decimal <= 0:
        raise ValueError("Testnet startup allocation must have positive conservative quote equity")
    taker_fee = epoch.configuration.taker_fee.decimal
    projected_obligation_fees = sum(
        (obligation.fixed_quote_principal.decimal * taker_fee for obligation in plan.obligations),
        Decimal("0"),
    )
    terminal_fee = plan.maximum_planned_inventory.decimal * best_bid * taker_fee
    fee_reserve = ExactDecimal.parse(
        format(allocation.fee_reserve.decimal + fee_reserve_quote_equivalent, "f"),
        kind="quote_quantity",
    )
    pending_buy_inventory = ExactDecimal.parse(
        format(
            sum(
                (
                    obligation.base_quantity.decimal
                    for obligation in plan.obligations
                    if obligation.role == "BUY" and obligation.base_quantity is not None
                ),
                Decimal("0"),
            ),
            "f",
        ),
        kind="base_quantity",
    )
    if safety_accounting_snapshot is None:
        allocation_fingerprint = content_identity(
            "binance-spot-testnet-startup-allocation/v1",
            {
                "quote_allocation": quote_allocation,
                "base_allocation": base_inventory,
                "account_state": rest_evidence.account_state.state_identity,
            },
        )
        current_equity = ExactDecimal.parse(format(equity_decimal, "f"), kind="quote_quantity")
        current_inventory = base_inventory
        fee_reserve_total = fee_reserve
        loss = LossFacts(
            schema_version="loss-facts/v1",
            initial_equity=current_equity,
            risk_day_baseline=current_equity,
            run_high_water_mark=current_equity,
            conservative_liquidation_equity=ExactDecimal.parse(
                format(max(equity_decimal - terminal_fee, Decimal("0")), "f"),
                kind="quote_quantity",
            ),
            prior_daily_loss_latched=False,
            prior_run_drawdown_latched=False,
            guardrail_recovery_approved=False,
            global_stop_latched=False,
        )
    else:
        from gridlab.runtime.contracts import TestnetSafetyAccountingSnapshotV1

        if type(safety_accounting_snapshot) is not TestnetSafetyAccountingSnapshotV1:
            raise TypeError("current Testnet safety requires a typed accounting snapshot")
        accounting = safety_accounting_snapshot
        if (
            not accounting.safety_inputs_ready
            or accounting.loss_facts is None
            or accounting.current_conservative_equity is None
            or getattr(accounting, "high_water_mark_evidence_complete", False) is not True
            or not accounting.account_reconciliation.ready
            or accounting.account_reconciliation.observed_at is None
            or accounting.observed_at.value > decision_time.value
            or decision_time.value - accounting.observed_at.value > timedelta(seconds=5)
            or accounting.account_reconciliation.observed_at.value > decision_time.value
            or decision_time.value - accounting.account_reconciliation.observed_at.value
            > timedelta(seconds=5)
        ):
            accounting_reason = accounting.reason or (
                "testnet_high_water_mark_evidence_incomplete"
                if getattr(accounting, "high_water_mark_evidence_complete", False) is not True
                else "testnet_safety_accounting_inputs_incomplete"
            )
            raise ValueError(
                "current Testnet safety accounting or run high-water evidence is unavailable: "
                f"{accounting_reason}"
            )
        if (
            accounting.allocation_id == ""
            or accounting.active_bbo_generation_id != current_best_bid_event.generation_identity
            or accounting.active_bbo_bid is None
            or accounting.active_bbo_bid.decimal != Decimal(quote.bid_price)
            or accounting.account_reconciliation.snapshot_identity is None
            or accounting.allocation_processing_position <= 0
        ):
            raise ValueError(
                "current Testnet safety accounting does not match the admitted allocation and BBO"
            )
        current_equity = accounting.current_conservative_equity
        current_inventory = ExactDecimal.parse(
            format(accounting.current_base_inventory.decimal, "f"),
            kind="base_quantity",
        )
        fee_reserve_total = ExactDecimal.parse(
            format(
                config.fee_headroom_usdt + accounting.fee_reserve_quote_equivalent.decimal,
                "f",
            ),
            kind="quote_quantity",
        )
        loss = accounting.loss_facts
        allocation_fingerprint = accounting.allocation_fingerprint

    capital = CapitalCommitmentFacts(
        schema_version="capital-commitment-facts/v1",
        allocation_fingerprint=allocation_fingerprint,
        epoch_id=epoch.epoch_id,
        capital_envelope=ExactDecimal.parse(
            format(config.max_managed_capital_usdt, "f"), kind="quote_quantity"
        ),
        committed_principal=current_equity,
        fee_reserve=fee_reserve_total,
        projected_obligation_fees=ExactDecimal.parse(
            format(projected_obligation_fees, "f"), kind="quote_quantity"
        ),
        projected_terminal_fees=ExactDecimal.parse(
            format(terminal_fee, "f"), kind="quote_quantity"
        ),
        exposure_increasing_buy_principals=tuple(
            obligation.fixed_quote_principal
            for obligation in plan.obligations
            if obligation.role == "BUY"
        ),
        effective_managed_orders=effective_managed_orders,
        foreign_open_orders=venue_rules.foreign_open_orders,
        authenticated_order_limit=venue_rules.max_open_orders,
        current_inventory=current_inventory,
        pending_buy_inventory=pending_buy_inventory,
        transition_bootstrap_inventory=ExactDecimal.parse("0", kind="base_quantity"),
        proposed_maximum_inventory=plan.maximum_planned_inventory,
        maximum_planned_inventory=plan.maximum_planned_inventory,
    )

    latest_kline = closed_kline_events[-1]
    private_stream_observed_at = (
        startup_readiness.private_stream_observed_at
        or startup_readiness.private_stream_subscribed_at
    )
    evidence_specs = (
        (
            EvidenceClass.VALUATION,
            quote.event_time,
            _testnet_quote_identity(current_best_bid_event),
            timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS),
        ),
        (
            EvidenceClass.STRATEGY_INPUT,
            latest_kline.received_time,
            latest_kline.source_payload_sha256,
            timedelta(minutes=1, seconds=15),
        ),
        (
            EvidenceClass.PRIVATE_STREAM,
            private_stream_observed_at,
            content_identity(
                "binance-testnet-private-stream-liveness/v1",
                {
                    "subscription_id": startup_readiness.private_stream_subscription_id,
                    "subscribed_at": startup_readiness.private_stream_subscribed_at,
                    "last_received_at": private_stream_observed_at,
                },
            ),
            timedelta(seconds=config.readiness_deadline_seconds),
        ),
        (
            EvidenceClass.CONTROL_PATH,
            startup_readiness.control_path_observed_at,
            content_identity(
                "binance-testnet-local-control-confirmation/v1",
                {"confirmed_at": startup_readiness.control_path_observed_at},
            ),
            timedelta(seconds=10),
        ),
        (
            EvidenceClass.CLOCK,
            startup_readiness.clock_evidence.response_received_at,
            startup_readiness.clock_evidence.evidence_id,
            timedelta(seconds=config.readiness_deadline_seconds),
        ),
    )
    freshness: list[FreshnessEvidence] = []
    for evidence_class, observed_at, evidence_id, maximum_age in evidence_specs:
        age = decision_time.value - observed_at.value
        condition = (
            EvidenceCondition.HEALTHY
            if timedelta(0) <= age <= maximum_age
            else EvidenceCondition.STALE
        )
        freshness.append(
            FreshnessEvidence(
                schema_version="freshness-evidence/v1",
                evidence_class=evidence_class,
                condition=condition,
                observed_at=observed_at,
                evidence_id=(
                    evidence_id
                    if evidence_id.startswith("sha256:")
                    else content_identity(
                        "binance-testnet-startup-freshness/v1",
                        {"evidence_class": evidence_class.value, "source": evidence_id},
                    )
                ),
            )
        )

    clock = startup_readiness.clock_evidence
    plan_range = (
        RangeCondition.BELOW_RANGE
        if best_bid <= plan.lower.decimal
        else RangeCondition.ABOVE_RANGE
        if best_bid >= plan.upper.decimal
        else RangeCondition.IN_RANGE
    )
    venue_condition = VenueConditionEvidence(
        schema_version="venue-condition-evidence/v1",
        condition=(
            SymbolCondition.TRADING
            if venue_rules.symbol_status == "TRADING"
            else SymbolCondition.SUSPENDED
        ),
        observed_at=venue_rules.observed_at,
        evidence_id=venue_rules.evidence_id,
        source=f"{venue_rules.source.system}:{venue_rules.source.stream}",
        wind_down_deadline=None,
    )
    return evaluate_safety_posture(
        decision_time=decision_time,
        capital=capital,
        loss=loss,
        freshness=tuple(freshness),
        clock=clock,
        lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=epoch.decision.state,
            epoch_transition_state="IDLE",
            runtime_lifecycle=runtime_lifecycle,
            reconciliation_state="RECONCILED",
        ),
        recovery=SafetyRecoveryFacts(
            schema_version="safety-recovery-facts/v1",
            prior_frozen_latched=False,
            frozen_recovery_approved=False,
        ),
        range_condition=plan_range,
        recovery_obligations=(),
        venue=venue_condition,
        prior_global_stop_latched=False,
    )


def _derive_testnet_session_safety_evaluation(
    session: TestnetApplicationStartupSession,
    *,
    control_path_observed_at: DomainTime,
) -> SafetyEvaluation:
    """Re-evaluate safety from current Testnet facts and durable allocation accounting."""
    from gridlab.runtime.contracts import (
        TestnetSafetyAccountingSnapshotV1,
        TestnetUnmanagedBalanceDeltaV1,
    )
    from gridlab.runtime.testnet_reconciliation import TestnetRestOverlapEvidence
    from gridlab.runtime.testnet import TestnetStartRefusal

    if not isinstance(control_path_observed_at, DomainTime):
        raise TypeError("Testnet safety requires a current observed control-path time")
    rest_evidence = session.rest_overlap_evidence
    seed = session.seed
    best_bid_event = session.current_best_bid_event
    clock_evidence = session.clock_evidence
    subscribed_at = session.private_stream_subscribed_at
    if (
        rest_evidence is None
        or type(rest_evidence) is not TestnetRestOverlapEvidence
        or not rest_evidence.trade_history_complete
    ):
        raise RuntimeError("current Testnet safety requires the retained complete REST overlap")
    if seed is None or getattr(seed, "environment", None) != "testnet":
        raise RuntimeError("current Testnet safety requires the original persisted Testnet seed")
    if not _venue_rules_materially_match(seed.venue_rules, session.venue_rules):
        raise TestnetStartRefusal(
            "VENUE_RULES_CHANGED",
            "current Testnet symbol filters differ from the persisted plan rules",
        )
    if best_bid_event is None or best_bid_event.best_bid_offer is None:
        raise RuntimeError("current Testnet safety requires a current Testnet best bid")
    if clock_evidence is None or subscribed_at is None:
        raise RuntimeError(
            "current Testnet safety requires observed clock and private-stream evidence"
        )
    generation_identity = getattr(session.active_market_generation, "source_identity", None)
    if (
        getattr(best_bid_event, "generation_identity", None) != generation_identity
        or getattr(best_bid_event, "symbol", None) != session.config.symbol
    ):
        raise RuntimeError("current Testnet safety BBO is outside the active public generation")

    reserve_events: dict[str, BinancePublicMarketEvent] = {}
    for event in session.fee_reserve_best_bid_events:
        symbol = getattr(event, "symbol", None)
        if (
            not isinstance(symbol, str)
            or getattr(event, "generation_identity", None) != generation_identity
            or event.best_bid_offer is None
            or symbol in reserve_events
        ):
            raise RuntimeError("current Testnet fee-reserve marks are invalid or cross-generation")
        reserve_events[symbol] = event
    if set(reserve_events) != {f"{reserve.asset}USDT" for reserve in session.config.fee_reserves}:
        raise RuntimeError("current Testnet safety lacks every configured fee-reserve mark")
    for event in (best_bid_event, *reserve_events.values()):
        age = _testnet_quote_age(event, control_path_observed_at)
        limit = timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS)
        if not timedelta(0) <= age <= limit:
            raise TestnetStartRefusal(
                "STARTUP_EVIDENCE_STALE",
                "Testnet quote is stale at the safety decision boundary",
                details={
                    "failed_stage": "strategy_safety_evaluation",
                    "required_evidence": f"BBO:{event.symbol}",
                    "measured_age_seconds": f"{age.total_seconds():.3f}",
                    "limit_seconds": f"{limit.total_seconds():.3f}",
                    "observation_identity": _testnet_quote_identity(event),
                },
            )

    reserve_value = sum(
        (
            reserve.quantity
            * Decimal(
                _required(
                    reserve_events[f"{reserve.asset}USDT"].best_bid_offer, "reserve BBO"
                ).bid_price
            )
            for reserve in session.config.fee_reserves
        ),
        Decimal("0"),
    )
    snapshot_reader = getattr(
        session.runtime,
        "testnet_safety_accounting_snapshot",
        None,
    )
    if not callable(snapshot_reader):
        raise RuntimeError("runtime does not expose durable current Testnet safety accounting")
    accounting = snapshot_reader(at=control_path_observed_at)
    if type(accounting) is not TestnetSafetyAccountingSnapshotV1:
        raise RuntimeError("runtime returned no typed current Testnet safety accounting snapshot")
    context = getattr(session.runtime, "testnet_context", None)
    projection_reader = getattr(session.runtime, "projection", None)
    if not callable(projection_reader):
        raise RuntimeError(
            "current Testnet safety requires the durable runtime lifecycle projection"
        )
    projection = projection_reader()
    runtime_phase = getattr(projection, "runtime_phase", None)
    runtime_lifecycle = getattr(runtime_phase, "value", None)
    if not isinstance(runtime_lifecycle, str) or not runtime_lifecycle:
        raise RuntimeError("current Testnet safety requires the actual runtime lifecycle phase")
    budget_reader = getattr(session.runtime, "testnet_budget_snapshot", None)
    binding_reader = getattr(session.runtime, "testnet_order_binding", None)
    reconciliation_reader = getattr(
        session.runtime,
        "testnet_order_reconciliation_required",
        None,
    )
    unmanaged_delta_reader = getattr(
        session.runtime,
        "testnet_unmanaged_balance_deltas",
        None,
    )
    if (
        not callable(budget_reader)
        or not callable(binding_reader)
        or not callable(reconciliation_reader)
        or not callable(unmanaged_delta_reader)
    ):
        raise RuntimeError(
            "current Testnet safety requires durable managed-order reconciliation APIs"
        )
    budget = budget_reader()
    if budget.open_managed_orders != len(rest_evidence.open_orders):
        raise RuntimeError(
            "current Testnet REST open orders differ from durable managed-order count"
        )
    current_allocation = None
    current_intents: dict[str, ManagedCommandIntent] = {}
    if rest_evidence.open_orders:
        allocation_reader = getattr(session.runtime, "allocation_projection", None)
        command_reader = getattr(session.runtime, "command_states", None)
        if not callable(allocation_reader) or not callable(command_reader):
            raise RuntimeError("current Testnet safety requires canonical managed-order facts")
        current_allocation = allocation_reader()
        managed_orders = {order.order_id: order for order in current_allocation.managed_orders}
        current_intents = {state.intent.command_id: state.intent for state in command_reader()}
        fills_by_order: dict[str, tuple[Decimal, Decimal]] = {}
        for fill in current_allocation.fills:
            prior_base, prior_quote = fills_by_order.get(
                fill.order_id, (Decimal("0"), Decimal("0"))
            )
            fills_by_order[fill.order_id] = (
                prior_base + fill.base_quantity,
                prior_quote + fill.quote_quantity,
            )
    for update in rest_evidence.open_orders:
        try:
            binding = binding_reader(update.client_order_id)
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("current Testnet REST open order is not registry-bound") from exc
        managed_order = (
            managed_orders.get(binding.managed_order_id) if current_allocation is not None else None
        )
        intent = current_intents.get(binding.command_id)
        booked_base, booked_quote = fills_by_order.get(
            binding.managed_order_id,
            (Decimal("0"), Decimal("0")),
        )
        if (
            binding.client_order_id != update.client_order_id
            or binding.venue_order_id != update.venue_order_id
            or reconciliation_reader(update.client_order_id)
            or managed_order is None
            or managed_order.state.value != "ACTIVE"
            or managed_order.side != getattr(intent, "side", None)
            or managed_order.requested_base_quantity != update.original_base_quantity.decimal
            or managed_order.cumulative_base_quantity != update.cumulative_base_quantity.decimal
            or booked_base != update.cumulative_base_quantity.decimal
            or booked_quote != update.cumulative_quote_quantity.decimal
            or intent is None
            or intent.managed_order_id != binding.managed_order_id
            or intent.quantity.decimal != update.original_base_quantity.decimal
            or intent.price is None
            or update.environment != "testnet"
            or update.symbol != session.config.symbol
            or update.account_scope_id != session.runtime.testnet_context.account_scope_id
            or update.generation_id != session.runtime.testnet_context.generation_id
            or update.order_status not in {"NEW", "PARTIALLY_FILLED"}
        ):
            raise RuntimeError("current Testnet REST open order differs from its durable binding")
    unmanaged_deltas = tuple(unmanaged_delta_reader())
    if any(
        type(delta) is not TestnetUnmanagedBalanceDeltaV1
        or delta.free_change.decimal != 0
        or delta.locked_change.decimal != 0
        for delta in unmanaged_deltas
    ):
        raise RuntimeError("unmanaged Testnet balance changes block current strategy safety")
    accounting_mismatches: list[str] = []
    if context is None:
        accounting_mismatches.append("allocation_context_missing")
    else:
        if accounting.allocation_id != context.allocation_id:
            accounting_mismatches.append("allocation_id")
        if accounting.fee_reserve_quantities != context.fee_reserves:
            accounting_mismatches.append("fee_reserve_quantities")
    if (
        accounting.account_reconciliation.snapshot_identity
        != rest_evidence.account_state.state_identity
    ):
        accounting_mismatches.append("account_snapshot_identity")
    if accounting.active_bbo_generation_id != generation_identity:
        accounting_mismatches.append("active_bbo_generation")
    if accounting.active_bbo_bid is None or accounting.active_bbo_bid.decimal != Decimal(
        best_bid_event.best_bid_offer.bid_price
    ):
        accounting_mismatches.append("active_bbo_bid")
    if accounting.active_bbo_observed_at != best_bid_event.best_bid_offer.event_time:
        accounting_mismatches.append("active_bbo_observed_at")
    if accounting.fee_reserve_quote_equivalent.decimal != reserve_value:
        accounting_mismatches.append("fee_reserve_quote_equivalent")
    if accounting_mismatches:
        mismatch_list = ", ".join(accounting_mismatches)
        raise RuntimeError(
            "current Testnet safety accounting does not match the persisted allocation "
            f"and marks: {mismatch_list}"
        )
    valuations = {item.asset: item for item in accounting.fee_reserve_valuations}
    if set(valuations) != {reserve.asset for reserve in session.config.fee_reserves}:
        raise RuntimeError(
            "current Testnet safety accounting omits a configured fee-reserve valuation"
        )
    for reserve in session.config.fee_reserves:
        symbol = f"{reserve.asset}USDT"
        event = reserve_events[symbol]
        valuation = valuations[reserve.asset]
        assert event.best_bid_offer is not None
        bid = Decimal(event.best_bid_offer.bid_price)
        if (
            valuation.quantity.decimal != reserve.quantity
            or valuation.bid_price.decimal != bid
            or valuation.generation_id != generation_identity
            or valuation.observed_at != event.best_bid_offer.event_time
            or valuation.quote_equivalent.decimal != reserve.quantity * bid
        ):
            raise RuntimeError(
                "current Testnet safety fee-reserve valuation does not match its retained market event"
            )

    readiness = TestnetStartupReadinessEvidence(
        clock_evidence=clock_evidence,
        private_stream_subscribed_at=subscribed_at,
        private_stream_subscription_id=_required(
            session.private_connection, "private subscription"
        ).subscription_id,
        control_path_observed_at=control_path_observed_at,
        private_stream_observed_at=session.private_stream_last_received_at,
    )
    evaluation = _derive_testnet_startup_safety_evaluation(
        config=session.config,
        activation=_PersistedActivation(epoch=seed.active_epoch),
        venue_rules=session.venue_rules,
        rest_evidence=rest_evidence,
        closed_kline_events=session.latest_closed_klines,
        current_best_bid_event=best_bid_event,
        fee_reserve_quote_equivalent=reserve_value,
        startup_readiness=readiness,
        decision_time=control_path_observed_at,
        safety_accounting_snapshot=accounting,
        runtime_lifecycle=runtime_lifecycle,
        effective_managed_orders=len(rest_evidence.open_orders),
    )
    # The safety input fingerprint retains the newly observed venue evidence.
    # Fill and continuation authorization use the equivalent persisted rule
    # identity that the reviewed epoch and order terms bind.
    return replace(evaluation, venue_evidence_id=seed.venue_rules.evidence_id)


def _int_setting(values: Mapping[str, str], name: str, default: int) -> int:
    raw = values.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _optional_int_setting(values: Mapping[str, str], name: str) -> int | None:
    raw = values.get(name)
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _decimal_setting(values: Mapping[str, str], name: str, default: Decimal) -> Decimal:
    raw = values.get(name)
    if raw is None:
        return default
    try:
        return Decimal(raw)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a decimal string") from exc


def _optional_decimal_setting(values: Mapping[str, str], name: str) -> Decimal | None:
    raw = values.get(name)
    if raw is None or raw == "":
        return None
    try:
        return Decimal(raw)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a decimal string") from exc


def _fee_reserves_setting(
    values: Mapping[str, str], name: str
) -> tuple[TestnetFeeReserveConfig, ...]:
    raw = values.get(name)
    if raw is None or raw == "":
        return ()
    reserves: list[TestnetFeeReserveConfig] = []
    for item in raw.split(","):
        if item.count(":") != 1:
            raise ValueError(f"{name} entries must use ASSET:quantity format")
        asset, raw_quantity = (part.strip() for part in item.split(":", 1))
        try:
            quantity = Decimal(raw_quantity)
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(f"{name} quantities must be decimal strings") from exc
        reserves.append(TestnetFeeReserveConfig(asset=asset, quantity=quantity))
    if len({item.asset for item in reserves}) != len(reserves):
        raise ValueError(f"{name} cannot repeat a reserve asset")
    return tuple(reserves)


class TestnetKlineBootstrap:
    """Fetch and validate a fixed warmup window from Testnet's public Kline API."""

    __test__ = False

    def __init__(
        self,
        *,
        config: TestnetApplicationConfig,
        transport: BinancePublicKlineRestTransport | None = None,
        readiness_trace: TestnetReadinessTrace | None = None,
        receipt_clock: Callable[[], DomainTime] | None = None,
    ) -> None:
        if not isinstance(config, TestnetApplicationConfig):
            raise TypeError("Testnet Kline bootstrap requires Testnet application config")
        self.config = config
        self._readiness_trace = readiness_trace
        self._receipt_clock = receipt_clock
        self.market_data_config = config.market_data_config()
        self.transport = (
            transport
            if transport is not None
            else UrllibBinancePublicKlineRestTransport(
                market_data_environment=BinancePublicMarketDataEnvironment.TESTNET
            )
        )
        if (
            getattr(self.transport, "market_data_environment", None)
            is not BinancePublicMarketDataEnvironment.TESTNET
        ):
            raise ValueError("Kline bootstrap transport must select Binance Spot Testnet")

    def fetch_initial_window(
        self,
        *,
        generation_identity: str,
        received_at: DomainTime,
        venue_server_time_ms: int,
    ) -> tuple[BinancePublicMarketEvent, ...]:
        """Return 120 exact closed bars; fail if Testnet history is short or discontinuous."""
        return self.fetch_closed_klines(
            self.config.initial_kline_bars,
            generation_identity=generation_identity,
            received_at=received_at,
            venue_server_time_ms=venue_server_time_ms,
        )

    def fetch_closed_klines(
        self,
        count: int,
        *,
        generation_identity: str,
        received_at: DomainTime,
        venue_server_time_ms: int,
        receipt_clock: Callable[[], DomainTime] | None = None,
        request_timing: dict[str, object] | None = None,
    ) -> tuple[BinancePublicMarketEvent, ...]:
        """Fetch an exact bounded count of latest closed 1m Testnet bars."""
        if type(count) is not int or not 1 <= count <= 999:
            raise ValueError("Kline bootstrap count must be between 1 and 999")
        if not isinstance(received_at, DomainTime):
            raise TypeError("Kline bootstrap requires a local received time")
        # A minute can roll over between the venue-time observation and the
        # latest-page request. The page can then contain two rows whose close
        # is beyond our observed cutoff. Keep that cutoff and allow one
        # extra row, within Binance's request bound.
        request_limit = min(count + 2, 1000)
        trace = self._readiness_trace
        timeout = self.config.kline_response_timeout_seconds
        if trace is not None:
            trace.check()
            timeout = min(timeout, trace.remaining())
        started = time.monotonic()
        response: BinanceHttpResponse = self.transport.get_klines(
            symbol=self.config.symbol,
            interval="1m",
            limit=request_limit,
            timeout_seconds=timeout,
            max_response_bytes=self.config.max_kline_response_bytes,
        )
        capture_clock = receipt_clock or self._receipt_clock
        if capture_clock is not None:
            received_at = capture_clock()
        if request_timing is not None:
            request_timing.update(
                limit=request_limit,
                venue_server_time_ms=venue_server_time_ms,
                response_received_at=received_at.identity_payload(),
                request_elapsed_ms=round((time.monotonic() - started) * 1000, 3),
            )
        if trace is not None:
            trace.check()
        events = parse_binance_public_klines_rest_page(
            response,
            config=self.market_data_config,
            received_time=received_at,
            venue_server_time_ms=venue_server_time_ms,
            generation_identity=generation_identity,
        )
        if len(events) < count:
            raise ValueError(
                "Testnet Kline bootstrap is incomplete: "
                f"{count} closed bars required, received {len(events)}"
            )
        window = events[-count:]
        for previous, current in zip(window, window[1:]):
            if current.source_sequence != previous.source_sequence + 60_000:
                raise ValueError("Testnet Kline bootstrap requires continuous 1m bars")
        return window


def _redacted_kline_source(event: BinancePublicMarketEvent) -> dict[str, object]:
    # These are the already validated, unmodified public OHLCV lexemes. The
    # digest identifies the full sourced row without copying unknown fields.
    bar = event.closed_kline
    assert bar is not None
    return {
        "stream": event.stream_name,
        "generation_identity": event.generation_identity,
        "source_payload_sha256": event.source_payload_sha256,
        "exchange_event_time_ms": event.exchange_event_time_ms,
        "received_at": event.received_time.identity_payload(),
        "row": {
            "open_time_ms": bar.open_time_ms,
            "close_time_ms": bar.close_time_ms,
            **{name: getattr(bar, name) for name in ("open", "high", "low", "close", "volume")},
        },
    }


class TestnetKlineOverlapConflict(ValueError):
    """Two admitted-source representations of the same closed candle disagree."""

    def __init__(self, previous, prior, replacement: BinancePublicMarketEvent) -> None:
        super().__init__("overlapping Testnet Kline source values conflict across generations")
        observed = replacement.closed_kline
        assert observed is not None
        self.prior_event = previous if isinstance(previous, BinancePublicMarketEvent) else None
        self.details = {
            "symbol": replacement.symbol,
            "open_time_ms": prior.open_time_ms,
            "prior_source": self.prior_event.stream_name if self.prior_event else "durable_kline",
            "prior_received_at": prior.received_time.identity_payload(),
            "replacement_source": replacement.stream_name,
            "replacement_received_at": replacement.received_time.identity_payload(),
            "prior_public_row": _redacted_kline_source(self.prior_event)
            if self.prior_event
            else None,
            "replacement_public_row": _redacted_kline_source(replacement),
            "differing_fields": {
                name: {"prior": getattr(prior, name), "replacement": getattr(observed, name)}
                for name in ("open", "high", "low", "close", "volume")
                if getattr(prior, name) != getattr(observed, name)
            },
        }


def reconcile_testnet_kline_overlap(
    *,
    previous_closed_klines: tuple[BinancePublicMarketEvent | MarketKline, ...],
    replacement_closed_klines: tuple[BinancePublicMarketEvent, ...],
    prior_generation_identity: str | None = None,
) -> str:
    """Return a durable continuity identity only for an observed REST overlap.

    The replacement window must contain the last prior closed candle with the
    same source values, followed by a gap-free one-minute sequence. A missing
    overlap or an unexplained candle difference is never treated as proof.
    """
    from gridlab.canonical._identity import content_identity

    if not previous_closed_klines or not replacement_closed_klines:
        raise ValueError("Testnet market reconnect requires closed-candle overlap evidence")
    previous = previous_closed_klines[-1]
    if isinstance(previous, BinancePublicMarketEvent):
        prior = previous.closed_kline
        prior_generation_identity = previous.generation_identity
        prior_symbol = previous.symbol
        if prior is None or previous.kind.value != "KLINE":
            raise ValueError("prior market evidence must end with a closed Testnet Kline")
    else:
        from gridlab.runtime.market_data import MarketKline

        if type(previous) is not MarketKline:
            raise TypeError("prior Testnet overlap rows must be MarketKline or market events")
        prior = previous
        prior_symbol = previous.symbol
    if not isinstance(prior_generation_identity, str) or not prior_generation_identity:
        raise ValueError("prior Testnet Kline generation identity is required")
    replacement_generation = replacement_closed_klines[0].generation_identity
    if any(
        item.kind.value != "KLINE"
        or item.closed_kline is None
        or item.generation_identity != replacement_generation
        or item.symbol != prior_symbol
        or item.canonical_event is None
        or item.canonical_event.source.system != _TESTNET_MARKET_SOURCE
        for item in replacement_closed_klines
    ):
        raise ValueError("replacement overlap must use one Testnet Kline generation and symbol")
    overlap = next(
        (
            item
            for item in replacement_closed_klines
            if item.closed_kline is not None
            and item.closed_kline.open_time_ms == prior.open_time_ms
        ),
        None,
    )
    if overlap is None or overlap.closed_kline is None:
        raise ValueError("replacement Testnet Klines do not overlap the previous generation")
    observed = overlap.closed_kline
    if (
        observed.open != prior.open
        or observed.high != prior.high
        or observed.low != prior.low
        or observed.close != prior.close
        or observed.volume != prior.volume
    ):
        raise TestnetKlineOverlapConflict(previous, prior, overlap)
    for left, right in zip(replacement_closed_klines, replacement_closed_klines[1:]):
        assert left.closed_kline is not None and right.closed_kline is not None
        if right.closed_kline.open_time_ms != left.closed_kline.open_time_ms + 60_000:
            raise ValueError("replacement Testnet Klines are not continuous")
    tail = replacement_closed_klines[-1].closed_kline
    assert tail is not None
    if tail.open_time_ms < prior.open_time_ms:
        raise ValueError("replacement Testnet Kline history does not reach the prior boundary")
    return content_identity(
        "binance-spot-testnet-kline-gap-reconciliation/v1",
        {
            "symbol": previous.symbol,
            "prior_generation_identity": prior_generation_identity,
            "replacement_generation_identity": replacement_generation,
            "prior_kline": prior,
            "overlap_kline": observed,
            "replacement_tail_kline": tail,
        },
    )


def fresh_testnet_klines_for_runtime_ingress(
    events: tuple[BinancePublicMarketEvent, ...],
    *,
    committed_at: DomainTime,
) -> tuple[BinancePublicMarketEvent, ...]:
    """Select only the REST-backfilled Klines that satisfy current ingress freshness.

    The full REST window proves overlap and supplies the rolling warmup window.
    Historical rows outside the runtime's fixed freshness bound are not new
    current events and must not be forced through the live ingress gate.
    """
    if not isinstance(events, tuple) or not events:
        raise TypeError("Testnet Kline ingress selection requires a non-empty event tuple")
    if not isinstance(committed_at, DomainTime):
        raise TypeError("Testnet Kline ingress selection requires a typed commit time")
    if any(
        type(event) is not BinancePublicMarketEvent
        or event.kind.value != "KLINE"
        or event.closed_kline is None
        or event.canonical_event is None
        for event in events
    ):
        raise TypeError("Testnet Kline ingress selection requires typed closed Kline events")

    maximum_freshness = testnet_ingress_capacity_policy().max_freshness
    selected = tuple(
        event
        for event in events
        if event.canonical_event is not None
        and max(
            committed_at.value - event.canonical_event.event_time.value,
            timedelta(0),
        )
        <= maximum_freshness
    )
    return selected


def _testnet_warmup_for_runtime_ingress(
    events: tuple[BinancePublicMarketEvent, ...],
    *,
    observation_window: timedelta,
    committed_at: DomainTime,
) -> tuple[BinancePublicMarketEvent, ...]:
    """Keep enough observed REST history for active-generation decisions."""
    interval = timedelta(minutes=1)
    needed = max(2, observation_window // interval)
    fresh = fresh_testnet_klines_for_runtime_ingress(events, committed_at=committed_at)
    if (
        observation_window % interval
        or len(events) < needed
        or not fresh
        or fresh[-1] != events[-1]
    ):
        raise ValueError("Testnet REST warmup lacks a current, complete adaptation window")
    return events[-needed:]


class TestnetMarketDataRuntimeIngress:
    """Bind normalized public Testnet events to the existing isolated runtime."""

    __test__ = False

    def __init__(
        self, *, runtime: SQLiteModeIsolatedRuntime, config: TestnetApplicationConfig
    ) -> None:
        if not isinstance(config, TestnetApplicationConfig):
            raise TypeError("Testnet market ingress requires Testnet application config")
        self._runtime = runtime
        self._config = config
        self._generation: MarketDataGeneration | None = None

    @property
    def generation(self) -> MarketDataGeneration | None:
        return self._generation

    def adopt_initial_generation(self, generation: MarketDataGeneration) -> None:
        """Attach to the initial generation already persisted by initialization."""
        from gridlab.runtime.market_data import MarketDataGeneration

        if self._generation is not None:
            raise RuntimeError("Testnet market ingress already has an active generation")
        if (
            type(generation) is not MarketDataGeneration
            or generation.source_name != _TESTNET_MARKET_SOURCE
            or generation.continuity != "new"
            or generation.predecessor_identity is not None
            or generation.ended_at is not None
        ):
            raise ValueError("only the initial open Testnet generation can be adopted")
        self._generation = generation

    def adopt_recovered_generation(self, generation: MarketDataGeneration) -> None:
        """Attach to the persisted active generation before a REST-bridged roll."""
        from gridlab.runtime.market_data import MarketDataGeneration

        active = getattr(self._runtime, "active_testnet_market_generation", None)
        if (
            type(generation) is not MarketDataGeneration
            or generation.source_name != _TESTNET_MARKET_SOURCE
            or generation.ended_at is not None
            or active is None
            or active.source_identity != generation.source_identity
        ):
            raise ValueError("recovered Testnet generation is not the persisted active source")
        if self._generation is not None:
            raise RuntimeError("Testnet market ingress already has an active generation")
        self._generation = generation

    def bind_generation(
        self,
        generation: MarketDataGeneration,
        *,
        committed_at: DomainTime,
        gap_reconciliation_identity: str | None = None,
    ) -> None:
        from gridlab.runtime.market_data import MarketDataGeneration

        if type(generation) is not MarketDataGeneration:
            raise TypeError("Testnet market ingress requires a typed market-data generation")
        if generation.source_name != _TESTNET_MARKET_SOURCE:
            raise ValueError("Testnet market ingress rejects non-Testnet source generations")
        if self._generation is None:
            if (
                generation.continuity != "new"
                or generation.predecessor_identity is not None
                or gap_reconciliation_identity is not None
            ):
                raise ValueError("the first Testnet market generation must start a fresh chain")
        else:
            previous = self._generation
            if (
                generation.predecessor_identity != previous.source_identity
                or generation.continuity not in {"proven", "reconciled"}
                or not isinstance(gap_reconciliation_identity, str)
                or not gap_reconciliation_identity.startswith("sha256:")
            ):
                raise ValueError("Testnet reconnect requires proven Kline overlap evidence")
            self._runtime.close_testnet_market_generation(
                previous.source_identity,
                closed_at=committed_at,
                reason="testnet_public_market_generation_replaced",
            )
        self._runtime.admit_testnet_market_generation(
            generation,
            committed_at=committed_at,
            gap_reconciliation_identity=gap_reconciliation_identity,
        )
        self._generation = generation

    def admit(
        self,
        event: BinancePublicMarketEvent,
        *,
        committed_at: DomainTime,
    ) -> object:
        from gridlab.canonical.events import CanonicalEvent, EventSource

        generation = self._generation
        if generation is None or event.generation_identity != generation.source_identity:
            raise ValueError("Testnet market observation is outside the active public generation")
        quote = event.best_bid_offer
        is_reserve_bbo = (
            event.kind.value == "BBO"
            and quote is not None
            and event.symbol in self._config.required_bbo_symbols
        )
        if (event.symbol != self._config.symbol and not is_reserve_bbo) or (
            event.canonical_event is None and quote is None
        ):
            raise ValueError(
                "Testnet decision market admits only configured symbol Klines and BBOs"
            )
        market_event: MarketKline | BestBidOffer
        if event.closed_kline is not None and event.kind.value == "KLINE":
            if event.symbol != self._config.symbol:
                raise ValueError("Testnet Kline input must match the configured strategy symbol")
            canonical_event = event.canonical_event
            market_event = event.closed_kline
            if canonical_event is None:
                raise ValueError("closed Testnet Kline is missing its canonical source event")
        elif quote is not None and event.kind.value == "BBO":
            market_event = quote
            canonical_event = event.canonical_event or CanonicalEvent.create(
                schema="binance-testnet-public-bbo/v1",
                source=EventSource(_TESTNET_MARKET_SOURCE, event.stream_name),
                source_event_key=event.source_event_key,
                source_sequence=event.source_sequence,
                event_time=quote.event_time,
                received_time=quote.received_time,
                correlation_id=generation.source_identity,
                causation_id=event.source_payload_sha256,
                payload={
                    "kind": "BBO",
                    "symbol": event.symbol,
                    "bid_price": quote.bid_price,
                    "bid_quantity": quote.bid_quantity,
                    "ask_price": quote.ask_price,
                    "ask_quantity": quote.ask_quantity,
                    "source_payload": event.source_payload,
                    "source_payload_sha256": event.source_payload_sha256,
                },
            )
        else:
            raise ValueError("Testnet strategy input accepts only closed Klines and BBO events")
        return self._runtime.admit_testnet_market_observation(
            event=canonical_event,
            market_event=market_event,
            generation=generation,
            committed_at=committed_at,
        )


def testnet_ingress_capacity_policy():
    """Return a bounded ingress policy for the isolated Testnet journal."""
    from gridlab.runtime.isolated import IngressCapacityPolicy

    return IngressCapacityPolicy(
        schema_version="runtime-ingress-capacity-policy/v1",
        max_items=4096,
        max_bytes=32 * 1024 * 1024,
        max_oldest_age=timedelta(minutes=5),
        # Startup collects REST/account readiness after bootstrapping candles;
        # this bound matches canonical Kline freshness, which still refuses
        # strategy evidence older than 75 seconds.
        max_persistence_latency=timedelta(minutes=1, seconds=15),
        # A closed 1m Kline can be up to 60s old when fetched mid-candle.
        # Canonical strategy-input safety applies the 75s bound; use the same
        # ingress ceiling while independent BBO safety remains at 5s.
        max_freshness=timedelta(minutes=1, seconds=15),
        min_disk_headroom_bytes=128 * 1024 * 1024,
    )


def initialize_testnet_runtime(
    config: TestnetApplicationConfig,
    build: TestnetSeedBuildResult,
    *,
    ingress_policy: IngressCapacityPolicy | None = None,
    runtime_factory: Callable[..., SQLiteModeIsolatedRuntime] | None = None,
) -> SQLiteModeIsolatedRuntime:
    """Create a new isolated Testnet runtime and fund only its explicit allocation."""
    from gridlab.canonical.values import ExactDecimal
    from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime

    if (
        not isinstance(config, TestnetApplicationConfig)
        or type(build) is not TestnetSeedBuildResult
    ):
        raise TypeError("Testnet runtime initialization requires config and typed seed result")
    path = config.database_path.expanduser()
    if path.exists():
        raise FileExistsError(
            "Testnet runtime database already exists; initialization will not replace it"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    policy = ingress_policy if ingress_policy is not None else testnet_ingress_capacity_policy()
    constructor = runtime_factory if runtime_factory is not None else SQLiteModeIsolatedRuntime
    runtime = constructor(
        path,
        seed=build.seed,
        ingress_policy=policy,
        testnet_context=build.context,
        # The seed decision time is the injected application clock reading.
        testnet_readiness_started_at=build.seed.active_epoch_started_at,
    )
    generation = build.market_data_generation
    if build.seed.active_epoch is None:
        if (
            config.mode is not TestnetMode.ORDER_SMOKE
            or generation is not None
            or build.seed.diagnostic_quote_evidence is None
        ):
            raise ValueError(
                "epoch-free runtime initialization requires the isolated diagnostic seed"
            )
    else:
        if generation is None or generation.source_name != _TESTNET_MARKET_SOURCE:
            raise ValueError(
                "new strategy Testnet runtime requires the actual Testnet market generation"
            )
        runtime.admit_testnet_market_generation(
            generation,
            committed_at=build.seed.active_epoch_started_at,
        )
    account_state = build.initial_account_state
    account_admission = runtime.admit_testnet_observation(
        account_state=account_state,
        admitted_at=build.seed.active_epoch_started_at,
    )
    if not getattr(account_admission, "admitted", False):
        raise RuntimeError("initial Testnet account snapshot was not admitted to the runtime")
    account_entry = runtime.process_next(
        committed_at=build.seed.active_epoch_started_at,
    )
    if account_entry is None:
        raise RuntimeError("initial Testnet account snapshot was not persisted before allocation")
    assets = {
        config.quote_asset: ExactDecimal.parse(
            format(build.initial_quote_allocation_usdt, "f"),
            kind="native_asset_quantity",
        )
    }
    inventory_assets: frozenset[str] = frozenset()
    if build.initial_base_allocation.decimal > 0:
        assets[config.base_asset] = ExactDecimal.parse(
            format(build.initial_base_allocation.decimal, "f"),
            kind="native_asset_quantity",
        )
        inventory_assets = frozenset({config.base_asset})
    for reserve in build.context.fee_reserves:
        if reserve.asset in assets:
            raise ValueError("Testnet fee reserve asset overlaps another explicit allocation asset")
        assets[reserve.asset] = reserve.quantity
    runtime.fund_testnet_allocation(
        assets=assets,
        inventory_assets=inventory_assets,
        source_event_id=account_state.state_identity,
        event_time=account_state.exchange_update_time,
        committed_at=build.seed.active_epoch_started_at,
    )
    return runtime


def _testnet_stop_budget_snapshot(runtime: SQLiteModeIsolatedRuntime):
    stop_budget = getattr(runtime, "testnet_stop_budget_snapshot", None)
    if callable(stop_budget):
        return stop_budget()
    return runtime.testnet_budget_snapshot()


def testnet_application_evidence_report(
    config: TestnetApplicationConfig,
    runtime: SQLiteModeIsolatedRuntime,
    *,
    lifecycle_action: str,
    operator_receipt: object | None = None,
) -> dict[str, object]:
    """Build a redacted local evidence view from durable runtime facts."""
    context = runtime.testnet_context
    budget = (
        _testnet_stop_budget_snapshot(runtime)
        if lifecycle_action in {"stop", "active-session-stopped", "controlled-restart-checkpoint"}
        else runtime.testnet_budget_snapshot()
    )
    limits = budget.effective_limits
    projection = runtime.projection()
    preview = getattr(operator_receipt, "preview", None)
    return {
        "schema_version": "testnet-application-evidence/v1",
        "environment": "testnet",
        "mode": config.mode.value,
        "symbol": config.symbol,
        "quote_asset": "USDT",
        "account_scope_id": context.account_scope_id,
        "generation_id": context.generation_id,
        "run_id": projection.run_id,
        "allocation_id": context.allocation_id,
        "database": str(config.database_path),
        "lifecycle_action": lifecycle_action,
        "runtime_phase": getattr(projection.runtime_phase, "value", str(projection.runtime_phase)),
        "safety_posture": getattr(
            projection.safety_posture, "value", str(projection.safety_posture)
        ),
        "limits": {
            "purpose": limits.purpose,
            "readiness_deadline_seconds": limits.readiness_deadline_seconds,
            "active_duration_seconds": limits.active_duration_seconds,
            "max_open_managed_orders": limits.max_open_managed_orders,
            "max_new_placement_intents": limits.max_new_placement_intents,
            "max_order_quote_notional_usdt": str(limits.max_order_quote_notional.decimal),
            "max_cumulative_quote_notional_usdt": (
                str(limits.max_cumulative_quote_notional.decimal)
                if limits.max_cumulative_quote_notional is not None
                else None
            ),
            "max_managed_capital_usdt": str(limits.max_managed_capital_quote_equivalent.decimal),
            "fee_headroom_usdt": str(limits.fee_headroom_quote_equivalent.decimal),
        },
        "budget": {
            "placement_intents": budget.placement_intents,
            "cumulative_submitted_quote_notional_usdt": str(
                budget.cumulative_submitted_quote_notional.decimal
            ),
            "open_managed_orders": budget.open_managed_orders,
            "managed_capital_quote_equivalent_usdt": (
                str(budget.managed_capital_quote_equivalent.decimal)
                if budget.managed_capital_quote_equivalent is not None
                else None
            ),
            "active_since": (
                budget.active_since.identity_payload() if budget.active_since is not None else None
            ),
            "stop_reason": budget.stop_reason,
        },
        "capital_accounting_definition": config.capital_accounting_definition,
        "fee_reserves": [
            {
                "asset": reserve.asset,
                "allocated_quantity": str(reserve.quantity.decimal),
                "mark_symbol": f"{reserve.asset}USDT",
            }
            for reserve in getattr(context, "fee_reserves", ())
        ],
        "operator_command": (
            {
                "admitted": getattr(operator_receipt, "admitted", None),
                "lifecycle": getattr(getattr(operator_receipt, "lifecycle", None), "value", None),
                "refusal_reason": getattr(operator_receipt, "refusal_reason", None),
                "preview_availability": getattr(
                    getattr(preview, "availability", None), "value", None
                ),
            }
            if operator_receipt is not None
            else None
        ),
        "plan_authorization": (
            {
                "authorization_id": runtime.testnet_plan_authorization.authorization_id,
                "preview_digest": runtime.testnet_plan_authorization.preview_digest,
                "intent_fingerprint": runtime.testnet_plan_authorization.intent_fingerprint,
                "allowed_intent_count": len(
                    runtime.testnet_plan_authorization.allowed_intent_fingerprints
                ),
                "expires_at": runtime.testnet_plan_authorization.expires_at.identity_payload(),
            }
            if getattr(runtime, "testnet_plan_authorization", None) is not None
            else None
        ),
        "secrets_included": False,
    }


class TestnetApplicationControl:
    """Submit explicit START/STOP confirmation through the durable runtime API."""

    __test__ = False

    def __init__(
        self,
        *,
        config: TestnetApplicationConfig,
        clock: Callable[[], DomainTime] | None = None,
    ) -> None:
        self._config = config
        self._clock = clock or _utc_now

    def invoke(
        self,
        runtime: SQLiteModeIsolatedRuntime,
        *,
        action: str,
        operator_id: str,
        confirmed: bool,
        confirmed_plan_digest: str | None = None,
        safety_evaluation_factory: Callable[[DomainTime], SafetyEvaluation] | None = None,
        strategy_eligibility_check: Callable[[DomainTime], None] | None = None,
        diagnostic_readiness_factory: Callable[[DomainTime], TestnetDiagnosticReadinessV1]
        | None = None,
        refresh_strategy_readiness: Callable[[], None] | None = None,
    ) -> dict[str, object]:
        if action not in {"status", "start", "stop", "restart", "smoke-second"}:
            raise ValueError("unsupported Testnet application action")
        if action in {"start", "stop", "restart"} and confirmed is not True:
            raise ValueError(f"explicit --confirm-{action} is required")
        if action in {"start", "restart", "smoke-second"}:
            if not isinstance(confirmed_plan_digest, str) or not confirmed_plan_digest:
                raise ValueError("exact --confirm-plan-digest is required for new Testnet exposure")
            from gridlab.runtime.testnet import TestnetPlanPreview

            preview = getattr(runtime, "testnet_plan_preview", None)
            if preview is None or type(preview) is not TestnetPlanPreview:
                raise RuntimeError("runtime has no persisted typed Testnet plan preview")
            if confirmed_plan_digest != preview.preview_digest:
                from gridlab.runtime.testnet import TestnetStartRefusal

                raise TestnetStartRefusal(
                    "PREVIEW_DIGEST_MISMATCH",
                    "confirmed plan digest does not match the persisted Testnet preview",
                )
            if action != "restart" and self._clock().value >= preview.expires_at.value:
                from gridlab.runtime.testnet import TestnetStartRefusal

                raise TestnetStartRefusal(
                    "PREVIEW_EXPIRED",
                    "persisted Testnet plan preview expired before confirmation",
                    details={"expires_at": preview.expires_at.value.isoformat()},
                )
        else:
            preview = None

        if action == "smoke-second":
            raise RuntimeError("runtime does not expose the bounded smoke second-order admission")
        is_diagnostic = getattr(runtime, "is_testnet_diagnostic_order", False) is True
        if action == "restart" and is_diagnostic:
            raise RuntimeError(
                "diagnostic Testnet order-smoke runs do not support strategy continuation"
            )
        if (
            action in {"start", "restart"}
            and callable(getattr(runtime, "testnet_safety_accounting_snapshot", None))
            and not is_diagnostic
            and safety_evaluation_factory is None
        ):
            raise RuntimeError("Testnet exposure requires a fresh typed current-safety evaluator")
        if action == "start" and is_diagnostic and diagnostic_readiness_factory is None:
            raise RuntimeError("diagnostic Testnet exposure requires fresh typed order readiness")
        if is_diagnostic and safety_evaluation_factory is not None:
            raise ValueError("diagnostic Testnet orders use their separate readiness contract")
        diagnostic_readiness = None
        if action == "start" and is_diagnostic:
            from gridlab.runtime.contracts import TestnetDiagnosticReadinessV1

            assert diagnostic_readiness_factory is not None
            readiness_started_at = self._clock()
            diagnostic_readiness = diagnostic_readiness_factory(readiness_started_at)
            if type(diagnostic_readiness) is not TestnetDiagnosticReadinessV1:
                raise TypeError("diagnostic readiness factory did not return typed evidence")
            readiness_checked_at = self._clock()
            if (
                diagnostic_readiness.observed_at.value > readiness_checked_at.value
                or readiness_checked_at.value - diagnostic_readiness.observed_at.value
                > timedelta(seconds=5)
            ):
                raise ValueError("diagnostic readiness expired before explicit START")
            if preview is None or readiness_checked_at.value >= preview.expires_at.value:
                raise ValueError(
                    "persisted diagnostic preview expired while collecting fresh readiness"
                )
        if action == "restart" and not callable(getattr(runtime, "continue_testnet_plan", None)):
            raise RuntimeError("runtime does not expose explicit same-plan Testnet continuation")
        receipt = None
        if action in {"start", "stop", "restart"}:
            from gridlab.canonical.operator_controls import StopDisposition
            from gridlab.runtime.isolated import (
                OperatorCommandKind,
                OperatorCommandLifecycle,
                OperatorCommandRequest,
            )

            now = self._clock()
            nonce = uuid.uuid4().hex
            kind = (
                OperatorCommandKind.OPERATOR_STOP if action == "stop" else OperatorCommandKind.START
            )
            request = OperatorCommandRequest(
                schema_version="operator-command-request/v1",
                kind=kind,
                operator_id=operator_id,
                environment="testnet",
                run_id=runtime.projection().run_id,
                idempotency_key=f"testnet-cli:{action}:{nonce}",
                nonce=nonce,
                requested_at=now,
                expires_at=DomainTime(now.value + timedelta(seconds=30)),
                disposition=(StopDisposition.RETAIN_HOLDING if action == "stop" else None),
            )
            receipt = runtime.admit_operator_command(request, admitted_at=now)
            if (
                not receipt.admitted
                or receipt.lifecycle is not OperatorCommandLifecycle.PREVIEW_ISSUED
            ):
                raise RuntimeError(
                    "Testnet operator command was not admitted: "
                    + (receipt.refusal_reason or receipt.lifecycle.value)
                )
            receipt = runtime.confirm_operator_command(
                receipt.command_id,
                confirmed_at=self._clock(),
            )
            if not receipt.admitted or receipt.lifecycle is not OperatorCommandLifecycle.APPLIED:
                refusal_reason = receipt.refusal_reason or receipt.lifecycle.value
                if action in {"start", "restart"}:
                    from gridlab.runtime.testnet import TestnetStartRefusal

                    if "stop" in refusal_reason or "frozen" in refusal_reason:
                        refusal_code = "RUNTIME_NOT_STARTABLE"
                    elif "account" in refusal_reason or "snapshot" in refusal_reason:
                        refusal_code = "ACCOUNT_STATE_CHANGED"
                    else:
                        refusal_code = "START_PRECONDITION_FAILED"
                    raise TestnetStartRefusal(
                        refusal_code,
                        "Testnet operator confirmation did not apply: " + refusal_reason,
                        details={"operator_refusal_reason": refusal_reason},
                    )
                raise RuntimeError("Testnet operator confirmation did not apply: " + refusal_reason)
        if action == "start":
            admit_initial_orders = getattr(runtime, "admit_testnet_initial_orders", None)
            if not callable(admit_initial_orders):
                raise RuntimeError(
                    "runtime does not expose durable Testnet initial-order admission"
                )
            try:
                if refresh_strategy_readiness is not None and not is_diagnostic:
                    refresh_strategy_readiness()
                committed_at = self._clock()
                if is_diagnostic and (
                    diagnostic_readiness is None
                    or diagnostic_readiness.observed_at.value > committed_at.value
                    or committed_at.value - diagnostic_readiness.observed_at.value
                    > timedelta(seconds=5)
                ):
                    raise ValueError("diagnostic readiness expired before durable plan admission")
                safety_evaluation = (
                    safety_evaluation_factory(committed_at)
                    if safety_evaluation_factory is not None and not is_diagnostic
                    else None
                )
                if safety_evaluation_factory is not None and not is_diagnostic:
                    from gridlab.canonical.safety import SafetyEvaluation

                    if type(safety_evaluation) is not SafetyEvaluation:
                        raise TypeError(
                            "Testnet safety evaluator did not return typed current evidence"
                        )
                if strategy_eligibility_check is not None and not is_diagnostic:
                    strategy_eligibility_check(committed_at)
                admission_kwargs: dict[str, object] = {
                    "preview_digest": confirmed_plan_digest,
                    "operator_id": operator_id,
                    "committed_at": committed_at,
                }
                if safety_evaluation is not None:
                    admission_kwargs["safety_evaluation"] = safety_evaluation
                if diagnostic_readiness is not None:
                    admission_kwargs["diagnostic_readiness"] = diagnostic_readiness
                admitted_intents = admit_initial_orders(
                    **admission_kwargs,
                )
                if not admitted_intents:
                    raise RuntimeError(
                        "confirmed Testnet preview admitted no canonical initial orders"
                    )
                authorization = getattr(runtime, "testnet_plan_authorization", None)
                from gridlab.runtime.testnet import TestnetPlanAuthorization

                if (
                    authorization is None
                    or type(authorization) is not TestnetPlanAuthorization
                    or authorization.preview_digest != confirmed_plan_digest
                    or authorization.operator_id != operator_id
                ):
                    raise RuntimeError(
                        "runtime did not persist authorization for the confirmed Testnet plan"
                    )
            except Exception:
                # The durable START is already confirmed, but no adapter exists
                # yet. Immediately latch STOP before propagating the refusal.
                try:
                    self.invoke(
                        runtime,
                        action="stop",
                        operator_id=operator_id,
                        confirmed=True,
                    )
                except Exception:
                    pass
                raise
        elif action == "restart":
            continue_plan = getattr(runtime, "continue_testnet_plan", None)
            if not callable(continue_plan):
                # This check is repeated after START because a runtime object
                # may be wrapped by an application adapter, but restart must
                # never turn into a START-only path.
                try:
                    self.invoke(
                        runtime,
                        action="stop",
                        operator_id=operator_id,
                        confirmed=True,
                    )
                except Exception:
                    pass
                raise RuntimeError(
                    "runtime does not expose explicit same-plan Testnet continuation"
                )
            try:
                if refresh_strategy_readiness is not None:
                    refresh_strategy_readiness()
                continued_at = self._clock()
                safety_evaluation = (
                    safety_evaluation_factory(continued_at)
                    if safety_evaluation_factory is not None
                    else None
                )
                if safety_evaluation_factory is not None:
                    from gridlab.canonical.safety import SafetyEvaluation

                    if type(safety_evaluation) is not SafetyEvaluation:
                        raise TypeError(
                            "Testnet safety evaluator did not return typed current evidence"
                        )
                continuation_kwargs: dict[str, object] = {
                    "preview_digest": confirmed_plan_digest,
                    "operator_id": operator_id,
                    "continued_at": continued_at,
                }
                if safety_evaluation is not None:
                    continuation_kwargs["safety_evaluation"] = safety_evaluation
                authorization = continue_plan(
                    **continuation_kwargs,
                )
                persisted_authorization = getattr(
                    runtime,
                    "testnet_plan_authorization",
                    None,
                )
                from gridlab.runtime.testnet import TestnetPlanAuthorization

                assert preview is not None
                if (
                    type(authorization) is not TestnetPlanAuthorization
                    or type(persisted_authorization) is not TestnetPlanAuthorization
                    or authorization != persisted_authorization
                    or authorization.preview_digest != confirmed_plan_digest
                    or authorization.operator_id != operator_id
                    or not authorization.covers(
                        epoch_id=preview.epoch_id,
                        generation_id=preview.generation_id,
                        at=self._clock(),
                    )
                ):
                    raise RuntimeError(
                        "runtime did not persist active authorization for the continued Testnet plan"
                    )
                # REST recovery may leave a terminal fill consequence deferred
                # under the expired authorization. Renew only the reviewed
                # same-plan authorization first, then evaluate that durable
                # consequence against the current safety evidence.
                _resolve_testnet_fill_consequence_candidates(
                    runtime,
                    safety_evaluation=safety_evaluation,
                    committed_at=continued_at,
                )
            except Exception:
                # START is already confirmed. Freeze the runtime if exact
                # continuation authorization cannot be restored.
                try:
                    self.invoke(
                        runtime,
                        action="stop",
                        operator_id=operator_id,
                        confirmed=True,
                    )
                except Exception:
                    pass
                raise
        if action == "stop" and is_diagnostic:
            _queue_testnet_diagnostic_stop_cancellations(
                runtime,
                requested_at=self._clock(),
            )
        elif action == "stop":
            _queue_testnet_strategy_stop_cancellations(
                runtime,
                requested_at=self._clock(),
            )
        report = testnet_application_evidence_report(
            self._config,
            runtime,
            lifecycle_action=action,
            operator_receipt=receipt,
        )
        if action == "restart":
            report["restart_recovered"] = True
        return report


def _queue_testnet_diagnostic_stop_cancellations(
    runtime: SQLiteModeIsolatedRuntime,
    *,
    requested_at: DomainTime,
) -> int:
    """Durably request cancellation for each registry-bound open diagnostic order."""
    from gridlab.runtime.contracts import CommandIntentKind, VenueOrderState
    from gridlab.runtime.testnet import managed_client_order_id

    queue_cancel = getattr(runtime, "queue_testnet_cancel_for_managed_order", None)
    if not callable(queue_cancel):
        raise RuntimeError("diagnostic Testnet STOP requires durable order cancellation support")
    queued = 0
    for state in runtime.projection().command_states:
        intent = state.intent
        if (
            intent.command_kind is not CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER
            or state.venue_order_state is not VenueOrderState.OPEN
        ):
            continue
        binding = runtime.testnet_order_binding(managed_client_order_id(intent))
        if binding.venue_order_id is None:
            continue
        queue_cancel(
            managed_order_id=intent.managed_order_id,
            requested_at=requested_at,
        )
        queued += 1
    if queued:
        processed = 0
        while processed < 64 and runtime.process_next(committed_at=requested_at) is not None:
            processed += 1
        if processed == 64:
            raise RuntimeError(
                "diagnostic Testnet STOP exceeded its bounded cancel-admission drain"
            )
    return queued


def _queue_testnet_strategy_stop_cancellations(
    runtime: SQLiteModeIsolatedRuntime,
    *,
    requested_at: DomainTime,
) -> int:
    """Cancel only registry-bound open strategy orders after STOP is durable."""
    from gridlab.runtime.contracts import CommandIntentKind, VenueOrderState
    from gridlab.runtime.testnet import managed_client_order_id

    projection_reader = getattr(runtime, "projection", None)
    if not callable(projection_reader):
        return 0
    projection = projection_reader()
    if not getattr(projection, "dispatch_interlock_active", False):
        raise RuntimeError("strategy Testnet STOP cancellation requires the durable STOP interlock")
    command_states = getattr(projection, "command_states", ())
    strategy_kinds = {
        CommandIntentKind.BOOTSTRAP_BUY,
        CommandIntentKind.PLACE_RUNG_ORDER,
    }
    cancelable = tuple(
        state
        for state in command_states
        if state.intent.command_kind in strategy_kinds
        and state.venue_order_state is VenueOrderState.OPEN
    )
    if not cancelable:
        return 0
    queue_cancel = getattr(runtime, "queue_testnet_cancel_for_managed_order", None)
    binding_reader = getattr(runtime, "testnet_order_binding", None)
    if not callable(queue_cancel) or not callable(binding_reader):
        raise RuntimeError(
            "strategy Testnet STOP requires durable managed-order cancellation support"
        )

    queued = 0
    for state in cancelable:
        intent = state.intent
        binding = binding_reader(managed_client_order_id(intent))
        if getattr(binding, "venue_order_id", None) is None:
            continue
        queue_cancel(
            managed_order_id=intent.managed_order_id,
            requested_at=requested_at,
        )
        queued += 1
    if queued:
        processed = 0
        while processed < 64 and runtime.process_next(committed_at=requested_at) is not None:
            processed += 1
        if processed == 64:
            raise RuntimeError("strategy Testnet STOP exceeded its bounded cancel-admission drain")
    return queued


def _resolve_testnet_fill_consequence_candidates(
    runtime: SQLiteModeIsolatedRuntime,
    *,
    safety_evaluation: SafetyEvaluation | None,
    committed_at: DomainTime,
) -> int:
    """Durably resolve registry-bound terminal strategy fills at one evidence boundary."""
    from gridlab.canonical.safety import SafetyEvaluation

    candidates_reader = getattr(runtime, "testnet_fill_consequence_candidates", None)
    resolve = getattr(runtime, "resolve_testnet_fill_consequence", None)
    if not callable(candidates_reader) or not callable(resolve):
        return 0
    if safety_evaluation is not None and type(safety_evaluation) is not SafetyEvaluation:
        raise TypeError(
            "Testnet fill consequence resolution requires typed current safety evidence"
        )
    candidates = candidates_reader()
    resolved = 0
    for candidate in candidates:
        managed_order_id = getattr(candidate, "managed_order_id", None)
        if not isinstance(managed_order_id, str) or not managed_order_id.startswith("sha256:"):
            raise RuntimeError("Testnet fill consequence candidate has no managed-order identity")
        resolution = resolve(
            managed_order_id=managed_order_id,
            safety_evaluation=safety_evaluation,
            committed_at=committed_at,
        )
        if getattr(getattr(resolution, "disposition", None), "value", None) == "ADMITTED":
            _process_testnet_runtime_until_idle(runtime, clock=lambda: committed_at)
        resolved += 1
    return resolved


def _resolve_testnet_session_fill_consequences(
    session: TestnetApplicationStartupSession,
    *,
    clock: Callable[[], DomainTime],
) -> int:
    """Use fresh session safety when available; persist a retryable deferral otherwise."""
    if getattr(session, "order_disabled", False):
        return 0
    seed = getattr(session, "seed", None)
    if getattr(getattr(seed, "active_epoch", None), "epoch_id", None) is None:
        return 0
    now = clock()
    safety_evaluation = None
    private_gap = getattr(session, "private_gap_open", None)
    if not getattr(session, "market_gap_open", False) and not (
        private_gap is not None and private_gap.is_set()
    ):
        try:
            candidate_safety = session.current_safety_evaluation(control_path_observed_at=now)
        except (RuntimeError, ValueError, TypeError):
            candidate_safety = None
        from gridlab.canonical.safety import EvidenceCondition, SafetyEvaluation

        if type(candidate_safety) is SafetyEvaluation and all(
            item.condition is EvidenceCondition.HEALTHY for item in candidate_safety.freshness
        ):
            safety_evaluation = candidate_safety
    return _resolve_testnet_fill_consequence_candidates(
        session.runtime,
        safety_evaluation=safety_evaluation,
        committed_at=now,
    )


def _utc_now() -> DomainTime:
    return DomainTime(datetime.now(tz=timezone.utc))


def _create_testnet_rest_api(
    credential: BinanceTestnetCredential,
    *,
    local_clock: Callable[[], DomainTime],
    monotonic: Callable[[], float],
    rest_api_factory: Callable[[BinanceTestnetCredential], BinanceSpotTestnetRestApi] | None,
    transport_factory: Callable[[], TestnetRestTransport] | None = None,
    readiness_trace: TestnetReadinessTrace | None = None,
) -> tuple[BinanceSpotTestnetRestApi, BinanceSpotTestnetClock | None, Callable[[], DomainTime]]:
    """Compose the Testnet-only server clock before constructing signed clients."""
    if rest_api_factory is not None:
        return rest_api_factory(credential), None, local_clock

    from gridlab.runtime.testnet_clock import (
        BinanceSpotTestnetClock,
        TestnetClockUnavailable,
    )
    from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi
    from gridlab.runtime.testnet_transport import UrllibTestnetRestTransport

    transport = (
        transport_factory()
        if transport_factory is not None
        else UrllibTestnetRestTransport(base_url="https://testnet.binance.vision")
    )
    discipline = BinanceSpotTestnetClock(
        transport,
        local_clock=local_clock,
        monotonic=monotonic,
        **_testnet_read_options(readiness_trace),
    )
    try:
        with _testnet_stage(readiness_trace, "clock_calibration_attempt", "rest"):
            discipline.synchronize()
    except TestnetClockUnavailable:
        # Preserve a raw-time fallback for read/cancel/reconciliation requests;
        # placement remains blocked until independent validation succeeds.
        pass
    # One bound clock source is shared by REST receipt timestamps and signed
    # request timestamps. The same discipline instance validates safety and is
    # passed to the Testnet adapter's placement guard.
    effective_clock = discipline.now
    return (
        BinanceSpotTestnetRestApi(
            transport,
            credential,
            clock=effective_clock,
            timestamp_clock=effective_clock,
            monotonic=monotonic,
            on_timestamp_rejected=discipline.record_timestamp_rejection,
            **_testnet_read_options(readiness_trace),
        ),
        discipline,
        effective_clock,
    )


def _testnet_read_options(trace: TestnetReadinessTrace | None) -> dict:
    if trace is None:
        return {}
    return {
        "read_deadline": lambda: trace.deadline,
        "read_observer": trace.observe_read,
    }


def _testnet_stage(trace: TestnetReadinessTrace | None, name: str, kind: str):
    return trace.stage(name, kind=kind) if trace is not None else nullcontext()


class TestnetOriginIntegrityError(RuntimeError):
    """The authenticated account origin cannot be used for a fresh run."""


def _prepare_testnet_origin(config, credential, rest_api, *, trace=None):
    from gridlab.runtime.testnet import (
        TestnetGenerationLedger,
        testnet_account_marker_from_rest_snapshot,
    )
    from gridlab.runtime.testnet_reconciliation import collect_rest_overlap_evidence

    with _testnet_stage(trace, "origin_open_orders", "rest"):
        initial_open_orders = rest_api.open_orders(symbol=config.symbol)
        if (
            initial_open_orders.status_code != 200
            or initial_open_orders.method != "GET"
            or initial_open_orders.path != "/api/v3/openOrders"
            or type(initial_open_orders.body) is not list
            or initial_open_orders.body
        ):
            raise TestnetOriginIntegrityError(
                "new Testnet run requires an authenticated empty symbol open-order set"
            )
    with _testnet_stage(trace, "origin_account", "rest"):
        initial_account = rest_api.account()
        if (
            initial_account.status_code != 200
            or initial_account.method != "GET"
            or initial_account.path != "/api/v3/account"
            or not isinstance(initial_account.body, Mapping)
        ):
            raise TestnetOriginIntegrityError(
                "new Testnet run requires a complete authenticated account snapshot"
            )
        origin_marker = testnet_account_marker_from_rest_snapshot(initial_account.body, ())
    generation = TestnetGenerationLedger(credential).establish(
        origin_marker, at=initial_account.received_at
    )
    identity = config.runtime_identity(account_generation_id=generation.generation_id)

    def collect_origin_overlap(*, last_trade_id=None):
        with _testnet_stage(trace, "authenticated_rest_overlap", "rest"):
            overlap = collect_rest_overlap_evidence(
                rest_api,
                symbol=config.symbol,
                last_observed_trade_id=last_trade_id,
                account_scope_id=identity.account_scope_id,
                generation_id=identity.generation_id,
            )
            marker = testnet_account_marker_from_rest_snapshot(
                overlap.account_evidence.body, overlap.open_orders
            )
            if marker != origin_marker or not overlap.trade_history_complete:
                raise TestnetOriginIntegrityError(
                    "authenticated Testnet account/open-order/trade evidence changed or is incomplete during startup"
                )
            return overlap

    return generation, origin_marker, collect_origin_overlap


def _session_testnet_clock(
    session: TestnetApplicationStartupSession | None,
    supplied_clock: Callable[[], DomainTime] | None,
) -> Callable[[], DomainTime]:
    if supplied_clock is not None:
        return supplied_clock
    discipline = session.clock_discipline if session is not None else None
    return discipline.now if discipline is not None else _utc_now


class TestnetMarketPumpUnavailable(RuntimeError):
    """Public market pump terminated or raised before delivering a record."""


class TestnetMarketReconnectExhausted(RuntimeError):
    """The public market pump exhausted its finite transient reconnect budget."""


class TestnetPrivatePumpUnavailable(RuntimeError):
    """Authenticated stream pump terminated or raised before delivering a frame."""


class _TestnetMarketRecordPump:
    """Keep the connector draining into a bounded, lossless startup queue."""

    def __init__(
        self,
        config: TestnetApplicationConfig,
        *,
        wall_clock: Callable[[], DomainTime] | None = None,
        readiness_trace: TestnetReadinessTrace | None = None,
        rest_api: BinanceSpotTestnetRestApi | None = None,
        max_reconnects: int = 3,
    ) -> None:
        from gridlab.runtime.binance_public import BinancePublicMarketDataConnector
        from gridlab.runtime.testnet_bbo import TestnetBBORefresh

        self._stop = threading.Event()
        if type(max_reconnects) is not int or not 0 <= max_reconnects <= 32:
            raise ValueError("Testnet market reconnect budget must be from zero through 32")
        self._readiness_trace = readiness_trace
        self._monotonic = (
            readiness_trace.monotonic if readiness_trace is not None else time.monotonic
        )
        fetch_depth = getattr(rest_api, "depth_top", None)
        self._bbo_refresh = (
            TestnetBBORefresh(
                fetch=fetch_depth,
                required_symbols=config.required_bbo_symbols,
                wall_clock=wall_clock or _utc_now,
                monotonic=self._monotonic,
                submit=_start_testnet_read_task,
                observe=readiness_trace.observe_market if readiness_trace is not None else None,
            )
            if fetch_depth is not None
            else None
        )
        market_config = config.market_data_config()
        # A one-record handoff lets a synchronous startup REST call stall the
        # connector's consumer. Match the connector's existing frame bound so
        # short account/reconciliation calls can complete without pausing
        # market ingestion. The queue stays bounded and never drops records;
        # if it fills, backpressure and the connector's age/overflow gates
        # remain authoritative.
        self._queue: queue.Queue[tuple[object, float]] = queue.Queue(
            maxsize=market_config.max_buffered_frames
        )
        self._shutdown_timeout_seconds = max(
            5.0,
            market_config.connection_timeout_seconds
            + market_config.close_timeout_seconds
            + market_config.receive_poll_seconds
            + 1.0,
        )
        connector_kwargs: _ConnectorOptions = (
            {"wall_clock": wall_clock} if wall_clock is not None else {}
        )
        if readiness_trace is not None:
            connector_kwargs["diagnostic_observer"] = readiness_trace.observe_market
            connector_kwargs["monotonic_clock"] = readiness_trace.monotonic
        self._max_reconnects = max_reconnects
        connector = BinancePublicMarketDataConnector(market_config, **connector_kwargs)
        self._thread = threading.Thread(
            target=self._pump,
            args=(connector,),
            name="gridlab-testnet-public-market",
            daemon=True,
        )
        self._thread.start()

    @property
    def queue_depth_frames(self) -> int:
        return self._queue.qsize()

    @property
    def queue_capacity_frames(self) -> int:
        return self._queue.maxsize

    def _put(self, item: object) -> bool:
        queued_at = self._monotonic()
        while not self._stop.is_set():
            try:
                self._queue.put((item, queued_at), timeout=0.1)
                if self._readiness_trace is not None:
                    self._readiness_trace.observe_market(
                        {
                            "event": "handoff_enqueued",
                            "handoff_peak_frames": self._queue.qsize(),
                            "handoff_put_ms": (self._monotonic() - queued_at) * 1000,
                        }
                    )
                return True
            except queue.Full:
                continue
        return False

    def _pump(self, connector: BinancePublicMarketDataConnector) -> None:
        from gridlab.runtime.binance_public import BinanceConnectorIncident, BinanceGenerationClosed

        transient_closures = 0
        fatal_incident = False
        nonretryable_closures = {
            "DEPTH_REST_RATE_LIMIT",
            "DEPTH_REST_BAN",
            "WEBSOCKET_RATE_LIMIT",
            "WEBSOCKET_BAN",
            "PLANNED_ROTATED",
            "PLANNED_ROTATION_FAILED",
            "STOP_REQUESTED",
        }
        try:
            # Keep recovery bounded over the lifetime of this pump, while
            # allowing repeated transient closures beyond the original three
            # attempts. The connector still owns fatal-signal, continuity,
            # generation, stop-event, and capped exponential-backoff checks.
            for record in connector.records(
                stop_event=self._stop, max_reconnects=self._max_reconnects
            ):
                if isinstance(record, BinanceConnectorIncident) and record.fatal:
                    fatal_incident = True
                if isinstance(record, BinanceGenerationClosed):
                    reason = record.generation.closure_reason
                    if reason not in nonretryable_closures:
                        transient_closures += 1
                if not self._put(record):
                    return
            if (
                not self._stop.is_set()
                and not fatal_incident
                and transient_closures > self._max_reconnects
            ):
                self._put(
                    TestnetMarketReconnectExhausted(
                        "public market reconnect budget exhausted after "
                        f"{transient_closures - 1} retries (limit {self._max_reconnects}); "
                        "market readiness remains closed"
                    )
                )
        except BaseException as exc:
            self._put(exc)
        finally:
            self._put(StopIteration())

    def next(self, *, timeout_seconds: float) -> object:
        if timeout_seconds <= 0:
            raise TimeoutError("Testnet startup readiness deadline expired")
        item = self.poll(timeout_seconds=timeout_seconds)
        if item is None:
            raise TimeoutError("Testnet startup readiness deadline expired")
        return item

    def poll(self, *, timeout_seconds: float) -> object | None:
        if timeout_seconds < 0:
            raise ValueError("market record poll timeout cannot be negative")
        deadline = self._monotonic() + timeout_seconds
        while True:
            try:
                # Apply queued market updates and generation boundaries ahead of REST.
                item, queued_at = self._queue.get_nowait()
            except queue.Empty:
                if self._bbo_refresh is not None:
                    quote = self._bbo_refresh.poll()
                    if quote is not None:
                        self.last_handoff_ms = None
                        return quote
                if timeout_seconds == 0:
                    return None
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    raise TimeoutError("Testnet startup readiness deadline expired") from None
                wait = min(remaining, 0.1) if self._bbo_refresh is not None else remaining
                try:
                    item, queued_at = self._queue.get(timeout=wait)
                except queue.Empty:
                    continue
            # Includes producer backpressure before queue.put succeeds.
            self.last_handoff_ms = (self._monotonic() - queued_at) * 1000
            if self._readiness_trace is not None:
                self._readiness_trace.observe_market(
                    {"event": "handoff_dequeued", "residence_ms": self.last_handoff_ms}
                )
            if isinstance(item, BaseException):
                if isinstance(item, TestnetMarketReconnectExhausted):
                    raise TestnetMarketPumpUnavailable(str(item)) from item
                raise TestnetMarketPumpUnavailable(
                    "Testnet public market stream failed during startup"
                ) from item
            if self._bbo_refresh is None or self._bbo_refresh.observe_market(item):
                return item

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self._shutdown_timeout_seconds)
        if self._thread.is_alive():
            raise TimeoutError("Testnet market record pump did not stop within its bound")


def _close_testnet_startup_resources_preserving_error(
    primary_error: Exception,
    *resources: object | None,
) -> None:
    cleanup_failures: list[Exception] = []
    for resource in resources:
        close = getattr(resource, "close", None)
        if not callable(close):
            continue
        try:
            close()
        except Exception as cleanup_error:
            cleanup_failures.append(cleanup_error)
    if cleanup_failures:
        failure_types = ", ".join(type(error).__name__ for error in cleanup_failures)
        primary_error.add_note("Testnet startup resource cleanup also failed: " + failure_types)


class _InitialConnectionTestnetStreamClient:
    """Let the stream supervisor consume startup's readiness subscription first."""

    def __init__(
        self,
        client: BinanceSpotTestnetUserDataStreamClient,
        initial_connection: TestnetUserDataStreamConnection,
    ) -> None:
        self._client = client
        self._initial_connection = initial_connection
        self._active_connection = initial_connection
        self._used_initial = False
        self._stopped = threading.Event()
        self._lock = threading.Lock()

    def connect(self) -> TestnetUserDataStreamConnection:
        from gridlab.runtime.testnet_transport import TestnetStreamTransportError

        with self._lock:
            if self._stopped.is_set():
                raise TestnetStreamTransportError("Testnet application stream is stopping")
            if not self._used_initial:
                self._used_initial = True
                return self._initial_connection
        connection = self._client.connect()
        with self._lock:
            self._active_connection = connection
            if self._stopped.is_set():
                connection.close()
                raise TestnetStreamTransportError("Testnet application stream is stopping")
        return connection

    def close(self) -> None:
        self._stopped.set()
        with self._lock:
            connection = self._active_connection
        if connection is not None:
            connection.close()

    @property
    def closing(self) -> bool:
        return self._stopped.is_set()


class _PrivateTestnetFramePump:
    """Read supervised authenticated frames without blocking public ingestion."""

    def __init__(self, session: TestnetApplicationStartupSession) -> None:
        if session.private_supervisor is None:
            raise RuntimeError("Testnet session has no authenticated stream supervisor")
        self._stop = threading.Event()
        self._queue: queue.Queue[object] = queue.Queue(maxsize=1)
        self._session = session
        self._thread = threading.Thread(
            target=self._pump,
            name="gridlab-testnet-private-stream",
            daemon=True,
        )
        self._thread.start()

    def _put(self, item: object) -> bool:
        while not self._stop.is_set():
            try:
                self._queue.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def _pump(self) -> None:
        try:
            for frame in _required(self._session.private_supervisor, "stream supervisor").frames():
                if not self._put(frame):
                    return
        except BaseException as exc:
            self._put(exc)
        finally:
            self._put(StopIteration())

    def poll(self, *, timeout_seconds: float) -> object | None:
        if timeout_seconds < 0:
            raise ValueError("private frame poll timeout cannot be negative")
        try:
            item = self._queue.get(timeout=timeout_seconds)
        except queue.Empty:
            return None
        if isinstance(item, BaseException):
            raise TestnetPrivatePumpUnavailable(
                "Testnet authenticated private stream failed"
            ) from item
        return item

    def close(self) -> None:
        self._stop.set()
        if self._session.private_stream_client is not None:
            self._session.private_stream_client.close()
        self._thread.join(timeout=5.0)
        if self._thread.is_alive():
            raise TimeoutError("Testnet private frame pump did not stop within its bound")


def _attach_testnet_private_supervisor(session: TestnetApplicationStartupSession) -> None:
    from gridlab.runtime.testnet_user_stream import TestnetUserDataStreamSupervisor

    if session.private_supervisor is not None:
        raise RuntimeError("Testnet session already has a private stream supervisor")
    if session.private_client is None or session.private_connection is None:
        raise RuntimeError("Testnet stream supervisor requires an authenticated connection")
    client = _InitialConnectionTestnetStreamClient(
        session.private_client,
        session.private_connection,
    )

    def on_gap(last_received_at: DomainTime | None) -> None:
        if session.order_disabled and client.closing:
            return
        observed_at = last_received_at or _utc_now()
        session.private_gap_open.set()
        if not session.order_disabled:
            session.market_gap_open = True
        generation = (
            session.market_ingress.generation
            if session.market_ingress is not None and not session.order_disabled
            else None
        )
        if generation is not None:
            session.runtime.close_testnet_market_generation(
                generation.source_identity,
                closed_at=observed_at,
                reason="testnet_private_stream_gap",
            )
        mark_gap = getattr(session.runtime, "mark_testnet_private_stream_gap", None)
        if not callable(mark_gap):
            raise RuntimeError("runtime does not expose durable Testnet private-gap interlock")
        mark_gap(reason="testnet_private_stream_interrupted", observed_at=observed_at)

    def reconcile_overlap(_last_received_at: DomainTime | None) -> bool:
        # A private-stream interruption durably stops exposure. We authenticate
        # the REST overlap here, then require an explicit operator restart,
        # which also establishes a fresh public generation and Kline bridge.
        if session.order_disabled:
            # The observer's regular REST overlap remains the sole journal writer.
            return False
        reopened = reopen_testnet_application(
            session.config,
            credential=session.credential,
            rest_api=session.rest_api,
        )
        session.runtime = reopened
        return False

    session.private_stream_client = client
    session.private_supervisor = TestnetUserDataStreamSupervisor(
        client,
        max_reconnects=3,
        on_gap=on_gap,
        reconcile_overlap=reconcile_overlap,
        clock=_utc_now,
    )


def _process_testnet_runtime_until_idle(
    runtime: SQLiteModeIsolatedRuntime,
    *,
    clock: Callable[[], DomainTime],
    max_items: int = 1024,
) -> int:
    processed = 0
    while processed < max_items:
        if runtime.process_next(committed_at=clock()) is None:
            return processed
        processed += 1
    raise RuntimeError("Testnet runtime processing exceeded its bounded drain")


def _dispatch_testnet_outbox_until_idle(
    session: TestnetApplicationStartupSession,
    adapter: BinanceTestnetAdapter,
    *,
    clock: Callable[[], DomainTime],
    max_commands: int = 32,
    cancel_only: bool = False,
) -> int:
    dispatched = 0
    while dispatched < max_commands:
        if not cancel_only and (session.private_gap_open.is_set() or session.market_gap_open):
            return dispatched
        if cancel_only and not session.runtime.projection().dispatch_interlock_active:
            raise RuntimeError("cancel-only Testnet drain requires a durable STOP interlock")
        result = session.runtime.dispatch_next(adapter, dispatched_at=clock())
        if result is None:
            return dispatched
        receipt = session.runtime.admit_transport_observation(
            result,
            committed_at=clock(),
        )
        if not getattr(receipt, "admitted", False) and not getattr(receipt, "duplicate", False):
            raise RuntimeError(
                "Testnet adapter dispatch observation was rejected by runtime ingress"
            )
        _process_testnet_runtime_until_idle(session.runtime, clock=clock)
        if not cancel_only:
            # A placement acknowledgement binds ownership but does not update
            # the exchange account snapshot. Reconcile open orders, trade
            # overlap, and balances before another placement can consume the
            # same startup allocation snapshot.
            _refresh_testnet_active_account_overlap(session, clock=clock)
            if session.runtime.projection().dispatch_interlock_active:
                # STOP can land while dispatch_next is waiting on the adapter.
                # Its first cancellation scan then sees DISPATCHING rather than
                # an open venue binding. Scan again after the acknowledgement
                # and REST overlap have made that binding durable, then keep
                # this drain cancel-only.
                requested_at = clock()
                if getattr(session.runtime, "is_testnet_diagnostic_order", False):
                    _queue_testnet_diagnostic_stop_cancellations(
                        session.runtime,
                        requested_at=requested_at,
                    )
                else:
                    _queue_testnet_strategy_stop_cancellations(
                        session.runtime,
                        requested_at=requested_at,
                    )
                cancel_only = True
        dispatched += 1
    raise RuntimeError("Testnet dispatch exceeded its bounded outbox drain")


def _rebind_testnet_market_generation(
    session: TestnetApplicationStartupSession,
    started_record: BinanceGenerationStarted,
    *,
    clock: Callable[[], DomainTime],
) -> None:
    from dataclasses import replace

    from gridlab.runtime.binance_public import BinanceGenerationStarted
    from gridlab.runtime.testnet_rules import server_time_ms

    if not isinstance(started_record, BinanceGenerationStarted):
        raise TypeError("Testnet market reconnect requires a generation-started record")
    ingress = _required(session.market_ingress, "market ingress")
    previous_generation = ingress.generation
    if previous_generation is None:
        raise RuntimeError("Testnet market reconnect has no predecessor generation")
    if started_record.generation.source_identity == previous_generation.source_identity:
        raise RuntimeError("Testnet market reconnect reused the previous source identity")
    time_evidence = session.rest_api.server_time()
    if (
        time_evidence.method != "GET"
        or time_evidence.path != "/api/v3/time"
        or time_evidence.status_code != 200
        or not isinstance(time_evidence.body, Mapping)
    ):
        raise RuntimeError("Testnet market reconnect requires current REST venue time")
    replacement_generation = replace(
        started_record.generation,
        predecessor_identity=previous_generation.source_identity,
        continuity="reconciled",
    )
    replacement_klines = TestnetKlineBootstrap(config=session.config).fetch_closed_klines(
        session.config.initial_kline_bars,
        generation_identity=replacement_generation.source_identity,
        received_at=clock(),
        venue_server_time_ms=server_time_ms(time_evidence.body),
        receipt_clock=clock,
    )
    previous_klines = session.runtime.testnet_latest_closed_klines(
        limit=session.config.initial_kline_bars,
        interval="1m",
    )
    gap_identity = reconcile_testnet_kline_overlap(
        previous_closed_klines=previous_klines,
        replacement_closed_klines=replacement_klines,
        prior_generation_identity=previous_generation.source_identity,
    )
    bound_at = clock()
    seed = _required(session.seed, "strategy seed")
    epoch = _required(seed.active_epoch, "active epoch")
    ingress_klines = _testnet_warmup_for_runtime_ingress(
        replacement_klines,
        observation_window=epoch.configuration.adaptation_policy.observation_window,
        committed_at=bound_at,
    )
    ingress.bind_generation(
        replacement_generation,
        committed_at=bound_at,
        gap_reconciliation_identity=gap_identity,
    )
    for event in ingress_klines:
        receipt = ingress.admit(event, committed_at=bound_at)
        if not getattr(receipt, "admitted", False):
            raise RuntimeError("Testnet reconnect Kline overlap was rejected")
        _process_testnet_runtime_until_idle(session.runtime, clock=clock)
    session.market_ingress = ingress
    session.active_market_generation = replacement_generation
    session.latest_closed_klines = replacement_klines
    session.market_reconciled_symbols.clear()
    session.market_gap_open = True


def _retain_testnet_live_market_evidence(
    session: TestnetApplicationStartupSession,
    event: BinancePublicMarketEvent,
) -> None:
    """Keep the active strategy's Kline window and valuation marks current."""
    kind = getattr(getattr(event, "kind", None), "value", None)
    if kind == "KLINE":
        if getattr(event, "closed_kline", None) is None:
            raise RuntimeError("Testnet Kline observation omitted its typed closed candle")
        retained = {item.source_event_key: item for item in session.latest_closed_klines}
        retained[event.source_event_key] = event
        session.latest_closed_klines = tuple(
            sorted(retained.values(), key=lambda item: item.source_sequence)[
                -session.config.initial_kline_bars :
            ]
        )
    elif kind == "BBO":
        if event.best_bid_offer is None:
            raise RuntimeError("Testnet BBO observation omitted its typed best quote")
        if event.symbol == session.config.symbol:
            session.current_best_bid_event = event
        elif event.symbol in session.config.required_bbo_symbols:
            retained = {item.symbol: item for item in session.fee_reserve_best_bid_events}
            retained[event.symbol] = event
            session.fee_reserve_best_bid_events = tuple(
                retained[symbol] for symbol in sorted(retained)
            )


def _testnet_market_incident_detail(
    incident: object,
    *,
    application_phase: str,
) -> str:
    """Render safe startup diagnostics without forwarding market payload content."""
    kind = str(getattr(incident, "kind", "UNKNOWN_MARKET_INCIDENT"))
    if kind not in {"STALE_MARKET_EVENT", "DEPTH_BRIDGE_TIMEOUT"}:
        return kind
    detail = str(getattr(incident, "detail", ""))
    event_identity = getattr(incident, "event_identity", None) or "unavailable"
    return (
        f"{kind}; application_phase={application_phase}; {detail}; event_identity={event_identity}"
    )


def _admit_testnet_private_frame(
    session: TestnetApplicationStartupSession,
    frame: object,
    *,
    clock: Callable[[], DomainTime],
) -> bool:
    from gridlab.runtime.testnet import (
        decode_execution_report,
        decode_testnet_account_state,
    )

    message = getattr(frame, "message", None)
    received_at = getattr(frame, "received_at", None)
    source_channel = getattr(frame, "source_channel", None)
    raw_payload = getattr(frame, "raw_payload", None)
    if not isinstance(message, Mapping) or not isinstance(received_at, DomainTime):
        raise TypeError("Testnet private stream produced an untyped frame")
    context = session.runtime.testnet_context
    event = message.get("event")
    if not isinstance(event, Mapping):
        raise RuntimeError("Testnet private frame omitted its authenticated event")
    event_type = event.get("e")
    if event_type == "executionReport":
        order_update, execution = decode_execution_report(
            message,
            account_scope_id=context.account_scope_id,
            generation_id=context.generation_id,
            received_at=received_at,
            source_channel=_required(source_channel, "source channel"),
            source_payload=raw_payload,
        )
        receipt = session.runtime.admit_testnet_observation(
            order_update=order_update,
            execution=execution,
            admitted_at=received_at,
        )
    elif event_type == "outboundAccountPosition":
        account_state = decode_testnet_account_state(
            message,
            account_scope_id=context.account_scope_id,
            generation_id=context.generation_id,
            received_at=received_at,
            source_channel=_required(source_channel, "source channel"),
            source_payload=raw_payload,
        )
        receipt = session.runtime.admit_testnet_observation(
            account_state=account_state,
            admitted_at=received_at,
        )
    elif event_type == "balanceUpdate":
        raise RuntimeError(
            "Testnet balance delta requires an authenticated full-account reconciliation before exposure"
        )
    else:
        return False
    if not getattr(receipt, "admitted", False) and not getattr(receipt, "duplicate", False):
        raise RuntimeError("authenticated Testnet private observation was rejected")
    _process_testnet_runtime_until_idle(session.runtime, clock=clock)
    session.private_stream_last_received_at = received_at
    overlap_reconciled = False
    if (
        event_type == "executionReport"
        and getattr(receipt, "admitted", False)
        and (execution is not None or order_update.order_status == "FILLED")
    ):
        overlap = _refresh_testnet_active_account_overlap(session, clock=clock)
        overlap_reconciled = True
        if order_update.order_status == "FILLED":
            if session.private_gap_open.is_set() or (
                session.seed is not None
                and session.seed.active_epoch is not None
                and session.market_gap_open
            ):
                raise RuntimeError(
                    "Testnet fill reaction is blocked while a private or market stream gap is open"
                )
            executions = tuple(
                item
                for item in overlap.executions
                if item.venue_order_id == order_update.venue_order_id
            )
            if not executions:
                raise RuntimeError(
                    "authenticated FILLED Testnet order has no matching REST trade evidence"
                )
            if execution is not None and not any(
                item.execution_identity == execution.execution_identity for item in executions
            ):
                raise RuntimeError(
                    "authenticated Testnet execution was absent from its REST reconciliation"
                )
    if not overlap_reconciled:
        _resolve_testnet_session_fill_consequences(session, clock=clock)
    return True


def _backpressure_seconds(backpressure: object, name: str) -> float | None:
    value = getattr(backpressure, name, None)
    return value.total_seconds() if value is not None else None


def _read_testnet_active_account_overlap(
    session: TestnetApplicationStartupSession,
) -> TestnetRestOverlapEvidence:
    from gridlab.runtime.testnet_reconciliation import collect_rest_overlap_evidence

    context = session.runtime.testnet_context
    return collect_rest_overlap_evidence(
        session.rest_api,
        symbol=session.config.symbol,
        last_observed_trade_id=session.runtime.testnet_last_observed_trade_id,
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
    )


class TestnetAccountOverlapUnreconciled(RuntimeError):
    """The authenticated account projection failed the current overlap check."""


def _refresh_testnet_active_account_overlap(
    session: TestnetApplicationStartupSession,
    *,
    clock: Callable[[], DomainTime],
    background_overlap: TestnetRestOverlapEvidence | None = None,
) -> TestnetRestOverlapEvidence:
    """Reconcile every authenticated private execution against fresh REST facts."""
    from gridlab.runtime.contracts import (
        TestnetAccountState,
        TestnetExecution,
        TestnetOrderUpdate,
    )
    from gridlab.runtime.testnet import testnet_account_marker_from_rest_snapshot
    from gridlab.runtime.testnet_reconciliation import split_prerun_unowned_executions

    context = session.runtime.testnet_context
    overlap = (
        _read_testnet_active_account_overlap(session)
        if background_overlap is None
        else background_overlap
    )
    if not overlap.trade_history_complete:
        raise RuntimeError("active Testnet fill reconciliation has incomplete trade overlap")
    for evidence, expected_path in (
        (overlap.open_orders_evidence, "/api/v3/openOrders"),
        *((page, "/api/v3/myTrades") for page in overlap.my_trades_pages),
        (overlap.account_evidence, "/api/v3/account"),
    ):
        if (
            evidence.method != "GET"
            or evidence.path != expected_path
            or evidence.status_code != 200
        ):
            raise RuntimeError("active Testnet fill reconciliation returned invalid REST evidence")

    # Account history before this run's origin snapshot is not strategy-owned
    # and is not a live delivery; every other execution is admitted for
    # ownership, deduplication and accounting.
    admissible_executions, _prerun_history = split_prerun_unowned_executions(
        overlap.executions,
        origin_update_time_ms=context.origin_account_marker.update_time_ms,
        bound_venue_order_ids=session.runtime.testnet_bound_venue_order_ids,
    )
    observations: tuple[TestnetOrderUpdate | TestnetExecution | TestnetAccountState, ...] = (
        *overlap.open_orders,
        *admissible_executions,
        overlap.account_state,
    )
    observations = tuple(
        sorted(
            observations,
            key=lambda item: (
                item.received_time.value,
                type(item).__name__,
            ),
        )
    )
    for observation in observations:
        received_at = observation.received_time
        if received_at.value > clock().value:
            raise RuntimeError("active Testnet REST observation is newer than the control clock")
        if type(observation) is TestnetOrderUpdate:
            receipt = session.runtime.admit_testnet_observation(
                order_update=observation,
                admitted_at=received_at,
            )
        elif type(observation) is TestnetExecution:
            receipt = session.runtime.admit_testnet_observation(
                execution=observation,
                admitted_at=received_at,
            )
        elif type(observation) is TestnetAccountState:
            receipt = session.runtime.admit_testnet_observation(
                account_state=observation,
                admitted_at=received_at,
            )
        else:
            raise RuntimeError("active Testnet REST overlap contained an untyped observation")
        if not getattr(receipt, "admitted", False) and not getattr(receipt, "duplicate", False):
            backpressure = getattr(receipt, "backpressure", None)
            raise RuntimeError(
                "active Testnet REST overlap observation was rejected: "
                f"kind={type(observation).__name__} "
                f"channel={getattr(observation, 'source_channel', None)} "
                f"consequence={getattr(getattr(backpressure, 'consequence', None), 'value', None)} "
                f"freshness_s={_backpressure_seconds(backpressure, 'freshness')} "
                f"oldest_age_s={_backpressure_seconds(backpressure, 'oldest_age')} "
                f"persistence_latency_s={_backpressure_seconds(backpressure, 'persistence_latency')} "
                f"pending_items={getattr(backpressure, 'pending_items', None)}"
            )
        _process_testnet_runtime_until_idle(session.runtime, clock=clock)

    marker = testnet_account_marker_from_rest_snapshot(
        overlap.account_evidence.body,
        overlap.open_orders,
    )
    session.runtime.validate_testnet_account_marker(
        marker,
        credential=session.credential,
        observed_at=overlap.account_evidence.received_at,
    )
    account_status = session.runtime.testnet_account_reconciliation_status(at=clock())
    if (
        not account_status.ready
        or account_status.reason is not None
        or account_status.snapshot_identity != overlap.account_state.state_identity
        or account_status.observed_at != overlap.account_state.received_time
    ):
        raise TestnetAccountOverlapUnreconciled(
            "active Testnet account snapshot does not reconcile with the allocation journal"
        )
    session.rest_overlap_evidence = overlap
    if background_overlap is None:
        clock_request_started_at = clock()
        clock_response = session.rest_api.server_time()
        session.clock_evidence = _observed_testnet_clock_evidence(
            discovery=_ClockObservation(server_time_response=clock_response),
            request_started_at=clock_request_started_at,
            clock_discipline=session.clock_discipline,
        )
    _resolve_testnet_session_fill_consequences(session, clock=clock)
    return overlap


def _testnet_diagnostic_quote_from_rest(
    rest_api: BinanceSpotTestnetRestApi,
    *,
    symbol: str,
    clock: Callable[[], DomainTime],
):
    """Retain one exact Binance REST bookTicker response and its request window."""
    import hashlib

    from gridlab.canonical.values import ExactDecimal
    from gridlab.runtime.contracts import TestnetDiagnosticQuoteEvidenceV1

    request_started_at = clock()
    response = rest_api.book_ticker(symbol=symbol)
    if (
        response.method != "GET"
        or response.path != "/api/v3/ticker/bookTicker"
        or response.status_code != 200
        or not isinstance(response.body, Mapping)
        or response.body.get("symbol") != symbol
    ):
        raise RuntimeError("Testnet diagnostic quote returned invalid public REST evidence")
    raw_hash = hashlib.sha256(response.raw_payload.encode("utf-8")).hexdigest()
    return TestnetDiagnosticQuoteEvidenceV1(
        schema_version="testnet-diagnostic-quote-evidence/v1",
        environment="testnet",
        symbol=symbol,
        bid_price=ExactDecimal.parse(str(response.body.get("bidPrice", "")), kind="price"),
        ask_price=ExactDecimal.parse(str(response.body.get("askPrice", "")), kind="price"),
        request_started_at=request_started_at,
        response_received_at=response.received_at,
        method=response.method,
        path=response.path,
        status_code=response.status_code,
        response_payload_sha256="sha256:" + raw_hash,
    )


def _refresh_testnet_diagnostic_readiness(
    session: TestnetApplicationStartupSession,
    *,
    control_path_observed_at: DomainTime,
) -> TestnetDiagnosticReadinessV1:
    """Collect fresh account, rule, clock, and REST quote evidence for M2."""
    import hashlib

    from gridlab.canonical._identity import content_identity
    from gridlab.canonical.events import EventSource
    from gridlab.canonical.safety import ClockEvidence
    from gridlab.canonical.values import ExactDecimal
    from gridlab.runtime.contracts import TestnetDiagnosticReadinessV1
    from gridlab.runtime.testnet_rules import discover_testnet_venue_rules

    if session.config.mode is not TestnetMode.ORDER_SMOKE or session.seed is None:
        raise RuntimeError(
            "diagnostic readiness is restricted to an initialized order-smoke runtime"
        )
    if getattr(session.seed, "active_epoch", None) is not None:
        raise RuntimeError("strategy runtime cannot use the M2 diagnostic readiness path")
    if session.private_gap_open.is_set():
        raise RuntimeError(
            "diagnostic placement is blocked while authenticated private-stream recovery is open"
        )
    clock = _session_testnet_clock(session, None)
    overlap = _refresh_testnet_active_account_overlap(session, clock=clock)
    request_started_at = clock()
    discovery = discover_testnet_venue_rules(
        session.rest_api,
        symbol=session.config.symbol,
        source=EventSource("binance-testnet", "rest-exchangeInfo"),
    )
    if discovery.symbol != session.config.symbol:
        raise RuntimeError("current Testnet venue discovery is scoped to another symbol")
    session.venue_rules = discovery.venue_rules
    session.clock_evidence = _observed_testnet_clock_evidence(
        discovery=discovery,
        request_started_at=request_started_at,
        clock_discipline=session.clock_discipline,
    )
    if (
        not _venue_rules_materially_match(session.seed.venue_rules, session.venue_rules)
        or session.venue_rules.environment != "testnet"
        or session.venue_rules.symbol_status != "TRADING"
        or not session.venue_rules.spot_trading_allowed
        or not session.venue_rules.limit_maker_supported
        or session.venue_rules.contradictory
        or session.venue_rules.foreign_open_orders != 0
    ):
        raise RuntimeError(
            "current Testnet venue permissions or filters differ from the diagnostic run"
        )
    if session.clock_discipline is None:
        raise RuntimeError("diagnostic placement requires the calibrated Testnet clock component")
    session.clock_discipline.require_placement_ready()
    clock_report = session.clock_discipline.report()
    quality = clock_report.get("calibration_quality")
    if not isinstance(quality, Mapping) or clock_report.get("placement_ready") is not True:
        raise RuntimeError("diagnostic placement requires current calibrated clock quality")

    quote = _testnet_diagnostic_quote_from_rest(
        session.rest_api,
        symbol=session.config.symbol,
        clock=clock,
    )
    observed_at = clock()
    if control_path_observed_at.value > observed_at.value:
        raise RuntimeError("diagnostic readiness request is future-dated")
    if observed_at.value < quote.response_received_at.value:
        raise RuntimeError("diagnostic decision boundary predates its Testnet quote response")
    account_status = session.runtime.testnet_account_reconciliation_status(at=observed_at)
    if (
        not account_status.ready
        or account_status.reason is not None
        or account_status.snapshot_identity != overlap.account_state.state_identity
        or account_status.observed_at != overlap.account_state.received_time
    ):
        raise RuntimeError(
            "diagnostic account snapshot is not reconciled against current allocation"
        )
    allocation = session.runtime.allocation_projection()
    if not allocation.last_invariants.passed:
        raise RuntimeError("diagnostic allocation journal failed its accounting invariants")
    calibration_identity = clock_report.get("calibration_evidence_id")
    sample_age = quality.get("sample_age_seconds")
    sample_rtt = quality.get("sample_round_trip_ms")
    sample_uncertainty = quality.get("uncertainty_ms")
    validation_age = quality.get("validation_age_seconds")
    validation_rtt = quality.get("validation_round_trip_ms")
    corrected_uncertainty = quality.get("validation_uncertainty_ms")
    residual = clock_report.get("corrected_residual_ms")
    if not isinstance(session.clock_evidence, ClockEvidence):
        raise RuntimeError("diagnostic readiness has no typed calibrated clock observation")
    if any(
        value is None
        for value in (
            calibration_identity,
            sample_age,
            sample_rtt,
            sample_uncertainty,
            validation_age,
            validation_rtt,
            corrected_uncertainty,
            residual,
        )
    ):
        raise RuntimeError(
            "diagnostic clock report is missing freshness or uncertainty measurements"
        )
    rest_identity = content_identity(
        "testnet-diagnostic-rest-overlap/v1",
        {
            "account_state_identity": overlap.account_state.state_identity,
            "open_order_identities": tuple(item.update_identity for item in overlap.open_orders),
            "execution_identities": tuple(item.execution_identity for item in overlap.executions),
            "trade_history_complete": overlap.trade_history_complete,
            "response_payload_sha256": tuple(
                hashlib.sha256(evidence.raw_payload.encode("utf-8")).hexdigest()
                for evidence in (
                    overlap.open_orders_evidence,
                    *overlap.my_trades_pages,
                    overlap.account_evidence,
                )
            ),
        },
    )
    readiness = TestnetDiagnosticReadinessV1(
        schema_version="testnet-diagnostic-readiness/v1",
        run_id=session.runtime.projection().run_id,
        account_scope_id=session.runtime.testnet_context.account_scope_id,
        generation_id=session.runtime.testnet_context.generation_id,
        observed_at=observed_at,
        quote_evidence=quote,
        # The runtime plan is bound to the immutable seed rules identity.
        # The newly discovered rules have already been compared field by field
        # above; retain their fresh observation time separately for expiry.
        venue_rules_id=session.seed.venue_rules.evidence_id,
        venue_rules_observed_at=session.venue_rules.observed_at,
        clock_evidence=session.clock_evidence,
        account_snapshot_identity=account_status.snapshot_identity,
        account_received_at=account_status.observed_at,
        account_reconciliation_identity=content_identity(
            "testnet-diagnostic-account-reconciliation/v1", account_status
        ),
        rest_overlap_identity=rest_identity,
        allocation_fingerprint=allocation.fingerprint,
        allocation_processing_position=allocation.processing_position,
        order_quote_principal=ExactDecimal.parse(
            format(session.config.grid_quote_principal_usdt, "f"), kind="quote_quantity"
        ),
        clock_calibration_identity=str(calibration_identity),
        clock_sample_age_seconds=Decimal(str(sample_age)),
        clock_sample_round_trip_ms=Decimal(str(sample_rtt)),
        clock_calibration_uncertainty_ms=Decimal(str(sample_uncertainty)),
        clock_validation_age_seconds=Decimal(str(validation_age)),
        clock_validation_round_trip_ms=Decimal(str(validation_rtt)),
        corrected_time_uncertainty_ms=Decimal(str(corrected_uncertainty)),
        corrected_time_residual_ms=Decimal(str(residual)),
    )
    session.diagnostic_quote_evidence = quote
    return readiness


_MAX_TESTNET_STRATEGY_INPUT_AGE_SECONDS = 15  # mirrors canonical.safety's strategy-input limit
_MAX_TESTNET_FINAL_READINESS_ROUNDS = 3


class TestnetFinalReadinessExpired(RuntimeError):
    """Required readiness evidence was not simultaneously current at the decision boundary."""

    __test__ = False

    def __init__(
        self,
        message: str,
        *,
        stage: str,
        required_evidence: str,
        measured_age: timedelta,
        limit: timedelta,
        observation_identity: str | None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.required_evidence = required_evidence
        self.measured_age = measured_age
        self.limit = limit
        self.observation_identity = observation_identity

    def refusal(self):
        from gridlab.runtime.testnet import TestnetStartRefusal

        return TestnetStartRefusal(
            "STARTUP_EVIDENCE_STALE",
            str(self),
            details={
                "failed_stage": self.stage,
                "required_evidence": self.required_evidence,
                "measured_age_seconds": f"{self.measured_age.total_seconds():.3f}",
                "limit_seconds": f"{self.limit.total_seconds():.3f}",
                "observation_identity": self.observation_identity,
                "preview_persisted": False,
                "order_intents_persisted": False,
                "order_binding_persisted": False,
            },
        )


def _reobserve_testnet_kline_window(
    *,
    config: TestnetApplicationConfig,
    rest_api: BinanceSpotTestnetRestApi,
    generation_identity: str,
    previous: tuple[BinancePublicMarketEvent, ...],
    clock: Callable[[], DomainTime],
) -> tuple[BinancePublicMarketEvent, ...]:
    """Fetch a new, overlap-verified closed-Kline observation with its true receipt time."""
    from gridlab.runtime.testnet_rules import server_time_ms

    time_evidence = rest_api.server_time()
    if (
        time_evidence.method != "GET"
        or time_evidence.path != "/api/v3/time"
        or time_evidence.status_code != 200
        or not isinstance(time_evidence.body, Mapping)
    ):
        raise RuntimeError("Kline re-observation requires current REST venue time")
    request_timing: dict[str, object] = {}
    fetched = TestnetKlineBootstrap(config=config).fetch_closed_klines(
        config.initial_kline_bars,
        generation_identity=generation_identity,
        received_at=clock(),
        venue_server_time_ms=server_time_ms(time_evidence.body),
        receipt_clock=clock,
        request_timing=request_timing,
    )
    try:
        reconcile_testnet_kline_overlap(
            previous_closed_klines=previous,
            replacement_closed_klines=fetched,
        )
    except TestnetKlineOverlapConflict as error:
        error.details["rest_request"] = request_timing
        raise
    return fetched


def _refresh_testnet_strategy_input(
    session: TestnetApplicationStartupSession,
    *,
    clock: Callable[[], DomainTime],
) -> None:
    """Re-observe the closed-Kline window from the venue and keep only genuine observations.

    Receipt times are never rewritten: the window is re-fetched, overlap-verified
    against the retained candles, and any strictly newer completed bar is admitted
    through the active generation's runtime ingress.
    """
    generation = session.active_market_generation
    if generation is None or not session.latest_closed_klines:
        raise RuntimeError(
            "final strategy-input refresh requires an active generation and Kline window"
        )
    fetched = _reobserve_testnet_kline_window(
        config=session.config,
        rest_api=session.rest_api,
        generation_identity=generation.source_identity,
        previous=session.latest_closed_klines,
        clock=clock,
    )
    _admit_refreshed_testnet_klines(session, fetched, clock=clock)


def _admit_refreshed_testnet_klines(
    session: TestnetApplicationStartupSession,
    fetched: tuple[BinancePublicMarketEvent, ...],
    *,
    clock: Callable[[], DomainTime],
) -> None:
    latest_known = session.latest_closed_klines[-1].source_sequence
    new_bars = tuple(event for event in fetched if event.source_sequence > latest_known)
    if new_bars:
        committed_at = clock()
        for event in new_bars:
            receipt = _required(session.market_ingress, "market ingress").admit(
                event, committed_at=committed_at
            )
            if not getattr(receipt, "admitted", False):
                raise RuntimeError(
                    "newly completed Testnet Kline was rejected during final readiness"
                )
            _process_testnet_runtime_until_idle(session.runtime, clock=clock)
    session.latest_closed_klines = fetched


def _establish_testnet_final_readiness(
    session: TestnetApplicationStartupSession,
    *,
    clock: Callable[[], DomainTime],
    monotonic: Callable[[], float],
    deadline: float,
    quote_headroom: timedelta = timedelta(0),
) -> None:
    """Acquire mutually current readiness evidence at the safety-decision boundary.

    Slow bootstrap and reconciliation are complete before this runs. Each bounded
    round re-observes strategy input (15 s limit), then the account and clock, then
    the BBO marks (5 s limit, bound to the account snapshot age). Nothing is
    relaxed; if a round cannot complete, a later round may retry up to a fixed
    maximum and the final failure is a structured refusal naming the stale input.
    """
    last_expiry: TestnetFinalReadinessExpired | None = None
    seed = _required(session.seed, "strategy seed")
    if seed.active_epoch is None:
        _refresh_testnet_active_account_overlap(session, clock=clock)
        if session.current_best_bid_event is not None:
            try:
                _refresh_testnet_startup_market_marks(session, clock=clock)
            except TestnetFinalReadinessExpired as expired:
                raise expired.refusal() from expired
        return
    for _round in range(_MAX_TESTNET_FINAL_READINESS_ROUNDS):
        if monotonic() > deadline:
            break
        _refresh_testnet_strategy_input(session, clock=clock)
        _refresh_testnet_active_account_overlap(session, clock=clock)
        try:
            _refresh_testnet_startup_market_marks(
                session,
                clock=clock,
                quote_headroom=quote_headroom,
            )
        except TestnetFinalReadinessExpired as expired:
            last_expiry = expired
            continue
        last_expiry = None
        break
    if last_expiry is not None:
        raise last_expiry.refusal()

    overlap = _required(session.rest_overlap_evidence, "account overlap")
    clock_evidence = _required(session.clock_evidence, "clock evidence")
    latest = _required(session.current_best_bid_event, "latest BBO")
    now = clock()
    checks = (
        (
            "STRATEGY_INPUT",
            session.latest_closed_klines[-1].received_time,
            _MAX_TESTNET_STRATEGY_INPUT_AGE_SECONDS,
            session.latest_closed_klines[-1].source_payload_sha256,
        ),
        (
            "ACCOUNT_SNAPSHOT",
            overlap.account_state.received_time,
            _MAX_TESTNET_BBO_AGE_SECONDS,
            overlap.account_state.state_identity,
        ),
        (
            "CLOCK",
            clock_evidence.response_received_at,
            session.config.readiness_deadline_seconds,
            clock_evidence.evidence_id,
        ),
        *(
            (
                f"BBO:{event.symbol}",
                _required(event.best_bid_offer, "BBO").event_time,
                _MAX_TESTNET_BBO_AGE_SECONDS,
                _testnet_quote_identity(event),
            )
            for event in (latest, *session.fee_reserve_best_bid_events)
        ),
    )
    for name, observed_at, limit_seconds, identity in checks:
        age = now.value - observed_at.value
        if not timedelta(0) <= age <= timedelta(seconds=limit_seconds):
            raise TestnetFinalReadinessExpired(
                f"{name} is not current at the final readiness boundary",
                stage="final_readiness_verification",
                required_evidence=name,
                measured_age=age,
                limit=timedelta(seconds=limit_seconds),
                observation_identity=identity,
            ).refusal()
    session.require_strategy_still_eligible(at=now)


def _refresh_testnet_startup_market_marks(
    session: TestnetApplicationStartupSession,
    *,
    clock: Callable[[], DomainTime],
    quote_headroom: timedelta = timedelta(0),
) -> None:
    """Ensure every retained startup BBO mark is fresh at the final safety boundary."""
    from gridlab.runtime.binance_public import (
        BinanceConnectorIncident,
        BinanceGenerationClosed,
        BinanceGenerationStarted,
        BinancePublicMarketEvent,
    )

    if session.rest_overlap_evidence is None:
        raise RuntimeError("Testnet startup market refresh requires fresh REST account evidence")
    account_received_at = session.rest_overlap_evidence.account_state.received_time
    required_symbols = session.config.required_bbo_symbols
    active_generation = _required(
        session.active_market_generation, "active market generation"
    ).source_identity

    def fresh_symbols_at(observed_at: DomainTime) -> set[str]:
        account_age = observed_at.value - account_received_at.value
        if not (timedelta(0) <= account_age <= timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS)):
            return set()
        events = (session.current_best_bid_event, *session.fee_reserve_best_bid_events)
        return {
            event.symbol
            for event in events
            if isinstance(event, BinancePublicMarketEvent)
            and event.kind.value == "BBO"
            and event.generation_identity == active_generation
            and event.symbol in required_symbols
            and event.best_bid_offer is not None
            and timedelta(0)
            <= _testnet_quote_age(event, observed_at)
            <= timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS) - quote_headroom
        }

    while not required_symbols.issubset(fresh_symbols_at(clock())):
        now = clock()
        account_age = max(now.value - account_received_at.value, timedelta(0))
        remaining_account_freshness = timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS) - account_age
        if remaining_account_freshness <= timedelta(0):
            raise TestnetFinalReadinessExpired(
                "Testnet account snapshot expired before all current BBO marks were available",
                stage="final_market_mark_acquisition",
                required_evidence="ACCOUNT_SNAPSHOT",
                measured_age=account_age,
                limit=timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS),
                observation_identity=session.rest_overlap_evidence.account_state.state_identity,
            )
        try:
            record = _required(session.market_pump, "market pump").next(
                timeout_seconds=min(remaining_account_freshness.total_seconds(), 1.0)
            )
        except TimeoutError:
            continue
        if isinstance(record, (BinanceGenerationStarted, BinanceGenerationClosed)):
            raise RuntimeError(
                "Testnet market generation changed during final startup safety refresh"
            )
        if isinstance(record, BinanceConnectorIncident):
            if record.fatal:
                detail = _testnet_market_incident_detail(
                    record.incident,
                    application_phase="final_startup_market_mark_refresh",
                )
                raise TestnetMarketStartupIncident(
                    kind=record.incident.kind,
                    application_phase="final_startup_market_mark_refresh",
                    rendered=detail,
                    incident=record.incident,
                )
            continue
        if not isinstance(record, BinancePublicMarketEvent):
            continue
        if record.generation_identity != active_generation:
            continue

        observed_at = clock()
        if record.kind.value == "KLINE" and record.closed_kline is not None:
            fresh_klines = fresh_testnet_klines_for_runtime_ingress(
                (record,),
                committed_at=observed_at,
            )
            if not fresh_klines:
                continue
        elif (
            record.kind.value != "BBO"
            or record.best_bid_offer is None
            or record.symbol not in required_symbols
            or not (
                timedelta(0)
                <= _testnet_quote_age(record, observed_at)
                <= timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS)
            )
        ):
            continue

        receipt = _required(session.market_ingress, "market ingress").admit(
            record, committed_at=observed_at
        )
        if not getattr(receipt, "admitted", False) and not getattr(receipt, "duplicate", False):
            raise RuntimeError("fresh Testnet startup market mark was rejected by runtime ingress")
        if getattr(receipt, "admitted", False):
            _process_testnet_runtime_until_idle(session.runtime, clock=clock)
        _retain_testnet_live_market_evidence(session, record)

    _resolve_testnet_session_fill_consequences(session, clock=clock)


def _refresh_testnet_admission_readiness(
    session: TestnetApplicationStartupSession,
    *,
    clock: Callable[[], DomainTime],
    monotonic: Callable[[], float],
    deadline: float,
) -> None:
    """Re-observe startup evidence when durable confirmation consumed its slack."""
    from gridlab.runtime.testnet import TestnetStartRefusal

    now = clock()
    headroom = timedelta(milliseconds=500)
    quote_limit = timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS)
    strategy_limit = timedelta(seconds=_MAX_TESTNET_STRATEGY_INPUT_AGE_SECONDS)
    marks = (session.current_best_bid_event, *session.fee_reserve_best_bid_events)
    account_age = (
        now.value
        - _required(
            session.rest_overlap_evidence, "account overlap"
        ).account_state.received_time.value
    )
    strategy_age = now.value - session.latest_closed_klines[-1].received_time.value
    if (
        timedelta(0) <= account_age <= quote_limit - headroom
        and timedelta(0) <= strategy_age <= strategy_limit - headroom
        and all(
            mark is not None
            and timedelta(0) <= _testnet_quote_age(mark, now) <= quote_limit - headroom
            for mark in marks
        )
    ):
        return
    if monotonic() < deadline:
        _establish_testnet_final_readiness(
            session,
            clock=clock,
            monotonic=monotonic,
            deadline=deadline,
            quote_headroom=headroom,
        )
    if monotonic() >= deadline:
        raise TestnetStartRefusal(
            "START_PRECONDITION_FAILED",
            "original Testnet startup deadline expired before the final admission refresh",
            details={"failed_stage": "strategy_admission_refresh"},
        )


def _refresh_testnet_clock_if_due(
    session: TestnetApplicationStartupSession,
    *,
    clock: Callable[[], DomainTime],
) -> bool:
    discipline = session.clock_discipline
    if discipline is None or not (discipline.refresh_due or discipline.validation_retry_due):
        return False
    from gridlab.runtime.testnet_clock import TestnetClockUnavailable

    try:
        session.clock_evidence = _read_testnet_clock_evidence(
            discipline,
            session.rest_api,
            clock,
        )
    except TestnetClockUnavailable:
        # The clock itself has closed placement readiness and retained retry state.
        return True
    return True


class _ExtendedTestnetObservation:
    """Keep live readiness evidence current and record one bounded active run."""

    def __init__(
        self,
        session: TestnetApplicationStartupSession,
        monitor: TestnetActiveRunMonitor,
        *,
        clock: Callable[[], DomainTime],
    ) -> None:
        self.session = session
        self.monitor = monitor
        self.clock = clock
        self.overlap: Future | None = None
        self.klines: Future | None = None
        self.clock_read: Future | None = None
        self.next_overlap_at = 0.0
        self.next_klines_at = 0.0
        self.last_network_report: dict[str, object] = {}
        self.next_network_report = 0.0
        self.read_failures = 0
        self.eligible = 0
        self.refused = 0
        self.last_evaluated_bar: int | None = None
        self.last_transport_state: tuple[bool, bool] | None = None
        self.last_capture_ms: float | None = None
        self.processing_ms: float | None = None
        self.clock_refresh_ms: float | None = None
        self.account_and_kline_refresh_ms: float | None = None
        self.previous_dispatch_ms: float | None = None
        self.account_overlap_unreconciled = False
        self.kline_overlap_conflict: TestnetKlineOverlapConflict | None = None
        self.refresh_timing: dict[str, dict[str, float]] = {}
        self.critical_reason: str | None = None
        self.startup_verified: bool | None = None

    def _record_kline_overlap_conflict(self, error: TestnetKlineOverlapConflict) -> None:
        self.kline_overlap_conflict = error
        incident = self.session.observation_incidents.setdefault("kline_overlap", {"count": 0})
        count = int(incident["count"]) + 1
        incident["count"] = count
        incident["last_at"] = self.clock().identity_payload()
        incident["details"] = error.details
        self.monitor.write_kline_conflict(count, error.details)

    def _background_read(self, name: str, scheduled: float, read: Callable[[], object]) -> Future:
        timing = {"scheduled_monotonic": scheduled}
        self.refresh_timing[name] = timing

        def observe():
            timing["started_monotonic"] = time.monotonic()
            try:
                return read()
            finally:
                timing["completed_monotonic"] = time.monotonic()

        return _start_testnet_read_task(observe)

    def advance_observation_clock(self) -> None:
        """Renew the read-only clock without making the consumer wait on remote I/O."""
        from gridlab.runtime.testnet_clock import TestnetClockUnavailable

        discipline = self.session.clock_discipline
        if discipline is None:
            return
        now = time.monotonic()
        if self.clock_read is not None:
            if not self.clock_read.done():
                return
            completed, self.clock_read = self.clock_read, None
            self.refresh_timing["clock"]["consumed_monotonic"] = now
            try:
                self.session.clock_evidence = completed.result()
            except TestnetClockUnavailable:
                # The shared discipline publishes rejection and expiry itself.
                self.refresh_timing["clock"]["refused"] = True
        if discipline.refresh_due or discipline.validation_retry_due:
            self.clock_read = self._background_read(
                "clock",
                now,
                lambda: _read_testnet_clock_evidence(discipline, self.session.rest_api, self.clock),
            )

    def advance(self) -> None:
        """Only collect read-only REST facts off the single durable writer."""
        from gridlab.runtime.testnet_private_api import TestnetApiError
        from gridlab.runtime.testnet_transport import TestnetTransportError

        session = self.session
        now = time.monotonic()
        read_errors = (OSError, TestnetApiError, TestnetTransportError)
        if self.overlap is not None and self.overlap.done():
            pending, self.overlap = self.overlap, None
            self.refresh_timing["account"]["consumed_monotonic"] = now
            try:
                overlap = pending.result()
            except read_errors:
                self.read_failures += 1
            else:
                received = overlap.account_state.received_time.value
                previous = _required(
                    session.rest_overlap_evidence, "account overlap"
                ).account_state.received_time.value
                if received > previous and timedelta(
                    0
                ) <= self.clock().value - received <= timedelta(seconds=5):
                    try:
                        _refresh_testnet_active_account_overlap(
                            session,
                            clock=self.clock,
                            background_overlap=overlap,
                        )
                    except TestnetAccountOverlapUnreconciled:
                        if not session.order_disabled:
                            raise
                        self.account_overlap_unreconciled = True
                    else:
                        self.account_overlap_unreconciled = False
        if self.overlap is None and now >= self.next_overlap_at:
            self.next_overlap_at = now + 3.0
            self.overlap = self._background_read(
                "account", now, lambda: _read_testnet_active_account_overlap(session)
            )
        if self.klines is not None and self.klines.done():
            pending, self.klines = self.klines, None
            self.refresh_timing["kline"]["consumed_monotonic"] = now
            try:
                generation, events = pending.result()
            except TestnetKlineOverlapConflict as error:
                if not session.order_disabled or error.prior_event is None:
                    raise
                self._record_kline_overlap_conflict(error)
            except read_errors:
                self.read_failures += 1
            else:
                latest = session.latest_closed_klines[-1]
                if (
                    generation
                    == _required(
                        session.active_market_generation, "active market generation"
                    ).source_identity
                    and events[-1].source_sequence >= latest.source_sequence
                ):
                    if self.kline_overlap_conflict is not None:
                        try:
                            reconcile_testnet_kline_overlap(
                                previous_closed_klines=session.latest_closed_klines,
                                replacement_closed_klines=events,
                            )
                        except TestnetKlineOverlapConflict as error:
                            self._record_kline_overlap_conflict(error)
                            return
                    _admit_refreshed_testnet_klines(session, events, clock=self.clock)
                    self.kline_overlap_conflict = None
        if self.klines is None and now >= self.next_klines_at and not session.market_gap_open:
            self.next_klines_at = now + 10.0
            generation = session.active_market_generation
            prior = session.latest_closed_klines
            if self.kline_overlap_conflict is not None:
                anchor = self.kline_overlap_conflict.prior_event
                assert anchor is not None
                prior = (anchor,)

            def read_klines():
                active = _required(generation, "active market generation")
                return active.source_identity, _reobserve_testnet_kline_window(
                    config=session.config,
                    rest_api=session.rest_api,
                    generation_identity=active.source_identity,
                    previous=prior,
                    clock=self.clock,
                )

            if generation is not None and prior:
                self.klines = self._background_read("kline", now, read_klines)

    def capture(self, *, final: bool = False, force: bool = False) -> bool:
        """Measurement failures never change trading or STOP decisions."""
        state = (self.session.market_gap_open, self.session.private_gap_open.is_set())
        transition = self.last_transport_state is not None and state != self.last_transport_state
        if not (final or force or transition or self.monitor.due):
            return False
        self.last_transport_state = state
        capture_started = time.monotonic()
        evidence_observed_monotonic = self.monitor.evidence_observation_time()
        try:
            reasons, details = self._facts()
            unknown_gates = details["unknown_gates"]
            hold = details["evidence_hold_seconds"]
            if not isinstance(unknown_gates, list) or not isinstance(hold, (float, int)):
                raise TypeError("invalid Testnet readiness sample")
            unknown = tuple(unknown_gates)
            lifetime = float(hold)
        except Exception as error:
            self.monitor.monitor_error = type(error).__name__
            reasons = tuple(
                name
                for open_gap, name in zip(
                    state, ("public_market_gap", "private_stream_gap"), strict=True
                )
                if open_gap
            )
            unknown = ("monitor_sample_failed",)
            lifetime = 1.25
            details = {"sqlite_path": str(self.session.config.database_path)}
        try:
            self.monitor.observe(
                reasons,
                details,
                final=final,
                unknown_reasons=unknown,
                valid_for_seconds=lifetime,
                evidence_observed_monotonic=evidence_observed_monotonic,
                transition=force or transition,
            )
        except Exception as error:
            # A snapshot assembly or write failure must reach the runner's
            # monitor-failure interlock without interrupting standard STOP.
            self.monitor.monitor_error = type(error).__name__
        self.last_capture_ms = (time.monotonic() - capture_started) * 1000
        if self.startup_verified is None:
            self.startup_verified = not unknown and self.monitor.monitor_error is None
        stop_reason = details.get("durable_stop_reason")
        assert stop_reason is None or isinstance(stop_reason, str)
        self.critical_reason = (
            "unresolved_financial_facts"
            if details.get("unresolved_financial_facts")
            else "allocation_accounting_inconsistent"
            if "allocation_accounting_inconsistent" in reasons
            else stop_reason
        )
        return True

    def _facts(self) -> tuple[tuple[str, ...], dict[str, object]]:
        from gridlab.accounting.allocation import Account
        from gridlab.runtime.testnet import TestnetStartRefusal, managed_client_order_id

        session = self.session
        runtime = session.runtime
        now = self.clock()
        reasons = []
        unknown = []
        evidence_lifetime = {"monitor_cadence": 1.25}
        generation = session.active_market_generation
        latest = session.current_best_bid_event
        quote_age = _testnet_quote_age(latest, now).total_seconds() if latest is not None else None
        quote_ready = (
            latest is not None
            and quote_age is not None
            and 0 <= quote_age <= _MAX_TESTNET_BBO_AGE_SECONDS
            and generation is not None
            and latest.generation_identity == generation.source_identity
        )
        if latest is None or generation is None:
            unknown.append("current_bbo_missing")
        elif not quote_ready:
            reasons.append("current_bbo_unavailable")
        else:
            assert quote_age is not None
            evidence_lifetime["quote"] = _MAX_TESTNET_BBO_AGE_SECONDS - quote_age
        if session.market_gap_open:
            reasons.append("public_market_gap")
        if session.private_gap_open.is_set():
            reasons.append("private_stream_gap")
        bar = session.latest_closed_klines[-1] if session.latest_closed_klines else None
        bar_age = (now.value - bar.received_time.value).total_seconds() if bar else None
        close_age = (
            (now.value - bar.canonical_event.event_time.value).total_seconds()
            if bar is not None and bar.canonical_event is not None
            else None
        )
        kline_ready = (
            self.kline_overlap_conflict is None
            and generation is not None
            and bar is not None
            and bar.generation_identity == generation.source_identity
            and bar_age is not None
            and 0 <= bar_age <= _MAX_TESTNET_STRATEGY_INPUT_AGE_SECONDS
            and close_age is not None
            and 0 <= close_age <= testnet_ingress_capacity_policy().max_freshness.total_seconds()
        )
        if self.kline_overlap_conflict is not None:
            reasons.append("closed_kline_overlap_conflict")
        elif bar is None or bar.canonical_event is None or generation is None:
            unknown.append("closed_kline_missing")
        elif not kline_ready:
            reasons.append("closed_kline_evidence_stale")
        else:
            assert bar_age is not None and close_age is not None
            evidence_lifetime["kline_observation"] = (
                _MAX_TESTNET_STRATEGY_INPUT_AGE_SECONDS - bar_age
            )
            evidence_lifetime["kline_close"] = (
                testnet_ingress_capacity_policy().max_freshness.total_seconds() - close_age
            )
        if kline_ready and bar is not None and bar.source_sequence != self.last_evaluated_bar:
            self.last_evaluated_bar = bar.source_sequence
            try:
                session.require_strategy_still_eligible(at=now)
            except TestnetStartRefusal:
                self.refused += 1
            else:
                self.eligible += 1
        account = runtime.testnet_account_reconciliation_status(at=now)
        if self.account_overlap_unreconciled:
            reasons.append("account_overlap_unreconciled")
        account_age = (
            (now.value - account.observed_at.value).total_seconds() if account.observed_at else None
        )
        if account.snapshot_identity is None or account_age is None:
            unknown.append(account.reason or "account_evidence_missing")
        elif not account.ready:
            reasons.append(account.reason or "account_evidence_unavailable")
        else:
            evidence_lifetime["account"] = _MAX_TESTNET_BBO_AGE_SECONDS - account_age
        clock_report = (
            session.clock_discipline.report() if session.clock_discipline is not None else {}
        )
        clock_read_timing = self.refresh_timing.get("clock", {})
        worker_begin = clock_read_timing.get("started_monotonic")
        worker_end = clock_read_timing.get("completed_monotonic")
        if not clock_report.get("calibration_evidence_id") or not clock_report.get(
            "validation_evidence_id"
        ):
            unknown.append(str(clock_report.get("reason") or "clock_evidence_unavailable"))
        elif clock_report.get("placement_ready") is not True:
            reasons.append(str(clock_report.get("reason") or "clock_evidence_unavailable"))
        else:
            max_age = float(clock_report["maximum_sample_age_seconds"])
            evidence_lifetime["clock_calibration"] = max_age - float(
                clock_report["sample_age_seconds"]
            )
            evidence_lifetime["clock_validation"] = max_age - float(
                clock_report["validation_age_seconds"]
            )

        elapsed = self.monitor.elapsed_seconds
        if session.active_trace is not None and elapsed >= self.next_network_report:
            trace = session.active_trace.report()
            market = trace["market"]
            if not isinstance(market, Mapping):
                raise TypeError("Testnet trace requires a market report")
            self.last_network_report = {
                "safe_get_by_endpoint": trace["safe_get_by_endpoint"],
                "market": {
                    name: market[name]
                    for name in (
                        "continuity_events",
                        "frames_by_stream",
                        "interarrival_by_stream",
                        "queue_peaks",
                        "rest_bbo_results",
                        "selected_bbo_observations_by_source",
                        "residence",
                    )
                },
            }
            self.next_network_report = (int(elapsed // 300) + 1) * 300

        allocation = runtime.allocation_projection()
        context = runtime.testnet_context
        budget = _testnet_stop_budget_snapshot(runtime)
        if budget.stop_reason:
            reasons.append("durable_runtime_stop")
        allocated_quote = allocation.balance(context.quote_asset, Account.AVAILABLE)
        reserved_quote = allocation.balance(context.quote_asset, Account.RESERVED)
        held_base = sum(
            (
                allocation.balance(context.base_asset, account_name)
                for account_name in (
                    Account.AVAILABLE,
                    Account.INVENTORY,
                    Account.RETAINED,
                    Account.RESERVED,
                )
            ),
            Decimal(0),
        )
        marked = allocated_quote + reserved_quote
        if held_base and quote_ready:
            assert latest is not None and latest.best_bid_offer is not None
            marked += held_base * Decimal(latest.best_bid_offer.bid_price)
        fees = {}
        for fill in allocation.fills:
            fees[fill.fee_asset] = format(allocation.fee_paid(fill.fee_asset), "f")
        realized = sum(
            (cycle.realized_quote_result for cycle in allocation.completed_cycles), Decimal(0)
        )
        placements = tuple(
            state
            for state in runtime.command_states()
            if state.intent.command_kind.value != "CANCEL_MANAGED_ORDER"
        )
        unresolved_financial_facts = len(runtime.testnet_unresolved_financial_facts())
        duplicate_fills = len(allocation.fills) - len({fill.fill_id for fill in allocation.fills})
        pending_bindings = sum(
            runtime.testnet_order_reconciliation_required(managed_client_order_id(state.intent))
            for state in placements
            if state.venue_order_id is not None
        )
        if unresolved_financial_facts:
            reasons.append("unresolved_financial_facts")
        if pending_bindings:
            reasons.append("managed_order_reconciliation_pending")
        if duplicate_fills or not allocation.last_invariants.passed:
            reasons.append("allocation_accounting_inconsistent")
        executions = {}
        for side in ("BUY", "SELL"):
            fills = tuple(fill for fill in allocation.fills if fill.side == side)
            base_quantity = sum((fill.base_quantity for fill in fills), Decimal(0))
            quote_quantity = sum((fill.quote_quantity for fill in fills), Decimal(0))
            executions[side] = {
                "orders_with_dispatch_attempts": sum(
                    state.intent.side == side and state.dispatch_attempts > 0
                    for state in placements
                ),
                "trade_count": len(fills),
                "partial_trade_count": sum(
                    fill.order_state.value == "PARTIALLY_FILLED" for fill in fills
                ),
                "base_quantity": format(base_quantity, "f"),
                "quote_quantity": format(quote_quantity, "f"),
                "average_execution_price": format(quote_quantity / base_quantity, "f")
                if base_quantity
                else None,
            }
        bbo = latest.best_bid_offer if quote_ready and latest is not None else None
        quote_bid = Decimal(bbo.bid_price) if bbo else None
        quote_ask = Decimal(bbo.ask_price) if bbo else None
        working = []
        order_status = {order.order_id: order.state.value for order in allocation.managed_orders}
        for state in placements:
            status = order_status.get(state.intent.managed_order_id)
            if (
                status not in {"ACTIVE", "PARTIALLY_FILLED", "CANCELLATION_PENDING"}
                or state.venue_order_id is None
            ):
                continue
            limit = state.intent.price
            reference = quote_bid if state.intent.side == "BUY" else quote_ask
            working.append(
                {
                    "venue_order_id": state.venue_order_id,
                    "status": status,
                    "side": state.intent.side,
                    "limit_price": str(limit.decimal) if limit else None,
                    "distance_from_same_side_bbo_bps": (
                        float((reference - limit.decimal) * 10000 / limit.decimal)
                        if reference is not None and limit is not None
                        else None
                    ),
                }
            )
        details = {
            "sqlite_path": str(session.config.database_path),
            "decision_at_utc": now.value.isoformat(),
            "unknown_gates": unknown,
            "evidence_hold_seconds": max(0.0, min(evidence_lifetime.values()))
            if not reasons
            else 1.25,
            "source_evidence_hold_seconds": evidence_lifetime,
            "active_market_generation": generation.source_identity
            if generation is not None
            else None,
            "active_depth_snapshot_count": session.active_depth_snapshot_count,
            "latest_active_depth_snapshot": session.latest_active_depth_snapshot,
            "unsupported_active_market_record": session.unsupported_active_market_record,
            "observation_incidents": session.observation_incidents,
            "private_frames_processed": session.private_frames_processed,
            "quote_identity": _testnet_quote_identity(latest) if latest is not None else None,
            "quote_source": latest.stream_name if latest is not None else None,
            "quote_received_at_utc": latest.received_time.value.isoformat()
            if latest is not None
            else None,
            "current_bid": str(quote_bid) if quote_bid is not None else None,
            "current_ask": str(quote_ask) if quote_ask is not None else None,
            "working_orders": working,
            "closed_kline_identity": bar.source_event_key if bar is not None else None,
            "closed_kline_generation": bar.generation_identity if bar is not None else None,
            "closed_kline_received_at_utc": bar.received_time.value.isoformat()
            if bar is not None
            else None,
            "account_evidence_identity": account.snapshot_identity,
            "account_received_at_utc": account.observed_at.value.isoformat()
            if account.observed_at
            else None,
            "account_age_seconds": account_age,
            "public_transport_gap": session.market_gap_open,
            "private_transport_gap": session.private_gap_open.is_set(),
            "refresh_monotonic": {
                name: dict(timing) for name, timing in self.refresh_timing.items()
            },
            "previous_monitor_capture_ms": self.last_capture_ms,
            "runtime_processing_ms": self.processing_ms,
            "clock_refresh_ms": self.clock_refresh_ms,
            "clock_worker_last_ms": (
                (worker_end - worker_begin) * 1000
                if worker_begin is not None and worker_end is not None
                else None
            ),
            "clock_worker_pending": self.clock_read is not None and not self.clock_read.done(),
            "account_and_kline_refresh_ms": self.account_and_kline_refresh_ms,
            "previous_dispatch_ms": self.previous_dispatch_ms,
            "allocation_processing_position": allocation.processing_position,
            "clock_evidence_ids": {
                field: clock_report.get(field)
                for field in ("calibration_evidence_id", "validation_evidence_id")
            },
            "quote_age_seconds": quote_age,
            "latest_closed_kline_age_seconds": close_age,
            "strategy_input_age_seconds": bar_age,
            "clock": clock_report,
            "clock_residual_ms": float(clock_report["corrected_residual_ms"])
            if clock_report.get("corrected_residual_ms") is not None
            else None,
            "clock_validation_rtt_ms": float(clock_report["validation_round_trip_ms"])
            if clock_report.get("validation_round_trip_ms") is not None
            else None,
            "clock_validation_uncertainty_ms": float(clock_report["validation_uncertainty_ms"])
            if clock_report.get("validation_uncertainty_ms") is not None
            else None,
            "network": self.last_network_report,
            "background_read_failures": self.read_failures,
            "strategy": {
                "startup_and_active_checks": session.strategy_checks,
                "eligible_active_checks": self.eligible,
                "refused_active_checks": self.refused,
                "latest_state": session.latest_strategy_state,
                "latest_reason": session.latest_strategy_reason,
            },
            "placement_intents": budget.placement_intents,
            "open_managed_orders": budget.open_managed_orders,
            "unresolved_financial_facts": unresolved_financial_facts,
            "pending_bindings": pending_bindings,
            "duplicate_fill_count": duplicate_fills,
            "executions_by_side": executions,
            "durable_stop_reason": budget.stop_reason,
            "allocation": {
                "available_quote": format(allocated_quote, "f"),
                "reserved_quote": format(reserved_quote, "f"),
                "base_holdings": format(held_base, "f"),
                "base_inventory": format(
                    allocation.balance(context.base_asset, Account.INVENTORY), "f"
                ),
                "execution_count": len(allocation.fills),
                "completed_grid_cycles": len(allocation.completed_cycles),
                "commissions": fees,
                "diagnostic_realized_cycle_quote": format(realized, "f"),
                "accounting_invariants_pass": allocation.last_invariants.passed,
            },
            "marked_equity_quote": float(marked) if not held_base or quote_ready else None,
        }
        return tuple(reasons), details

    def first_hour_checkpoint(self) -> dict[str, object]:
        score = self.monitor.qualification_at(3600)
        failed, facts = self._facts()
        issues = []
        if score["unknown_seconds"]:
            issues.append("readiness_evidence_incomplete")
        elif score["passes_99_percent"] is not True:
            issues.append("technical_readiness_below_99_percent")
        if failed or facts["unknown_gates"]:
            issues.append("current_safety_evidence_not_ready")
        allocation = facts["allocation"]
        if not isinstance(allocation, Mapping) or not allocation["accounting_invariants_pass"]:
            issues.append("accounting_invariant_failed")
        if self.monitor.monitor_error:
            issues.append("monitor_error")
        database = self.session.config.database_path
        storage = {}
        try:
            active_bytes = database.stat().st_size
            wal = database.with_name(f"{database.name}-wal")
            if wal.exists():
                active_bytes += wal.stat().st_size
            # Budget the measured first-hour database footprint for each
            # remaining hour in addition to the existing disk safety margin.
            required_free = (
                5 * active_bytes + testnet_ingress_capacity_policy().min_disk_headroom_bytes
            )
            free_bytes = shutil.disk_usage(database.parent).free
            storage = {
                "active_bytes": active_bytes,
                "estimated_required_free_bytes": required_free,
                "actual_free_bytes": free_bytes,
            }
            if free_bytes < required_free:
                issues.append("insufficient_estimated_endurance_disk_headroom")
        except OSError:
            issues.append("resource_evidence_unavailable")
        report = {
            "readiness": score,
            "current_failed_gates": list(failed),
            "current_unknown_gates": facts["unknown_gates"],
            "failed_checks": issues,
            "storage": storage,
        }
        if not self.monitor.write_first_hour_checkpoint(report):
            issues.append("checkpoint_evidence_write_failed")
        return report


def run_testnet_active_session(
    session: TestnetApplicationStartupSession,
    adapter: BinanceTestnetAdapter | None,
    *,
    action: str,
    operator_id: str,
    clock: Callable[[], DomainTime] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    stop_requested: Callable[[], bool] = lambda: False,
    stop_command_applied: bool = False,
    checkpoint_after_first_reconciled_order: bool = False,
    monitor_evidence_file: Path | None = None,
    observe_seconds: int | None = None,
) -> dict[str, object]:
    """Consume only runtime-durable Testnet commands for the bounded session."""
    from gridlab.runtime.binance_public import (
        BinanceConnectorIncident,
        BinanceDepthSnapshotRecord,
        BinanceGenerationClosed,
        BinanceGenerationStarted,
        BinancePublicMarketEvent,
    )

    if not isinstance(session, TestnetApplicationStartupSession):
        raise TypeError("Testnet session runner requires retained startup resources")
    if action not in {"start", "restart", "stop", "observe"}:
        raise ValueError("Testnet active session supports start, restart, stop, or observe")
    observing = action == "observe"
    if observing != session.order_disabled or (
        observing
        and (
            adapter is not None
            or observe_seconds is None
            or not 1 <= observe_seconds <= 21600
            or monitor_evidence_file is None
            or stop_command_applied
            or session.config.mode is not TestnetMode.STRATEGY
        )
    ):
        raise ValueError(
            "Testnet observation requires a guarded strategy session, no adapter and a bounded monitor window"
        )
    if checkpoint_after_first_reconciled_order and (
        action != "start" or session.config.mode is not TestnetMode.STRATEGY
    ):
        raise ValueError("Testnet restart checkpoint requires initial strategy START")
    wall_clock = _session_testnet_clock(session, clock)
    if action != "stop":
        budget = session.runtime.testnet_budget_snapshot()
        if observing:
            if (
                budget.active_since is not None
                or budget.placement_intents
                or budget.open_managed_orders
                or session.runtime.command_states()
            ):
                raise RuntimeError("Testnet observation requires an unarmed, empty run")
            observation_started = wall_clock()
        elif budget.active_since is None:
            raise RuntimeError("Testnet active clock has no durable confirmed START boundary")
        if session.private_frame_pump is None:
            session.private_frame_pump = _PrivateTestnetFramePump(session)

    def retain_incident(source: str, reason: str) -> None:
        incident = session.observation_incidents.setdefault(source, {"count": 0})
        incident["count"] = int(incident["count"]) + 1
        incident["last_reason"] = reason
        incident["last_at"] = wall_clock().identity_payload()

    def consume_public_record(record: object) -> bool:
        if isinstance(record, BinanceDepthSnapshotRecord):
            # The connector owns the depth bridge. Its snapshot marker can
            # reach the runner after START and is not an executable quote.
            session.active_depth_snapshot_count += 1
            session.latest_active_depth_snapshot = {
                "generation_identity": record.generation_identity,
                "symbol": record.snapshot.symbol,
                "last_update_id": record.snapshot.last_update_id,
                "bridge_status": record.bridge_status.value,
                "snapshot_received_at": record.snapshot.received_time.identity_payload(),
                "consumed_at": wall_clock().identity_payload(),
                "source_payload_sha256": record.snapshot.source_payload_sha256,
            }
            return True
        if isinstance(record, BinanceGenerationClosed):
            closed_at = record.generation.ended_at or wall_clock()
            session.runtime.close_testnet_market_generation(
                record.generation.source_identity,
                closed_at=closed_at,
                reason=record.generation.closure_reason
                or "testnet_public_market_generation_closed",
            )
            session.market_gap_open = True
            return True
        if isinstance(record, BinanceGenerationStarted):
            if (
                session.market_ingress is not None
                and session.market_ingress.generation is not None
                and record.generation.source_identity
                == session.market_ingress.generation.source_identity
            ):
                return False
            _rebind_testnet_market_generation(session, record, clock=wall_clock)
            return True
        if isinstance(record, BinanceConnectorIncident):
            if record.fatal:
                detail = _testnet_market_incident_detail(
                    record.incident,
                    application_phase="active_session_market_stream",
                )
                if observing:
                    session.market_gap_open = True
                    retain_incident("public_connector", detail)
                    return True
                raise RuntimeError(
                    f"Testnet public market connector reported a fatal incident ({detail})"
                )
            return False
        if isinstance(record, BinancePublicMarketEvent):
            if (
                record.symbol not in session.config.required_bbo_symbols
                and record.kind.value != "KLINE"
            ):
                raise RuntimeError("Testnet public market stream emitted an unconfigured symbol")
            if record.kind.value == "KLINE" and record.symbol != session.config.symbol:
                raise RuntimeError("Testnet strategy stream emitted a Kline for another symbol")
            if record.kind.value not in {"KLINE", "BBO"}:
                return False
            if record.kind.value == "BBO":
                age = _testnet_quote_age(record, wall_clock())
                if age < timedelta(0) or age > timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS):
                    return False
            receipt = _required(session.market_ingress, "market ingress").admit(
                record, committed_at=wall_clock()
            )
            if not getattr(receipt, "admitted", False) and not getattr(receipt, "duplicate", False):
                raise RuntimeError("Testnet public market observation was rejected")
            _process_testnet_runtime_until_idle(session.runtime, clock=wall_clock)
            _retain_testnet_live_market_evidence(session, record)
            if record.kind.value == "BBO":
                session.market_reconciled_symbols.add(record.symbol)
                if session.config.required_bbo_symbols.issubset(session.market_reconciled_symbols):
                    session.market_gap_open = False
            _resolve_testnet_session_fill_consequences(
                session,
                clock=wall_clock,
            )
            return True
        record_type = type(record).__name__
        session.unsupported_active_market_record = {
            "record_type": record_type,
            "consumed_at": wall_clock().identity_payload(),
        }
        raise RuntimeError(
            f"Testnet public market pump emitted an unrecognized record ({record_type})"
        )

    def apply_stop_and_drain() -> None:
        if observing:
            return
        if not stop_command_applied:
            TestnetApplicationControl(config=session.config, clock=wall_clock).invoke(
                session.runtime,
                action="stop",
                operator_id=operator_id,
                confirmed=True,
            )
        _dispatch_testnet_outbox_until_idle(
            session,
            _required(adapter, "dispatch adapter"),
            clock=wall_clock,
            cancel_only=True,
        )

    stop_reason = "operator_stop" if action == "stop" else "active_window_expired"
    observer: _ExtendedTestnetObservation | None = None
    first_hour_checkpoint: dict[str, object] | None = None
    public_pump_available = True
    private_pump_available = True
    try:
        if action != "stop":
            active_since = observation_started if observing else budget.active_since
            active_seconds = (
                observe_seconds if observing else budget.effective_limits.active_duration_seconds
            )
            assert active_since is not None and active_seconds is not None
            require_endurance_checkpoint = not observing and active_seconds == 21600
            if require_endurance_checkpoint and monitor_evidence_file is None:
                raise RuntimeError("six-hour Testnet strategy requires active monitor evidence")
            active_deadline = active_since.value + timedelta(seconds=active_seconds)
            initial_remaining = max(0.0, (active_deadline - wall_clock().value).total_seconds())
            monotonic_deadline = monotonic() + initial_remaining

            def remaining_window() -> float:
                if observing:
                    assert observer is not None
                    return active_seconds - observer.monitor.elapsed_seconds
                return min(
                    (active_deadline - wall_clock().value).total_seconds(),
                    monotonic_deadline - monotonic(),
                )

            if monitor_evidence_file is not None:
                source_revision = os.environ.get("GRIDLAB_TESTNET_SOURCE_REVISION", "")
                observer = _ExtendedTestnetObservation(
                    session,
                    TestnetActiveRunMonitor(
                        monitor_evidence_file,
                        active_seconds,
                        monotonic,
                        elapsed_before_monitor=(
                            0.0 if observing else max(0.0, active_seconds - initial_remaining)
                        ),
                        initial_failed_reasons=(
                            ("awaiting_initial_monitored_dispatch",)
                            if require_endurance_checkpoint and action == "start"
                            else ()
                        ),
                        hourly_summaries=observing,
                        start_on_first_sample=observing,
                        provenance={
                            "session_identity": getattr(session.seed, "run_id", None),
                            "active_since_utc": active_since.value.isoformat(),
                            "order_disabled": observing,
                            "declared_source_revision": source_revision
                            if re.fullmatch(r"[a-f0-9]{40}", source_revision)
                            else None,
                            "application_source_sha256": _TESTNET_APPLICATION_SOURCE_SHA256,
                            "configuration": _public_configuration_report(session.config),
                            "clock_policy": TESTNET_CLOCK_POLICY.report(),
                        },
                    ),
                    clock=wall_clock,
                )
            while remaining_window() > 0:
                if stop_requested():
                    stop_reason = "operator_interrupt"
                    break
                did_work = False
                processing_started = monotonic()
                try:
                    public_record = (
                        session.market_pump.poll(timeout_seconds=0)
                        if session.market_pump is not None and public_pump_available
                        else None
                    )
                except TestnetMarketPumpUnavailable as failure:
                    if not observing:
                        raise
                    public_pump_available = False
                    session.market_gap_open = True
                    retain_incident("public_pump", type(failure.__cause__).__name__)
                    public_record = None
                if public_record is not None:
                    did_work = consume_public_record(public_record) or did_work
                try:
                    private_frame = (
                        _required(session.private_frame_pump, "private frame pump").poll(
                            timeout_seconds=0
                        )
                        if private_pump_available
                        else None
                    )
                except TestnetPrivatePumpUnavailable as failure:
                    if not observing:
                        raise
                    private_pump_available = False
                    session.private_gap_open.set()
                    retain_incident("private_pump", type(failure.__cause__).__name__)
                    private_frame = None
                if private_frame is not None:
                    session.private_frames_processed += 1
                    did_work = (
                        _admit_testnet_private_frame(
                            session,
                            private_frame,
                            clock=wall_clock,
                        )
                        or did_work
                    )
                _process_testnet_runtime_until_idle(session.runtime, clock=wall_clock)
                clock_refresh_started = monotonic()
                if observer is not None:
                    observer.processing_ms = (clock_refresh_started - processing_started) * 1000
                if observing:
                    assert observer is not None
                    observer.advance_observation_clock()
                else:
                    _refresh_testnet_clock_if_due(session, clock=wall_clock)
                if observer is not None:
                    refresh_started = monotonic()
                    observer.clock_refresh_ms = (refresh_started - clock_refresh_started) * 1000
                    observer.advance()
                    observer.account_and_kline_refresh_ms = (monotonic() - refresh_started) * 1000
                    checkpoint_due = (
                        (require_endurance_checkpoint or observing)
                        and first_hour_checkpoint is None
                        and observer.monitor.elapsed_seconds >= 3600
                    )
                    sampled = observer.capture(force=checkpoint_due)
                    if require_endurance_checkpoint and observer.monitor.monitor_error is not None:
                        stop_reason = "critical_monitor_failure"
                        break
                    if require_endurance_checkpoint and observer.startup_verified is False:
                        stop_reason = "monitor_startup_evidence_incomplete"
                        break
                    if checkpoint_due:
                        first_hour_checkpoint = observer.first_hour_checkpoint()
                        if require_endurance_checkpoint and first_hour_checkpoint["failed_checks"]:
                            stop_reason = "first_hour_qualification_failed"
                            break
                    if (
                        require_endurance_checkpoint
                        and sampled
                        and observer.critical_reason is not None
                    ):
                        stop_reason = observer.critical_reason
                        break
                if remaining_window() <= 0:
                    break
                if not observing and (
                    observer is None
                    or (
                        timedelta(0)
                        <= wall_clock().value
                        - _required(
                            session.rest_overlap_evidence, "account overlap"
                        ).account_state.received_time.value
                        <= timedelta(seconds=5)
                    )
                ):
                    dispatch_started = monotonic()
                    _dispatch_testnet_outbox_until_idle(
                        session, _required(adapter, "dispatch adapter"), clock=wall_clock
                    )
                    if observer is not None:
                        observer.previous_dispatch_ms = (monotonic() - dispatch_started) * 1000
                if stop_requested():
                    stop_reason = "operator_interrupt"
                    break
                if checkpoint_after_first_reconciled_order:
                    checkpoint = _testnet_restart_checkpoint(session, clock=wall_clock)
                    if checkpoint is not None:
                        if observer is not None:
                            observer.capture(final=True)
                        return checkpoint
                if not did_work:
                    remaining = remaining_window()
                    if remaining > 0:
                        sleep(min(0.1, remaining))
            else:
                stop_reason = "active_window_expired"
        if observer is not None:
            observer.capture(final=True)
            if (
                observing
                and first_hour_checkpoint is None
                and observer.monitor.elapsed_seconds >= 3600
            ):
                first_hour_checkpoint = observer.first_hour_checkpoint()
        apply_stop_and_drain()
    except KeyboardInterrupt:
        stop_reason = "operator_interrupt"
        if observer is not None:
            observer.capture(final=True)
        apply_stop_and_drain()
    except Exception:
        stop_reason = "session_failure"
        if observer is not None:
            observer.capture(final=True)
        if not stop_command_applied:
            try:
                apply_stop_and_drain()
            except Exception:
                pass
        raise

    if observing:
        assert observer is not None
        assert observe_seconds is not None
        assert session.seed is not None and session.seed.active_epoch is not None
        budget = session.runtime.testnet_budget_snapshot()
        return {
            "schema_version": "testnet-order-disabled-endurance/v1",
            "environment": "testnet",
            "order_authority": False,
            "observation_end_reason": stop_reason,
            "started_at_utc": observation_started.identity_payload(),
            "expected_seconds": observe_seconds,
            "elapsed_seconds": observer.monitor.elapsed_seconds,
            "monitor_error": observer.monitor.monitor_error,
            "readiness": observer.monitor.qualification_at(observe_seconds),
            "incidents": session.observation_incidents,
            "private_frames_processed": session.private_frames_processed,
            "placement_intents": budget.placement_intents,
            "open_managed_orders": budget.open_managed_orders,
            "durable_command_count": len(session.runtime.command_states()),
            "run_id": session.seed.run_id,
            "configuration_id": session.seed.active_epoch.configuration.configuration_id,
            "clock": session.clock_discipline.report()
            if session.clock_discipline is not None
            else None,
            "first_hour_checkpoint": first_hour_checkpoint,
        }

    try:
        session.runtime = reopen_testnet_application(
            session.config,
            credential=session.credential,
            rest_api=session.rest_api,
            clock=wall_clock,
        )
        first_overlap_complete = True
    except Exception:
        first_overlap_complete = False
    if first_overlap_complete:
        _dispatch_testnet_outbox_until_idle(
            session,
            _required(adapter, "dispatch adapter"),
            clock=wall_clock,
            cancel_only=True,
        )
        try:
            session.runtime = reopen_testnet_application(
                session.config,
                credential=session.credential,
                rest_api=session.rest_api,
                clock=wall_clock,
            )
            from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime

            budget = _testnet_stop_budget_snapshot(session.runtime)
            unresolved = SQLiteModeIsolatedRuntime.load_testnet_recovery_targets(
                session.config.database_path.expanduser()
            )
            unmanaged = tuple(session.runtime.testnet_unmanaged_balance_deltas())
            unmanaged_changes = tuple(
                delta
                for delta in unmanaged
                if delta.free_change.decimal != 0 or delta.locked_change.decimal != 0
            )
            reconcile_run = getattr(
                session.runtime,
                "testnet_recovery_status",
                None,
            )
            if not callable(reconcile_run):
                raise RuntimeError(
                    "Testnet runtime does not expose typed managed-order recovery status"
                )
            recovery_status = reconcile_run(at=wall_clock())
            account_status = getattr(recovery_status, "account_reconciliation", None)
            if account_status is None:
                raise RuntimeError(
                    "Testnet recovery status omitted account reconciliation evidence"
                )
            account_observed_at = getattr(account_status, "observed_at", None)
            account_snapshot_identity = getattr(
                account_status,
                "snapshot_identity",
                None,
            )
            account_status_at = wall_clock()
            account_age = (
                account_status_at.value - account_observed_at.value
                if isinstance(account_observed_at, DomainTime)
                else None
            )
            account_ready = (
                getattr(account_status, "ready", False) is True
                and getattr(account_status, "reason", None) is None
                and isinstance(account_snapshot_identity, str)
                and account_snapshot_identity.startswith("sha256:")
                and account_age is not None
                and timedelta(0) <= account_age <= timedelta(seconds=5)
            )
            reconciliation = {
                "complete": (
                    budget.open_managed_orders == 0
                    and not unresolved
                    and not unmanaged_changes
                    and account_ready
                    and getattr(recovery_status, "ready", False) is True
                    and getattr(recovery_status, "open_managed_orders", None) == 0
                    and not getattr(recovery_status, "unresolved_command_ids", ("missing",))
                ),
                "source": "authenticated-testnet-rest-overlap",
                "rest_overlap_complete": True,
                "open_managed_orders": budget.open_managed_orders,
                "unresolved_order_bindings": len(unresolved),
                "unresolved_commands": len(getattr(recovery_status, "unresolved_command_ids", ())),
                "unmanaged_balance_assets_examined": len(unmanaged),
                "unmanaged_balance_deltas": len(unmanaged_changes),
                "account_reconciliation": {
                    "ready": account_ready,
                    "reason": getattr(account_status, "reason", None),
                    "snapshot_identity": account_snapshot_identity,
                    "observed_at": (
                        account_observed_at.identity_payload()
                        if isinstance(account_observed_at, DomainTime)
                        else None
                    ),
                },
            }
        except Exception:
            reconciliation = {
                "complete": False,
                "source": "authenticated-testnet-rest-overlap",
                "rest_overlap_complete": False,
            }
    else:
        reconciliation = {
            "complete": False,
            "source": "authenticated-testnet-rest-overlap",
            "rest_overlap_complete": False,
        }
    report = testnet_application_evidence_report(
        session.config,
        session.runtime,
        lifecycle_action="active-session-stopped",
    )
    report["stop_reason"] = stop_reason
    report["stop_reconciliation"] = reconciliation
    if observer is not None:
        report["monitor_evidence"] = {
            "path": str(observer.monitor.path),
            "elapsed_seconds": observer.monitor.elapsed_seconds,
            "error": observer.monitor.monitor_error,
        }
    if first_hour_checkpoint is not None:
        report["first_hour_checkpoint"] = first_hour_checkpoint
    if action == "restart":
        report["restart_recovered"] = True
    if session.clock_discipline is not None:
        report["clock_sync"] = session.clock_discipline.report()
    return report


def _testnet_restart_checkpoint(
    session: TestnetApplicationStartupSession, *, clock: Callable[[], DomainTime]
) -> dict[str, object] | None:
    """Exit after authenticated durable placement so explicit continuation can reopen."""
    runtime = session.runtime
    at = clock()
    budget = _testnet_stop_budget_snapshot(runtime)
    if budget.active_since is None or budget.stop_reason is not None:
        return None
    remaining = (
        budget.active_since.value
        + timedelta(seconds=budget.effective_limits.active_duration_seconds)
        - at.value
    )
    order_ids = runtime.testnet_bound_venue_order_ids
    if (
        remaining <= timedelta(0)
        or not order_ids
        or any(not item.isascii() or not item.isdecimal() for item in order_ids)
        or runtime.pending_ingress()
    ):
        return None
    status = runtime.testnet_recovery_status(at=at)
    if (
        not status.account_reconciliation.ready
        or status.unresolved_command_ids
        or any(
            state.lifecycle.value in {"DISPATCH_READY", "DISPATCHING"}
            for state in runtime.command_states()
        )
    ):
        return None
    report = testnet_application_evidence_report(
        session.config,
        runtime,
        lifecycle_action="controlled-restart-checkpoint",
    )
    report["checkpoint"] = {
        "venue_order_ids": sorted(order_ids),
        "account_snapshot_identity": status.account_reconciliation.snapshot_identity,
        "active_seconds_remaining": remaining.total_seconds(),
    }
    return report


def _testnet_unadmitted_stop_report(
    session: TestnetApplicationStartupSession,
    *,
    clock: Callable[[], DomainTime],
    payload: dict[str, object],
) -> dict[str, object]:
    """Finalize STOP from authenticated read-only recovery before plan admission."""
    runtime = session.runtime
    budget = _testnet_stop_budget_snapshot(runtime)
    if (
        budget.placement_intents != 0
        or budget.cumulative_submitted_quote_notional.decimal != 0
        or budget.open_managed_orders != 0
        or runtime.command_states()
        or runtime.pending_ingress()
        or not runtime.projection().dispatch_interlock_active
        or budget.stop_reason is None
    ):
        raise RuntimeError(
            "Testnet run lacks plan authorization and has unresolved execution state"
        )
    status = runtime.testnet_recovery_status(at=clock())
    account = status.account_reconciliation
    return {
        **payload,
        "lifecycle_action": "active-session-stopped",
        "stop_reason": "operator_stop",
        "order_actions": "none",
        "stop_reconciliation": {
            "complete": status.ready,
            "source": "authenticated-testnet-rest-overlap",
            "rest_overlap_complete": True,
            "open_managed_orders": status.open_managed_orders,
            "unresolved_order_bindings": 0,
            "unresolved_commands": len(status.unresolved_command_ids),
            "account_reconciliation": {
                "ready": account.ready,
                "reason": account.reason,
                "snapshot_identity": account.snapshot_identity,
            },
        },
    }


def _observed_testnet_clock_evidence(
    *,
    discovery: TestnetVenueDiscoveryEvidence | _ClockObservation,
    request_started_at: DomainTime,
    clock_discipline: ClockCalibration | None = None,
    validated_check: TestnetClockCheck | None = None,
):
    from gridlab.canonical._identity import content_identity
    from gridlab.canonical.safety import ClockEvidence, EvidenceCondition
    from gridlab.canonical.values import ExactDecimal
    from gridlab.runtime.testnet_rules import server_time_ms

    response = discovery.server_time_response
    if (
        response.method != "GET"
        or response.path != "/api/v3/time"
        or response.status_code != 200
        or not isinstance(response.body, Mapping)
    ):
        raise ValueError("Testnet startup requires a successful observed server-time response")
    venue_time = DomainTime(
        datetime(1970, 1, 1, tzinfo=timezone.utc)
        + timedelta(milliseconds=server_time_ms(response.body))
    )
    round_trip = response.received_at.value - request_started_at.value
    if round_trip < timedelta(0):
        raise ValueError("Testnet server-time response preceded its observed request start")
    midpoint = request_started_at.value + round_trip / 2
    offset = abs(venue_time.value - midpoint)
    check = validated_check
    if clock_discipline is not None:
        check = clock_discipline.observe(response, request_started_at=request_started_at)
    if check is not None:
        condition = EvidenceCondition.HEALTHY if check.healthy else EvidenceCondition.REJECTED
    else:
        condition = (
            EvidenceCondition.HEALTHY
            if offset <= timedelta(milliseconds=int(TESTNET_CLOCK_POLICY.max_measured_residual_ms))
            else EvidenceCondition.REJECTED
        )
    raw_hash = __import__("hashlib").sha256(response.raw_payload.encode("utf-8")).hexdigest()
    evidence_id = content_identity(
        "binance-spot-testnet-clock-evidence/v1",
        {
            "request_started_at": request_started_at,
            "response_received_at": response.received_at,
            "venue_time": venue_time,
            "source_payload_sha256": "sha256:" + raw_hash,
            "clock_check_id": check.evidence_id if check is not None else None,
        },
    )
    return ClockEvidence(
        schema_version="clock-evidence/v1",
        condition=condition,
        request_sent_at=request_started_at,
        response_received_at=response.received_at,
        venue_time=venue_time,
        scheduling_delay=ExactDecimal.parse(
            format(Decimal(str(round_trip.total_seconds())), ".6f"),
            kind="duration_seconds",
        ),
        authenticated_timestamp_rejected=False,
        evidence_id=evidence_id,
    )


def _read_testnet_clock_evidence(
    discipline: ClockCalibration,
    rest_api: BinanceSpotTestnetRestApi,
    clock: Callable[[], DomainTime],
    *,
    observations: list | None = None,
):
    if discipline.refresh_due:
        from gridlab.runtime.testnet_private_api import TestnetRestEvidence

        sent, response, check = discipline.renew()
        if not isinstance(response, TestnetRestEvidence):
            raise TypeError("Testnet clock renewal requires REST evidence")
        if observations is not None:
            observations.append((sent, response))
        return _observed_testnet_clock_evidence(
            discovery=_ClockObservation(server_time_response=response),
            request_started_at=sent,
            validated_check=check,
        )
    sent = clock()
    response = rest_api.server_time()
    if observations is not None:
        observations.append((sent, response))
    return _observed_testnet_clock_evidence(
        discovery=_ClockObservation(server_time_response=response),
        request_started_at=sent,
        clock_discipline=discipline,
    )


def build_confirmed_testnet_adapter(
    config: TestnetApplicationConfig,
    runtime: SQLiteModeIsolatedRuntime,
    credential: BinanceTestnetCredential,
    plan_preview: TestnetPlanPreview,
    *,
    confirmed_preview_digest: str,
    operator_id: str,
    confirmed_at: DomainTime,
    aggressive_allowed: bool = False,
    cancel_only: bool = False,
    continued_plan: bool = False,
    clock: PlacementClock | None = None,
) -> BinanceTestnetAdapter:
    """Build the fixed-endpoint adapter after start or same-plan continuation."""
    from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
    from gridlab.runtime.testnet import (
        BinanceTestnetAdapter,
        BinanceTestnetCredential,
        TestnetPlanAuthorization,
        TestnetPlanPreview,
    )
    from gridlab.runtime.testnet_transport import UrllibTestnetRestTransport

    if type(credential) is not BinanceTestnetCredential or credential.environment != "testnet":
        raise ValueError("Testnet adapter requires local Testnet credentials")
    if type(plan_preview) is not TestnetPlanPreview:
        raise TypeError("Testnet adapter requires the runtime's typed Testnet plan preview")
    if not isinstance(confirmed_preview_digest, str) or (
        confirmed_preview_digest != plan_preview.preview_digest
    ):
        raise ValueError("explicit plan digest does not match the current Testnet preview")
    if not cancel_only and (
        plan_preview.previewed_at.value > confirmed_at.value
        or (not continued_plan and confirmed_at.value >= plan_preview.expires_at.value)
    ):
        raise ValueError("Testnet plan preview is stale or not yet available for confirmation")
    snapshot = SQLiteModeIsolatedRuntime.load_testnet_seed_snapshot(
        config.database_path.expanduser()
    )
    generation = runtime.testnet_generation
    scope_id = snapshot.seed.runtime_scope_id
    if (
        plan_preview.epoch_id != scope_id
        or plan_preview.symbol != config.symbol
        or plan_preview.generation_id != generation.generation_id
        or plan_preview.venue_rules_id != snapshot.seed.venue_rules.evidence_id
    ):
        raise ValueError(
            "Testnet plan preview differs from the persisted run, venue, or account generation"
        )
    authorization = getattr(runtime, "testnet_plan_authorization", None)
    if (
        authorization is None
        or type(authorization) is not TestnetPlanAuthorization
        or authorization.preview_digest != confirmed_preview_digest
        or (not cancel_only and authorization.operator_id != operator_id)
        or authorization.epoch_id != plan_preview.epoch_id
        or authorization.generation_id != plan_preview.generation_id
        or (
            not cancel_only
            and not authorization.covers(
                epoch_id=plan_preview.epoch_id,
                generation_id=plan_preview.generation_id,
                at=confirmed_at,
            )
        )
    ):
        raise ValueError(
            "runtime has no fresh persisted authorization for the confirmed Testnet plan"
        )
    return BinanceTestnetAdapter(
        transport=UrllibTestnetRestTransport(base_url="https://testnet.binance.vision"),
        credential=credential,
        symbol=config.symbol,
        rules=snapshot.seed.venue_rules,
        generation=generation,
        authorization=authorization,
        aggressive_allowed=aggressive_allowed,
        clock=clock,
    )


def _testnet_startup_market_events(
    *,
    closed_kline_events: Sequence[BinancePublicMarketEvent],
    current_best_bid_event: BinancePublicMarketEvent,
    fee_reserve_events: Sequence[BinancePublicMarketEvent],
) -> tuple[BinancePublicMarketEvent, ...]:
    """Deliver the closed warmup window before valuation evidence."""
    if not closed_kline_events:
        raise RuntimeError("Testnet startup requires a closed Kline for runtime plan admission")
    latest_kline = closed_kline_events[-1]
    if latest_kline.kind.value != "KLINE" or latest_kline.closed_kline is None:
        raise RuntimeError("Testnet startup plan evidence must end with a closed Kline")
    return (*closed_kline_events, current_best_bid_event, *fee_reserve_events)


def start_new_testnet_application(
    config: TestnetApplicationConfig,
    *,
    clock: Callable[[], DomainTime] | None = None,
    monotonic: Callable[[], float] | None = None,
    rest_api_factory: Callable[[BinanceTestnetCredential], BinanceSpotTestnetRestApi] | None = None,
    public_record_pump_factory: Callable[[TestnetApplicationConfig], _TestnetMarketRecordPump]
    | None = None,
    private_stream_client_factory: Callable[
        [BinanceTestnetCredential], BinanceSpotTestnetUserDataStreamClient
    ]
    | None = None,
    runtime_factory: Callable[..., SQLiteModeIsolatedRuntime] | None = None,
    readiness_trace: TestnetReadinessTrace | None = None,
    order_disabled: bool = False,
) -> TestnetApplicationStartupSession:
    """Collect read-only readiness evidence and initialize a new isolated run.

    The first-run caller is `plan-preview`; this path does not confirm START or
    submit orders. It refuses to derive a new seed on an existing database.
    """
    from gridlab.canonical.events import EventSource
    from gridlab.runtime.binance_public import (
        BinanceGenerationClosed,
        BinanceGenerationStarted,
        BinancePublicMarketEvent,
        BinanceConnectorIncident,
    )
    from gridlab.runtime.testnet_rules import discover_testnet_venue_rules, server_time_ms
    from gridlab.runtime.testnet_user_stream import BinanceSpotTestnetUserDataStreamClient
    from gridlab.runtime.testnet_transport import (
        OrderDisabledTestnetRestTransport,
        OrderDisabledTestnetUserStreamTransport,
        WebsocketsTestnetUserStreamTransport,
    )

    if not isinstance(config, TestnetApplicationConfig):
        raise TypeError("new Testnet startup requires application config")
    database_path = config.database_path.expanduser()
    if database_path.exists():
        raise FileExistsError(
            "Testnet runtime database already exists; new-run startup will not overwrite it"
        )
    if config.initial_quote_allocation_usdt is None:
        raise ValueError(
            "set GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT explicitly before first Testnet start"
        )
    local_clock = clock or _utc_now
    monotonic_clock = (
        readiness_trace.monotonic if readiness_trace is not None else (monotonic or time.monotonic)
    )
    deadline = (
        readiness_trace.startup_deadline
        if readiness_trace is not None
        else (monotonic_clock() + config.readiness_deadline_seconds)
    )
    with _testnet_stage(readiness_trace, "credential_provider", "local"):
        credential = config.credential_provider.load().for_adapter()
    if getattr(credential, "environment", None) != "testnet":
        raise RuntimeError("credential provider did not return Binance Spot Testnet credentials")
    with _testnet_stage(readiness_trace, "clock_calibration", "rest"):
        rest_options: _RestOptions = {}
        if order_disabled:
            rest_options["transport_factory"] = OrderDisabledTestnetRestTransport
        if readiness_trace is not None:
            rest_options["readiness_trace"] = readiness_trace
        rest_api, clock_discipline, wall_clock = _create_testnet_rest_api(
            credential,
            local_clock=local_clock,
            monotonic=monotonic_clock,
            rest_api_factory=rest_api_factory,
            **rest_options,
        )

    with _testnet_stage(readiness_trace, "venue_discovery", "rest"):
        clock_request_started_at = wall_clock()
        discovery = discover_testnet_venue_rules(
            rest_api,
            symbol=config.symbol,
            source=EventSource("binance-testnet", "rest-exchangeInfo"),
        )
        fee_reserve_rules = _discover_testnet_fee_reserve_rules(config, rest_api)
        clock_evidence = _observed_testnet_clock_evidence(
            discovery=discovery,
            request_started_at=clock_request_started_at,
            clock_discipline=clock_discipline,
        )
        if readiness_trace is not None and clock_discipline is not None:
            readiness_trace.last_evidence = {"clock": clock_discipline.report()}
    if discovery.venue_rules.environment != "testnet":
        raise RuntimeError("Testnet startup rejected non-Testnet venue rules")

    market_pump = None
    generation = None
    best_bid_event = None
    fee_reserve_events: dict[str, BinancePublicMarketEvent] = {}
    klines: tuple[BinancePublicMarketEvent, ...] = ()

    private_client = (
        private_stream_client_factory(credential)
        if private_stream_client_factory is not None
        else BinanceSpotTestnetUserDataStreamClient(
            OrderDisabledTestnetUserStreamTransport()
            if order_disabled
            else WebsocketsTestnetUserStreamTransport(),
            credential,
            clock=wall_clock,
            timestamp_clock=wall_clock,
        )
    )
    private_connection = None
    try:
        if config.mode is TestnetMode.ORDER_SMOKE:
            private_connection = private_client.connect()
            private_subscribed_at = wall_clock()
        account_generation, origin_marker, collect_origin_overlap = _prepare_testnet_origin(
            config, credential, rest_api, trace=readiness_trace
        )
        rest_overlap = collect_origin_overlap()
        if monotonic_clock() > deadline:
            raise TimeoutError("Testnet readiness deadline expired before seed construction")
        if config.mode is TestnetMode.ORDER_SMOKE:
            clock_request_started_at = wall_clock()
            clock_response = rest_api.server_time()
            clock_evidence = _observed_testnet_clock_evidence(
                discovery=_ClockObservation(server_time_response=clock_response),
                request_started_at=clock_request_started_at,
                clock_discipline=clock_discipline,
            )
            quote_evidence = _testnet_diagnostic_quote_from_rest(
                rest_api,
                symbol=config.symbol,
                clock=wall_clock,
            )
            decision_time = wall_clock()
            built = build_testnet_diagnostic_runtime_seed(
                config=config,
                account_generation=account_generation,
                account_origin_marker=origin_marker,
                venue_discovery=discovery,
                rest_evidence=rest_overlap,
                quote_evidence=quote_evidence,
                clock_evidence=clock_evidence,
                decision_time=decision_time,
            )
        else:
            # Prepare authenticated overlap before opening the bounded market
            # queue. The final readiness pass still re-observes account state.
            market_pump = (
                public_record_pump_factory(config)
                if public_record_pump_factory is not None
                else _TestnetMarketRecordPump(
                    config,
                    wall_clock=wall_clock,
                    readiness_trace=readiness_trace,
                    rest_api=rest_api,
                )
            )
            with _testnet_stage(readiness_trace, "public_generation", "market_wait"):
                first_record = market_pump.next(
                    timeout_seconds=max(0.0, deadline - monotonic_clock())
                )
            if not isinstance(first_record, BinanceGenerationStarted):
                raise RuntimeError(
                    "Testnet market connector did not begin with a generation record"
                )
            generation = first_record.generation
            if generation.source_name != _TESTNET_MARKET_SOURCE:
                raise RuntimeError("Testnet startup rejected a non-Testnet market generation")
            with _testnet_stage(readiness_trace, "initial_kline_window", "rest"):
                bootstrap_options: _BootstrapOptions = {}
                if readiness_trace is not None:
                    bootstrap_options = {
                        "readiness_trace": readiness_trace,
                        "receipt_clock": wall_clock,
                    }
                bootstrap = TestnetKlineBootstrap(config=config, **bootstrap_options)
                kline_server_time_ms = server_time_ms(rest_api.server_time().body)
                klines = bootstrap.fetch_initial_window(
                    generation_identity=generation.source_identity,
                    received_at=wall_clock(),
                    venue_server_time_ms=kline_server_time_ms,
                )
            while best_bid_event is None or len(fee_reserve_events) != len(config.fee_reserves):
                with _testnet_stage(readiness_trace, "initial_market_marks", "market_wait"):
                    record = market_pump.next(
                        timeout_seconds=max(0.0, deadline - monotonic_clock())
                    )
                if isinstance(record, BinanceGenerationStarted):
                    raise RuntimeError("Testnet market generation changed before startup was ready")
                if isinstance(record, BinanceGenerationClosed):
                    raise RuntimeError("Testnet market generation closed before startup was ready")
                if isinstance(record, BinanceConnectorIncident) and record.fatal:
                    detail = _testnet_market_incident_detail(
                        record.incident,
                        application_phase="first_run_market_readiness",
                    )
                    raise TestnetMarketStartupIncident(
                        kind=str(getattr(record.incident, "kind", "UNKNOWN_MARKET_INCIDENT")),
                        application_phase="first_run_market_readiness",
                        rendered=detail,
                        incident=record.incident,
                    )
                if (
                    isinstance(record, BinancePublicMarketEvent)
                    and record.kind.value == "BBO"
                    and record.generation_identity == generation.source_identity
                    and record.symbol in config.required_bbo_symbols
                    and record.best_bid_offer is not None
                ):
                    age = _testnet_quote_age(record, wall_clock())
                    if timedelta(0) <= age <= timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS):
                        if record.symbol == config.symbol:
                            best_bid_event = record
                        else:
                            fee_reserve_events[record.symbol] = record
            with _testnet_stage(readiness_trace, "kline_overlap", "rest"):
                klines = _reobserve_testnet_kline_window(
                    config=config,
                    rest_api=rest_api,
                    generation_identity=generation.source_identity,
                    previous=klines,
                    clock=wall_clock,
                )
            with _testnet_stage(readiness_trace, "private_stream_subscription", "websocket"):
                private_connection = private_client.connect()
            private_subscribed_at = wall_clock()
            funding_freshness = timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS)
            account_age = wall_clock().value - rest_overlap.account_state.received_time.value
            if account_age >= funding_freshness - timedelta(milliseconds=500):
                rest_overlap = collect_origin_overlap()
            with _testnet_stage(readiness_trace, "funding_market_marks", "market_wait"):
                best_bid_event, fee_reserve_events = _refresh_testnet_startup_bbo_before_decision(
                    config=config,
                    market_pump=market_pump,
                    generation=generation,
                    best_bid_event=best_bid_event,
                    fee_reserve_events=fee_reserve_events,
                    wall_clock=wall_clock,
                    monotonic_clock=monotonic_clock,
                    deadline=deadline,
                )
            decision_time = wall_clock()
            account_age = decision_time.value - rest_overlap.account_state.received_time.value
            if not timedelta(0) <= account_age <= funding_freshness:
                raise TestnetFinalReadinessExpired(
                    "Testnet account snapshot is not current at allocation funding",
                    stage="initial_allocation_funding",
                    required_evidence="ACCOUNT_SNAPSHOT",
                    measured_age=account_age,
                    limit=funding_freshness,
                    observation_identity=rest_overlap.account_state.state_identity,
                ).refusal()
            readiness = TestnetStartupReadinessEvidence(
                clock_evidence=clock_evidence,
                private_stream_subscribed_at=private_subscribed_at,
                private_stream_subscription_id=private_connection.subscription_id,
                control_path_observed_at=decision_time,
            )
            with _testnet_stage(readiness_trace, "strategy_seed_validation", "validation"):
                built = build_testnet_runtime_seed(
                    config=config,
                    market_data_generation=generation,
                    account_generation=account_generation,
                    account_origin_marker=origin_marker,
                    closed_kline_events=klines,
                    current_best_bid_event=best_bid_event,
                    fee_reserve_best_bid_events=tuple(
                        fee_reserve_events[symbol] for symbol in sorted(fee_reserve_events)
                    ),
                    fee_reserve_venue_rules=fee_reserve_rules,
                    venue_rules=discovery.venue_rules,
                    rest_evidence=rest_overlap,
                    startup_readiness=readiness,
                    decision_time=decision_time,
                )
        with _testnet_stage(readiness_trace, "journal_initialization", "persistence"):
            runtime = initialize_testnet_runtime(config, built, runtime_factory=runtime_factory)
        ingress = None
        if generation is not None:
            ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
            ingress.adopt_initial_generation(generation)
            # Retain the strategy's bounded Kline history for immediate fills,
            # whose decisions use closed bars in the durable active generation.
            assert built.seed.active_epoch is not None and best_bid_event is not None
            startup_market_events = _testnet_startup_market_events(
                closed_kline_events=_testnet_warmup_for_runtime_ingress(
                    klines,
                    observation_window=built.seed.active_epoch.configuration.adaptation_policy.observation_window,
                    committed_at=decision_time,
                ),
                current_best_bid_event=best_bid_event,
                fee_reserve_events=tuple(
                    fee_reserve_events[symbol] for symbol in sorted(fee_reserve_events)
                ),
            )
            for market_event in startup_market_events:
                admission = ingress.admit(market_event, committed_at=decision_time)
                if not getattr(admission, "admitted", False):
                    raise RuntimeError("initial Testnet market valuation was not admitted")
                if runtime.process_next(committed_at=decision_time) is None:
                    raise RuntimeError("initial Testnet market valuation was not persisted")
        session = TestnetApplicationStartupSession(
            runtime=runtime,
            config=config,
            credential=credential,
            rest_api=rest_api,
            market_pump=market_pump,
            private_client=private_client,
            private_connection=private_connection,
            market_ingress=ingress,
            active_market_generation=generation,
            latest_closed_klines=klines,
            venue_rules=discovery.venue_rules,
            market_reconciled_symbols=set(config.required_bbo_symbols),
            seed=built.seed,
            rest_overlap_evidence=rest_overlap,
            clock_evidence=clock_evidence,
            private_stream_subscribed_at=private_subscribed_at,
            private_stream_last_received_at=private_subscribed_at,
            current_best_bid_event=best_bid_event,
            fee_reserve_best_bid_events=tuple(
                fee_reserve_events[symbol] for symbol in sorted(fee_reserve_events)
            ),
            clock_discipline=clock_discipline,
            diagnostic_quote_evidence=built.seed.diagnostic_quote_evidence,
            economic_diagnostic=built.economic_diagnostic,
            order_disabled=order_disabled,
        )
        _attach_testnet_private_supervisor(session)
        # Seed construction and durable initialization can consume most of the
        # safety freshness window. Establish one mutually current readiness
        # state at the decision boundary (no policy is relaxed).
        with _testnet_stage(readiness_trace, "final_readiness", "reconciliation"):
            _establish_testnet_final_readiness(
                session,
                clock=wall_clock,
                monotonic=monotonic_clock,
                deadline=deadline,
            )
        return session
    except Exception as startup_error:
        _retain_testnet_refusal_clock(startup_error, clock_discipline)
        _close_testnet_startup_resources_preserving_error(
            startup_error,
            private_connection,
            market_pump,
        )
        raise


def _refresh_testnet_startup_bbo_before_decision(
    *,
    config: TestnetApplicationConfig,
    market_pump: _TestnetMarketRecordPump,
    generation: MarketDataGeneration,
    best_bid_event: BinancePublicMarketEvent,
    fee_reserve_events: dict[str, BinancePublicMarketEvent],
    wall_clock: Callable[[], DomainTime],
    monotonic_clock: Callable[[], float],
    deadline: float,
) -> tuple[BinancePublicMarketEvent, dict[str, BinancePublicMarketEvent]]:
    """Replace startup BBO marks that aged during REST reconciliation.

    The 5 s valuation freshness limit is not relaxed: newer same-generation
    marks are taken from the live pump, and startup fails if none arrive.
    """
    from gridlab.runtime.binance_public import (
        BinanceConnectorIncident,
        BinanceGenerationClosed,
        BinanceGenerationStarted,
        BinancePublicMarketEvent,
    )

    margin = timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS - 0.5)
    marks = dict(fee_reserve_events)
    marks[config.symbol] = best_bid_event

    def is_fresh(event: BinancePublicMarketEvent) -> bool:
        return timedelta(0) <= _testnet_quote_age(event, wall_clock()) <= margin

    while not all(
        symbol in marks and is_fresh(marks[symbol]) for symbol in config.required_bbo_symbols
    ):
        remaining = deadline - monotonic_clock()
        if remaining <= 0:
            raise TimeoutError("Testnet readiness deadline expired while refreshing BBO marks")
        record = market_pump.next(timeout_seconds=remaining)
        if isinstance(record, (BinanceGenerationStarted, BinanceGenerationClosed)):
            raise RuntimeError("Testnet market generation changed before the startup decision")
        if isinstance(record, BinanceConnectorIncident):
            if record.fatal:
                raise TestnetMarketStartupIncident(
                    kind=str(getattr(record.incident, "kind", "UNKNOWN_MARKET_INCIDENT")),
                    application_phase="startup_bbo_refresh",
                    rendered=_testnet_market_incident_detail(
                        record.incident, application_phase="startup_bbo_refresh"
                    ),
                    incident=record.incident,
                )
            continue
        if (
            isinstance(record, BinancePublicMarketEvent)
            and record.kind.value == "BBO"
            and record.generation_identity == generation.source_identity
            and record.symbol in config.required_bbo_symbols
            and record.best_bid_offer is not None
            and is_fresh(record)
        ):
            marks[record.symbol] = record
    return (
        marks[config.symbol],
        {symbol: event for symbol, event in marks.items() if symbol != config.symbol},
    )


def reopen_testnet_application(
    config: TestnetApplicationConfig,
    *,
    credential: BinanceTestnetCredential,
    rest_api: BinanceSpotTestnetRestApi,
    runtime_api: type[SQLiteModeIsolatedRuntime] | None = None,
    clock: Callable[[], DomainTime] | None = None,
    evidence_sink: Callable[[TestnetRestOverlapEvidence], None] | None = None,
) -> SQLiteModeIsolatedRuntime:
    """Read fresh authenticated overlap before reopening the persisted Testnet DB."""
    from collections.abc import Mapping as MappingType
    import hashlib

    from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
    from gridlab.runtime.testnet import (
        BinanceTestnetCredential,
        decode_testnet_my_trade,
        decode_testnet_order_response,
        testnet_account_marker_from_rest_snapshot,
    )
    from gridlab.runtime.testnet_reconciliation import (
        collect_rest_overlap_evidence,
        split_prerun_unowned_executions,
    )

    runtime_class = runtime_api or SQLiteModeIsolatedRuntime
    if type(credential) is not BinanceTestnetCredential or credential.environment != "testnet":
        raise RuntimeError("credential provider did not return Binance Spot Testnet credentials")
    api = rest_api
    path = config.database_path.expanduser()
    snapshot = runtime_class.load_testnet_seed_snapshot(path)
    context = snapshot.context
    if (
        context.limits.fill_observation_candidate is not None
        or config.fill_observation_candidate is not None
    ) and config.runtime_limits() != context.limits:
        raise ValueError("fill-observation settings do not match the journal's persisted limits")
    symbol = (
        snapshot.seed.active_epoch.configuration.symbol
        if snapshot.seed.active_epoch is not None
        else f"{context.base_asset}{context.quote_asset}"
    )
    latest_marker = runtime_class.load_latest_testnet_account_marker(path)
    targets = runtime_class.load_testnet_recovery_targets(path)
    recovery_observations: list[TestnetOrderUpdate | TestnetExecution | TestnetAccountState] = []
    queried_order_updates: dict[str, TestnetOrderUpdate] = {}
    for target in targets:
        order_evidence = api.query_order(
            symbol=symbol,
            orig_client_order_id=target.client_order_id,
        )
        if not isinstance(order_evidence.body, MappingType):
            raise RuntimeError("Testnet managed-order query returned no typed order object")
        order_update = decode_testnet_order_response(
            order_evidence.body,
            account_scope_id=context.account_scope_id,
            generation_id=context.generation_id,
            received_at=order_evidence.received_at,
            source_payload=order_evidence.raw_payload,
        )
        if (
            order_update.client_order_id != target.client_order_id
            or order_update.symbol != symbol
            or (
                target.venue_order_id is not None
                and order_update.venue_order_id != target.venue_order_id
            )
        ):
            raise RuntimeError(
                "authenticated Testnet order query does not match its durable binding"
            )
        queried_order_updates[order_update.venue_order_id] = order_update
        recovery_observations.append(order_update)
        try:
            venue_order_id = int(order_update.venue_order_id)
        except ValueError as exc:
            raise RuntimeError("managed Testnet order ID is not a native Binance order ID") from exc
        trade_page = api.my_trades(symbol=symbol, order_id=venue_order_id, limit=1000)
        if not isinstance(trade_page.body, list) or len(trade_page.body) >= 1000:
            raise RuntimeError("Testnet managed-order trade overlap is incomplete or unbounded")
        page_hash = hashlib.sha256(trade_page.raw_payload.encode("utf-8")).hexdigest()
        for trade in trade_page.body:
            if not isinstance(trade, MappingType):
                raise RuntimeError("Testnet myTrades returned an invalid row")
            execution = decode_testnet_my_trade(
                trade,
                account_scope_id=context.account_scope_id,
                generation_id=context.generation_id,
                received_at=trade_page.received_at,
                source_payload_sha256=page_hash,
            )
            if (
                execution.symbol != symbol
                or execution.venue_order_id != order_update.venue_order_id
            ):
                raise RuntimeError("Testnet managed-order trade overlap conflicts with its order")
            recovery_observations.append(execution)

    last_trade_id = runtime_class.load_testnet_last_observed_trade_id(path)
    rest_overlap = collect_rest_overlap_evidence(
        api,
        symbol=symbol,
        last_observed_trade_id=last_trade_id,
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
    )
    if not rest_overlap.trade_history_complete:
        raise RuntimeError("Testnet authenticated trade overlap is incomplete")
    open_order_updates = list(rest_overlap.open_orders)

    present_order_ids = {item.venue_order_id for item in open_order_updates}
    for missing_order_id in sorted(set(latest_marker.known_order_ids) - present_order_ids):
        already_queried_update = queried_order_updates.get(missing_order_id)
        if already_queried_update is not None:
            if already_queried_update.order_status not in {"FILLED", "CANCELED", "EXPIRED"}:
                raise RuntimeError(
                    "a disappeared Testnet open order lacks authenticated terminal status"
                )
            continue
        try:
            venue_order_id = int(missing_order_id)
        except ValueError as exc:
            raise RuntimeError(
                "prior Testnet open-order marker cannot be reconciled by native ID"
            ) from exc
        order_evidence = api.query_order(symbol=symbol, order_id=venue_order_id)
        if not isinstance(order_evidence.body, MappingType):
            raise RuntimeError("Testnet terminal-order query returned no typed order object")
        update = decode_testnet_order_response(
            order_evidence.body,
            account_scope_id=context.account_scope_id,
            generation_id=context.generation_id,
            received_at=order_evidence.received_at,
            source_payload=order_evidence.raw_payload,
        )
        if (
            update.venue_order_id != missing_order_id
            or update.symbol != symbol
            or update.order_status not in {"FILLED", "CANCELED", "EXPIRED"}
        ):
            raise RuntimeError(
                "a disappeared Testnet open order lacks authenticated terminal status"
            )
        recovery_observations.append(update)

    account_evidence = rest_overlap.account_evidence
    if not isinstance(account_evidence.body, MappingType):
        raise RuntimeError("Testnet account request did not return a complete account snapshot")
    marker = testnet_account_marker_from_rest_snapshot(
        account_evidence.body,
        open_order_updates,
    )
    recovery_observations.extend(rest_overlap.open_orders)
    managed_trade_executions, _prerun_history = split_prerun_unowned_executions(
        rest_overlap.executions,
        origin_update_time_ms=context.origin_account_marker.update_time_ms,
        bound_venue_order_ids={
            str(target.venue_order_id) for target in targets if target.venue_order_id is not None
        },
    )
    recovery_observations.extend(managed_trade_executions)
    recovery_observations.append(rest_overlap.account_state)
    recovery_observations.sort(
        key=lambda item: (
            observed.value
            if (
                observed := getattr(
                    item, "exchange_update_time", getattr(item, "exchange_transaction_time", None)
                )
            )
            is not None
            else account_evidence.received_at.value,
            type(item).__name__,
        )
    )
    observed_at = account_evidence.received_at
    runtime = runtime_class.reopen_testnet(
        path,
        ingress_policy=testnet_ingress_capacity_policy(),
        account_marker=marker,
        credential=credential,
        observed_at=observed_at,
        authenticated_observations=tuple(recovery_observations),
        recovered_at=(clock or _utc_now)(),
    )
    if snapshot.seed.active_epoch is not None:
        # REST recovery can surface a terminal fill without a private frame.
        # Persist a deferral until a new session supplies current strategy safety.
        _resolve_testnet_fill_consequence_candidates(
            runtime,
            safety_evaluation=None,
            committed_at=(clock or _utc_now)(),
        )
    if evidence_sink is not None:
        evidence_sink(rest_overlap)
    return runtime


def recover_testnet_terminal_identity(
    config: TestnetApplicationConfig,
    *,
    client_order_id: str,
    native_order_id: int,
    operator_id: str,
    clock: Callable[[], DomainTime] | None = None,
    rest_api_factory: Callable[[BinanceTestnetCredential], BinanceSpotTestnetRestApi] | None = None,
) -> dict[str, object]:
    """Run the narrowly scoped, read-only exchange repair for an older journal."""
    from hashlib import sha256

    from gridlab.runtime.testnet import (
        decode_testnet_account_state,
        decode_testnet_order_response,
        testnet_account_marker_from_rest_snapshot,
    )

    if not client_order_id or type(native_order_id) is not int or native_order_id < 0:
        raise ValueError("terminal Testnet recovery requires explicit client and native order IDs")
    if not config.database_path.expanduser().is_file():
        raise FileNotFoundError("terminal Testnet recovery requires an existing database")
    runtime = _open_local_testnet_runtime(config)
    if config.mode is not TestnetMode.STRATEGY or runtime.is_testnet_diagnostic_order:
        raise ValueError("legacy terminal Testnet recovery requires the persisted strategy mode")
    scope = runtime.testnet_context
    symbol = config.symbol
    if symbol != f"{scope.base_asset}{scope.quote_asset}":
        raise ValueError("terminal Testnet recovery symbol differs from the persisted scope")
    binding = runtime.testnet_order_binding(client_order_id)
    if binding.venue_order_id not in {client_order_id, str(native_order_id)}:
        raise ValueError("terminal Testnet recovery conflicts with the persisted order identity")
    credential = config.credential_provider.load().for_adapter()
    if (
        credential.environment != "testnet"
        or credential.credential_fingerprint != scope.testnet_generation.credential_fingerprint
        or credential.key_vault_version != scope.testnet_generation.key_vault_version
    ):
        raise ValueError("terminal Testnet recovery requires the persisted credential generation")
    api, _, _ = _create_testnet_rest_api(
        credential,
        local_clock=clock or _utc_now,
        monotonic=time.monotonic,
        rest_api_factory=rest_api_factory,
    )
    client_evidence = api.query_order(symbol=symbol, orig_client_order_id=client_order_id)
    native_evidence = api.query_order(symbol=symbol, order_id=native_order_id)
    order_updates = []
    for evidence in (client_evidence, native_evidence):
        body = evidence.body
        if not isinstance(body, Mapping):
            raise ValueError("terminal Testnet order query returned no order object")
        update = decode_testnet_order_response(
            body,
            account_scope_id=scope.account_scope_id,
            generation_id=scope.generation_id,
            received_at=evidence.received_at,
            source_payload=evidence.raw_payload,
        )
        if (
            update.client_order_id != client_order_id
            or update.venue_order_id != str(native_order_id)
            or update.symbol != symbol
            or update.order_status != "CANCELED"
            or update.cumulative_base_quantity.decimal != 0
            or update.cumulative_quote_quantity.decimal != 0
        ):
            raise ValueError(
                "terminal Testnet order query did not verify both identities and zero-fill cancellation"
            )
        order_updates.append(update)
    first, second = client_evidence.body, native_evidence.body
    side, price = first.get("side"), first.get("price")
    if (
        side not in {"BUY", "SELL"}
        or not isinstance(price, str)
        or second.get("side") != side
        or not isinstance(second.get("price"), str)
        or Decimal(second["price"]) != Decimal(price)
    ):
        raise ValueError("terminal Testnet order queries disagree on order terms")
    trades = api.my_trades(symbol=symbol, order_id=native_order_id, limit=1000)
    if trades.body != []:
        raise ValueError(
            "terminal Testnet identity recovery requires an empty order-scoped trade history"
        )
    open_orders = api.open_orders(symbol=symbol)
    if not isinstance(open_orders.body, list):
        raise ValueError(
            "terminal Testnet identity recovery requires a complete open order observation"
        )
    open_updates = tuple(
        decode_testnet_order_response(
            row,
            account_scope_id=scope.account_scope_id,
            generation_id=scope.generation_id,
            received_at=open_orders.received_at,
            source_payload=open_orders.raw_payload,
        )
        for row in open_orders.body
    )
    if any(
        item.client_order_id == client_order_id or item.venue_order_id == str(native_order_id)
        for item in open_updates
    ):
        raise ValueError(
            "terminal Testnet identity recovery target is still present in open orders"
        )
    account = api.account()
    if not isinstance(account.body, Mapping):
        raise ValueError("terminal Testnet identity recovery requires a complete account snapshot")
    account_state = decode_testnet_account_state(
        account.body,
        account_scope_id=scope.account_scope_id,
        generation_id=scope.generation_id,
        received_at=account.received_at,
        source_channel="binance-testnet-rest-account",
        source_payload=account.raw_payload,
    )
    marker = testnet_account_marker_from_rest_snapshot(account.body, open_updates)
    recovery = runtime.recover_testnet_terminal_identity(
        credential=credential,
        order_by_client=order_updates[0],
        order_by_native=order_updates[1],
        side=side,
        price=Decimal(price),
        empty_trades_sha256=sha256(trades.raw_payload.encode()).hexdigest(),
        account_state=account_state,
        account_marker=marker,
        operator_id=operator_id,
    )
    return {
        "status": "RECONCILED",
        "environment": "testnet",
        "action": "recover-terminal-identity",
        "order_actions": "none",
        "stop_interlock": True,
        "financial_executions": 0,
        "recovery": recovery,
    }


def _open_existing_testnet_runtime(config: TestnetApplicationConfig) -> SQLiteModeIsolatedRuntime:
    """Resolve local credentials and fixed Testnet REST endpoints on request."""
    from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi
    from gridlab.runtime.testnet_transport import UrllibTestnetRestTransport

    credential = config.credential_provider.load().for_adapter()
    rest_api = BinanceSpotTestnetRestApi(
        UrllibTestnetRestTransport(base_url="https://testnet.binance.vision"),
        credential,
    )
    return reopen_testnet_application(
        config,
        credential=credential,
        rest_api=rest_api,
    )


def _venue_rules_materially_match(left: VenueRuleEvidence, right: VenueRuleEvidence) -> bool:
    fields = (
        "environment",
        "foreign_open_orders",
        "symbol_status",
        "spot_trading_allowed",
        "limit_maker_supported",
        "contradictory",
        "tick_size",
        "step_size",
        "minimum_price",
        "maximum_price",
        "minimum_quantity",
        "maximum_quantity",
        "minimum_notional",
        "maximum_notional",
        "max_open_orders",
    )
    return all(getattr(left, name, None) == getattr(right, name, None) for name in fields)


def _discover_testnet_fee_reserve_rules(
    config: TestnetApplicationConfig,
    rest_api: BinanceSpotTestnetRestApi,
) -> dict[str, VenueRuleEvidence]:
    """Require each explicitly configured ASSETUSDT valuation market to be tradable."""
    if not config.fee_reserves:
        return {}
    from gridlab.canonical.events import EventSource
    from gridlab.runtime.testnet_rules import discover_testnet_venue_rules

    rules_by_symbol: dict[str, VenueRuleEvidence] = {}
    for symbol in sorted(config.required_bbo_symbols - {config.symbol}):
        discovery = discover_testnet_venue_rules(
            rest_api,
            symbol=symbol,
            source=EventSource("binance-testnet", "rest-exchangeInfo"),
        )
        rules = discovery.venue_rules
        if (
            rules.environment != "testnet"
            or rules.symbol_status != "TRADING"
            or not rules.spot_trading_allowed
        ):
            raise RuntimeError(
                "configured fee-reserve valuation symbol is not tradable on Spot Testnet"
            )
        rules_by_symbol[symbol] = rules
    return rules_by_symbol


def _open_existing_testnet_application_session(
    config: TestnetApplicationConfig,
    *,
    clock: Callable[[], DomainTime] | None = None,
    monotonic: Callable[[], float] | None = None,
    rest_api_factory: Callable[[BinanceTestnetCredential], BinanceSpotTestnetRestApi] | None = None,
    public_record_pump_factory: Callable[[TestnetApplicationConfig], _TestnetMarketRecordPump]
    | None = None,
    private_stream_client_factory: Callable[
        [BinanceTestnetCredential], BinanceSpotTestnetUserDataStreamClient
    ]
    | None = None,
    cancel_only: bool = False,
    monitor_trace: TestnetReadinessTrace | None = None,
) -> TestnetApplicationStartupSession:
    """Reconcile a saved run and collect placement evidence when needed."""
    from dataclasses import replace

    from gridlab.canonical.events import EventSource
    from gridlab.runtime.binance_public import (
        BinanceConnectorIncident,
        BinanceGenerationClosed,
        BinanceGenerationStarted,
        BinancePublicMarketEvent,
    )
    from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
    from gridlab.runtime.testnet_rules import discover_testnet_venue_rules, server_time_ms
    from gridlab.runtime.testnet_transport import WebsocketsTestnetUserStreamTransport
    from gridlab.runtime.testnet_user_stream import BinanceSpotTestnetUserDataStreamClient

    local_clock = clock or _utc_now
    monotonic_clock = monotonic or time.monotonic
    deadline = monotonic_clock() + config.readiness_deadline_seconds
    credential = config.credential_provider.load().for_adapter()
    if getattr(credential, "environment", None) != "testnet":
        raise RuntimeError("credential provider did not return Binance Spot Testnet credentials")
    rest_api, clock_discipline, wall_clock = _create_testnet_rest_api(
        credential,
        local_clock=local_clock,
        monotonic=monotonic_clock,
        rest_api_factory=rest_api_factory,
        readiness_trace=monitor_trace,
    )
    reopen_evidence: list[TestnetRestOverlapEvidence] = []
    runtime = reopen_testnet_application(
        config,
        credential=credential,
        rest_api=rest_api,
        clock=wall_clock,
        evidence_sink=reopen_evidence.append,
    )
    if len(reopen_evidence) != 1:
        raise RuntimeError("Testnet restart did not retain its authenticated REST overlap evidence")
    rest_overlap_evidence = reopen_evidence[0]
    snapshot = SQLiteModeIsolatedRuntime.load_testnet_seed_snapshot(
        config.database_path.expanduser()
    )
    saved_rules = snapshot.seed.venue_rules
    if cancel_only:
        saved_mode = (
            TestnetMode.ORDER_SMOKE if snapshot.seed.active_epoch is None else TestnetMode.STRATEGY
        )
        saved_symbol = f"{snapshot.context.base_asset}{snapshot.context.quote_asset}"
        if config.mode is not saved_mode or config.symbol != saved_symbol:
            raise RuntimeError("Testnet STOP configuration differs from the stored mode or symbol")
        # STOP uses the persisted order terms and authenticated REST overlap.
        # The placement-only public stream, regime and clock gates do not
        # control cancellation of registry-bound orders.
        return TestnetApplicationStartupSession(
            runtime=runtime,
            config=config,
            credential=credential,
            rest_api=rest_api,
            market_pump=None,
            private_client=None,
            private_connection=None,
            market_ingress=None,
            active_market_generation=None,
            latest_closed_klines=(),
            venue_rules=saved_rules,
            seed=snapshot.seed,
            rest_overlap_evidence=rest_overlap_evidence,
            clock_discipline=clock_discipline,
        )
    clock_request_started_at = wall_clock()
    discovery = discover_testnet_venue_rules(
        rest_api,
        symbol=config.symbol,
        source=EventSource("binance-testnet", "rest-exchangeInfo"),
    )
    clock_evidence = _observed_testnet_clock_evidence(
        discovery=discovery,
        request_started_at=clock_request_started_at,
        clock_discipline=clock_discipline,
    )
    if not _venue_rules_materially_match(saved_rules, discovery.venue_rules):
        from gridlab.runtime.testnet import TestnetStartRefusal

        raise TestnetStartRefusal(
            "VENUE_RULES_CHANGED",
            "current Testnet symbol filters differ from the persisted plan rules",
            details={
                "persisted_evidence_id": saved_rules.evidence_id,
                "current_evidence_id": discovery.venue_rules.evidence_id,
            },
        )
    _discover_testnet_fee_reserve_rules(config, rest_api)
    if snapshot.seed.active_epoch is None:
        if config.mode is not TestnetMode.ORDER_SMOKE:
            raise RuntimeError("persisted diagnostic Testnet run must reopen in order-smoke mode")
        private_connection = None
        session: TestnetApplicationStartupSession | None = None
        private_client = None
        try:
            private_client = (
                private_stream_client_factory(credential)
                if private_stream_client_factory is not None
                else BinanceSpotTestnetUserDataStreamClient(
                    WebsocketsTestnetUserStreamTransport(),
                    credential,
                    clock=wall_clock,
                    timestamp_clock=wall_clock,
                )
            )
            private_connection = private_client.connect()
            private_subscribed_at = wall_clock()
            session = TestnetApplicationStartupSession(
                runtime=runtime,
                config=config,
                credential=credential,
                rest_api=rest_api,
                market_pump=None,
                private_client=private_client,
                private_connection=private_connection,
                market_ingress=None,
                active_market_generation=None,
                latest_closed_klines=(),
                venue_rules=discovery.venue_rules,
                market_reconciled_symbols=set(),
                seed=snapshot.seed,
                rest_overlap_evidence=rest_overlap_evidence,
                clock_evidence=clock_evidence,
                private_stream_subscribed_at=private_subscribed_at,
                private_stream_last_received_at=private_subscribed_at,
                clock_discipline=clock_discipline,
                diagnostic_quote_evidence=snapshot.seed.diagnostic_quote_evidence,
            )
            _attach_testnet_private_supervisor(session)
            return session
        except Exception as startup_error:
            _retain_testnet_refusal_clock(startup_error, clock_discipline)
            if session is not None:
                _close_testnet_startup_resources_preserving_error(startup_error, session)
            else:
                _close_testnet_startup_resources_preserving_error(
                    startup_error,
                    private_connection,
                    private_client,
                )
            raise

    previous_generation = runtime.active_testnet_market_generation
    if previous_generation is None:
        raise RuntimeError(
            "Testnet strategy restart has no active persisted market generation to reconcile"
        )
    market_pump = (
        public_record_pump_factory(config)
        if public_record_pump_factory is not None
        else _TestnetMarketRecordPump(
            config,
            wall_clock=wall_clock,
            rest_api=rest_api,
            readiness_trace=monitor_trace,
        )
    )
    private_connection = None
    session = None
    try:
        started = market_pump.next(timeout_seconds=max(0.0, deadline - monotonic_clock()))
        if not isinstance(started, BinanceGenerationStarted):
            raise RuntimeError("Testnet market connector did not begin with a new generation")
        if started.generation.source_name != _TESTNET_MARKET_SOURCE:
            raise RuntimeError("Testnet restart rejected a non-Testnet public generation")
        replacement_generation = replace(
            started.generation,
            predecessor_identity=previous_generation.source_identity,
            continuity="reconciled",
        )
        kline_server_time_ms = server_time_ms(rest_api.server_time().body)
        replacement_klines = TestnetKlineBootstrap(config=config).fetch_closed_klines(
            config.initial_kline_bars,
            generation_identity=replacement_generation.source_identity,
            received_at=wall_clock(),
            venue_server_time_ms=kline_server_time_ms,
            receipt_clock=wall_clock,
        )
        previous_klines = runtime.testnet_latest_closed_klines(
            limit=config.initial_kline_bars,
            interval="1m",
        )
        gap_identity = reconcile_testnet_kline_overlap(
            previous_closed_klines=previous_klines,
            replacement_closed_klines=replacement_klines,
            prior_generation_identity=previous_generation.source_identity,
        )
        ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
        ingress.adopt_recovered_generation(previous_generation)
        decision_time = wall_clock()
        ingress_klines = _testnet_warmup_for_runtime_ingress(
            replacement_klines,
            observation_window=snapshot.seed.active_epoch.configuration.adaptation_policy.observation_window,
            committed_at=decision_time,
        )
        ingress.bind_generation(
            replacement_generation,
            committed_at=decision_time,
            gap_reconciliation_identity=gap_identity,
        )
        for event in ingress_klines:
            admission = ingress.admit(event, committed_at=decision_time)
            if not getattr(admission, "admitted", False):
                raise RuntimeError("Testnet restart Kline overlap was not admitted")
            if runtime.process_next(committed_at=decision_time) is None:
                raise RuntimeError("Testnet restart Kline was not durably processed")
        best_bid_event = None
        fee_reserve_events: dict[str, BinancePublicMarketEvent] = {}
        while best_bid_event is None or len(fee_reserve_events) != len(config.fee_reserves):
            record = market_pump.next(timeout_seconds=max(0.0, deadline - monotonic_clock()))
            if isinstance(record, BinanceGenerationStarted):
                raise RuntimeError("Testnet market generation changed before restart readiness")
            if isinstance(record, BinanceGenerationClosed):
                raise RuntimeError("Testnet market generation closed before restart readiness")
            if isinstance(record, BinanceConnectorIncident) and record.fatal:
                detail = _testnet_market_incident_detail(
                    record.incident,
                    application_phase="restart_market_readiness",
                )
                raise RuntimeError(
                    "Testnet market connector reported a fatal restart incident " + detail
                )
            if (
                isinstance(record, BinancePublicMarketEvent)
                and record.kind.value == "BBO"
                and record.generation_identity == replacement_generation.source_identity
                and record.symbol in config.required_bbo_symbols
                and record.best_bid_offer is not None
            ):
                age = _testnet_quote_age(record, wall_clock())
                if timedelta(0) <= age <= timedelta(seconds=_MAX_TESTNET_BBO_AGE_SECONDS):
                    if record.symbol == config.symbol:
                        best_bid_event = record
                    else:
                        fee_reserve_events[record.symbol] = record
        for market_event in (best_bid_event, *fee_reserve_events.values()):
            admission = ingress.admit(market_event, committed_at=wall_clock())
            if not getattr(admission, "admitted", False):
                raise RuntimeError("Testnet restart market valuation was not admitted")
            if runtime.process_next(committed_at=wall_clock()) is None:
                raise RuntimeError("Testnet restart market valuation was not durably processed")
        private_client = (
            private_stream_client_factory(credential)
            if private_stream_client_factory is not None
            else BinanceSpotTestnetUserDataStreamClient(
                WebsocketsTestnetUserStreamTransport(),
                credential,
                clock=wall_clock,
                timestamp_clock=wall_clock,
            )
        )
        private_connection = private_client.connect()
        private_subscribed_at = wall_clock()
        session = TestnetApplicationStartupSession(
            runtime=runtime,
            config=config,
            credential=credential,
            rest_api=rest_api,
            market_pump=market_pump,
            private_client=private_client,
            private_connection=private_connection,
            market_ingress=ingress,
            active_market_generation=replacement_generation,
            latest_closed_klines=replacement_klines,
            venue_rules=discovery.venue_rules,
            market_reconciled_symbols=set(config.required_bbo_symbols),
            seed=snapshot.seed,
            rest_overlap_evidence=rest_overlap_evidence,
            clock_evidence=clock_evidence,
            private_stream_subscribed_at=private_subscribed_at,
            private_stream_last_received_at=private_subscribed_at,
            current_best_bid_event=best_bid_event,
            fee_reserve_best_bid_events=tuple(
                fee_reserve_events[symbol] for symbol in sorted(fee_reserve_events)
            ),
            clock_discipline=clock_discipline,
        )
        _attach_testnet_private_supervisor(session)
        # REST reconciliation happens before stream setup. Re-establish current
        # strategy input, account, clock and marks together after the slow
        # Kline/market/private startup; any stale input fails closed.
        _establish_testnet_final_readiness(
            session,
            clock=wall_clock,
            monotonic=monotonic_clock,
            deadline=deadline,
        )

        def refresh_at_admission() -> None:
            _refresh_testnet_admission_readiness(
                session,
                clock=wall_clock,
                monotonic=monotonic_clock,
                deadline=deadline,
            )

        session.refresh_strategy_readiness = refresh_at_admission
        if monitor_trace is not None:
            monitor_trace.deadline = None
            session.active_trace = monitor_trace
        return session
    except Exception as startup_error:
        _retain_testnet_refusal_clock(startup_error, clock_discipline)
        if session is not None:
            _close_testnet_startup_resources_preserving_error(startup_error, session)
        else:
            _close_testnet_startup_resources_preserving_error(
                startup_error,
                private_connection,
                market_pump,
            )
        raise


def _open_local_testnet_runtime(config: TestnetApplicationConfig) -> SQLiteModeIsolatedRuntime:
    """Open the persisted local journal for status without credential or network access."""
    from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime

    path = config.database_path.expanduser()
    snapshot = SQLiteModeIsolatedRuntime.load_testnet_seed_snapshot(path)
    return SQLiteModeIsolatedRuntime(
        path,
        seed=snapshot.seed,
        ingress_policy=testnet_ingress_capacity_policy(),
        testnet_context=snapshot.context,
    )


def _start_testnet_read_task(work: Callable[[], _T]) -> Future[_T]:
    """Keep synchronous reads off the market consumer and avoid unbounded joins."""
    future: Future[_T] = Future()

    def run() -> None:
        try:
            future.set_result(work())
        except Exception as error:
            future.set_exception(error)

    threading.Thread(target=run, daemon=True, name="gridlab-testnet-read").start()
    return future


def _run_testnet_readiness_diagnostic(
    config: TestnetApplicationConfig,
    *,
    observe_seconds: int,
    trace: TestnetReadinessTrace,
    clock: Callable[[], DomainTime] | None = None,
) -> dict[str, object]:
    """Observe the M3 input paths without a journal, operator control, or adapter."""
    from gridlab.canonical.events import EventSource
    from gridlab.runtime.binance_public import (
        BinanceConnectorIncident,
        BinanceGenerationClosed,
        BinanceGenerationStarted,
    )
    from gridlab.runtime.testnet_rules import discover_testnet_venue_rules, server_time_ms
    from gridlab.runtime.testnet_clock import TestnetClockUnavailable
    from gridlab.runtime.testnet import TestnetStartRefusal
    from gridlab.runtime.testnet_transport import (
        TestnetTransportError,
        WebsocketsTestnetUserStreamTransport,
    )
    from gridlab.runtime.testnet_private_api import TestnetApiError
    from gridlab.runtime.testnet_reconciliation import merge_testnet_executions
    from gridlab.runtime.testnet_user_stream import (
        BinanceSpotTestnetUserDataStreamClient,
        TestnetStreamIdle,
        TestnetUserDataStreamConfig,
    )

    strategy_observations: list[dict[str, object]] = []
    cleanup_failures: dict[str, str] = {}
    report: dict[str, object] = {
        "schema_version": "testnet-runtime-readiness-diagnostic/v1",
        "action": "readiness-diagnostic",
        "environment": "testnet",
        "symbol": config.symbol,
        "mode": config.mode.value,
        "order_actions": "none",
        "credentials_included": False,
        "clock_policy": TESTNET_CLOCK_POLICY.report(),
        "execution_boundary": {
            "orders_submitted": 0,
            "orders_cancelled": 0,
            "orders_amended": 0,
            "trading_commands": 0,
            "trading_journal_created": False,
            "production_endpoint_accessed": False,
        },
        "strategy_eligibility": {"status": "NOT_EVALUATED"},
        "strategy_observations": strategy_observations,
    }
    pump = private = None
    closed = threading.Event()
    private_error: queue.SimpleQueue[str] = queue.SimpleQueue()
    private_thread = None
    pending: Future | None = None
    pending_clock: Future | None = None
    try:
        if config.mode is not TestnetMode.STRATEGY or config.initial_quote_allocation_usdt is None:
            raise ValueError(
                "readiness diagnostic requires strategy mode and explicit quote allocation"
            )
        with trace.stage("credential_provider", kind="local"):
            credential = config.credential_provider.load().for_adapter()
            if credential.environment != "testnet":
                raise ValueError("readiness diagnostic requires a Testnet credential")
        with trace.stage("clock_calibration", kind="rest"):
            rest, discipline, wall = _create_testnet_rest_api(
                credential,
                local_clock=clock or _utc_now,
                monotonic=trace.monotonic,
                rest_api_factory=None,
                readiness_trace=trace,
            )
        assert discipline is not None
        with trace.stage("venue_discovery", kind="rest"):
            sent_at = wall()
            discovery = discover_testnet_venue_rules(
                rest,
                symbol=config.symbol,
                source=EventSource("binance-testnet", "rest-exchangeInfo"),
            )
            fee_rules = _discover_testnet_fee_reserve_rules(config, rest)
            clock_evidence = _observed_testnet_clock_evidence(
                discovery=discovery,
                request_started_at=sent_at,
                clock_discipline=discipline,
            )
            if discovery.venue_rules.environment != "testnet":
                raise TestnetOriginIntegrityError("unexpected venue environment")
            exchange_response = getattr(discovery, "exchange_info_response", None)
            rate_limits = (
                exchange_response.body.get("rateLimits", [])
                if exchange_response is not None
                else []
            )
            report["request_weight_limits"] = [
                {name: entry[name] for name in ("interval", "intervalNum", "limit")}
                for entry in rate_limits
                if isinstance(entry, Mapping)
                and entry.get("rateLimitType") == "REQUEST_WEIGHT"
                and all(name in entry for name in ("interval", "intervalNum", "limit"))
            ]
        trace.last_evidence = {"clock": discipline.report()}
        trace.observe_clock(discipline.report())
        account_generation, origin_marker, collect_overlap = _prepare_testnet_origin(
            config, credential, rest, trace=trace
        )
        overlap = collect_overlap()
        initial_executions = overlap.executions
        cursor = max((item.trade_id for item in overlap.executions), default=None)
        report["initial_trade_pages"] = len(overlap.my_trades_pages)
        trade_pages = len(overlap.my_trades_pages)
        report["trade_pages"] = trade_pages
        with trace.stage("private_stream_subscription", kind="websocket"):
            remaining = trace.remaining()
            private = BinanceSpotTestnetUserDataStreamClient(
                WebsocketsTestnetUserStreamTransport(),
                credential,
                clock=wall,
                timestamp_clock=wall,
                monotonic=trace.monotonic,
                config=TestnetUserDataStreamConfig(
                    connection_timeout_seconds=min(10.0, remaining / 2),
                    subscription_timeout_seconds=min(10.0, remaining / 2),
                ),
            ).connect()
            subscribed_at = wall()

        def watch_private() -> None:
            try:
                while not closed.is_set():
                    try:
                        private.receive()
                    except TestnetStreamIdle:
                        continue
            except Exception as error:
                if not closed.is_set():
                    private_error.put(type(error).__name__)

        private_thread = threading.Thread(
            target=watch_private, daemon=True, name="gridlab-readiness-private"
        )
        private_thread.start()
        with trace.stage("public_stream_start", kind="local"):
            pump = _TestnetMarketRecordPump(
                config,
                wall_clock=wall,
                readiness_trace=trace,
                rest_api=rest,
            )

        def revalidate_clock():
            with trace.stage("clock_revalidation", kind="rest"):
                try:
                    if discipline.refresh_due:
                        with trace.stage("clock_recalibration", kind="rest"):
                            if discipline.early_recalibration_due:
                                with trace.stage("clock_early_recalibration", kind="rest"):
                                    return _read_testnet_clock_evidence(discipline, rest, wall)
                            return _read_testnet_clock_evidence(discipline, rest, wall)
                    return _read_testnet_clock_evidence(discipline, rest, wall)
                finally:
                    trace.observe_clock(discipline.report())

        def refresh(generation, previous, *, need_klines):
            bars = previous
            if need_klines:
                with trace.stage("closed_kline_observation", kind="rest"):
                    server = rest.server_time()
                    bars = TestnetKlineBootstrap(
                        config=config,
                        readiness_trace=trace,
                        receipt_clock=wall,
                    ).fetch_initial_window(
                        generation_identity=generation.source_identity,
                        received_at=wall(),
                        venue_server_time_ms=server_time_ms(server.body),
                    )
                    if previous:
                        reconcile_testnet_kline_overlap(
                            previous_closed_klines=previous, replacement_closed_klines=bars
                        )
            updated = collect_overlap(last_trade_id=cursor)
            merge_testnet_executions(initial_executions, updated.executions)
            if any(cursor is None or item.trade_id > cursor for item in updated.executions):
                raise TestnetOriginIntegrityError("unexpected trade during read-only observation")
            return generation.source_identity, bars, updated

        generation = None
        klines: tuple[BinancePublicMarketEvent, ...] = ()
        bbo: dict[str, BinancePublicMarketEvent] = {}
        classified = None
        next_refresh = trace.monotonic()
        next_clock_check = next_refresh
        last_market_failure = None
        read_failure = None
        clock_read_failure = None
        while trace.remaining() > 0:
            if not private_error.empty():
                report["private_stream_failure"] = private_error.get()
                raise TestnetOriginIntegrityError(
                    "private subscription interrupted during observation"
                )
            try:
                record = pump.poll(timeout_seconds=min(0.1, trace.remaining()))
            except TimeoutError:
                record = None
            if isinstance(record, BinanceGenerationStarted):
                generation = record.generation
                bbo.clear()
                last_market_failure = None
            elif isinstance(record, BinanceGenerationClosed):
                generation = None
                bbo.clear()
                last_market_failure = "public_generation_closed"
                trace.observe_market(
                    {
                        "event": "market_continuity",
                        "reason": record.generation.closure_reason or last_market_failure,
                    }
                )
            elif isinstance(record, BinanceConnectorIncident) and record.fatal:
                generation = None
                bbo.clear()
                last_market_failure = str(
                    getattr(record.incident, "kind", "public_market_incident")
                )
                trace.observe_market({"event": "market_continuity", "reason": last_market_failure})
            elif (
                isinstance(record, BinancePublicMarketEvent)
                and generation is not None
                and record.generation_identity == generation.source_identity
            ):
                if (
                    record.best_bid_offer is not None
                    and record.symbol in config.required_bbo_symbols
                ):
                    bbo[record.symbol] = record
                    trace.observe_market({"event": "bbo_selected", "source": record.stream_name})
                if (
                    record.closed_kline is not None
                    and klines
                    and klines[-1].generation_identity == generation.source_identity
                    and record.source_sequence > klines[-1].source_sequence
                ):
                    if record.source_sequence == klines[-1].source_sequence + 60_000:
                        klines = (*klines[1:], record)
                    else:
                        read_failure = "kline_gap_pending_rest_overlap"
                        next_refresh = trace.monotonic()
            elapsed = trace.monotonic()
            if pending is not None and pending.done():
                try:
                    generation_id, observed_bars, overlap = pending.result()
                    trade_pages += len(overlap.my_trades_pages)
                    report["trade_pages"] = trade_pages
                    if generation is not None and generation_id == generation.source_identity:
                        if (
                            not klines
                            or observed_bars[-1].source_sequence >= klines[-1].source_sequence
                        ):
                            klines = observed_bars
                    read_failure = None
                except (
                    TestnetTransportError,
                    TestnetApiError,
                    TestnetClockUnavailable,
                    TimeoutError,
                ) as error:
                    read_failure = type(error).__name__
                pending = None
                next_refresh = elapsed + 1.0
            if pending_clock is not None and pending_clock.done():
                try:
                    clock_evidence = pending_clock.result()
                    clock_read_failure = None
                except (
                    TestnetTransportError,
                    TestnetApiError,
                    TestnetClockUnavailable,
                    TimeoutError,
                ) as error:
                    clock_read_failure = f"clock_read:{type(error).__name__}"
                pending_clock = None
            now = wall()
            clock_report = discipline.report()
            account_age = (now.value - overlap.account_state.received_time.value).total_seconds()
            kline_age = (
                (now.value - klines[-1].received_time.value).total_seconds() if klines else None
            )
            close_age = (
                (
                    now.value
                    - _required(klines[-1].canonical_event, "closed kline").event_time.value
                ).total_seconds()
                if klines
                else None
            )
            reasons = []
            if generation is None:
                reasons.append(last_market_failure or "public_generation_pending")
            if not 0 <= account_age <= _MAX_TESTNET_BBO_AGE_SECONDS:
                reasons.append("account_snapshot_stale")
            ages = {
                symbol: _testnet_quote_age(event, now).total_seconds()
                for symbol, event in bbo.items()
            }
            if not config.required_bbo_symbols.issubset(ages) or any(
                not 0 <= age <= _MAX_TESTNET_BBO_AGE_SECONDS for age in ages.values()
            ):
                reasons.append("current_bbo_unavailable")
            bars_current = bool(
                generation
                and klines
                and klines[-1].generation_identity == generation.source_identity
                and kline_age is not None
                and 0 <= kline_age <= _MAX_TESTNET_STRATEGY_INPUT_AGE_SECONDS
                and close_age is not None
                and 0
                <= close_age
                <= testnet_ingress_capacity_policy().max_freshness.total_seconds()
            )
            if not bars_current:
                reasons.append("closed_kline_evidence_stale")
            if not discipline.placement_ready or clock_evidence.condition.value != "HEALTHY":
                reasons.append(str(clock_report["reason"] or "clock_observation_unhealthy"))
            if clock_read_failure:
                reasons.append(clock_read_failure)
            if read_failure:
                reasons.append(read_failure)
            if not reasons and trace.synchronized_at is None:
                trace.begin_observation(observe_seconds)
            trace.sample(
                tuple(reasons),
                {
                    "account_age_seconds": account_age,
                    "bbo_age_seconds": ages,
                    "bbo_sources": {symbol: event.stream_name for symbol, event in bbo.items()},
                    "strategy_input_age_seconds": kline_age,
                    "latest_bar_close_age_seconds": close_age,
                    "private_subscription_age_seconds": (
                        now.value - subscribed_at.value
                    ).total_seconds(),
                    "kline_source": klines[-1].stream_name if klines else None,
                    "overlap_refresh_pending": pending is not None,
                    "clock_refresh_pending": pending_clock is not None,
                    "clock": clock_report,
                },
            )
            if not reasons and classified != klines[-1].source_event_key:
                assert generation is not None
                classified = klines[-1].source_event_key
                try:
                    with trace.stage("strategy_eligibility", kind="validation"):
                        build_testnet_runtime_seed(
                            config=config,
                            market_data_generation=generation,
                            account_generation=account_generation,
                            account_origin_marker=origin_marker,
                            closed_kline_events=klines,
                            current_best_bid_event=bbo[config.symbol],
                            fee_reserve_best_bid_events=tuple(
                                event for symbol, event in bbo.items() if symbol != config.symbol
                            ),
                            fee_reserve_venue_rules=fee_rules,
                            venue_rules=discovery.venue_rules,
                            rest_evidence=overlap,
                            startup_readiness=TestnetStartupReadinessEvidence(
                                clock_evidence=clock_evidence,
                                private_stream_subscribed_at=subscribed_at,
                                private_stream_subscription_id=private.subscription_id,
                                control_path_observed_at=now,
                            ),
                            decision_time=now,
                        )
                    eligibility: dict[str, object] = {"status": "ELIGIBLE"}
                except TestnetCanonicalPlanRejected as error:
                    eligibility = {
                        "status": "INELIGIBLE",
                        "gates": [
                            {"name": gate.name, "reason": gate.reason}
                            for gate in error.activation.gates
                            if gate.outcome.value != "PASSED"
                        ],
                    }
                except TestnetStartRefusal as error:
                    eligibility = {
                        "status": "REFUSED",
                        "reason_code": error.reason_code,
                        **{
                            name: error.details[name]
                            for name in (
                                "posture",
                                "placement_allowed",
                                "safety_reason_codes",
                                "evidence",
                            )
                            if name in error.details
                        },
                    }
                except (ValueError, RuntimeError) as error:
                    if isinstance(error, TestnetReadinessDeadline):
                        raise
                    eligibility = {
                        "status": "REFUSED",
                        "category": type(error).__name__,
                    }
                report["strategy_eligibility"] = eligibility
                if len(strategy_observations) < 64:
                    strategy_observations.append(
                        {
                            "elapsed_ms": round((elapsed - trace.started) * 1000, 3),
                            **eligibility,
                        }
                    )
            if (
                generation is not None
                and pending_clock is None
                and (
                    elapsed >= next_clock_check
                    or (
                        clock_read_failure is None
                        and (discipline.validation_retry_due or discipline.refresh_due)
                    )
                )
            ):
                next_clock_check = elapsed + 12.0
                pending_clock = _start_testnet_read_task(revalidate_clock)
            if pending is None and generation is not None and elapsed >= next_refresh:
                pending = _start_testnet_read_task(
                    partial(
                        refresh,
                        generation,
                        klines,
                        need_klines=not bars_current or _required(kline_age, "kline age") >= 9.0,
                    )
                )
        report["status"] = "OBSERVED" if trace.synchronized_at is not None else "STARTUP_DEADLINE"
        if trace.synchronized_at is None:
            report["failure"] = {"reason": "startup_deadline_without_technical_readiness"}
    except Exception as error:
        report["status"] = "BLOCKED"
        report["failure"] = {
            **refusal_site(error),
            "reason": (
                str(error)
                if isinstance(error, (TestnetReadinessDeadline, TestnetOriginIntegrityError))
                else type(error).__name__
            ),
        }
    finally:
        trace.finish_sampling()
        report["refresh_pending_at_observation_end"] = pending is not None and not pending.done()
        report["clock_refresh_pending_at_observation_end"] = (
            pending_clock is not None and not pending_clock.done()
        )
        closed.set()
        for label, item in (("public_stream", pump), ("private_stream", private)):
            if item is not None:
                try:
                    item.close()
                except Exception as error:
                    cleanup_failures[label] = type(error).__name__
                    report["cleanup_failures"] = cleanup_failures
        if private_thread is not None:
            private_thread.join(timeout=1.0)
    report["timing"] = trace.report()
    return report


def _run_order_disabled_endurance(
    config: TestnetApplicationConfig,
    *,
    monitor_path: Path,
    observe_seconds: int,
    trace: TestnetReadinessTrace,
    clock: Callable[[], DomainTime] | None,
) -> dict[str, object]:
    """Run the production observation loop with a fresh, shadow allocation."""
    from gridlab.accounting.allocation import Account

    session = start_new_testnet_application(
        config,
        clock=clock,
        readiness_trace=trace,
        order_disabled=True,
    )
    try:
        # A short read-only overlap is collected after the fixed observation window.
        trace.begin_observation(observe_seconds + 30)
        session.active_trace = trace
        report = run_testnet_active_session(
            session,
            None,
            action="observe",
            operator_id="read-only",
            monitor_evidence_file=monitor_path,
            observe_seconds=observe_seconds,
        )
    finally:
        session.close()
    try:
        _refresh_testnet_active_account_overlap(
            session,
            clock=_session_testnet_clock(session, clock),
        )
    except Exception as error:
        report["terminal_account_overlap"] = {"complete": False, "error_type": type(error).__name__}
    else:
        terminal = session.runtime.allocation_projection()
        report["terminal_account_overlap"] = {
            "complete": True,
            "shadow_quote_available": str(terminal.balance(config.quote_asset, Account.AVAILABLE)),
            "shadow_base_inventory": str(terminal.balance(config.base_asset, Account.INVENTORY)),
            "accounting_invariants_pass": terminal.last_invariants.passed,
            "fills": len(terminal.fills),
        }
    report["timing"] = trace.report()
    return report


def main(
    argv: Sequence[str] | None = None,
    *,
    runtime_factory: Callable[[TestnetApplicationConfig], SQLiteModeIsolatedRuntime] | None = None,
    fresh_run_factory: Callable[[TestnetApplicationConfig], TestnetApplicationStartupSession]
    | None = None,
    clock: Callable[[], DomainTime] | None = None,
    environ: Mapping[str, str] | None = None,
    adapter_factory: Callable[..., BinanceTestnetAdapter] | None = None,
    session_runner: Callable[..., dict[str, object]] | None = None,
) -> int:
    """Run the bounded Testnet local operator entry point.

    Credential resolution occurs only after an operator requests a runtime
    command. `config` is secret-free and does not open the database or exchange.
    """
    from gridlab.runtime.testnet import TestnetStartRefusal

    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    configuration = subparsers.add_parser(
        "config", help="print redacted effective Testnet settings"
    )
    configuration.add_argument(
        "--manifest-file",
        type=Path,
        help="validate and show the effective multi-grid Testnet configuration offline",
    )
    diagnostic = subparsers.add_parser(
        "readiness-diagnostic", help="observe Testnet without order authority"
    )
    diagnostic.add_argument(
        "--observe-seconds", type=int, default=75, choices=range(1, 301), metavar="1..300"
    )
    diagnostic.add_argument("--evidence-file", type=Path, required=True)
    observation = subparsers.add_parser(
        "endurance-observation",
        help="observe the real strategy runtime without order authority",
    )
    observation.add_argument("--evidence-file", type=Path, required=True)
    observation.add_argument("--monitor-evidence-file", type=Path, required=True)
    observation.add_argument("--observe-seconds", type=int, choices=(3600, 21600), default=3600)
    for name in (
        "status",
        "plan-preview",
        "start",
        "stop",
        "restart",
        "smoke-second",
        "recover-terminal-identity",
    ):
        command = subparsers.add_parser(name)
        if name == "recover-terminal-identity":
            command.add_argument("--client-order-id", required=True)
            command.add_argument("--native-order-id", type=int, required=True)
        if name == "plan-preview":
            command.add_argument(
                "--refresh",
                action="store_true",
                help="collect fresh Testnet evidence and replace an unadmitted saved preview",
            )
            command.add_argument(
                "--economic-rejection-file",
                type=Path,
                help="write a canonical rejected-plan diagnostic without order authorization",
            )
        if name == "start" or name == "restart":
            command.add_argument("--confirm-start", action="store_true")
            command.add_argument(
                "--monitor-evidence-file",
                type=Path,
                help="write periodic and terminal redacted evidence for continuous strategy operation",
            )
        if name == "start":
            command.add_argument(
                "--checkpoint-after-first-reconciled-order",
                action="store_true",
                help="exit after a reconciled placement for explicit continuation of this same run",
            )
        elif name == "stop":
            command.add_argument("--confirm-stop", action="store_true")
        elif name == "smoke-second":
            command.add_argument("--confirm-smoke-second", action="store_true")
        if name in {"start", "restart", "smoke-second"}:
            command.add_argument("--confirm-plan-digest")
        command.add_argument(
            "--operator-id",
            default=(environ or os.environ).get(
                "GRIDLAB_TESTNET_OPERATOR_ID", "local-testnet-operator"
            ),
        )
        command.add_argument("--evidence-file", type=Path)
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.action == "config" and args.manifest_file is not None:
        from gridlab.runtime.testnet_profiles import load_testnet_account_manifest

        try:
            manifest = load_testnet_account_manifest(args.manifest_file.expanduser())
        except (OSError, ValueError) as error:
            configuration.error(str(error))
        print(json.dumps({**manifest.to_payload(), "order_authority": False}, indent=2))
        return 0

    config = TestnetApplicationConfig.from_environment(environ)
    monitor_path = getattr(args, "monitor_evidence_file", None)
    if (
        monitor_path is None
        and args.action in {"start", "restart"}
        and config.runtime_limits().extended_strategy_duration
    ):
        monitor_path = config.database_path.with_suffix(f".{args.action}.monitor.json")
    monitor_trace = None
    if monitor_path is not None:
        monitor_path = monitor_path.expanduser()
        if config.mode is not TestnetMode.STRATEGY:
            parser.error("active monitoring requires Testnet strategy mode")
        if monitor_path.exists() or any(
            monitor_path.parent.glob(f"{monitor_path.stem}.interval-*")
        ):
            raise FileExistsError("Testnet active monitoring evidence already exists")
        monitor_trace = TestnetReadinessTrace(
            monotonic=time.monotonic,
            startup_seconds=config.readiness_deadline_seconds,
        )
    if getattr(args, "checkpoint_after_first_reconciled_order", False) and (
        config.mode is not TestnetMode.STRATEGY
    ):
        parser.error("restart checkpoint requires Testnet strategy mode")
    if args.action == "config":
        payload = _public_configuration_report(config)
    elif args.action == "recover-terminal-identity":
        if args.evidence_file is not None and args.evidence_file.expanduser().exists():
            raise FileExistsError("Testnet identity recovery evidence path already exists")
        payload = recover_testnet_terminal_identity(
            config,
            client_order_id=args.client_order_id,
            native_order_id=args.native_order_id,
            operator_id=args.operator_id,
            clock=clock,
        )
    elif args.action == "endurance-observation":
        if args.evidence_file.expanduser().exists():
            raise FileExistsError("Testnet observation evidence path already exists")
        assert monitor_path is not None and monitor_trace is not None
        try:
            payload = _run_order_disabled_endurance(
                config,
                monitor_path=monitor_path,
                observe_seconds=args.observe_seconds,
                trace=monitor_trace,
                clock=clock,
            )
        except Exception as error:
            payload = {
                "schema_version": "testnet-order-disabled-endurance/v1",
                "environment": "testnet",
                "order_authority": False,
                "observation_end_reason": "observation_failed",
                "error_type": type(error).__name__,
                "reason_code": getattr(error, "reason_code", None),
                "message": str(error),
                "timing": monitor_trace.report(),
            }
        _write_exclusive_json(args.evidence_file, payload)
        print(json.dumps(payload, sort_keys=True, indent=2))
        return 0 if payload["observation_end_reason"] == "active_window_expired" else 4
    elif args.action == "readiness-diagnostic":
        if args.evidence_file.expanduser().exists():
            raise FileExistsError("Testnet diagnostic evidence path already exists")
        trace = TestnetReadinessTrace(
            monotonic=time.monotonic, startup_seconds=config.readiness_deadline_seconds
        )
        payload = _run_testnet_readiness_diagnostic(
            config, observe_seconds=args.observe_seconds, trace=trace, clock=clock
        )
        _write_exclusive_json(args.evidence_file, payload)
        print(json.dumps(payload, sort_keys=True, indent=2))
        return 0 if payload["status"] == "OBSERVED" else 4
    elif args.action == "plan-preview":
        database_exists = config.database_path.expanduser().exists()
        refresh_preview = bool(getattr(args, "refresh", False))
        if database_exists and runtime_factory is None and not refresh_preview:
            from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime

            preview = SQLiteModeIsolatedRuntime.load_testnet_plan_preview(
                config.database_path.expanduser()
            )
            if preview is None:
                raise RuntimeError("no persisted Testnet plan preview is available")
            payload = _testnet_plan_preview_report(config, preview)
            opened: SQLiteModeIsolatedRuntime | TestnetApplicationStartupSession | None = None
            session = None
        elif runtime_factory is not None:
            opened = runtime_factory(config)
        elif database_exists and refresh_preview and runtime_factory is None:
            try:
                opened = _open_existing_testnet_application_session(config, clock=clock)
            except TestnetFinalReadinessExpired as expired:
                opened = None
                refusal = expired.refusal()
                payload = refusal.report()
                payload["action"] = "plan-preview"
                print(json.dumps(payload, sort_keys=True, indent=2))
                return 4
            except TestnetStartRefusal as refusal:
                payload = refusal.report()
                payload["action"] = "plan-preview"
                print(json.dumps(payload, sort_keys=True, indent=2))
                return 4
        elif not database_exists:
            startup_trace = (
                TestnetReadinessTrace(
                    monotonic=time.monotonic, startup_seconds=config.readiness_deadline_seconds
                )
                if fresh_run_factory is None
                else None
            )
            try:
                opened = (fresh_run_factory or start_new_testnet_application)(
                    config,
                    **(
                        {"clock": clock, "readiness_trace": startup_trace}
                        if startup_trace is not None
                        else {}
                    ),
                )
            except TestnetMarketStartupIncident as incident_error:
                payload = _startup_incident_report(config, incident_error)
                if startup_trace is not None:
                    payload["timing"] = startup_trace.report()
                destination = getattr(args, "evidence_file", None)
                if destination is None and startup_trace is not None:
                    destination = config.database_path.with_suffix(".startup-timing-refusal.json")
                if destination is not None:
                    destination = destination.expanduser()
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_text(
                        json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8"
                    )
                print(json.dumps(payload, sort_keys=True, indent=2))
                return 3
            except TestnetCanonicalPlanRejected as rejected:
                payload = _testnet_economic_rejection_report(config, rejected)
                if startup_trace is not None:
                    payload["timing"] = startup_trace.report()
                destination = getattr(args, "economic_rejection_file", None)
                if destination is None:
                    database_path = config.database_path.expanduser()
                    destination = database_path.with_suffix(
                        database_path.suffix + ".economic-rejection.json"
                    )
                payload["economic_rejection_file"] = str(destination.expanduser())
                _write_exclusive_json(destination, payload)
                print(json.dumps(payload, sort_keys=True, indent=2))
                return 2
            except TestnetStartRefusal as refusal:
                payload = refusal.report()
                payload["action"] = "plan-preview"
                if startup_trace is not None:
                    payload["timing"] = startup_trace.report()
                destination = getattr(args, "evidence_file", None)
                if destination is None and startup_trace is not None:
                    destination = config.database_path.with_suffix(".startup-timing-refusal.json")
                if destination is not None:
                    destination = destination.expanduser()
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_text(
                        json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8"
                    )
                print(json.dumps(payload, sort_keys=True, indent=2))
                return 4
            except Exception as error:
                if startup_trace is None:
                    raise
                payload = {
                    "schema_version": "testnet-startup-timing-refusal/v1",
                    "action": "plan-preview",
                    "status": "REFUSED",
                    "order_actions": "none",
                    "reason_code": type(error).__name__,
                    "failure": refusal_site(error),
                    "timing": startup_trace.report(),
                }
                destination = args.evidence_file or config.database_path.with_suffix(
                    ".startup-timing-refusal.json"
                )
                _write_exclusive_json(destination, payload)
                print(json.dumps(payload, sort_keys=True, indent=2))
                return 4
        if not (database_exists and runtime_factory is None and not refresh_preview):
            session = opened if isinstance(opened, TestnetApplicationStartupSession) else None
            runtime = (
                opened.runtime if isinstance(opened, TestnetApplicationStartupSession) else opened
            )
            operator_clock = _session_testnet_clock(session, clock)
            try:
                diagnostic_readiness = None
                if (
                    session is not None
                    and getattr(runtime, "is_testnet_diagnostic_order", False) is True
                ):
                    diagnostic_readiness = session.current_diagnostic_readiness(
                        control_path_observed_at=operator_clock()
                    )
                previewed_at = operator_clock()
                preview = (
                    None if refresh_preview else getattr(runtime, "testnet_plan_preview", None)
                )
                if preview is None and (
                    not database_exists or runtime_factory is not None or refresh_preview
                ):
                    preview_writer = getattr(runtime, "testnet_initial_plan_preview", None)
                    if callable(preview_writer):
                        preview_kwargs: dict[str, object] = {
                            "previewed_at": previewed_at,
                            "expires_at": DomainTime(
                                previewed_at.value
                                + timedelta(seconds=min(120, config.readiness_deadline_seconds))
                            ),
                        }
                        if diagnostic_readiness is not None:
                            preview_kwargs["diagnostic_readiness"] = diagnostic_readiness
                        elif session is not None and runtime_factory is None:
                            preview_kwargs["safety_evaluation"] = session.current_safety_evaluation(
                                control_path_observed_at=previewed_at
                            )
                        preview = preview_writer(**preview_kwargs)
                if preview is None:
                    raise RuntimeError("no persisted Testnet plan preview is available")
                payload = _testnet_plan_preview_report(
                    config,
                    preview,
                    economic_diagnostic=(
                        session.economic_diagnostic if session is not None else None
                    ),
                )
                if config.fill_observation_candidate is not None:
                    assert runtime is not None
                    payload["selected_buy_cycle_economics"] = _economic_json_value(
                        runtime.testnet_reviewed_initial_buy_cycles()
                    )
                if session is not None and session.clock_discipline is not None:
                    payload["clock_sync"] = session.clock_discipline.report()
            except TestnetStartRefusal as refusal:
                _retain_testnet_refusal_clock(
                    refusal, session.clock_discipline if session is not None else None
                )
                payload = refusal.report()
                payload["action"] = "plan-preview"
                destination = getattr(args, "evidence_file", None)
                if destination is not None:
                    destination = destination.expanduser()
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_text(
                        json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8"
                    )
                print(json.dumps(payload, sort_keys=True, indent=2))
                return 4
            finally:
                if session is not None:
                    session.close()
    else:
        confirmation = bool(
            getattr(args, "confirm_start", False)
            or getattr(args, "confirm_stop", False)
            or getattr(args, "confirm_smoke_second", False)
        )
        if args.action in {"start", "stop", "restart", "smoke-second"} and not confirmation:
            parser.error(f"{args.action} requires its explicit confirmation flag")
        if args.action in {"start", "restart", "smoke-second"} and not getattr(
            args, "confirm_plan_digest", None
        ):
            parser.error(
                f"{args.action} requires --confirm-plan-digest from the persisted plan preview"
            )
        database_exists = config.database_path.expanduser().exists()
        if args.action == "status" and not database_exists:
            payload = _not_initialized_report(config)
        else:
            if args.action in {"stop", "restart"} and not database_exists:
                raise FileNotFoundError(
                    "Testnet runtime is not initialized; no credentials or network calls were made"
                )
            if (
                args.action == "start"
                and not database_exists
                and runtime_factory is None
                and fresh_run_factory is None
            ):
                raise FileNotFoundError(
                    "Testnet runtime is not initialized; run `plan-preview` first to create and review the bounded plan"
                )
            if runtime_factory is not None:
                opened = runtime_factory(config)
            elif args.action == "start" and not database_exists:
                opened = (fresh_run_factory or start_new_testnet_application)(
                    config,
                    **({"clock": clock} if fresh_run_factory is None else {}),
                )
            elif args.action == "status":
                opened = _open_local_testnet_runtime(config)
            elif args.action in {"start", "stop", "restart", "smoke-second"}:
                try:
                    session_options: _SessionOptions = {}
                    if args.action == "stop":
                        session_options["cancel_only"] = True
                    if monitor_trace is not None:
                        session_options["monitor_trace"] = monitor_trace
                    opened = _open_existing_testnet_application_session(
                        config,
                        clock=clock,
                        **session_options,
                    )
                except (TestnetStartRefusal, TestnetMarketStartupIncident) as reopen_refusal:
                    if args.action not in {"start", "restart"}:
                        raise
                    if isinstance(reopen_refusal, TestnetMarketStartupIncident):
                        refusal_payload = _startup_incident_report(config, reopen_refusal)
                        refusal_payload["action"] = args.action
                        refusal_code = 3
                    else:
                        refusal_payload = reopen_refusal.report()
                        refusal_payload["action"] = args.action
                        refusal_code = 4
                    refusal_payload["stop_latched_after_refusal"] = False
                    destination = getattr(args, "evidence_file", None)
                    if destination is not None:
                        destination = destination.expanduser()
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        destination.write_text(
                            json.dumps(refusal_payload, sort_keys=True, indent=2) + "\n",
                            encoding="utf-8",
                        )
                    print(json.dumps(refusal_payload, sort_keys=True, indent=2))
                    return refusal_code
            else:
                opened = _open_existing_testnet_runtime(config)
            session = opened if isinstance(opened, TestnetApplicationStartupSession) else None
            runtime = (
                opened.runtime if isinstance(opened, TestnetApplicationStartupSession) else opened
            )
            operator_clock = _session_testnet_clock(session, clock)
            dispatch_started = False
            try:
                safety_evaluation_factory = None
                strategy_eligibility_check = None
                diagnostic_readiness_factory = None
                if session is not None and args.action in {"start", "restart"}:
                    if getattr(runtime, "is_testnet_diagnostic_order", False) is True:

                        def diagnostic_readiness_factory(observed_at: DomainTime):
                            return session.current_diagnostic_readiness(
                                control_path_observed_at=observed_at
                            )
                    elif runtime_factory is None:

                        def safety_evaluation_factory(observed_at: DomainTime):
                            return session.current_safety_evaluation(
                                control_path_observed_at=observed_at
                            )

                        def strategy_eligibility_check(checked_at: DomainTime) -> None:
                            session.require_strategy_still_eligible(at=checked_at)

                payload = TestnetApplicationControl(
                    config=config,
                    clock=operator_clock,
                ).invoke(
                    runtime,
                    action=args.action,
                    operator_id=args.operator_id,
                    confirmed=confirmation,
                    confirmed_plan_digest=getattr(args, "confirm_plan_digest", None),
                    safety_evaluation_factory=safety_evaluation_factory,
                    strategy_eligibility_check=strategy_eligibility_check,
                    diagnostic_readiness_factory=diagnostic_readiness_factory,
                    refresh_strategy_readiness=(
                        session.refresh_strategy_readiness if session is not None else None
                    ),
                )
                if (
                    session is not None
                    and args.action == "stop"
                    and getattr(runtime, "testnet_plan_authorization", None) is None
                ):
                    payload = _testnet_unadmitted_stop_report(
                        session,
                        clock=operator_clock,
                        payload=payload,
                    )
                elif session is not None:
                    preview = getattr(runtime, "testnet_plan_preview", None)
                    authorization = getattr(runtime, "testnet_plan_authorization", None)
                    if preview is None or authorization is None:
                        raise RuntimeError(
                            "Testnet run has no saved plan authorization for its session"
                        )
                    cancel_only = args.action == "stop"
                    confirmed_digest = (
                        preview.preview_digest if cancel_only else args.confirm_plan_digest
                    )
                    if adapter_factory is None:
                        adapter = build_confirmed_testnet_adapter(
                            config,
                            runtime,
                            session.credential,
                            preview,
                            confirmed_preview_digest=confirmed_digest,
                            operator_id=authorization.operator_id,
                            confirmed_at=operator_clock(),
                            cancel_only=cancel_only,
                            continued_plan=args.action == "restart",
                            clock=session.clock_discipline,
                        )
                    else:
                        adapter = adapter_factory(
                            config,
                            runtime,
                            session.credential,
                            preview,
                            confirmed_preview_digest=confirmed_digest,
                            operator_id=authorization.operator_id,
                            confirmed_at=operator_clock(),
                            cancel_only=cancel_only,
                            continued_plan=args.action == "restart",
                        )
                    runner = session_runner or run_testnet_active_session
                    dispatch_started = True
                    runner_options: _RunnerOptions = {}
                    if getattr(args, "checkpoint_after_first_reconciled_order", False):
                        runner_options["checkpoint_after_first_reconciled_order"] = True
                    if monitor_path is not None:
                        runner_options["monitor_evidence_file"] = monitor_path
                    payload = runner(
                        session,
                        adapter,
                        action=args.action,
                        operator_id=args.operator_id,
                        clock=operator_clock,
                        stop_command_applied=args.action == "stop",
                        **runner_options,
                    )
            except Exception as start_error:
                stop_latched = False
                if session is not None and args.action in {"start", "restart"}:
                    try:
                        TestnetApplicationControl(
                            config=config,
                            clock=operator_clock,
                        ).invoke(
                            runtime,
                            action="stop",
                            operator_id=args.operator_id,
                            confirmed=True,
                        )
                        stop_latched = True
                    except Exception:
                        pass
                start_refusal = _start_refusal_from(
                    start_error,
                    action=args.action,
                    dispatch_started=dispatch_started,
                )
                if start_refusal is None:
                    raise
                _retain_testnet_refusal_clock(
                    start_refusal, session.clock_discipline if session is not None else None
                )
                refusal_payload = start_refusal.report()
                refusal_payload["action"] = args.action
                refusal_payload["stop_latched_after_refusal"] = stop_latched
                refusal_payload["next_step"] = (
                    "A refused START latches STOP for this run; review the reason, then "
                    "create a new plan-preview run if the condition is legitimate to retry."
                )
                destination = getattr(args, "evidence_file", None)
                if destination is not None:
                    destination = destination.expanduser()
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_text(
                        json.dumps(refusal_payload, sort_keys=True, indent=2) + "\n",
                        encoding="utf-8",
                    )
                print(json.dumps(refusal_payload, sort_keys=True, indent=2))
                return 4
            finally:
                if session is not None:
                    session.close()
    rendered = json.dumps(payload, sort_keys=True, indent=2)
    if getattr(args, "evidence_file", None) is not None:
        final_destination: Path = args.evidence_file.expanduser()
        final_destination.parent.mkdir(parents=True, exist_ok=True)
        final_destination.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


def _public_configuration_report(config: TestnetApplicationConfig) -> dict[str, object]:
    limits = config.runtime_limits()
    return {
        "schema_version": "testnet-application-config-report/v1",
        "environment": "testnet",
        "mode": config.mode.value,
        "symbol": config.symbol,
        "database": str(config.database_path),
        "market_data_source": _TESTNET_MARKET_SOURCE,
        "market_data_rest_base_url": config.market_data_config().rest_api_base_url,
        "market_data_websocket_url": config.market_data_config().websocket_url,
        "testnet_kline_queue_age_seconds": config.market_data_config().testnet_kline_queue_age_seconds,
        "readiness_deadline_seconds": limits.readiness_deadline_seconds,
        "active_duration_seconds": limits.active_duration_seconds,
        "active_session_profile": "extended_strategy"
        if limits.extended_strategy_duration
        else limits.purpose,
        "strategy_profile": TESTNET_FILL_OBSERVATION_PROFILE
        if config.fill_observation_candidate
        else "baseline",
        "fill_observation_candidate": config.fill_observation_candidate,
        "strategy_rung_count": config.strategy_rung_count,
        "strategy_geometry": dict(
            zip(
                (
                    "normal_half_width",
                    "high_volatility_half_width",
                    "maximum_half_width",
                    "maximum_upward_shift",
                ),
                config.strategy_geometry,
                strict=True,
            )
        ),
        "max_open_managed_orders": limits.max_open_managed_orders,
        "max_new_placement_intents": limits.max_new_placement_intents,
        "max_order_quote_notional_usdt": str(limits.max_order_quote_notional.decimal),
        "max_cumulative_quote_notional_usdt": (
            str(limits.max_cumulative_quote_notional.decimal)
            if limits.max_cumulative_quote_notional is not None
            else None
        ),
        "max_managed_capital_usdt": str(limits.max_managed_capital_quote_equivalent.decimal),
        "fee_headroom_usdt": str(limits.fee_headroom_quote_equivalent.decimal),
        "grid_quote_principal_usdt": (
            str(config.grid_quote_principal_usdt)
            if config.grid_quote_principal_usdt is not None
            else None
        ),
        "initial_quote_allocation_usdt": (
            str(config.initial_quote_allocation_usdt)
            if config.initial_quote_allocation_usdt is not None
            else None
        ),
        "initial_base_allocation": str(config.initial_base_allocation),
        "marketable_limit_deviation_bps": config.marketable_limit_deviation_bps,
        "capital_accounting_definition": config.capital_accounting_definition,
        "fee_reserves": [
            {
                "asset": reserve.asset,
                "quantity": str(reserve.quantity),
                "mark_symbol": f"{reserve.asset}USDT",
            }
            for reserve in config.fee_reserves
        ],
        "credentials_resolved": False,
    }


def _not_initialized_report(config: TestnetApplicationConfig) -> dict[str, object]:
    return {
        "schema_version": "testnet-application-status/v1",
        "environment": "testnet",
        "initialized": False,
        "runtime_phase": "NOT_INITIALIZED",
        "database": str(config.database_path),
        "credentials_resolved": False,
        "network_access": False,
    }


def _economic_json_value(value: object) -> object:
    """Render exact canonical operands without losing decimal kind or value."""
    from collections.abc import Mapping as MappingType

    from gridlab.canonical.values import ExactDecimal

    if isinstance(value, ExactDecimal):
        return value.identity_payload()
    if isinstance(value, DomainTime):
        return value.identity_payload()
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _economic_json_value(getattr(value, item.name)) for item in fields(value)
        }
    if isinstance(value, MappingType):
        return {str(key): _economic_json_value(item) for key, item in value.items()}
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (tuple, list)):
        return [_economic_json_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"unsupported economic diagnostic value: {type(value).__name__}")


def _testnet_economic_rejection_report(
    config: TestnetApplicationConfig,
    rejection: TestnetCanonicalPlanRejected,
) -> dict[str, object]:
    activation = rejection.activation
    return {
        "schema_version": "testnet-canonical-economic-rejection/v1",
        "environment": "testnet",
        "mode": config.mode.value,
        "symbol": config.symbol,
        "lifecycle_action": "plan-preview",
        "status": "REJECTED",
        "actionable": False,
        "start_authorization_allowed": False,
        "order_submission_authorized": False,
        "preview_digest": None,
        "plan_authorization": None,
        "epoch_id": getattr(getattr(activation, "epoch", None), "epoch_id", None),
        "activation_lifecycle": getattr(getattr(activation, "lifecycle", None), "value", None),
        "ladder_placement_allowed": bool(getattr(activation, "ladder_placement_allowed", False)),
        "failed_gates": [
            {
                "name": gate.name,
                "outcome": getattr(gate.outcome, "value", str(gate.outcome)),
                "reason": gate.reason,
            }
            for gate in getattr(activation, "gates", ())
            if getattr(getattr(gate, "outcome", None), "value", None) != "PASSED"
        ],
        "economic_diagnostic": _economic_json_value(rejection.economic_diagnostic),
        "reason": str(rejection),
        "credentials_included": False,
        "secrets_included": False,
    }


def _write_exclusive_json(destination: Path, payload: Mapping[str, object]) -> None:
    path = destination.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, sort_keys=True, indent=2)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(rendered + "\n")


def _testnet_plan_preview_report(
    config: TestnetApplicationConfig,
    preview: TestnetPlanPreview,
    *,
    economic_diagnostic: InitialEpochEconomicDiagnostic | None = None,
) -> dict[str, object]:
    from gridlab.runtime.testnet import TestnetPlanPreview

    if type(preview) is not TestnetPlanPreview:
        raise TypeError("runtime returned an invalid Testnet plan preview")
    return {
        "schema_version": "testnet-application-plan-preview/v1",
        "environment": "testnet",
        "initialized": config.database_path.expanduser().exists(),
        "lifecycle_action": "plan-preview",
        "start_confirmed": False,
        "plan_confirmation_required": True,
        "preview_digest": preview.preview_digest,
        "configuration_id": preview.configuration_id,
        "fill_observation_candidate": config.fill_observation_candidate,
        "epoch_id": preview.epoch_id,
        "generation_id": preview.generation_id,
        "venue_rules_id": preview.venue_rules_id,
        "symbol": preview.symbol,
        "rung_count": preview.rung_count,
        "gross_base_quantity": str(preview.gross_base.decimal),
        "gross_quote_notional_usdt": str(preview.gross_quote.decimal),
        "intent_fingerprint": getattr(preview, "intent_fingerprint", None),
        "exact_order_terms": [
            {
                "intent_fingerprint": item.intent_fingerprint,
                "managed_order_id": item.managed_order_id,
                "client_order_id": item.client_order_id,
                "symbol": item.symbol,
                "side": item.side,
                "quantity": item.quantity.canonical,
                "price": item.price.canonical,
                "quote_notional_usdt": item.notional.canonical,
                "order_style": item.order_style,
                "order_type": item.order_type,
                "time_in_force": item.time_in_force,
                "aggressive_allowed": item.aggressive_allowed,
                "wire_parameters": [list(pair) for pair in item.wire_parameters],
            }
            for item in getattr(preview, "order_intents", ())
        ],
        "previewed_at": preview.previewed_at.identity_payload(),
        "expires_at": preview.expires_at.identity_payload(),
        "economic_assessment": (
            _economic_json_value(economic_diagnostic) if economic_diagnostic is not None else None
        ),
        "confirm_command": (
            "start --confirm-start --confirm-plan-digest " + preview.preview_digest
        ),
        "credentials_included": False,
    }


if __name__ == "__main__":
    raise SystemExit(main())
