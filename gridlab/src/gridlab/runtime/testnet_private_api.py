from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlsplit

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_signing import (
    TESTNET_SPOT_REST_BASE,
    binance_timestamp_ms,
    encode_query,
    signed_query,
)
from gridlab.runtime.testnet_transport import (
    TestnetHttpResponse,
    TestnetReadRetryPolicy,
    TestnetRestTransport,
    TestnetTransportError,
    request_safe_get,
)


UTC = timezone.utc
_ALLOWED_TESTNET_HOSTS = {"testnet.binance.vision", "api1.testnet.binance.vision"}


class TestnetCredential(Protocol):
    @property
    def api_key(self) -> str: ...

    @property
    def api_secret(self) -> str: ...

    @property
    def rest_base_url(self) -> str: ...


def _now() -> DomainTime:
    return DomainTime(datetime.now(tz=UTC))


@dataclass(frozen=True, slots=True)
class TestnetRestEvidence:
    """One exact REST response with local receipt provenance."""

    method: str
    path: str
    body: Any
    raw_payload: str
    received_at: DomainTime
    status_code: int


class TestnetApiError(RuntimeError):
    def __init__(self, response: TestnetHttpResponse):
        body = response.json_body
        error_code = body.get("code") if isinstance(body, Mapping) else None
        message = body.get("msg") if isinstance(body, Mapping) else None
        self.status_code = response.status_code
        self.error_code = error_code if isinstance(error_code, int) else None
        self.api_message = message if isinstance(message, str) else None
        self.retry_after_seconds = response.retry_after_seconds
        super().__init__(
            f"Binance Spot Testnet REST returned HTTP {self.status_code}"
            + (f" code {self.error_code}" if self.error_code is not None else "")
        )

    @property
    def is_order_not_found(self) -> bool:
        return self.error_code == -2013


class BinanceSpotTestnetRestApi:
    """Narrow public and authenticated read surface for Binance Spot Testnet.

    This client exposes only safe GET operations. New-order and cancellation
    writes stay on the adapter's single-dispatch path and cannot be passed to
    the retrying read helper.
    """

    def __init__(
        self,
        transport: TestnetRestTransport,
        credential: TestnetCredential,
        *,
        recv_window_ms: int = 5000,
        retry_policy: TestnetReadRetryPolicy = TestnetReadRetryPolicy(),
        clock: Callable[[], DomainTime] = _now,
        timestamp_clock: Callable[[], DomainTime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        read_deadline: Callable[[], float | None] | None = None,
        read_observer: Callable[[dict[str, object]], None] | None = None,
        on_timestamp_rejected: Callable[[], None] | None = None,
    ) -> None:
        if not 1 <= recv_window_ms <= 60000:
            raise ValueError("recvWindow must be between 1 and 60000 milliseconds")
        base_url = getattr(transport, "base_url", TESTNET_SPOT_REST_BASE)
        parsed = urlsplit(base_url)
        credential_host = (urlsplit(credential.rest_base_url).hostname or "").lower()
        if (
            parsed.scheme != "https"
            or parsed.hostname not in _ALLOWED_TESTNET_HOSTS
            or parsed.hostname != credential_host
        ):
            raise ValueError(
                "authenticated Testnet reads require an official Spot Testnet REST host"
            )
        self._transport = transport
        self._credential = credential
        self._recv_window_ms = recv_window_ms
        self._retry_policy = retry_policy
        self._clock = clock
        self._timestamp_clock = timestamp_clock or clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._read_deadline = read_deadline
        self._read_observer = read_observer
        self._on_timestamp_rejected = on_timestamp_rejected

    def observing_reads(
        self, observer: Callable[[dict[str, object]], None]
    ) -> BinanceSpotTestnetRestApi:
        """Return a scoped client sharing the transport, clock and original retry policy."""
        existing = self._read_observer

        def combined(event: dict[str, object]) -> None:
            observer(event)
            if existing is not None:
                existing(event)

        scoped = copy(self)
        scoped._read_observer = combined
        return scoped

    def server_time(self) -> TestnetRestEvidence:
        return self._get_public("/api/v3/time")

    def exchange_info(self, *, symbol: str | None = None) -> TestnetRestEvidence:
        params = (("symbol", symbol),) if symbol is not None else ()
        return self._get_public("/api/v3/exchangeInfo", params=params)

    def book_ticker(self, *, symbol: str) -> TestnetRestEvidence:
        """Fetch one public Testnet quote snapshot with its local receipt time."""
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("bookTicker requires an uppercase symbol")
        return self._get_public(
            "/api/v3/ticker/bookTicker",
            params=(("symbol", symbol),),
        )

    def depth_top(
        self,
        *,
        symbol: str,
        read_deadline: Callable[[], float] | None = None,
    ) -> TestnetRestEvidence:
        """Fetch a bounded public top-five depth snapshot for one symbol."""
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("depth_top requires an uppercase symbol")
        return self._get_public(
            "/api/v3/depth",
            params=(("symbol", symbol), ("limit", "5")),
            policy=TestnetReadRetryPolicy(
                max_attempts=2,
                attempt_timeout_seconds=1.5,
                total_deadline_seconds=2.0,
                initial_backoff_seconds=0.1,
                max_backoff_seconds=0.25,
            ),
            read_deadline=read_deadline,
        )

    def query_order(
        self,
        *,
        symbol: str,
        order_id: int | None = None,
        orig_client_order_id: str | None = None,
    ) -> TestnetRestEvidence:
        if (order_id is None) == (orig_client_order_id is None):
            raise ValueError("query_order requires exactly one order identity")
        params: list[tuple[str, str]] = [("symbol", symbol)]
        if order_id is not None:
            if type(order_id) is not int or order_id < 0:
                raise ValueError("order_id must be a non-negative integer")
            params.append(("orderId", str(order_id)))
        else:
            if not orig_client_order_id:
                raise ValueError("orig_client_order_id must be non-empty")
            params.append(("origClientOrderId", orig_client_order_id))
        return self._get_signed("/api/v3/order", params=tuple(params))

    def open_orders(self, *, symbol: str | None = None) -> TestnetRestEvidence:
        params = (("symbol", symbol),) if symbol is not None else ()
        return self._get_signed("/api/v3/openOrders", params=params)

    def my_trades(
        self,
        *,
        symbol: str,
        order_id: int | None = None,
        from_id: int | None = None,
        limit: int = 1000,
    ) -> TestnetRestEvidence:
        if order_id is not None and (type(order_id) is not int or order_id < 0):
            raise ValueError("order_id must be a non-negative integer")
        if from_id is not None and (type(from_id) is not int or from_id < 0):
            raise ValueError("from_id must be a non-negative integer")
        if not 1 <= limit <= 1000:
            raise ValueError("myTrades limit must be between 1 and 1000")
        params: list[tuple[str, str]] = [("symbol", symbol)]
        if order_id is not None:
            params.append(("orderId", str(order_id)))
        if from_id is not None:
            params.append(("fromId", str(from_id)))
        params.append(("limit", str(limit)))
        return self._get_signed("/api/v3/myTrades", params=tuple(params))

    def account(self) -> TestnetRestEvidence:
        return self._get_signed("/api/v3/account")

    def _get_public(
        self,
        path: str,
        *,
        params: Sequence[tuple[str, str | None]] = (),
        policy: TestnetReadRetryPolicy | None = None,
        read_deadline: Callable[[], float] | None = None,
    ) -> TestnetRestEvidence:
        actual = tuple((key, value) for key, value in params if value is not None)
        return self._get(
            path,
            query=lambda: encode_query(actual),
            api_key=None,
            policy=policy,
            read_deadline=read_deadline,
        )

    def _get_signed(
        self,
        path: str,
        *,
        params: Sequence[tuple[str, str]] = (),
    ) -> TestnetRestEvidence:
        def signed() -> str:
            return signed_query(
                params,
                secret=self._credential.api_secret,
                timestamp_ms=binance_timestamp_ms(self._timestamp_clock()),
                recv_window_ms=self._recv_window_ms,
            )

        return self._get(path, query=signed, api_key=self._credential.api_key)

    def _get(
        self,
        path: str,
        *,
        query: Callable[[], str],
        api_key: str | None,
        policy: TestnetReadRetryPolicy | None = None,
        read_deadline: Callable[[], float] | None = None,
    ) -> TestnetRestEvidence:
        kwargs: dict[str, Any] = {}
        if self._monotonic is not None:
            kwargs["monotonic"] = self._monotonic
        if self._sleep is not None:
            kwargs["sleep"] = self._sleep
        deadlines = tuple(
            deadline for deadline in (self._read_deadline, read_deadline) if deadline is not None
        )
        if deadlines:

            def combined_read_deadline() -> float | None:
                values = tuple(value for deadline in deadlines if (value := deadline()) is not None)
                return min(values) if values else None

            kwargs["read_deadline"] = combined_read_deadline
        if self._read_observer is not None:
            kwargs["read_observer"] = self._read_observer
        response = request_safe_get(
            self._transport,
            path,
            query=query,
            api_key=api_key,
            policy=policy or self._retry_policy,
            **kwargs,
        )
        received_at = self._clock()
        if not 200 <= response.status_code < 300:
            error = TestnetApiError(response)
            if (
                api_key is not None
                and error.error_code == -1021
                and self._on_timestamp_rejected is not None
            ):
                self._on_timestamp_rejected()
            raise error
        if response.json_body is None:
            raise TestnetTransportError("Binance Spot Testnet REST response was not valid JSON")
        return TestnetRestEvidence(
            method="GET",
            path=path,
            body=response.json_body,
            raw_payload=response.raw,
            received_at=received_at,
            status_code=response.status_code,
        )


__all__ = [
    "BinanceSpotTestnetRestApi",
    "TestnetApiError",
    "TestnetRestEvidence",
]
