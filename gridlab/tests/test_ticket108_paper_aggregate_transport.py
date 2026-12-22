from unittest.mock import Mock, call

from gridlab.runtime.binance_public import PersistentBinancePublicAggregateTradesRestTransport


def test_paper_aggregate_requests_share_one_connection(monkeypatch):
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = 200
    response.getheaders.return_value = [("X-MBX-USED-WEIGHT-1M", "4")]
    response.read.return_value = b"[]"
    response.will_close = False
    connection_factory = Mock(return_value=connection)
    monkeypatch.setattr("http.client.HTTPSConnection", connection_factory)

    transport = PersistentBinancePublicAggregateTradesRestTransport()
    for cursor in (None, 42):
        result = transport.get_aggregate_trades(
            symbol="BTCUSDT", from_id=cursor, limit=1000,
            timeout_seconds=3, max_response_bytes=100,
        )
        assert result.body == b"[]"
    transport.close()

    connection_factory.assert_called_once_with("data-api.binance.vision", timeout=3)
    assert connection.request.call_args_list == [
        call("GET", "/api/v3/aggTrades?symbol=BTCUSDT&limit=1000",
             headers={"Accept": "application/json"}),
        call("GET", "/api/v3/aggTrades?symbol=BTCUSDT&fromId=42&limit=1000",
             headers={"Accept": "application/json"}),
    ]
    assert response.read.call_args_list == [call(101), call(101)]
    connection.close.assert_called_once()
