from __future__ import annotations

import json
import socket
import sqlite3
import time
from contextlib import closing, nullcontext
from datetime import datetime, timedelta
from threading import Event
from urllib.parse import parse_qs, urlsplit

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    BinancePublicMarketDataEnvironment,
    normalize_binance_public_message,
)
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.testnet import BinanceTestnetCredential
from gridlab.runtime.testnet_campaign_application import CampaignApplication, main, run_campaign
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignIO as _TestnetCampaignIO
from gridlab.runtime.testnet_private_api import TestnetHttpResponse
from gridlab.runtime.testnet_report_liveness import verify_testnet_backup_for_restore
from gridlab.runtime.testnet_transport import (
    RecordedTestnetUserStreamTransport,
    TestnetStreamTransportError,
)
from gridlab.runtime.testnet_user_stream import BinanceSpotTestnetUserDataStreamClient
from test_testnet_campaign_application import FixtureVenue
from test_ticket168_testnet_shared_admission import NOW


class RehearsalVenue(FixtureVenue):
    """Recorded HTTP wire peer; the campaign composes its real REST/clock clients."""

    def __init__(self, *args, admit_request=None, **kwargs):
        self.request_records: list[tuple[str, str]] = []
        self.admit_request = admit_request
        super().__init__(*args, **kwargs)

    def record_request(self, method, path):
        if self.admit_request is not None:
            self.admit_request()
        clean_path = urlsplit(path).path
        if not method or not clean_path or "?" in clean_path:
            raise ValueError("request summary requires method and path only")
        self.request_records.append((str(method).upper(), clean_path))

    def clock(self):
        if hasattr(self, "runtime_clock"):
            return self.runtime_clock()
        return super().clock()

    def request(self, method, path, *, query="", api_key=None, **kwargs):
        self.record_request(method, path)
        if path == "/api/v3/time":
            observed = getattr(self, "runtime_clock", lambda: NOW)()
            stamp = int(observed.value.timestamp() * 1000)
            return _response(200, {"serverTime": stamp})
        if path == "/api/v3/exchangeInfo":
            symbol = parse_qs(query).get("symbol", [None])[0]
            assert symbol in {"BTCUSDT", "ETHUSDT"}
            observed = getattr(self, "runtime_clock", lambda: NOW)()
            return _response(200, {"timezone": "UTC", "serverTime": int(observed.value.timestamp() * 1000),
                                  "symbols": [_exchange_symbol(symbol)]})
        if path == "/api/v3/account" and hasattr(self, "runtime_clock"):
            receipt = super().request(method, path, query=query, api_key=api_key, **kwargs)
            body = {**receipt.json_body, "updateTime": int(self.runtime_clock().value.timestamp() * 1000)}
            return _response(receipt.status_code, body)
        return super().request(method, path, query=query, api_key=api_key, **kwargs)


def _response(status: int, body: object) -> TestnetHttpResponse:
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    return TestnetHttpResponse(status, {}, body, raw)


def _exchange_symbol(symbol: str) -> dict[str, object]:
    is_btc = symbol == "BTCUSDT"
    return {
        "symbol": symbol,
        "status": "TRADING",
        "baseAsset": symbol[:-4],
        "quoteAsset": "USDT",
        "baseAssetPrecision": 8,
        "quoteAssetPrecision": 8,
        "orderTypes": ["LIMIT", "LIMIT_MAKER", "MARKET"],
        "isSpotTradingAllowed": True,
        "permissions": ["SPOT"],
        "filters": [
            {"filterType": "PRICE_FILTER", "minPrice": "0.10" if is_btc else "0.01",
             "maxPrice": "10000000", "tickSize": "0.10" if is_btc else "0.01"},
            {"filterType": "LOT_SIZE", "minQty": "0.000001" if is_btc else "0.0001",
             "maxQty": "100000", "stepSize": "0.000001" if is_btc else "0.0001"},
            {"filterType": "MIN_NOTIONAL", "minNotional": "5", "applyToMarket": True,
             "avgPriceMins": 5},
            {"filterType": "MAX_NUM_ORDERS", "maxNumOrders": 200},
        ],
    }


class QuietPrivateSession:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed = Event()
        self.venue = None

    def send(self, message: str) -> None:
        self.sent.append(message)

    def recv(self, timeout=None) -> str:
        if self.closed.is_set():
            raise TestnetStreamTransportError("recorded stream closed")
        if self.sent:
            request = json.loads(self.sent.pop(0))
            return json.dumps({"id": request["id"], "status": 200,
                               "result": {"subscriptionId": 7}}, separators=(",", ":"))
        if self.venue is not None:
            orders = tuple(self.venue.orders.values())
            initial_buy = next((row["clientOrderId"] for row in orders
                                if row["symbol"] == "ETHUSDT" and row["side"] == "BUY"), None)
            for row in orders:
                if (row["symbol"] == "ETHUSDT" and row["status"] in {"NEW", "PARTIALLY_FILLED"}
                        and (row["side"] == "SELL" or row["clientOrderId"] == initial_buy)):
                    frame = self.venue.fill(row)
                    return json.dumps({"subscriptionId": 7, "event": frame.event}, separators=(",", ":"))
        if self.closed.wait(timeout or 0.01):
            raise TestnetStreamTransportError("recorded stream closed")
        raise TimeoutError("quiet recorded stream")

    def close(self) -> None:
        self.closed.set()


class RawPublicPump:
    """Feed real normalized Binance public frames into the campaign grid IO."""

    def __init__(self, symbol: str, clock) -> None:
        self.clock = clock
        self.identity = f"fixture-public-{symbol.lower()}-generation-1"
        self.generation = MarketDataGeneration(
            schema_version="market-data-generation/v1",
            source_name="binance-testnet-public",
            endpoint="wss://stream.testnet.binance.vision/ws",
            subscriptions=(f"{symbol.lower()}@bookTicker", f"{symbol.lower()}@kline_1m"),
            source_identity=self.identity,
            predecessor_identity=None,
            continuity="new",
            closure_reason=None,
            started_at=clock(),
            ended_at=None,
        )
        config = BinancePublicMarketDataConfig(
            symbol=symbol, market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        )
        self.symbol = symbol
        self.config = config
        self._sequence = 0
        self._records = [BinanceGenerationStarted(self.generation)]

    def poll(self, timeout_seconds=0):
        if self._records:
            return self._records.pop(0)
        self._sequence += 1
        received = self.clock()
        symbol = self.symbol
        raw = json.dumps({"stream": f"{symbol.lower()}@bookTicker", "data": {
            "u": self._sequence, "s": symbol,
            "b": "51282.0" if symbol == "BTCUSDT" else "1548.99", "B": "1",
            "a": "51282.1" if symbol == "BTCUSDT" else "1549.01", "A": "1",
        }}, separators=(",", ":"))
        return normalize_binance_public_message(
            raw, config=self.config, received_time=received, generation_identity=self.identity,
        )

    def close(self):
        self._records.clear()


def run_recorded_campaign(monkeypatch, tmp_path, confirm=None, admit_request=None, stop=None):
    import urllib.request

    from gridlab.runtime.testnet_profiles import load_testnet_account_manifest

    manifest_path = ("gridlab/examples/testnet-multi-grid/supervised/stage-a.json")
    manifest = load_testnet_account_manifest(manifest_path, executable_campaign=True)
    directory = tmp_path / "real-io-rehearsal"
    venue = RehearsalVenue(manifest, directory, admit_request=admit_request)
    elapsed = 0.001
    confirmed = False
    stopped = False

    def monotonic():
        return elapsed

    def local_clock() -> DomainTime:
        return DomainTime(NOW.value + timedelta(seconds=elapsed))

    def sleep(seconds):
        nonlocal elapsed, confirmed, stopped
        # Confirm on the owner's wait boundary after durable preview publication.
        preview_path = directory / "preview.json"
        if preview_path.is_file() and not confirmed:
            digest = json.loads(preview_path.read_text(encoding="utf-8"))["preview_set_digest"]
            if confirm is None:
                main(["start", "--directory", str(directory), "--preview-digest", digest,
                      "--operator", "offline-rehearsal"])
            else:
                confirm(directory, digest)
            confirmed = True
        if stop and not stopped and len(venue.trades) == 4 and len(venue.placement_params) == 4:
            stop(directory, local_clock())
            stopped = True
        # Give the private stream real time to run. The fixture
        # clock does not age signed evidence while coverage instruments a write.
        time.sleep(seconds)
        elapsed = round(elapsed + seconds, 6)

    venue.runtime_clock = local_clock
    credential = BinanceTestnetCredential("fixture-key", "fixture-secret", "fixture-generation")
    private_session = QuietPrivateSession()
    private_session.venue = venue

    class KlineResponse:
        status = 200
        headers = {}

        def __init__(self, request):
            self.url = request.full_url
            symbol = parse_qs(urlsplit(self.url).query)["symbol"][0]
            self.body = json.dumps(_klines(local_clock(), symbol)).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def geturl(self):
            return self.url

        def read(self, length=-1):
            return self.body if length < 0 else self.body[:length]

    class KlineOpener:
        def open(self, request, timeout=None):
            parsed = urlsplit(request.full_url)
            venue.record_request(request.get_method(), parsed.path)
            assert parsed.scheme == "https"
            assert parsed.netloc == "testnet.binance.vision"
            assert parsed.path == "/api/v3/klines"
            return KlineResponse(request)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_handlers: KlineOpener())
    monkeypatch.setattr(socket, "create_connection", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("offline rehearsal attempted a real network connection")
    ))
    def market_pump_factory(config, _rest, clock):
        return RawPublicPump(config.symbol, clock)

    def private_stream_factory(bound_credential):
        return BinanceSpotTestnetUserDataStreamClient(
            RecordedTestnetUserStreamTransport([private_session]), bound_credential,
            clock=local_clock, timestamp_clock=local_clock,
        )

    io = _TestnetCampaignIO(
        profiles=manifest.grids,
        credential=credential,
        transport_factory=lambda: venue,
        market_pump_factory=market_pump_factory,
        private_stream_factory=private_stream_factory,
        local_clock=local_clock,
        monotonic=monotonic,
    )
    try:
        assert io.clock_ready
        private_deadline = time.monotonic() + 2
        while not io.private_ready and time.monotonic() < private_deadline:
            time.sleep(0.01)
        assert io.private_ready
        assert set(io.exchange_info_evidence) == {"BTCUSDT", "ETHUSDT"}
        assert all(io.grids[profile.grid_id].rules.evidence.source.stream == f"exchangeInfo:{profile.symbol}"
                   for profile in manifest.grids)

        clean = run_campaign(
            stage="stage-a", manifest=manifest, campaign_id="real-io-rehearsal", directory=directory,
            seconds=4, source_revision="1" * 40, io=io, power_guard=nullcontext(),
            lock_root=tmp_path / "authority",
            application_factory=lambda *args: CampaignApplication(
                *args, monotonic=monotonic, sleep=sleep,
            ),
        )
        status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
        # Manual STOP must reconcile but can never count as a completed deadline.
        assert clean is (stop is None), {key: status.get(key) for key in ("state", "reason", "failure_sites")}
        expected_reason = "account_stop" if stop else "deadline"
        assert status["reason"] == expected_reason and status["reconciled"] is True
        assert status["order_authority"] is False
        assert all(grid.last_quote_event is not None and grid.last_quote_event.exchange_event_time_ms is None
                   for grid in io.grids.values())
        preview = json.loads((directory / "preview.json").read_text(encoding="utf-8"))
        for entry in preview["grids"]:
            latest = io.grids[entry["grid_id"]].bars[-1].closed_kline.candle_bar.closed_at.value
            previewed_at = datetime.fromisoformat(entry["preview"]["previewed_at"].replace("Z", "+00:00"))
            assert latest < previewed_at  # The preview follows the candle's closing time.
        assert {order["symbol"] for order in venue.placement_params} == {"BTCUSDT", "ETHUSDT"}
        assert all(order["type"] == "LIMIT_MAKER" for order in venue.placement_params)
        eth_sides = [order["side"] for order in venue.placement_params if order["symbol"] == "ETHUSDT"]
        terminal = json.loads((directory / "financial-terminal.json").read_text(encoding="utf-8"))
        event_types = [json.loads(line).get("type") for line in
                       (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        assert eth_sides == ["BUY", "SELL", "BUY"], {
            "eth_sides": eth_sides,
            "trade_count": len(venue.trades),
            "order_states": [(row["symbol"], row["side"], row["status"], row["executedQty"])
                             for row in venue.orders.values()],
            "eth_strategy": status.get("strategy", {}).get("diagnostic-eth"),
            "eth_terminal": next(grid for grid in terminal["grids"] if grid["symbol"] == "ETHUSDT"),
            "events": event_types[-12:],
            "private_ready": io.private_ready, "private_gap": io.private.gap_open,
        }
        assert len(venue.trades) == 4
        eth_terminal = next(grid for grid in terminal["grids"] if grid["symbol"] == "ETHUSDT")
        assert len(eth_terminal["fills"]) == 4
        assert len(eth_terminal["completed_cycles"]) == 1
        assert all(order["venue_order_id"] for grid in terminal["grids"] for order in grid["orders"])
        assert not terminal["unexplained_native_differences"]
        assert not terminal["unresolved_execution_ids"]
        assert all(grid["balance_breakdown"]["USDT"]["reserved"] == "0" for grid in terminal["grids"])
        [backup_manifest] = (directory / "backups").glob("*.json")
        restored = tmp_path / "restored.sqlite3"
        backup = verify_testnet_backup_for_restore(
            backup_manifest, expected_account_scope_id=terminal["account_scope_id"],
            expected_campaign_id=terminal["campaign_id"], expected_generation_id=terminal["generation_id"],
            expected_manifest_id=terminal["manifest_id"], restore_to=restored,
        )
        assert backup.compression == "gzip"
        with (
            closing(sqlite3.connect((directory / "campaign.sqlite3").as_uri() + "?mode=ro", uri=True)) as original,
            closing(sqlite3.connect(restored.as_uri() + "?mode=ro", uri=True)) as restored_database,
        ):
            executions = original.execute(
                "SELECT status, json_extract(execution_json, '$.source_channel') FROM testnet_campaign_executions"
            ).fetchall()
            assert len(executions) == 4 and all(status == "APPLIED" for status, _ in executions)
            assert any(channel == "binance-testnet-user-data-websocket-api" for _, channel in executions)
            for sql in (
                "SELECT projection_json FROM testnet_admission_allocations ORDER BY grid_id",
                "SELECT receipt_id, balance_body_sha256, metadata_sha256 FROM testnet_balance_observations ORDER BY sequence",
            ):
                assert original.execute(sql).fetchall() == restored_database.execute(sql).fetchall()
        assert status["state"] == "STOPPED" and status["reconciled"] is True
        assert status["reason"] == expected_reason
        assert io.clock_discipline.placement_ready
        counts = {}
        for method, path in venue.request_records:
            key = (method, path)
            counts[key] = counts.get(key, 0) + 1
        requests = [{"method": method, "path": path, "count": count}
                    for (method, path), count in sorted(counts.items())]
        assert all("?" not in request["path"] for request in requests)
        assert all(set(request) == {"method", "path", "count"} for request in requests)
        return {"status": status, "venue_request_count": len(venue.request_records),
                "venue_requests": requests}
    finally:
        io.close()


def test_executable_campaign_reaches_signed_post_and_deadline_reconcile_with_real_campaign_io(
    monkeypatch, tmp_path,
):
    report = run_recorded_campaign(monkeypatch, tmp_path)
    assert report["status"]["state"] == "STOPPED"
    assert report["venue_request_count"] > 0
    assert report["venue_requests"]


def _klines(now: DomainTime, symbol: str) -> list[list[object]]:
    now_ms = int(now.value.timestamp() * 1000)
    current_open = now_ms // 60_000 * 60_000
    rows = []
    price = "51282.05" if symbol == "BTCUSDT" else "1550"
    high = "51300" if symbol == "BTCUSDT" else "1560"
    low = "51200" if symbol == "BTCUSDT" else "1540"
    for index in range(122):
        opened = current_open - (122 - index) * 60_000
        close = opened + 59_999
        rows.append([opened, price, high, low, price, "1", close,
                     price, 2, "0.5", price, "0"])
    return rows
