from datetime import datetime, timedelta, timezone
import json

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import BinanceHttpResponse, BinancePublicProtocolError
from gridlab.runtime.binance_safety_source import BinanceSafetySourceCollector
from gridlab.runtime.paper_clock import calibrate_paper_clock
from gridlab.runtime.paper_launch import _safety_source_policy


@pytest.mark.parametrize("offset, accepted", [(29, True), (61, False)])
def test_paper_clock_calibrates_host_offset_and_independently_checks_time(offset, accepted):
    baseline = datetime(2026, 12, 22, tzinfo=timezone.utc)
    elapsed_ms = 0
    response_bias = 0

    def host_clock():
        return DomainTime(baseline + timedelta(milliseconds=elapsed_ms))

    class Transport:
        def get(self, path, **_):
            nonlocal elapsed_ms
            assert path == "/api/v3/time"
            elapsed_ms += 200
            midpoint = baseline + timedelta(
                seconds=offset + response_bias, milliseconds=elapsed_ms - 100
            )
            return BinanceHttpResponse(200, {}, json.dumps({
                "serverTime": int(midpoint.timestamp() * 1000)
            }).encode())

    transport = Transport()
    policy = _safety_source_policy()
    raw = BinanceSafetySourceCollector(transport=transport, policy=policy, clock=host_clock)
    with pytest.raises(BinancePublicProtocolError, match="skew policy"):
        raw.collect_server_time()

    if not accepted:
        with pytest.raises(BinancePublicProtocolError, match="insufficient usable"):
            calibrate_paper_clock(raw.sample_server_time, monotonic=lambda: elapsed_ms / 1000)
        return

    clock = calibrate_paper_clock(raw.sample_server_time, monotonic=lambda: elapsed_ms / 1000)
    assert clock.now().value == host_clock().value + timedelta(seconds=29)
    verified = BinanceSafetySourceCollector(
        transport=transport, policy=policy, clock=clock.now, clock_uncertainty=clock.uncertainty
    )
    assert verified.collect_server_time().measured_clock_skew == timedelta(0)
    response_bias = 1.4
    with pytest.raises(BinancePublicProtocolError, match="skew policy"):
        verified.collect_server_time()
