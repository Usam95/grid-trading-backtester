from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.paper_campaign_coverage import PaperGridCoverage

_BASE = datetime(2026, 12, 24, tzinfo=timezone.utc)


def at(ms):
    return DomainTime(_BASE + timedelta(milliseconds=ms))


def test_silence_expires_from_trade_time_without_backfill():
    coverage = PaperGridCoverage()
    coverage.start(at(0))
    coverage.observe(at(1000), at(500))
    coverage.observe(at(2000), at(1500))
    assert coverage.finish(at(7000)) == {"active_ms": 3501, "paused_ms": 0, "unready_ms": 3499}
    assert coverage.finish(at(9000))["active_ms"] == 3501


def test_pause_only_recovers_on_fresh_evidence_and_grids_are_independent():
    first, second = PaperGridCoverage(), PaperGridCoverage()
    for grid in (first, second):
        grid.start(at(0))
        grid.observe(at(0), at(0))
    first.pause(at(1000))
    first.observe(at(5000), at(1000))
    first.observe(at(6000), at(5500))
    assert first.finish(at(8000)) == {"active_ms": 3000, "paused_ms": 5000, "unready_ms": 0}
    assert second.finish(at(8000)) == {"active_ms": 3001, "paused_ms": 0, "unready_ms": 4999}


def test_old_batches_are_unready_and_future_skew_cannot_extend_ttl():
    coverage = PaperGridCoverage()
    coverage.start(at(0))
    coverage.observe(at(1000), at(2500))
    with pytest.raises(ValueError):
        coverage.observe(at(1100), at(2601))
    coverage.observe(at(5000), at(0))
    with pytest.raises(ValueError):
        coverage.observe(at(4999), at(4000))
    assert coverage.finish(at(7000)) == {"active_ms": 3001, "paused_ms": 0, "unready_ms": 3999}


def test_duration_is_bounded_and_no_mutation_after_finish():
    coverage = PaperGridCoverage(max_duration_ms=1000)
    coverage.start(at(0))
    coverage.observe(at(0), at(0))
    assert coverage.finish(at(10000)) == {"active_ms": 1000, "paused_ms": 0, "unready_ms": 0}
    with pytest.raises(ValueError):
        coverage.observe(at(10001), at(10001))
