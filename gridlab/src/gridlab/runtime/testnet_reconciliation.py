from __future__ import annotations

import hashlib
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from datetime import datetime, timezone
from enum import Enum

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import TestnetAccountState, TestnetExecution, TestnetOrderUpdate
from gridlab.runtime.testnet import (
    decode_testnet_account_state,
    decode_testnet_my_trade,
    decode_testnet_order_response,
)
from gridlab.runtime.testnet_private_api import (
    BinanceSpotTestnetRestApi,
    TestnetApiError,
    TestnetRestEvidence,
)


BOUND_ORDER_QUERY_CHANNEL = "binance-testnet-rest-order-query-by-native-id"


class TestnetEvidenceConflict(RuntimeError):
    """The same exchange trade identity was reported with incompatible facts."""


def _now() -> DomainTime:
    return DomainTime(datetime.now(tz=timezone.utc))


class UnknownSubmissionState(str, Enum):
    ORDER_FOUND = "ORDER_FOUND"
    UNRESOLVED = "UNRESOLVED"


@dataclass(frozen=True, slots=True)
class TestnetExecutionCoverage:
    accounted_base_quantity: ExactDecimal
    accounted_quote_quantity: ExactDecimal
    observed_cumulative_base_quantity: ExactDecimal
    observed_cumulative_quote_quantity: ExactDecimal
    cumulative_ahead_of_trades: bool
    trades_ahead_of_cumulative: bool


@dataclass(frozen=True, slots=True)
class TestnetUnknownSubmissionResolution:
    state: UnknownSubmissionState
    order_update: TestnetOrderUpdate | None
    executions: tuple[TestnetExecution, ...]
    query_attempts: int
    reason: str
    order_evidence: TestnetRestEvidence | None = None
    trade_evidence_pages: tuple[TestnetRestEvidence, ...] = ()
    trade_history_complete: bool | None = None


@dataclass(frozen=True, slots=True)
class TestnetRestOverlapEvidence:
    requested_from_trade_id: int | None
    open_orders: tuple[TestnetOrderUpdate, ...]
    executions: tuple[TestnetExecution, ...]
    account_state: TestnetAccountState
    open_orders_evidence: TestnetRestEvidence
    my_trades_evidence: TestnetRestEvidence
    my_trades_pages: tuple[TestnetRestEvidence, ...]
    trade_history_complete: bool
    account_evidence: TestnetRestEvidence


@dataclass(frozen=True, slots=True)
class TestnetSymbolOverlapEvidence:
    symbol: str
    requested_from_trade_id: int | None
    open_orders: tuple[TestnetOrderUpdate, ...]
    executions: tuple[TestnetExecution, ...]
    open_orders_evidence: TestnetRestEvidence
    my_trades_pages: tuple[TestnetRestEvidence, ...]
    trade_history_complete: bool


@dataclass(frozen=True, slots=True)
class TestnetCampaignOverlapEvidence:
    """Ordered symbol observations followed by one account balance observation."""

    symbols: tuple[TestnetSymbolOverlapEvidence, ...]
    account_state: TestnetAccountState
    account_evidence: TestnetRestEvidence

    @property
    def complete(self) -> bool:
        """Whether every per-symbol trade cursor had complete overlap."""
        return all(symbol.trade_history_complete for symbol in self.symbols)


def testnet_trade_identity(execution: TestnetExecution) -> str:
    """Return the canonical identity shared by REST and user-stream trade facts."""

    return content_identity(
        "binance-testnet-trade/v1",
        {
            "environment": execution.environment,
            "account_scope_id": execution.account_scope_id,
            "generation_id": execution.generation_id,
            "symbol": execution.symbol,
            "trade_id": execution.trade_id,
        },
    )


def merge_testnet_executions(
    *sources: Iterable[TestnetExecution],
) -> tuple[TestnetExecution, ...]:
    """Deduplicate overlap by canonical trade identity and reject fact conflicts."""

    merged: dict[str, TestnetExecution] = {}
    for source in sources:
        for execution in source:
            identity = testnet_trade_identity(execution)
            prior = merged.get(identity)
            if prior is None:
                merged[identity] = execution
                continue
            if not _same_economic_facts(prior, execution):
                raise TestnetEvidenceConflict(
                    f"conflicting economic facts for Binance trade {execution.trade_id}"
                )
            if prior.client_order_id is None and execution.client_order_id is not None:
                merged[identity] = execution
    return tuple(
        merged[identity]
        for identity in sorted(
            merged,
            key=lambda key: (
                merged[key].exchange_transaction_time.value,
                merged[key].trade_id,
            ),
        )
    )


def execution_coverage(
    order_update: TestnetOrderUpdate,
    executions: Iterable[TestnetExecution],
) -> TestnetExecutionCoverage:
    """Compare individual trade totals with order cumulative values only."""

    matching = merge_testnet_executions(executions)
    matching = tuple(
        execution
        for execution in matching
        if execution.environment == order_update.environment
        and execution.account_scope_id == order_update.account_scope_id
        and execution.generation_id == order_update.generation_id
        and execution.symbol == order_update.symbol
        and execution.venue_order_id == order_update.venue_order_id
    )
    base = sum((item.last_base_quantity.decimal for item in matching), Decimal("0"))
    quote = sum((item.last_quote_quantity.decimal for item in matching), Decimal("0"))
    observed_base = order_update.cumulative_base_quantity.decimal
    observed_quote = order_update.cumulative_quote_quantity.decimal
    return TestnetExecutionCoverage(
        accounted_base_quantity=ExactDecimal.parse(format(base, "f"), kind="native_asset_quantity"),
        accounted_quote_quantity=ExactDecimal.parse(
            format(quote, "f"), kind="native_asset_quantity"
        ),
        observed_cumulative_base_quantity=order_update.cumulative_base_quantity,
        observed_cumulative_quote_quantity=order_update.cumulative_quote_quantity,
        cumulative_ahead_of_trades=base < observed_base or quote < observed_quote,
        trades_ahead_of_cumulative=base > observed_base or quote > observed_quote,
    )


def resolve_ambiguous_submission(
    api: BinanceSpotTestnetRestApi,
    *,
    symbol: str,
    client_order_id: str,
    account_scope_id: str,
    generation_id: str,
    max_queries: int = 3,
    initial_backoff_seconds: float = 0.25,
    max_backoff_seconds: float = 1.0,
    max_trade_pages: int = 5,
    trade_page_size: int = 1000,
    sleep: Callable[[float], None] = time.sleep,
    received_at: Callable[[], DomainTime] | None = None,
    bound_order_id: int | None = None,
) -> TestnetUnknownSubmissionResolution:
    """Resolve an unknown placement through bounded reads, never a resubmit.

    Repeated not-found results remain `UNRESOLVED`; absence from one order
    query is not proof the placement failed at the venue.
    For a previously bound order, the caller can query by its native ID and
    evaluate the returned client identity in the context of a known cancel.
    """

    if not client_order_id:
        raise ValueError("ambiguous submission resolution requires its original client ID")
    if bound_order_id is not None and (type(bound_order_id) is not int or bound_order_id < 0):
        raise ValueError("bound order lookup requires a non-negative native order ID")
    if type(max_queries) is not int or not 1 <= max_queries <= 10:
        raise ValueError("max_queries must be between 1 and 10")
    for field_name, value in (
        ("initial_backoff_seconds", initial_backoff_seconds),
        ("max_backoff_seconds", max_backoff_seconds),
    ):
        if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{field_name} must be finite and positive")
    if initial_backoff_seconds > max_backoff_seconds:
        raise ValueError("initial backoff cannot exceed maximum backoff")
    _validate_trade_paging(max_trade_pages, trade_page_size)

    clock = received_at or _now
    for attempt in range(1, max_queries + 1):
        try:
            evidence = (
                api.query_order(symbol=symbol, orig_client_order_id=client_order_id)
                if bound_order_id is None
                else api.query_order(symbol=symbol, order_id=bound_order_id)
            )
        except TestnetApiError as exc:
            if not exc.is_order_not_found:
                raise
            if attempt < max_queries:
                sleep(min(initial_backoff_seconds * (2 ** (attempt - 1)), max_backoff_seconds))
                continue
            return TestnetUnknownSubmissionResolution(
                state=UnknownSubmissionState.UNRESOLVED,
                order_update=None,
                executions=(),
                query_attempts=attempt,
                reason="bounded_order_queries_returned_not_found",
            )
        update = decode_testnet_order_response(
            _as_mapping(evidence.body, "order query"),
            account_scope_id=account_scope_id,
            generation_id=generation_id,
            received_at=clock(),
            source_payload=evidence.raw_payload,
            source_channel=(
                "binance-testnet-rest-order-query"
                if bound_order_id is None
                else BOUND_ORDER_QUERY_CHANNEL
            ),
        )
        if update.symbol != symbol:
            raise TestnetEvidenceConflict("authenticated order query returned a different symbol")
        if bound_order_id is None and update.client_order_id != client_order_id:
            raise TestnetEvidenceConflict(
                "authenticated order query returned a different client-order identity"
            )
        if bound_order_id is not None and update.venue_order_id != str(bound_order_id):
            raise TestnetEvidenceConflict(
                "authenticated order query returned a different native order ID"
            )
        try:
            venue_order_id = int(update.venue_order_id)
        except ValueError as exc:
            raise ValueError("order query returned a non-numeric venue order ID") from exc
        trade_pages, executions, trade_history_complete = _collect_trade_history(
            api,
            symbol=symbol,
            order_id=venue_order_id,
            from_id=None,
            account_scope_id=account_scope_id,
            generation_id=generation_id,
            max_pages=max_trade_pages,
            page_size=trade_page_size,
        )
        return TestnetUnknownSubmissionResolution(
            state=UnknownSubmissionState.ORDER_FOUND,
            order_update=update,
            executions=executions,
            query_attempts=attempt,
            reason=(
                "authenticated_order_query_found_original_client_id"
                if bound_order_id is None
                else "authenticated_order_query_found_bound_native_id"
            ),
            order_evidence=evidence,
            trade_evidence_pages=trade_pages,
            trade_history_complete=trade_history_complete,
        )
    raise AssertionError("bounded unknown-submission query loop did not return")


def collect_rest_overlap_evidence(
    api: BinanceSpotTestnetRestApi,
    *,
    symbol: str,
    last_observed_trade_id: int | None,
    account_scope_id: str,
    generation_id: str,
    max_trade_pages: int = 5,
    trade_page_size: int = 1000,
) -> TestnetRestOverlapEvidence:
    """Collect open orders, inclusive trade overlap, and account snapshot.

    `fromId` is the last observed ID, not ID + 1, so a reconnect deliberately
    re-reads one known trade for identity-based overlap deduplication. `None`
    explicitly means there is no persisted trade cursor; trade ID zero remains
    a valid cursor and must reappear on a resumed session.
    """
    overlap = _collect_symbol_overlap(
        api,
        symbol=symbol,
        last_observed_trade_id=last_observed_trade_id,
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        max_trade_pages=max_trade_pages,
        trade_page_size=trade_page_size,
    )
    account_state, account_evidence = _collect_account_state(
        api, account_scope_id=account_scope_id, generation_id=generation_id
    )
    return TestnetRestOverlapEvidence(
        requested_from_trade_id=overlap.requested_from_trade_id,
        open_orders=overlap.open_orders,
        executions=overlap.executions,
        account_state=account_state,
        open_orders_evidence=overlap.open_orders_evidence,
        my_trades_evidence=overlap.my_trades_pages[0],
        my_trades_pages=overlap.my_trades_pages,
        trade_history_complete=overlap.trade_history_complete,
        account_evidence=account_evidence,
    )


def collect_rest_campaign_overlap(
    api: BinanceSpotTestnetRestApi,
    *,
    symbol_cursors: Mapping[str, int | None],
    on_symbol_complete: Callable[[], None] | None = None,
    account_scope_id: str,
    generation_id: str,
    max_trade_pages: int = 5,
    trade_page_size: int = 1000,
) -> TestnetCampaignOverlapEvidence:
    """Collect bounded overlap for every supplied campaign symbol.

    The caller supplies the complete pinned symbol set, keeps dispatch held,
    and checks all exact observations against one durable local cutoff. The
    separate venue responses preserve their individual receipt times.
    """
    if not 1 <= len(symbol_cursors) <= 5:
        raise ValueError("campaign REST overlap requires one through five symbols")
    symbols = []
    for symbol, cursor in sorted(symbol_cursors.items()):
        symbols.append(
            _collect_symbol_overlap(
                api,
                symbol=symbol,
                last_observed_trade_id=cursor,
                account_scope_id=account_scope_id,
                generation_id=generation_id,
                max_trade_pages=max_trade_pages,
                trade_page_size=trade_page_size,
            )
        )
        if on_symbol_complete is not None:
            on_symbol_complete()
    account_state, account_evidence = _collect_account_state(
        api, account_scope_id=account_scope_id, generation_id=generation_id
    )
    return TestnetCampaignOverlapEvidence(tuple(symbols), account_state, account_evidence)


def _collect_symbol_overlap(
    api: BinanceSpotTestnetRestApi,
    *,
    symbol: str,
    last_observed_trade_id: int | None,
    account_scope_id: str,
    generation_id: str,
    max_trade_pages: int,
    trade_page_size: int,
) -> TestnetSymbolOverlapEvidence:

    if last_observed_trade_id is not None and (
        type(last_observed_trade_id) is not int or last_observed_trade_id < 0
    ):
        raise ValueError("last_observed_trade_id must be None or a non-negative integer")
    _validate_trade_paging(max_trade_pages, trade_page_size)
    orders_evidence = api.open_orders(symbol=symbol)
    trade_pages, executions, trade_history_complete = _collect_trade_history(
        api,
        symbol=symbol,
        order_id=None,
        from_id=last_observed_trade_id,
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        max_pages=max_trade_pages,
        page_size=trade_page_size,
    )
    if last_observed_trade_id is not None and not any(
        execution.trade_id == last_observed_trade_id for execution in executions
    ):
        # A complete-looking empty/forward-only response cannot prove that the
        # persisted overlap anchor still exists. Keep reconciliation incomplete
        # so a reset or pruned history cannot silently resume the stream.
        trade_history_complete = False
    order_rows = _as_sequence(orders_evidence.body, "open orders")
    open_orders = tuple(
        decode_testnet_order_response(
            _as_mapping(row, "open order"),
            account_scope_id=account_scope_id,
            generation_id=generation_id,
            received_at=orders_evidence.received_at,
            source_payload=orders_evidence.raw_payload,
            source_channel="binance-testnet-rest-openOrders",
        )
        for row in order_rows
    )
    if any(order.symbol != symbol for order in open_orders):
        raise TestnetEvidenceConflict("open-order evidence names a different symbol")
    if any(execution.symbol != symbol for execution in executions):
        raise TestnetEvidenceConflict("trade overlap names a different symbol")
    return TestnetSymbolOverlapEvidence(
        symbol=symbol,
        requested_from_trade_id=last_observed_trade_id,
        open_orders=open_orders,
        executions=executions,
        open_orders_evidence=orders_evidence,
        my_trades_pages=trade_pages,
        trade_history_complete=trade_history_complete,
    )


def _collect_account_state(
    api: BinanceSpotTestnetRestApi,
    *,
    account_scope_id: str,
    generation_id: str,
) -> tuple[TestnetAccountState, TestnetRestEvidence]:
    account_evidence = api.account()
    account_state = decode_testnet_account_state(
        _as_mapping(account_evidence.body, "account"),
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        received_at=account_evidence.received_at,
        source_channel="binance-testnet-rest-account-snapshot",
        source_payload=account_evidence.raw_payload,
    )
    return account_state, account_evidence


def _validate_trade_paging(max_pages: int, page_size: int) -> None:
    if type(max_pages) is not int or not 1 <= max_pages <= 10:
        raise ValueError("max_trade_pages must be between 1 and 10")
    if type(page_size) is not int or not 1 <= page_size <= 1000:
        raise ValueError("trade_page_size must be between 1 and 1000")


def _collect_trade_history(
    api: BinanceSpotTestnetRestApi,
    *,
    symbol: str,
    order_id: int | None,
    from_id: int | None,
    account_scope_id: str,
    generation_id: str,
    max_pages: int,
    page_size: int,
) -> tuple[tuple[TestnetRestEvidence, ...], tuple[TestnetExecution, ...], bool]:
    """Fetch bounded myTrades pages and report if the page cap truncated them."""

    _validate_trade_paging(max_pages, page_size)
    cursor = from_id
    pages: list[TestnetRestEvidence] = []
    executions: list[TestnetExecution] = []
    complete = False
    for _ in range(max_pages):
        page = api.my_trades(
            symbol=symbol,
            order_id=order_id,
            from_id=cursor,
            limit=page_size,
        )
        pages.append(page)
        rows = _as_sequence(page.body, "myTrades")
        executions.extend(
            _decode_trade_page(
                page,
                account_scope_id=account_scope_id,
                generation_id=generation_id,
            )
        )
        trade_ids = tuple(_my_trade_id(row) for row in rows)
        if any(left >= right for left, right in zip(trade_ids, trade_ids[1:])):
            raise TestnetEvidenceConflict(
                "myTrades page is not in strictly increasing trade-ID order"
            )
        if cursor is not None and trade_ids and trade_ids[0] < cursor:
            raise TestnetEvidenceConflict("myTrades page returned a trade before its fromId cursor")
        if len(rows) < page_size:
            complete = True
            break
        cursor = trade_ids[-1] + 1
    return tuple(pages), merge_testnet_executions(executions), complete


def _decode_trade_page(
    evidence: TestnetRestEvidence,
    *,
    account_scope_id: str,
    generation_id: str,
) -> tuple[TestnetExecution, ...]:
    rows = _as_sequence(evidence.body, "myTrades")
    decoded = tuple(
        decode_testnet_my_trade(
            _as_mapping(row, "myTrades row"),
            account_scope_id=account_scope_id,
            generation_id=generation_id,
            received_at=evidence.received_at,
            source_payload_sha256=(
                f"sha256:{hashlib.sha256(evidence.raw_payload.encode('utf-8')).hexdigest()}"
            ),
        )
        for row in rows
    )
    return merge_testnet_executions(decoded)


def split_prerun_unowned_executions(
    executions: Iterable[TestnetExecution],
    *,
    origin_update_time_ms: int,
    bound_venue_order_ids: Iterable[str],
) -> tuple[tuple[TestnetExecution, ...], tuple[TestnetExecution, ...]]:
    """Separate account history that predates the run from facts needing accounting.

    A trade is pre-run history only when no durable managed-order binding owns
    its venue order and its exchange time is not after the account update time
    captured at the run's origin snapshot. Every other trade, including an
    unbound trade after that origin, stays in the first group so ownership
    ambiguity still fails closed at admission. Original timestamps are kept.
    """

    if type(origin_update_time_ms) is not int or origin_update_time_ms < 0:
        raise ValueError("origin account update time must be a non-negative integer")
    bound = frozenset(bound_venue_order_ids)
    admitted: list[TestnetExecution] = []
    prerun: list[TestnetExecution] = []
    for execution in executions:
        transaction_ms = int(execution.exchange_transaction_time.value.timestamp() * 1000)
        if execution.venue_order_id not in bound and transaction_ms <= origin_update_time_ms:
            prerun.append(execution)
        else:
            admitted.append(execution)
    return tuple(admitted), tuple(prerun)


def _as_mapping(value: object, context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"Binance {context} response must be a JSON object")
    return value


def _as_sequence(value: object, context: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError(f"Binance {context} response must be a JSON array")
    return value


def _my_trade_id(row: object) -> int:
    trade_id = _as_mapping(row, "myTrades row").get("id")
    if type(trade_id) is not int or trade_id < 0:
        raise ValueError("Binance myTrades rows require non-negative integer trade IDs")
    return trade_id


def _same_economic_facts(left: TestnetExecution, right: TestnetExecution) -> bool:
    if left.client_order_id is not None and right.client_order_id is not None:
        if left.client_order_id != right.client_order_id:
            return False
    return (
        left.venue_order_id == right.venue_order_id
        and left.side == right.side
        and left.last_base_quantity.decimal == right.last_base_quantity.decimal
        and left.last_quote_quantity.decimal == right.last_quote_quantity.decimal
        and left.last_price.decimal == right.last_price.decimal
        and left.exchange_transaction_time == right.exchange_transaction_time
        and left.commission_quantity.decimal == right.commission_quantity.decimal
        and (
            left.commission_asset == right.commission_asset
            or (
                left.commission_quantity.decimal == 0
                and (left.commission_asset is None or right.commission_asset is None)
            )
        )
    )


__all__ = [
    "TestnetEvidenceConflict",
    "TestnetExecutionCoverage",
    "TestnetRestOverlapEvidence",
    "TestnetUnknownSubmissionResolution",
    "UnknownSubmissionState",
    "collect_rest_overlap_evidence",
    "execution_coverage",
    "merge_testnet_executions",
    "resolve_ambiguous_submission",
    "split_prerun_unowned_executions",
    "testnet_trade_identity",
]
