from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Iterator, Mapping, Protocol, Sequence


def _lowercase_headers(headers: Mapping[str, Any] | None) -> dict[str, str]:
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
        super().__init__(reason)
        self.reason = reason
        if cause is not None:
            self.__cause__ = cause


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
        if not self._exchanges:
            raise AssertionError(f"unexpected transport call {method} {path} {query}")
        exchange = self._exchanges.pop(0)
        if exchange.method.upper() != method.upper() or exchange.path != path:
            raise AssertionError(
                f"unexpected transport call {method} {path} {query}; expected {exchange.method} {exchange.path}"
            )
        if exchange.error is not None:
            raise exchange.error
        if exchange.response is None:
            raise AssertionError(
                f"recorded exchange for {method} {path} has neither response nor error"
            )
        self.calls.append((method, path, query))
        return exchange.response


class RecordedStreamTransport:
    def __init__(self, messages: Sequence[Mapping[str, Any]]):
        self._messages = tuple(dict(message) for message in messages)

    def messages(self) -> Iterator[Mapping[str, Any]]:
        yield from self._messages


class UrllibTestnetRestTransport:
    def __init__(self, base_url: str = "https://testnet.binance.vision"):
        self.base_url = base_url

    def _response_from_payload(
        self, status_code: int, headers: Mapping[str, Any] | None, payload: bytes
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
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
                payload = response.read()
                return self._response_from_payload(
                    int(getattr(response, "status")),
                    getattr(response, "headers", {}),
                    payload,
                )
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            return self._response_from_payload(
                int(getattr(exc, "status", exc.code)),
                getattr(exc, "headers", getattr(exc, "hdrs", {})),
                payload,
            )
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
            raise TestnetTransportError(f"testnet transport failed: {exc}") from exc
