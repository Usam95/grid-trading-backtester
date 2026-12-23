"""Per-grid public safety transport with a persistent server-time connection."""

from __future__ import annotations

import http.client
import math
from contextlib import contextmanager

from gridlab.runtime.binance_public import BinanceHttpResponse, BinancePublicTransportError
from gridlab.runtime.binance_safety_source import UrllibBinanceSafetyRestTransport


class _CampaignSafetyTransport:
    def __init__(self):
        self._connection = None
        self._closed = False
        self._other_routes = UrllibBinanceSafetyRestTransport()

    def close(self):
        self._closed = True
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def get(self, *, path, timeout_seconds, max_response_bytes):
        if self._closed:
            raise RuntimeError("campaign safety transport is closed")
        if path != "/api/v3/time":
            # The existing transport validates the fixed exchangeInfo route.
            return self._other_routes.get(
                path=path, timeout_seconds=timeout_seconds, max_response_bytes=max_response_bytes
            )
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or type(max_response_bytes) is not int
            or max_response_bytes <= 0
        ):
            raise ValueError("timeout and response byte limit must be positive")
        try:
            if self._connection is None:
                self._connection = http.client.HTTPSConnection(
                    "api.binance.com", timeout=timeout_seconds
                )
            elif self._connection.sock is not None:
                self._connection.sock.settimeout(timeout_seconds)
            self._connection.request("GET", "/api/v3/time", headers={"Accept": "application/json"})
            response = self._connection.getresponse()
            try:
                body = response.read(max_response_bytes + 1)
                result = BinanceHttpResponse(response.status, dict(response.getheaders()), body)
                # Never reuse a connection with an unread response or a redirect.
                if len(body) > max_response_bytes or response.status != 200 or response.will_close:
                    self._connection.close()
                    self._connection = None
                return result
            finally:
                response.close()
        except (OSError, http.client.HTTPException) as exc:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            raise BinancePublicTransportError("public Binance server time request failed") from exc


@contextmanager
def campaign_safety_transport():
    """Own one connection for one grid; requests are never retried here."""
    transport = _CampaignSafetyTransport()
    try:
        yield transport
    finally:
        transport.close()
