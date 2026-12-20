"""Strict, path-independent identities for opt-in multi-grid Testnet campaigns."""

from __future__ import annotations

import json
from collections.abc import Set
from dataclasses import dataclass
from decimal import InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping

from gridlab.canonical._identity import content_identity
from gridlab.canonical.configuration import Spacing
from gridlab.canonical.values import ExactDecimal


_MANIFEST_SCHEMA = "testnet-account-manifest/v1"
_PROFILE_SCHEMA = "testnet-grid-profile/v1"
_QUOTE_KIND = "quote_quantity"
_MANIFEST_KEYS = frozenset(
    {
        "purpose",
        "order_authority",
        "account_fixture",
        "environment",
        "quote_asset",
        "total_quote",
        "outside_quote",
        "max_open_buy_notional",
        "grids",
    }
)
_GRID_BINDING_KEYS = frozenset({"grid_id", "allocation_id", "allocated_quote", "profile_file"})
_PROFILE_KEYS = frozenset(
    {
        "purpose",
        "order_authority",
        "grid_id",
        "symbol",
        "level_count_including_bounds",
        "spacing",
        "principal_usdt",
        "fee_reserve_usdt_within_allocation",
        "local_max_open_buy_notional_usdt",
        "closed_candle_interval",
    }
)


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


def _load_json(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as source:
            value = json.load(
                source,
                object_pairs_hook=_strict_object,
                parse_constant=_reject_json_constant,
            )
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"invalid JSON in {path.name}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return value


def _keys(
    payload: Mapping[str, Any],
    expected: Set[str],
    *,
    name: str,
    optional: frozenset[str] = frozenset(),
) -> None:
    unknown = set(payload) - expected
    missing = expected - set(payload) - optional
    if unknown:
        raise ValueError(f"{name} contains unsupported fields: {', '.join(sorted(unknown))}")
    if missing:
        raise ValueError(f"{name} is missing fields: {', '.join(sorted(missing))}")


def _text(payload: Mapping[str, Any], key: str, *, name: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{name}.{key} must be a non-empty trimmed string")
    return value


def _decimal(value: Any, *, name: str, positive: bool = True) -> ExactDecimal:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a source-exact decimal string")
    try:
        result = ExactDecimal.parse(value, kind=_QUOTE_KIND)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a valid canonical decimal string") from exc
    if positive and result.decimal <= 0:
        raise ValueError(f"{name} must be positive")
    if not positive and result.decimal < 0:
        raise ValueError(f"{name} must be non-negative")
    return result


def _identity_decimal(payload: Any, *, name: str, positive: bool = True) -> ExactDecimal:
    if not isinstance(payload, dict) or set(payload) != {"kind", "value"}:
        raise ValueError(f"{name} must contain only kind and value")
    if payload.get("kind") != _QUOTE_KIND:
        raise ValueError(f"{name} must use exact kind {_QUOTE_KIND}")
    return _decimal(payload.get("value"), name=name, positive=positive)


def _identity_text(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty trimmed string")
    return value


@dataclass(frozen=True, slots=True)
class TestnetGridProfile:
    """Immutable effective strategy profile bound to exactly one allocation."""

    grid_id: str
    symbol: str
    allocation_id: str
    allocated_quote: ExactDecimal
    level_count_including_bounds: int
    spacing: Spacing
    principal_quote: ExactDecimal
    fee_reserve_quote: ExactDecimal
    local_max_open_buy_notional: ExactDecimal
    candle_interval: str
    schema_version: str = _PROFILE_SCHEMA

    def __post_init__(self) -> None:
        for field in ("grid_id", "allocation_id"):
            _identity_text(getattr(self, field), name=field)
        if (
            not isinstance(self.symbol, str)
            or not self.symbol.isascii()
            or not self.symbol.isalnum()
        ):
            raise ValueError("symbol must be an uppercase USDT Spot symbol")
        if self.symbol != self.symbol.upper() or not self.symbol.endswith("USDT"):
            raise ValueError("symbol must be an uppercase USDT Spot symbol")
        base_asset = self.symbol[:-4]
        if not base_asset or base_asset == "USDT":
            raise ValueError("symbol must contain a non-empty base asset before USDT")
        if (
            type(self.level_count_including_bounds) is not int
            or self.level_count_including_bounds < 2
        ):
            raise ValueError("level_count_including_bounds must be an integer of at least two")
        if not isinstance(self.spacing, Spacing):
            raise TypeError("spacing must be a canonical Spacing value")
        if self.candle_interval != "1m":
            raise ValueError("only the closed one-minute candle interval is supported")
        if self.schema_version != _PROFILE_SCHEMA:
            raise ValueError("unsupported Testnet grid profile schema")
        for name in (
            "allocated_quote",
            "principal_quote",
            "fee_reserve_quote",
            "local_max_open_buy_notional",
        ):
            value = getattr(self, name)
            if not isinstance(value, ExactDecimal) or value.kind != _QUOTE_KIND:
                raise ValueError(f"{name} must be an exact {_QUOTE_KIND}")
            if value.decimal <= 0:
                raise ValueError(f"{name} must be positive")
        if Fraction(self.principal_quote.decimal) + Fraction(
            self.fee_reserve_quote.decimal
        ) > Fraction(self.allocated_quote.decimal):
            raise ValueError("principal and fee reserve exceed the grid allocation")
        if self.principal_quote.decimal > self.local_max_open_buy_notional.decimal:
            raise ValueError("principal exceeds the grid's local open BUY limit")

    @property
    def effective_profile_id(self) -> str:
        return content_identity("testnet-grid-effective-profile/v1", self._identity_value())

    def _identity_value(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "grid_id": self.grid_id,
            "symbol": self.symbol,
            "allocation_id": self.allocation_id,
            "allocated_quote": self.allocated_quote,
            "level_count_including_bounds": self.level_count_including_bounds,
            "spacing": self.spacing,
            "principal_quote": self.principal_quote,
            "fee_reserve_quote": self.fee_reserve_quote,
            "local_max_open_buy_notional": self.local_max_open_buy_notional,
            "candle_interval": self.candle_interval,
        }

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "grid_id": self.grid_id,
            "symbol": self.symbol,
            "allocation_id": self.allocation_id,
            "allocated_quote": self.allocated_quote.to_payload(),
            "level_count_including_bounds": self.level_count_including_bounds,
            "spacing": self.spacing.value,
            "principal_quote": self.principal_quote.to_payload(),
            "fee_reserve_quote": self.fee_reserve_quote.to_payload(),
            "local_max_open_buy_notional": self.local_max_open_buy_notional.to_payload(),
            "candle_interval": self.candle_interval,
            "effective_profile_id": self.effective_profile_id,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> TestnetGridProfile:
        expected = {
            "schema_version",
            "grid_id",
            "symbol",
            "allocation_id",
            "allocated_quote",
            "level_count_including_bounds",
            "spacing",
            "principal_quote",
            "fee_reserve_quote",
            "local_max_open_buy_notional",
            "candle_interval",
            "effective_profile_id",
        }
        if not isinstance(payload, dict):
            raise ValueError("effective grid profile payload must be an object")
        _keys(payload, expected, name="effective grid profile")
        spacing = payload["spacing"]
        try:
            spacing_value = Spacing(spacing)
        except (ValueError, TypeError) as exc:
            raise ValueError("effective grid profile has unsupported spacing") from exc
        profile = cls(
            schema_version=_identity_text(payload["schema_version"], name="schema_version"),
            grid_id=_identity_text(payload["grid_id"], name="grid_id"),
            symbol=_identity_text(payload["symbol"], name="symbol"),
            allocation_id=_identity_text(payload["allocation_id"], name="allocation_id"),
            allocated_quote=_identity_decimal(payload["allocated_quote"], name="allocated_quote"),
            level_count_including_bounds=payload["level_count_including_bounds"],
            spacing=spacing_value,
            principal_quote=_identity_decimal(payload["principal_quote"], name="principal_quote"),
            fee_reserve_quote=_identity_decimal(
                payload["fee_reserve_quote"], name="fee_reserve_quote"
            ),
            local_max_open_buy_notional=_identity_decimal(
                payload["local_max_open_buy_notional"], name="local_max_open_buy_notional"
            ),
            candle_interval=_identity_text(payload["candle_interval"], name="candle_interval"),
        )
        if payload["effective_profile_id"] != profile.effective_profile_id:
            raise ValueError("effective grid profile digest does not match its content")
        return profile


@dataclass(frozen=True, slots=True)
class TestnetAccountManifest:
    """Immutable normalized account policy and its complete grid profile set."""

    logical_account_id: str
    quote_asset: str
    total_quote: ExactDecimal
    unallocated_quote: ExactDecimal
    max_open_buy_notional: ExactDecimal
    grids: tuple[TestnetGridProfile, ...]
    environment: str = "testnet"
    schema_version: str = _MANIFEST_SCHEMA

    def __post_init__(self) -> None:
        _identity_text(self.logical_account_id, name="logical_account_id")
        if self.environment != "testnet":
            raise ValueError("only the Testnet environment is supported")
        if self.quote_asset != "USDT":
            raise ValueError("only USDT quote asset is supported")
        if self.schema_version != _MANIFEST_SCHEMA:
            raise ValueError("unsupported Testnet account manifest schema")
        if not isinstance(self.grids, tuple) or not 1 <= len(self.grids) <= 5:
            raise ValueError("manifest must contain between one and five grids")
        if any(not isinstance(grid, TestnetGridProfile) for grid in self.grids):
            raise TypeError("manifest grids must be TestnetGridProfile values")
        for field in ("total_quote", "unallocated_quote", "max_open_buy_notional"):
            value = getattr(self, field)
            if not isinstance(value, ExactDecimal) or value.kind != _QUOTE_KIND:
                raise ValueError(f"{field} must be an exact {_QUOTE_KIND}")
        if self.total_quote.decimal <= 0 or self.unallocated_quote.decimal < 0:
            raise ValueError("total quote must be positive and unallocated quote non-negative")
        if self.max_open_buy_notional.decimal <= 0:
            raise ValueError("max open BUY notional must be positive")
        grid_ids = [grid.grid_id for grid in self.grids]
        allocation_ids = [grid.allocation_id for grid in self.grids]
        symbols = [grid.symbol for grid in self.grids]
        if len(set(grid_ids)) != len(grid_ids):
            raise ValueError("grid IDs must be unique")
        if len(set(allocation_ids)) != len(allocation_ids):
            raise ValueError("allocation IDs must be unique")
        if len(set(symbols)) != len(symbols):
            raise ValueError("active symbols must be unique")
        if any(
            grid.local_max_open_buy_notional.decimal > self.max_open_buy_notional.decimal
            for grid in self.grids
        ):
            raise ValueError("a grid local BUY limit exceeds the account limit")
        allocated = sum(
            (Fraction(grid.allocated_quote.decimal) for grid in self.grids), Fraction(0)
        )
        if allocated + Fraction(self.unallocated_quote.decimal) != Fraction(
            self.total_quote.decimal
        ):
            raise ValueError("grid allocations and unallocated quote must equal total quote")
        object.__setattr__(self, "grids", tuple(sorted(self.grids, key=lambda grid: grid.grid_id)))

    @property
    def manifest_id(self) -> str:
        return content_identity("testnet-account-manifest/v1", self._identity_value())

    def _identity_value(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "environment": self.environment,
            "logical_account_id": self.logical_account_id,
            "quote_asset": self.quote_asset,
            "total_quote": self.total_quote,
            "unallocated_quote": self.unallocated_quote,
            "max_open_buy_notional": self.max_open_buy_notional,
            "grids": [grid.effective_profile_id for grid in self.grids],
        }

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "environment": self.environment,
            "logical_account_id": self.logical_account_id,
            "quote_asset": self.quote_asset,
            "total_quote": self.total_quote.to_payload(),
            "unallocated_quote": self.unallocated_quote.to_payload(),
            "max_open_buy_notional": self.max_open_buy_notional.to_payload(),
            "grids": [grid.to_payload() for grid in self.grids],
            "manifest_id": self.manifest_id,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> TestnetAccountManifest:
        expected = {
            "schema_version",
            "environment",
            "logical_account_id",
            "quote_asset",
            "total_quote",
            "unallocated_quote",
            "max_open_buy_notional",
            "grids",
            "manifest_id",
        }
        if not isinstance(payload, dict):
            raise ValueError("account manifest payload must be an object")
        _keys(payload, expected, name="account manifest")
        raw_grids = payload["grids"]
        if not isinstance(raw_grids, list):
            raise ValueError("account manifest grids must be a list")
        manifest = cls(
            schema_version=_identity_text(payload["schema_version"], name="schema_version"),
            environment=_identity_text(payload["environment"], name="environment"),
            logical_account_id=_identity_text(
                payload["logical_account_id"], name="logical_account_id"
            ),
            quote_asset=_identity_text(payload["quote_asset"], name="quote_asset"),
            total_quote=_identity_decimal(payload["total_quote"], name="total_quote"),
            unallocated_quote=_identity_decimal(
                payload["unallocated_quote"], name="unallocated_quote", positive=False
            ),
            max_open_buy_notional=_identity_decimal(
                payload["max_open_buy_notional"], name="max_open_buy_notional"
            ),
            grids=tuple(TestnetGridProfile.from_payload(grid) for grid in raw_grids),
        )
        if payload["manifest_id"] != manifest.manifest_id:
            raise ValueError("account manifest digest does not match its content")
        return manifest


def _source_profile(
    payload: Mapping[str, Any],
    *,
    binding: Mapping[str, Any],
    purpose: str,
) -> TestnetGridProfile:
    _keys(payload, _PROFILE_KEYS, name="grid profile")
    if payload["purpose"] != purpose or payload["order_authority"] is not False:
        raise ValueError(f"grid profile must have purpose {purpose!r} and no order authority")
    grid_id = _text(payload, "grid_id", name="grid profile")
    if grid_id != binding["grid_id"]:
        raise ValueError("profile grid_id does not match its allocation binding")
    spacing_value = payload["spacing"]
    if not isinstance(spacing_value, str):
        raise ValueError("spacing must be a supported name")
    try:
        spacing = Spacing(spacing_value)
    except ValueError as exc:
        raise ValueError(f"unsupported spacing: {spacing_value}") from exc
    return TestnetGridProfile(
        grid_id=grid_id,
        symbol=_text(payload, "symbol", name="grid profile"),
        allocation_id=_text(binding, "allocation_id", name="grid binding"),
        allocated_quote=_decimal(binding["allocated_quote"], name="allocated_quote"),
        level_count_including_bounds=payload["level_count_including_bounds"],
        spacing=spacing,
        principal_quote=_decimal(payload["principal_usdt"], name="principal_usdt"),
        fee_reserve_quote=_decimal(
            payload["fee_reserve_usdt_within_allocation"],
            name="fee_reserve_usdt_within_allocation",
        ),
        local_max_open_buy_notional=_decimal(
            payload["local_max_open_buy_notional_usdt"],
            name="local_max_open_buy_notional_usdt",
        ),
        candle_interval=_text(payload, "closed_candle_interval", name="grid profile"),
    )


def load_testnet_account_manifest(
    path: str | Path,
    *,
    executable_campaign: bool = False,
) -> TestnetAccountManifest:
    """Load profile files relative to the manifest and return a self-contained snapshot."""

    manifest_path = Path(path)
    payload = _load_json(manifest_path)
    _keys(
        payload,
        _MANIFEST_KEYS,
        name="account manifest file",
        optional=frozenset({"environment"}),
    )
    purpose = (
        "supervised_testnet_campaign" if executable_campaign else "offline_design_example_only"
    )
    if payload["purpose"] != purpose or payload["order_authority"] is not False:
        raise ValueError(f"account manifest must have purpose {purpose!r} and no order authority")
    environment = payload.get("environment", "testnet")
    if environment != "testnet":
        raise ValueError("only the Testnet environment is supported")
    if payload["quote_asset"] != "USDT":
        raise ValueError("only USDT quote asset is supported")
    bindings = payload["grids"]
    if not isinstance(bindings, list) or not 1 <= len(bindings) <= 5:
        raise ValueError("manifest must contain between one and five grid bindings")
    grids: list[TestnetGridProfile] = []
    for binding in bindings:
        if not isinstance(binding, dict):
            raise ValueError("each grid binding must be an object")
        _keys(binding, _GRID_BINDING_KEYS, name="grid binding")
        profile_file = _text(binding, "profile_file", name="grid binding")
        profile_path = Path(profile_file)
        if (
            profile_path.is_absolute()
            or len(profile_path.parts) != 1
            or profile_file in {".", ".."}
        ):
            raise ValueError("profile_file must name a sibling file, not a path")
        profile_payload = _load_json(manifest_path.parent / profile_path)
        grids.append(_source_profile(profile_payload, binding=binding, purpose=purpose))
    return TestnetAccountManifest(
        logical_account_id=_text(payload, "account_fixture", name="account manifest"),
        quote_asset=_text(payload, "quote_asset", name="account manifest"),
        total_quote=_decimal(payload["total_quote"], name="total_quote"),
        unallocated_quote=_decimal(payload["outside_quote"], name="outside_quote", positive=False),
        max_open_buy_notional=_decimal(
            payload["max_open_buy_notional"], name="max_open_buy_notional"
        ),
        grids=tuple(grids),
        environment=environment,
    )
