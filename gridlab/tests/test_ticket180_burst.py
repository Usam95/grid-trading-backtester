import pytest

from gridlab.runtime.capture_burst_probe import run_probe


def test_offline_burst_verifies_interleaved_values_and_measures_lag():
    report = run_probe(symbol_count=3, records_per_symbol=20)
    assert report["verified"] is True
    assert report["records"] == sum(report["counts"].values()) == 60
    assert len(report["counts"]) == 3
    assert report["raw_bytes"] > report["gzip_bytes"] > 0
    assert report["sealed_bytes"] >= report["gzip_bytes"]
    assert report["records_per_second"] > 0
    lag = report["producer_to_write_ms"]
    assert 0 <= lag["p50"] <= lag["p95"] <= lag["max"]


@pytest.mark.parametrize("kwargs", [
    {"symbol_count": 0}, {"symbol_count": 6}, {"records_per_symbol": 0},
    {"records_per_symbol": 4097},
])
def test_probe_rejects_unbounded_work(kwargs):
    with pytest.raises(ValueError):
        run_probe(**kwargs)
