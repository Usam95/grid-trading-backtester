from __future__ import annotations

import http.client
import json
import math
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence


TESTNET_SPOT_WS_API_URL = "wss://ws-api.testnet.binance.vision/ws-api/v3"


def _lowercase_headers(
    headers: Mapping[str, object] | http.client.HTTPMessage | None,
) -> dict[str, str]:
    lowered: dict[str, str] = {}
    if headers is None:
        return lowered
    for key, value in headers.items():
        lowered[str(key).lower()] = str(value)
    return lowered


def _parse_json_body(raw: str) -> Any:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, (dict, list)):
        return parsed
    return None


@dataclass(frozen=True, slots=True)
class TestnetHttpResponse:
    __test__ = False

    status_code: int
    headers: Mapping[str, str]
    json_body: Any
    raw: str

    def __post_init__(self) -> None:
        if type(self.status_code) is not int:
            raise TypeError("status_code must be an int")
        object.__setattr__(self, "headers", _lowercase_headers(self.headers))

    @property
    def used_weight(self) -> int | None:
        for key in ("x-mbx-used-weight-1m", "x-mbx-used-weight"):
            value = self.headers.get(key)
            if value is None:
                continue
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                return None
        return None

    @property
    def retry_after_seconds(self) -> int | None:
        value = self.headers.get("retry-after")
        if value is None:
            return None
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return None


class TestnetTransportError(Exception):
    __test__ = False

    def __init__(self, reason: str, *, cause: BaseException | None = None):
        lowered = reason.casefold()
        if "?" in reason or any(
            marker in lowered for marker in ("signature=", "apikey=", "api_key=", "secret=")
        ):
            reason = "testnet transport failed"
        super().__init__(reason)
        self.reason = reason
        if cause is not None:
            self.__cause__ = cause


class TestnetReadDeadlineExceeded(TestnetTransportError):
    """A bounded idempotent read could not finish within its total deadline."""

    def __init__(self, reason: str, *, last_response: TestnetHttpResponse | None = None):
        super().__init__(reason)
        self.last_response = last_response


@dataclass(frozen=True, slots=True)
class TestnetReadRetryPolicy:
    max_attempts: int = 3
    attempt_timeout_seconds: float = 2.0
    total_deadline_seconds: float = 8.0
    initial_backoff_seconds: float = 0.25
    max_backoff_seconds: float = 1.0

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 10:
            raise ValueError("safe-read max_attempts must be between 1 and 10")
        for field_name in (
            "attempt_timeout_seconds",
            "total_deadline_seconds",
            "initial_backoff_seconds",
            "max_backoff_seconds",
        ):
            value = getattr(self, field_name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{field_name} must be a finite positive number")
        if self.initial_backoff_seconds > self.max_backoff_seconds:
            raise ValueError("initial backoff cannot exceed maximum backoff")


def request_safe_get(
    transport: TestnetRestTransport,
    path: str,
    *,
    query: str | Callable[[], str] = "",
    api_key: str | None = None,
    policy: TestnetReadRetryPolicy = TestnetReadRetryPolicy(),
    read_deadline: Callable[[], float | None] | None = None,
    read_observer: Callable[[dict[str, object]], None] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> TestnetHttpResponse:
    """Perform a GET with bounded retry/backoff; writes cannot use this path.

    ``query`` may be a supplier so a signed read can receive a fresh timestamp
    on each retry. HTTP 408, 429, 418, and 5xx responses are retried; other
    responses are returned to the caller for domain-specific classification.
    A server-provided Retry-After value takes precedence over local backoff.
    """

    query_supplier = query if callable(query) else lambda: query
    local_deadline = monotonic() + policy.total_deadline_seconds
    last_response: TestnetHttpResponse | None = None
    last_error: TestnetTransportError | None = None

    for attempt in range(policy.max_attempts):
        started = monotonic()
        global_deadline = read_deadline() if read_deadline is not None else None
        deadline = (
            min(local_deadline, global_deadline) if global_deadline is not None else local_deadline
        )
        remaining = deadline - started
        if remaining <= 0:
            break
        attempt_deadline = min(deadline, started + policy.attempt_timeout_seconds)
        response: TestnetHttpResponse | None = None
        attempt_error: TestnetTransportError | None = None
        try:
            response = transport.request(
                "GET",
                path,
                query=query_supplier(),
                api_key=api_key,
                timeout_seconds=min(policy.attempt_timeout_seconds, remaining),
            )
        except TestnetTransportError as exc:
            last_error = exc
            attempt_error = exc
        else:
            finished = monotonic()
            last_response = response
            if finished >= attempt_deadline:
                _observe_read_attempt(
                    read_observer,
                    path=path,
                    attempt=attempt + 1,
                    started=started,
                    finished=finished,
                    response=response,
                    outcome="late_response",
                    backoff=None,
                )
                raise TestnetReadDeadlineExceeded(
                    "safe Testnet GET response exceeded its bounded read deadline",
                    last_response=response,
                )
            retryable = response.status_code in {408, 418, 429} or response.status_code >= 500
            if not retryable:
                _observe_read_attempt(
                    read_observer,
                    path=path,
                    attempt=attempt + 1,
                    started=started,
                    finished=finished,
                    response=response,
                    outcome="response",
                    backoff=None,
                )
                return response
        if attempt_error is not None:
            finished = monotonic()

        if attempt + 1 == policy.max_attempts:
            _observe_read_attempt(
                read_observer,
                path=path,
                attempt=attempt + 1,
                started=started,
                finished=finished,
                response=response,
                outcome="response" if response is not None else "transport_error",
                backoff=None,
            )
            if response is not None:
                return response
            break
        global_deadline = read_deadline() if read_deadline is not None else None
        deadline = (
            min(local_deadline, global_deadline) if global_deadline is not None else local_deadline
        )
        remaining = deadline - monotonic()
        if remaining <= 0:
            _observe_read_attempt(
                read_observer,
                path=path,
                attempt=attempt + 1,
                started=started,
                finished=finished,
                response=response,
                outcome="retry_deadline",
                backoff=None,
            )
            break
        retry_after = response.retry_after_seconds if response is not None else None
        backoff = min(
            policy.initial_backoff_seconds * (2**attempt),
            policy.max_backoff_seconds,
        )
        delay = float(retry_after) if retry_after is not None else backoff
        if delay >= remaining:
            _observe_read_attempt(
                read_observer,
                path=path,
                attempt=attempt + 1,
                started=started,
                finished=finished,
                response=response,
                outcome="retry_deadline",
                backoff=None,
            )
            break
        before_sleep = monotonic()
        sleep(delay)
        after_sleep = monotonic()
        _observe_read_attempt(
            read_observer,
            path=path,
            attempt=attempt + 1,
            started=started,
            finished=finished,
            response=response,
            outcome="retry",
            backoff=max(0.0, after_sleep - before_sleep),
            backoff_started=before_sleep,
            backoff_finished=after_sleep,
        )

    if read_deadline is not None:
        explicit_deadline = read_deadline()
        if explicit_deadline is not None and monotonic() >= explicit_deadline:
            raise TestnetReadDeadlineExceeded(
                "safe Testnet GET exhausted its shared read deadline",
                last_response=last_response,
            ) from None
    if last_response is not None:
        return last_response
    if last_error is not None:
        raise TestnetReadDeadlineExceeded(
            "safe Testnet GET exhausted its bounded retry deadline",
            last_response=last_response,
        ) from None
    raise TestnetReadDeadlineExceeded(
        "safe Testnet GET exhausted its bounded retry deadline"
    ) from None


def _observe_read_attempt(
    observer: Callable[[dict[str, object]], None] | None,
    *,
    path: str,
    attempt: int,
    started: float,
    finished: float,
    response: TestnetHttpResponse | None,
    outcome: str,
    backoff: float | None,
    backoff_started: float | None = None,
    backoff_finished: float | None = None,
) -> None:
    if observer is None:
        return
    status_code = response.status_code if response is not None else None
    event: dict[str, object] = {
        "path": path,
        "attempt": attempt,
        "started_monotonic": started,
        "finished_monotonic": finished,
        "duration_seconds": max(0.0, finished - started),
        "status_code": status_code,
        "timestamp_rejected": (
            response is not None
            and isinstance(response.json_body, Mapping)
            and response.json_body.get("code") == -1021
        ),
        "used_weight": response.used_weight if response is not None else None,
        "status_category": (
            f"{status_code // 100}xx"
            if status_code is not None
            else "transport_error"
            if outcome in {"retry", "retry_deadline", "transport_error"}
            else outcome
        ),
        "outcome": outcome,
        "backoff_seconds": backoff,
        "backoff_started_monotonic": backoff_started,
        "backoff_finished_monotonic": backoff_finished,
    }
    try:
        observer(event)
    except Exception:
        # Diagnostics must never alter request or safety behavior.
        pass


class TestnetRestTransport(Protocol):
    base_url: str

    def request(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> TestnetHttpResponse: ...


class TestnetStreamTransport(Protocol):
    def messages(self) -> Iterator[Mapping[str, Any]]: ...


class TestnetWebSocketSession(Protocol):
    def send(self, message: str) -> None: ...

    def recv(self, timeout: float | None = None) -> str | bytes: ...

    def close(self) -> None: ...


class TestnetUserStreamTransport(Protocol):
    def connect(
        self,
        url: str,
        *,
        open_timeout_seconds: float,
        close_timeout_seconds: float,
        max_message_bytes: int,
    ) -> TestnetWebSocketSession: ...


class TestnetStreamTransportError(TestnetTransportError):
    """A private user-data WebSocket connection or frame failed."""


class WebsocketsTestnetUserStreamTransport:
    """Bounded JSON WebSocket transport for the Spot Testnet WS API."""

    def connect(
        self,
        url: str = TESTNET_SPOT_WS_API_URL,
        *,
        open_timeout_seconds: float = 10.0,
        close_timeout_seconds: float = 5.0,
        max_message_bytes: int = 256 * 1024,
    ) -> TestnetWebSocketSession:
        from urllib.parse import urlsplit

        parsed = urlsplit(url)
        if parsed.scheme != "wss" or parsed.hostname != "ws-api.testnet.binance.vision":
            raise ValueError("Testnet user stream requires the official Spot Testnet WS API host")
        if not math.isfinite(open_timeout_seconds) or open_timeout_seconds <= 0:
            raise ValueError("WebSocket open timeout must be finite and positive")
        if not math.isfinite(close_timeout_seconds) or close_timeout_seconds <= 0:
            raise ValueError("WebSocket close timeout must be finite and positive")
        if type(max_message_bytes) is not int or max_message_bytes <= 0:
            raise ValueError("WebSocket message limit must be a positive integer")
        try:
            from websockets.sync.client import connect
        except ImportError as exc:
            raise TestnetStreamTransportError(
                "the websockets package is required for private Testnet user data"
            ) from exc
        try:
            return connect(
                url,
                open_timeout=open_timeout_seconds,
                close_timeout=close_timeout_seconds,
                max_size=max_message_bytes,
                max_queue=1,
                ping_interval=20,
                ping_timeout=60,
                proxy=None,
            )
        except Exception as exc:
            raise TestnetStreamTransportError(
                "Testnet user-data WebSocket connection failed",
                cause=exc,
            ) from exc


class RecordedTestnetWebSocketSession:
    def __init__(self, frames: Sequence[str]):
        self._frames = list(frames)
        self.sent: list[str] = []
        self.closed = False

    def send(self, message: str) -> None:
        if self.closed:
            raise TestnetStreamTransportError("recorded WebSocket is closed")
        self.sent.append(message)

    def recv(self, timeout: float | None = None) -> str:
        if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("WebSocket receive timeout must be finite and positive")
        if self.closed or not self._frames:
            raise TestnetStreamTransportError("recorded WebSocket frames exhausted")
        return self._frames.pop(0)

    def close(self) -> None:
        self.closed = True


class RecordedTestnetUserStreamTransport:
    def __init__(
        self,
        sessions: Sequence[TestnetWebSocketSession | TestnetStreamTransportError],
    ):
        self._sessions = list(sessions)
        self.calls: list[str] = []

    def connect(
        self,
        url: str = TESTNET_SPOT_WS_API_URL,
        *,
        open_timeout_seconds: float = 10.0,
        close_timeout_seconds: float = 5.0,
        max_message_bytes: int = 256 * 1024,
    ) -> TestnetWebSocketSession:
        self.calls.append(url)
        if not self._sessions:
            raise AssertionError("unexpected Testnet WebSocket connect")
        session = self._sessions.pop(0)
        if isinstance(session, TestnetStreamTransportError):
            raise session
        return session


@dataclass(frozen=True, slots=True)
class RecordedExchange:
    method: str
    path: str
    response: TestnetHttpResponse | None = None
    error: TestnetTransportError | None = None


class RecordedTestnetTransport:
    base_url = "https://testnet.binance.vision"

    def __init__(self, exchanges: Sequence[RecordedExchange]):
        self._exchanges = list(exchanges)
        self.calls: list[tuple[str, str, str]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> TestnetHttpResponse:
        self.calls.append((method, path, query))
        if not self._exchanges:
            raise AssertionError(f"unexpected transport call {method} {path}")
        exchange = self._exchanges.pop(0)
        if exchange.method.upper() != method.upper() or exchange.path != path:
            raise AssertionError(
                f"unexpected transport call {method} {path}; expected {exchange.method} {exchange.path}"
            )
        if exchange.error is not None:
            raise exchange.error
        if exchange.response is None:
            raise AssertionError(
                f"recorded exchange for {method} {path} has neither response nor error"
            )
        return exchange.response


class RecordedStreamTransport:
    def __init__(self, messages: Sequence[Mapping[str, Any]]):
        self._messages = tuple(dict(message) for message in messages)

    def messages(self) -> Iterator[Mapping[str, Any]]:
        yield from self._messages


class UrllibTestnetRestTransport:
    _MAX_RESPONSE_BYTES = 8 * 1024 * 1024
    _READ_CHUNK_BYTES = 64 * 1024

    def __init__(self, base_url: str = "https://testnet.binance.vision"):
        self.base_url = base_url

    def _response_from_payload(
        self,
        status_code: int,
        headers: Mapping[str, object] | http.client.HTTPMessage | None,
        payload: bytes,
    ) -> TestnetHttpResponse:
        raw = payload.decode("utf-8", errors="replace")
        return TestnetHttpResponse(
            status_code=status_code,
            headers=_lowercase_headers(headers),
            json_body=_parse_json_body(raw),
            raw=raw,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> TestnetHttpResponse:
        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{query}"
        request = urllib.request.Request(url, method=method.upper())
        request.add_header("Accept", "application/json")
        if api_key is not None:
            request.add_header("X-MBX-APIKEY", api_key)
        try:
            with self._open(request, timeout_seconds) as response:
                payload = self._read_response(response, timeout_seconds)
                return self._response_from_payload(
                    int(getattr(response, "status")),
                    getattr(response, "headers", {}),
                    payload,
                )
        except urllib.error.HTTPError as exc:
            payload = self._read_response(exc, timeout_seconds)
            return self._response_from_payload(
                int(getattr(exc, "status", exc.code)),
                getattr(exc, "headers", getattr(exc, "hdrs", {})),
                payload,
            )
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError):
            # Do not echo the request URL: signed query parameters must never
            # enter exception text, diagnostics, or operator-facing outcomes.
            raise TestnetTransportError("testnet REST transport failed") from None

    def _open(self, request: urllib.request.Request, timeout_seconds: float) -> Any:
        return urllib.request.urlopen(request, timeout=timeout_seconds)  # noqa: S310

    def _read_response(self, response: Any, timeout_seconds: float) -> bytes:
        deadline = time.monotonic() + timeout_seconds
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = response.read(self._READ_CHUNK_BYTES)
            if not chunk:
                return b"".join(chunks)
            total += len(chunk)
            if total > self._MAX_RESPONSE_BYTES:
                raise TestnetTransportError("testnet REST response exceeded its byte limit")
            chunks.append(chunk)
            if time.monotonic() >= deadline:
                raise TestnetTransportError("testnet REST response exceeded its bounded read time")


class CampaignReadTransport(UrllibTestnetRestTransport):
    """Reuse verified TLS only for GETs to the fixed Spot Testnet host."""

    def __init__(self) -> None:
        super().__init__()
        self._idle: list[tuple[float, http.client.HTTPSConnection]] = []
        self._lock = threading.Lock()
        self._closed = False
        self._host = "testnet.binance.vision"
        proxy = urllib.request.getproxies().get("https")
        self._proxy = (
            urllib.parse.urlsplit(proxy)
            if proxy and not urllib.request.proxy_bypass(self._host)
            else None
        )

    def _acquire(self, timeout: float) -> http.client.HTTPSConnection:
        with self._lock:
            if self._closed:
                raise TestnetTransportError("Testnet campaign transport closed")
            while self._idle:
                returned, conn = self._idle.pop()
                if conn.sock is not None and time.monotonic() - returned < 5:
                    conn.timeout = timeout
                    conn.sock.settimeout(timeout)
                    return conn
                conn.close()
        if self._proxy is None:
            return http.client.HTTPSConnection(self._host, timeout=timeout)
        conn = http.client.HTTPSConnection(
            self._proxy.hostname or "", self._proxy.port or 80, timeout=timeout
        )
        conn.set_tunnel(self._host, 443)
        return conn

    def request(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> TestnetHttpResponse:
        if self.base_url != "https://testnet.binance.vision" or not path.startswith("/api/v3/"):
            raise PermissionError("fixed Spot Testnet endpoint required")
        if method != "GET" or (
            self._proxy is not None
            and (
                self._proxy.scheme != "http"
                or not self._proxy.hostname
                or self._proxy.username is not None
            )
        ):
            return super().request(
                method, path, query=query, api_key=api_key, timeout_seconds=timeout_seconds
            )
        headers = {"Accept": "application/json"}
        if api_key is not None:
            headers["X-MBX-APIKEY"] = api_key
        conn = None
        try:
            conn = self._acquire(timeout_seconds)
            conn.request("GET", path + ("?" + query if query else ""), headers=headers)
            with conn.getresponse() as response:
                payload = self._read_response(response, timeout_seconds)
                result = self._response_from_payload(response.status, response.headers, payload)
                reusable = not response.will_close and response.status == 200
            with self._lock:
                if reusable and not self._closed and len(self._idle) < 6:
                    self._idle.append((time.monotonic(), conn))
                    conn = None
            return result
        except (http.client.HTTPException, OSError, ValueError):
            raise TestnetTransportError("Testnet campaign GET failed") from None
        finally:
            if conn is not None:
                conn.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            while self._idle:
                self._idle.pop()[1].close()


class OrderDisabledTestnetRestTransport(UrllibTestnetRestTransport):
    """Only permit the observation's known Testnet reads, with no redirects."""

    _READ_PATHS = frozenset(
        {
            "/api/v3/time",
            "/api/v3/exchangeInfo",
            "/api/v3/account",
            "/api/v3/openOrders",
            "/api/v3/myTrades",
            "/api/v3/order",
            "/api/v3/depth",
            "/api/v3/ticker/bookTicker",
        }
    )

    def __init__(self) -> None:
        super().__init__()

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        self._opener = urllib.request.build_opener(NoRedirect())

    def request(self, method: str, path: str, **kwargs) -> TestnetHttpResponse:
        if method != "GET" or path not in self._READ_PATHS:
            raise PermissionError("order-disabled Testnet transport blocked a REST operation")
        return super().request(method, path, **kwargs)

    def _open(self, request: urllib.request.Request, timeout_seconds: float) -> Any:
        if self.base_url != "https://testnet.binance.vision":
            raise PermissionError("order-disabled Testnet transport requires the Spot Testnet host")
        return self._opener.open(request, timeout=timeout_seconds)


class _SubscriptionOnlyTestnetWebSocket:
    def __init__(self, connection: TestnetWebSocketSession) -> None:
        self._connection = connection

    def send(self, message: str) -> None:
        payload = _parse_json_body(message)
        if (
            not isinstance(payload, dict)
            or payload.get("method") != "userDataStream.subscribe.signature"
        ):
            raise PermissionError(
                "order-disabled Testnet transport only permits user-data subscription"
            )
        self._connection.send(message)

    def recv(self, timeout: float | None = None):
        return self._connection.recv(timeout=timeout)

    def close(self) -> None:
        self._connection.close()


class OrderDisabledTestnetUserStreamTransport(WebsocketsTestnetUserStreamTransport):
    def connect(self, url: str = TESTNET_SPOT_WS_API_URL, **kwargs) -> TestnetWebSocketSession:
        if url != TESTNET_SPOT_WS_API_URL:
            raise PermissionError(
                "order-disabled Testnet transport requires the Testnet user stream"
            )
        return _SubscriptionOnlyTestnetWebSocket(super().connect(url, **kwargs))
