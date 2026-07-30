"""Manifest contracts for native Binance one-second candles and trades.

The module deliberately has no network policy.  It admits only source objects
that an official-catalog adapter actually observed, then normalizes their rows
without binary floating-point conversion.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Iterable, Sequence


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SYMBOL = re.compile(r"^[A-Z0-9]{5,20}$")
_NATIVE_KINDS = {"klines_1s", "trades"}


@dataclass(frozen=True, slots=True)
class ArchiveEvidence:
    kind: str
    archive_date: date
    sha256: str
    content_length: int

    def __post_init__(self) -> None:
        if self.kind == "klines_30s":
            raise ValueError("native 30s archives are prohibited; derive diagnostics from 1s")
        if self.kind not in _NATIVE_KINDS:
            raise ValueError(f"unsupported high-frequency archive kind: {self.kind}")
        if not _SHA256.fullmatch(self.sha256):
            raise ValueError("archive SHA-256 must be lowercase hexadecimal")
        if self.content_length <= 0:
            raise ValueError("archive content length must be positive")


@dataclass(frozen=True, slots=True)
class CoverageEvidence:
    symbol: str
    kind: str
    first_available: date
    last_available: date
    available_dates: tuple[date, ...]
    missing_dates: tuple[date, ...]
    source_identities: tuple[str, ...]
    estimated_bytes: int
    coverage_id: str


@dataclass(frozen=True, slots=True)
class IndividualTrade:
    trade_id: int
    event_time: datetime
    price: Decimal
    quantity: Decimal
    quote_quantity: Decimal
    buyer_is_maker: bool
    best_match: bool
    source_sha256: str
    source_row: int


@dataclass(frozen=True, slots=True)
class OneSecondCandle:
    open_time: datetime
    close_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal
    trade_count: int
    taker_buy_base_volume: Decimal
    taker_buy_quote_volume: Decimal
    source_sha256: str
    source_row: int
    interval: timedelta = timedelta(seconds=1)
    fill_authority: bool = False


@dataclass(frozen=True, slots=True)
class ThirtySecondDiagnostic:
    schema: str
    parent_dataset_id: str
    diagnostic_id: str
    start: datetime
    end_exclusive: datetime
    source_candle_count: int
    bucket_count: int
    native: bool = False
    promotion_eligible: bool = False


@dataclass(frozen=True, slots=True)
class OneSecondCrossCheck:
    passed: bool
    checked_candles: int
    checked_trades: int
    findings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HighFrequencyManifest:
    schema: str
    dataset_id: str
    symbol: str
    coverage_identities: tuple[str, ...]
    candle_count: int
    trade_count: int
    first_event_time: datetime
    last_event_time: datetime
    quality_approved: bool
    quality_findings: tuple[str, ...]
    candle_fill_authority: bool = False
    trade_fill_authority: bool = True


def _identity(schema: str, value: object) -> str:
    raw = json.dumps(
        {"schema": schema, "value": value},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _decimal(value: object, field: str, *, positive: bool = False) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} is not a source-exact decimal") from exc
    if not result.is_finite() or (positive and result <= 0) or (not positive and result < 0):
        raise ValueError(f"{field} is outside its accepted range")
    return result


def _timestamp(value: object) -> datetime:
    if isinstance(value, bool):
        raise ValueError("event time must be an integer timestamp")
    try:
        raw = int(str(value))
    except ValueError as exc:
        raise ValueError("event time must be an integer timestamp") from exc
    width = len(str(abs(raw)))
    if width == 13:
        seconds, remainder = divmod(raw, 1_000)
        micros = remainder * 1_000
    elif width == 16:
        seconds, micros = divmod(raw, 1_000_000)
    else:
        raise ValueError("event time must be milliseconds or microseconds")
    return datetime.fromtimestamp(seconds, tz=timezone.utc) + timedelta(microseconds=micros)


def _boolean(value: object, field: str) -> bool:
    normalized = str(value).lower()
    if normalized not in {"true", "false"}:
        raise ValueError(f"{field} must be true or false")
    return normalized == "true"


def probe_high_frequency_coverage(
    symbol: str, archives: Iterable[ArchiveEvidence]
) -> dict[str, CoverageEvidence]:
    """Describe only official source objects that were actually observed."""
    normalized_symbol = symbol.upper()
    if not _SYMBOL.fullmatch(normalized_symbol):
        raise ValueError("symbol must be 5-20 uppercase ASCII letters or digits")
    grouped: dict[str, list[ArchiveEvidence]] = {}
    for archive in archives:
        grouped.setdefault(archive.kind, []).append(archive)
    result: dict[str, CoverageEvidence] = {}
    for kind, items in sorted(grouped.items()):
        ordered = sorted(items, key=lambda item: (item.archive_date, item.sha256))
        dates = tuple(sorted({item.archive_date for item in ordered}))
        if len(dates) != len(ordered):
            raise ValueError(f"{kind} coverage contains duplicate archive dates")
        expected = tuple(
            dates[0] + timedelta(days=offset) for offset in range((dates[-1] - dates[0]).days + 1)
        )
        missing = tuple(day for day in expected if day not in set(dates))
        payload = {
            "symbol": normalized_symbol,
            "kind": kind,
            "archives": [asdict(item) for item in ordered],
            "missing_dates": missing,
        }
        result[kind] = CoverageEvidence(
            symbol=normalized_symbol,
            kind=kind,
            first_available=dates[0],
            last_available=dates[-1],
            available_dates=dates,
            missing_dates=missing,
            source_identities=tuple(item.sha256 for item in ordered),
            estimated_bytes=sum(item.content_length for item in ordered),
            coverage_id=_identity("binance-high-frequency-coverage/v1", payload),
        )
    return result


def normalize_individual_trades(
    rows: Sequence[Sequence[object]], *, source_sha256: str
) -> tuple[IndividualTrade, ...]:
    """Normalize official trade rows and apply the frozen deterministic order."""
    if not _SHA256.fullmatch(source_sha256):
        raise ValueError("source SHA-256 must be lowercase hexadecimal")
    normalized: list[IndividualTrade] = []
    ids: set[int] = set()
    for source_row, row in enumerate(rows, start=1):
        if len(row) != 7:
            raise ValueError("individual trade row must contain 7 fields")
        try:
            trade_id = int(str(row[0]))
        except ValueError as exc:
            raise ValueError("trade id must be an integer") from exc
        if trade_id < 0:
            raise ValueError("trade id must be non-negative")
        if trade_id in ids:
            raise ValueError(f"duplicate trade id: {trade_id}")
        ids.add(trade_id)
        price = _decimal(row[1], "price", positive=True)
        quantity = _decimal(row[2], "quantity", positive=True)
        quote_quantity = _decimal(row[3], "quote quantity", positive=True)
        normalized.append(
            IndividualTrade(
                trade_id=trade_id,
                event_time=_timestamp(row[4]),
                price=price,
                quantity=quantity,
                quote_quantity=quote_quantity,
                buyer_is_maker=_boolean(row[5], "buyer-is-maker"),
                best_match=_boolean(row[6], "best-match"),
                source_sha256=source_sha256,
                source_row=source_row,
            )
        )
    normalized.sort(key=lambda trade: (trade.event_time, trade.trade_id, trade.source_row))
    return tuple(normalized)


def normalize_one_second_candles(
    rows: Sequence[Sequence[object]], *, source_sha256: str
) -> tuple[OneSecondCandle, ...]:
    """Normalize native 1s rows; candles remain validation-only evidence."""
    if not _SHA256.fullmatch(source_sha256):
        raise ValueError("source SHA-256 must be lowercase hexadecimal")
    candles: list[OneSecondCandle] = []
    for source_row, row in enumerate(rows, start=1):
        if len(row) != 12:
            raise ValueError("one-second kline row must contain 12 fields")
        try:
            open_raw, close_raw = int(str(row[0])), int(str(row[6]))
        except ValueError as exc:
            raise ValueError("one-second kline boundary must be an integer timestamp") from exc
        widths = {len(str(abs(open_raw))), len(str(abs(close_raw)))}
        if len(widths) != 1 or widths.pop() not in {13, 16}:
            raise ValueError("one-second kline timestamp unit is mixed or invalid")
        resolution = 1_000 if len(str(abs(open_raw))) == 13 else 1_000_000
        if close_raw != open_raw + resolution - 1:
            raise ValueError("one-second kline close boundary is invalid")
        opened = _timestamp(row[0])
        closed = _timestamp(row[6])
        open_, high, low, close = (
            _decimal(row[index], field, positive=True)
            for index, field in zip(range(1, 5), ("open", "high", "low", "close"))
        )
        if high < max(open_, close) or low > min(open_, close):
            raise ValueError("one-second OHLC values are inconsistent")
        try:
            trade_count = int(str(row[8]))
        except ValueError as exc:
            raise ValueError("trade count must be an integer") from exc
        if trade_count < 0:
            raise ValueError("trade count must be non-negative")
        candles.append(
            OneSecondCandle(
                open_time=opened,
                close_time=closed,
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=_decimal(row[5], "volume"),
                quote_volume=_decimal(row[7], "quote volume"),
                trade_count=trade_count,
                taker_buy_base_volume=_decimal(row[9], "taker buy base volume"),
                taker_buy_quote_volume=_decimal(row[10], "taker buy quote volume"),
                source_sha256=source_sha256,
                source_row=source_row,
            )
        )
    candles.sort(key=lambda candle: (candle.open_time, candle.source_row))
    if len({candle.open_time for candle in candles}) != len(candles):
        raise ValueError("duplicate one-second candle boundary")
    return tuple(candles)


def derive_thirty_second_diagnostics(
    candles: Sequence[OneSecondCandle], *, parent_dataset_id: str
) -> ThirtySecondDiagnostic:
    """Identify a derived 30s view without creating native or promotion evidence."""
    if not candles:
        raise ValueError("30s diagnostics require native 1s parents")
    ordered = sorted(candles, key=lambda candle: candle.open_time)
    start = ordered[0].open_time
    end = ordered[-1].close_time + timedelta(microseconds=1)
    buckets = {int((candle.open_time - start).total_seconds()) // 30 for candle in ordered}
    payload = {
        "parent_dataset_id": parent_dataset_id,
        "source_rows": [
            (candle.source_sha256, candle.source_row, candle.open_time.isoformat())
            for candle in ordered
        ],
    }
    return ThirtySecondDiagnostic(
        schema="derived-30s-diagnostic/v1",
        parent_dataset_id=parent_dataset_id,
        diagnostic_id=_identity("derived-30s-diagnostic/v1", payload),
        start=start,
        end_exclusive=end,
        source_candle_count=len(ordered),
        bucket_count=len(buckets),
    )


def cross_check_one_second_candles(
    candles: Sequence[OneSecondCandle], trades: Sequence[IndividualTrade]
) -> OneSecondCrossCheck:
    """Cross-check native 1s summaries without deriving execution order from them."""
    findings: list[str] = []
    ordered_trades = sorted(trades, key=lambda trade: (trade.event_time, trade.trade_id))
    checked_trades = 0
    checked_trade_ids: set[int] = set()
    for candle in sorted(candles, key=lambda item: item.open_time):
        members = [
            trade
            for trade in ordered_trades
            if candle.open_time <= trade.event_time <= candle.close_time
        ]
        checked_trades += len(members)
        checked_trade_ids.update(trade.trade_id for trade in members)
        if not members:
            if candle.trade_count or candle.volume:
                findings.append(f"{candle.open_time.isoformat()}: missing individual trades")
            continue
        prices = [trade.price for trade in members]
        volume = sum((trade.quantity for trade in members), Decimal("0"))
        quote_volume = sum((trade.quote_quantity for trade in members), Decimal("0"))
        expected = (
            (members[0].price, candle.open, "open"),
            (max(prices), candle.high, "high"),
            (min(prices), candle.low, "low"),
            (members[-1].price, candle.close, "close"),
            (volume, candle.volume, "volume"),
            (quote_volume, candle.quote_volume, "quote_volume"),
            (len(members), candle.trade_count, "trade_count"),
        )
        for actual, summarized, field in expected:
            if actual != summarized:
                findings.append(
                    f"{candle.open_time.isoformat()}: {field} trades={actual} candle={summarized}"
                )
    uncovered = [
        trade.trade_id for trade in ordered_trades if trade.trade_id not in checked_trade_ids
    ]
    if uncovered:
        findings.append(f"individual trades outside 1s coverage: {uncovered}")
    return OneSecondCrossCheck(
        passed=not findings,
        checked_candles=len(candles),
        checked_trades=checked_trades,
        findings=tuple(findings),
    )


def build_high_frequency_manifest(
    symbol: str,
    *,
    coverage: dict[str, CoverageEvidence],
    candles: Sequence[OneSecondCandle],
    trades: Sequence[IndividualTrade],
) -> HighFrequencyManifest:
    """Bind observed coverage, exact records, and cross-check evidence by content."""
    normalized_symbol = symbol.upper()
    if set(coverage) != _NATIVE_KINDS:
        raise ValueError("high-frequency admission requires observed 1s and trade coverage")
    if not candles or not trades:
        raise ValueError("high-frequency admission requires non-empty 1s and trade records")
    if any(item.symbol != normalized_symbol for item in coverage.values()):
        raise ValueError("coverage symbol does not match the manifested dataset")
    check = cross_check_one_second_candles(candles, trades)
    coverage_findings = tuple(
        f"{kind}: missing archive date {day.isoformat()}"
        for kind, evidence in sorted(coverage.items())
        for day in evidence.missing_dates
    )
    findings = coverage_findings + check.findings
    first_event = min(candles[0].open_time, trades[0].event_time)
    last_event = max(candles[-1].close_time, trades[-1].event_time)
    payload = {
        "symbol": normalized_symbol,
        "coverage": {kind: evidence.coverage_id for kind, evidence in sorted(coverage.items())},
        "candles": [
            (item.source_sha256, item.source_row, item.open_time.isoformat()) for item in candles
        ],
        "trades": [
            (item.source_sha256, item.source_row, item.trade_id, item.event_time.isoformat())
            for item in trades
        ],
        "quality_findings": findings,
        "candle_fill_authority": False,
        "trade_fill_authority": True,
    }
    return HighFrequencyManifest(
        schema="binance-high-frequency-manifest/v1",
        dataset_id=_identity("binance-high-frequency-manifest/v1", payload),
        symbol=normalized_symbol,
        coverage_identities=tuple(evidence.coverage_id for _, evidence in sorted(coverage.items())),
        candle_count=len(candles),
        trade_count=len(trades),
        first_event_time=first_event,
        last_event_time=last_event,
        quality_approved=not findings,
        quality_findings=findings,
    )
