from __future__ import annotations

import json
import math
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Event
from typing import Any, Protocol

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_signing import user_data_stream_subscribe_params
from gridlab.runtime.testnet_transport import (
    TESTNET_SPOT_WS_API_URL,
    TestnetStreamTransportError,
    TestnetUserStreamTransport,
    TestnetWebSocketSession,
)


UTC = timezone.utc
TESTNET_USER_STREAM_CHANNEL = "binance-testnet-user-data-websocket-api"


class TestnetUserStreamCredential(Protocol):
    @property
    def api_key(self) -> str: ...

    @property
    def api_secret(self) -> str: ...


class TestnetUserStreamError(RuntimeError):
    pass


class TestnetStreamIdle(TimeoutError):
    """A finite receive poll elapsed while the WebSocket remained open."""


class TestnetUserStreamInterrupted(TestnetUserStreamError):
    """A bounded reconnect sequence ended with an observation gap still open."""


def _now() -> DomainTime:
    return DomainTime(datetime.now(tz=UTC))


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    decoded: dict[str, Any] = {}
    for key, value in pairs:
        if key in decoded:
            raise ValueError(f"duplicate JSON field {key!r} in Testnet user stream frame")
        decoded[key] = value
    return decoded


@dataclass(frozen=True, slots=True)
class TestnetUserDataStreamConfig:
    connection_timeout_seconds: float = 10.0
    receive_poll_seconds: float = 1.0
    close_timeout_seconds: float = 5.0
    subscription_timeout_seconds: float = 10.0
    max_message_bytes: int = 256 * 1024
    recv_window_ms: int = 5000

    def __post_init__(self) -> None:
        for field_name in (
            "connection_timeout_seconds",
            "receive_poll_seconds",
            "close_timeout_seconds",
            "subscription_timeout_seconds",
        ):
            value = getattr(self, field_name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{field_name} must be finite and positive")
        if type(self.max_message_bytes) is not int or self.max_message_bytes <= 0:
            raise ValueError("max_message_bytes must be a positive integer")
        if not 1 <= self.recv_window_ms <= 60000:
            raise ValueError("recvWindow must be between 1 and 60000 milliseconds")


@dataclass(frozen=True, slots=True)
class TestnetUserDataFrame:
    raw_payload: str
    message: Mapping[str, Any]
    event: Mapping[str, Any]
    subscription_id: int
    received_at: DomainTime
    source_channel: str = TESTNET_USER_STREAM_CHANNEL


class TestnetUserDataStreamConnection:
    def __init__(
        self,
        session: TestnetWebSocketSession,
        *,
        subscription_id: int,
        config: TestnetUserDataStreamConfig,
        clock: Callable[[], DomainTime],
    ) -> None:
        self._session = session
        self.subscription_id = subscription_id
        self._config = config
        self._clock = clock
        self._closed = False

    def begin_liveness_probe(self) -> Event | None:
        """Return the Ping acknowledgment event when this transport supports it."""
        ping = getattr(self._session, "ping", None)
        if self._closed or ping is None:
            return None
        try:
            return ping()
        except Exception as exc:
            raise TestnetStreamTransportError(
                "Testnet user-data liveness probe failed", cause=exc
            ) from exc

    def receive(self) -> TestnetUserDataFrame:
        if self._closed:
            raise TestnetStreamTransportError("Testnet user-data connection is closed")
        try:
            raw = self._session.recv(timeout=self._config.receive_poll_seconds)
        except TimeoutError as exc:
            raise TestnetStreamIdle("Testnet user-data receive poll elapsed") from exc
        except TestnetStreamTransportError:
            raise
        except Exception as exc:
            raise TestnetStreamTransportError(
                "Testnet user-data frame receive failed",
                cause=exc,
            ) from exc
        if not isinstance(raw, str):
            raise TestnetStreamTransportError("Testnet user-data stream expected a JSON text frame")
        if len(raw.encode("utf-8")) > self._config.max_message_bytes:
            raise TestnetStreamTransportError("Testnet user-data frame exceeded its byte limit")
        try:
            message = json.loads(raw, object_pairs_hook=_unique_pairs)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TestnetStreamTransportError("Testnet user-data frame was invalid JSON") from exc
        if not isinstance(message, dict):
            raise TestnetStreamTransportError("Testnet user-data frame must be a JSON object")
        event = message.get("event")
        subscription_id = message.get("subscriptionId")
        if not isinstance(event, Mapping):
            raise TestnetStreamTransportError("Testnet user-data frame omitted its event object")
        if type(subscription_id) is not int or subscription_id != self.subscription_id:
            raise TestnetStreamTransportError(
                "Testnet user-data frame has an unexpected subscription ID"
            )
        event_type = event.get("e")
        if event_type == "eventStreamTerminated":
            raise TestnetStreamTransportError("Binance terminated the Testnet user-data stream")
        if event_type == "serverShutdown":
            raise TestnetStreamTransportError("Binance announced a Testnet WebSocket shutdown")
        return TestnetUserDataFrame(
            raw_payload=raw,
            message=message,
            event=event,
            subscription_id=subscription_id,
            received_at=self._clock(),
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._session.close()
        except Exception as exc:
            raise TestnetStreamTransportError(
                "Testnet user-data connection close failed",
                cause=exc,
            ) from exc


class BinanceSpotTestnetUserDataStreamClient:
    """HMAC-compatible `userDataStream.subscribe.signature` client."""

    def __init__(
        self,
        transport: TestnetUserStreamTransport,
        credential: TestnetUserStreamCredential,
        *,
        config: TestnetUserDataStreamConfig = TestnetUserDataStreamConfig(),
        clock: Callable[[], DomainTime] = _now,
        timestamp_clock: Callable[[], DomainTime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        request_id: Callable[[], str] | None = None,
    ) -> None:
        self._transport = transport
        self._credential = credential
        self._config = config
        self._clock = clock
        self._timestamp_clock = timestamp_clock or clock
        self._monotonic = monotonic
        self._request_id = request_id or (lambda: str(uuid.uuid4()))

    def connect(self) -> TestnetUserDataStreamConnection:
        session = self._transport.connect(
            TESTNET_SPOT_WS_API_URL,
            open_timeout_seconds=self._config.connection_timeout_seconds,
            close_timeout_seconds=self._config.close_timeout_seconds,
            max_message_bytes=self._config.max_message_bytes,
        )
        request_id = self._request_id()
        params = user_data_stream_subscribe_params(
            api_key=self._credential.api_key,
            secret=self._credential.api_secret,
            timestamp_ms=int(self._timestamp_clock().value.timestamp() * 1000),
            recv_window_ms=self._config.recv_window_ms,
        )
        request = {
            "id": request_id,
            "method": "userDataStream.subscribe.signature",
            "params": params,
        }
        try:
            session.send(json.dumps(request, separators=(",", ":"), ensure_ascii=False))
            subscription_id = self._await_subscription(session, request_id)
        except Exception:
            try:
                session.close()
            finally:
                raise
        return TestnetUserDataStreamConnection(
            session,
            subscription_id=subscription_id,
            config=self._config,
            clock=self._clock,
        )

    def _await_subscription(self, session: TestnetWebSocketSession, request_id: str) -> int:
        deadline = self._monotonic() + self._config.subscription_timeout_seconds
        while True:
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise TestnetUserStreamError("Testnet user-data subscription deadline expired")
            try:
                raw = session.recv(timeout=remaining)
            except Exception as exc:
                raise TestnetStreamTransportError(
                    "Testnet user-data subscription response was not received",
                    cause=exc,
                ) from exc
            if (
                not isinstance(raw, str)
                or len(raw.encode("utf-8")) > self._config.max_message_bytes
            ):
                raise TestnetStreamTransportError("Testnet subscription response was invalid")
            try:
                response = json.loads(raw, object_pairs_hook=_unique_pairs)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise TestnetStreamTransportError(
                    "Testnet subscription response was invalid JSON"
                ) from exc
            if not isinstance(response, dict):
                raise TestnetStreamTransportError("Testnet subscription response must be an object")
            if response.get("id") != request_id:
                # The signed subscribe call is the only request in this session.
                # A nonmatching response cannot be safely correlated.
                raise TestnetStreamTransportError("Testnet subscription response ID did not match")
            if response.get("status") != 200:
                raise TestnetUserStreamError("Binance rejected the Testnet user-data subscription")
            result = response.get("result")
            subscription_id = result.get("subscriptionId") if isinstance(result, Mapping) else None
            if type(subscription_id) is not int or subscription_id < 0:
                raise TestnetStreamTransportError("Testnet subscription response omitted its ID")
            return subscription_id


class _StreamConnector(Protocol):
    def connect(self) -> TestnetUserDataStreamConnection: ...


class TestnetUserDataStreamSupervisor:
    """Reconnect a private stream and block post-gap delivery until REST overlap.

    `on_gap` is the runtime's durable gap marker. `reconcile_overlap` must
    complete authenticated REST overlap reconciliation before this supervisor
    clears `gap_open` or yields any frame from the replacement connection.
    A callback may return `False` when its bounded reconciliation is incomplete;
    the supervisor then closes the replacement and leaves the gap open.
    """

    def __init__(
        self,
        client: _StreamConnector,
        *,
        max_reconnects: int = 3,
        reconnect_initial_seconds: float = 0.25,
        reconnect_max_seconds: float = 5.0,
        on_gap: Callable[[DomainTime | None], None] = lambda _: None,
        reconcile_overlap: Callable[[DomainTime | None], bool | None],
        clock: Callable[[], DomainTime] = _now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if type(max_reconnects) is not int or max_reconnects < 0:
            raise ValueError("max_reconnects must be a non-negative integer")
        for field_name, value in (
            ("reconnect_initial_seconds", reconnect_initial_seconds),
            ("reconnect_max_seconds", reconnect_max_seconds),
        ):
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{field_name} must be finite and positive")
        if reconnect_initial_seconds > reconnect_max_seconds:
            raise ValueError("reconnect initial backoff cannot exceed its maximum")
        self._client = client
        self._max_reconnects = max_reconnects
        self._initial_backoff = reconnect_initial_seconds
        self._max_backoff = reconnect_max_seconds
        self._on_gap = on_gap
        self._reconcile_overlap = reconcile_overlap
        self._clock = clock
        self._sleep = sleep
        self.gap_open = False

    def frames(self) -> Iterator[TestnetUserDataFrame]:
        connection = self._client.connect()
        reconnects = 0
        last_received_at: DomainTime | None = None
        try:
            while True:
                try:
                    frame = connection.receive()
                except TestnetStreamIdle:
                    continue
                except TestnetStreamTransportError as exc:
                    self.gap_open = True
                    self._on_gap(last_received_at)
                    connection.close()
                    if reconnects >= self._max_reconnects:
                        raise TestnetUserStreamInterrupted(
                            "Testnet user-data stream ended before its observation gap was closed"
                        ) from exc
                    while reconnects < self._max_reconnects:
                        delay = min(
                            self._initial_backoff * (2**reconnects),
                            self._max_backoff,
                        )
                        self._sleep(delay)
                        reconnects += 1
                        try:
                            replacement = self._client.connect()
                        except TestnetStreamTransportError:
                            continue
                        try:
                            overlap_complete = self._reconcile_overlap(last_received_at)
                            if overlap_complete is False:
                                raise TestnetUserStreamInterrupted(
                                    "Testnet user-data gap remains open after bounded REST overlap"
                                )
                        except Exception:
                            replacement.close()
                            raise
                        connection = replacement
                        break
                    else:
                        raise TestnetUserStreamInterrupted(
                            "Testnet user-data reconnect attempts were exhausted with a gap open"
                        ) from exc
                    self.gap_open = False
                    continue
                last_received_at = frame.received_at
                yield frame
        finally:
            connection.close()


__all__ = [
    "BinanceSpotTestnetUserDataStreamClient",
    "TESTNET_USER_STREAM_CHANNEL",
    "TestnetStreamIdle",
    "TestnetUserDataFrame",
    "TestnetUserDataStreamConfig",
    "TestnetUserDataStreamConnection",
    "TestnetUserDataStreamSupervisor",
    "TestnetUserStreamError",
    "TestnetUserStreamInterrupted",
]
