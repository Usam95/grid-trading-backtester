"""Correlate active-loop observations with retries without recording request secrets."""
import json
import time

import pytest

from gridlab.runtime.testnet import BinanceTestnetCredential
from gridlab.runtime.testnet_campaign_application import _ActiveReads
from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi
from test_ticket164_testnet_transport import response


def test_read_batch_records_retry_weight_and_no_signed_request_data():
    calls = []
    observed = []

    class Transport:
        def request(self, method, path, *, query, api_key, timeout_seconds):
            assert method == "GET" and "signature=" in query
            calls.append(path)
            return response(503 if len(calls) == 1 else 200, {"private": "never-store"},
                            headers={"X-MBX-USED-WEIGHT-1M": str(40 + len(calls))})

    api = BinanceSpotTestnetRestApi(
        Transport(), BinanceTestnetCredential("fixture-key", "fixture-secret", "v1"),
        sleep=lambda seconds: None, read_observer=observed.append,
    )
    reads = _ActiveReads(api, lambda: None, time.monotonic)
    assert reads.account().body["private"] == "never-store"
    [attempt] = reads.attempts
    assert [row["status_code"] for row in attempt["transport"]] == [503, 200]
    assert [row["used_weight"] for row in attempt["transport"]] == [41, 42]
    assert [row["attempt"] for row in attempt["transport"]] == [1, 2]
    assert attempt["invoked_utc_ns"] <= attempt["returned_utc_ns"]
    assert all(row["finished_monotonic"] >= row["started_monotonic"] for row in attempt["transport"])
    before = json.dumps(attempt)
    api.account()
    assert len(observed) == 3 and before == json.dumps(attempt)
    assert not any(token in before for token in ("fixture-key", "fixture-secret", "signature=", "never-store"))


def test_failed_read_keeps_completed_invocation_times_without_exception_details():
    class Failed:
        def account(self):
            raise OSError("fixture-secret")

    reads = _ActiveReads(Failed(), lambda: None, time.monotonic)
    with pytest.raises(OSError):
        reads.account()
    [attempt] = reads.attempts
    assert attempt["outcome"] == "failed"
    assert attempt["scheduled_utc_ns"] <= attempt["invoked_utc_ns"] <= attempt["returned_utc_ns"]
    assert "fixture-secret" not in json.dumps(attempt)
