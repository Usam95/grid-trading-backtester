from datetime import datetime
from types import SimpleNamespace

from backend.research_capacity import MAX_SUPPORTED_SELECTED_REPLAY_BARS
from backend.research_data_selection import replay_range_suggestions
from backend.schemas import StudioDatasetBrowserEntry, StudioVerifiedRange


def _range(identity, start, end):
    return StudioVerifiedRange(
        identity=identity, start=datetime.fromisoformat(start), end=datetime.fromisoformat(end)
    )


def _dataset(*ranges, status="verified"):
    return StudioDatasetBrowserEntry.model_construct(
        symbol="BTCEUR", interval="1m", readiness="ready",
        validation=SimpleNamespace(status=status), verified_ranges=list(ranges),
    )


def test_suggestions_use_separate_verified_ranges_and_clip_to_development():
    dataset = _dataset(
        _range("large", "2022-01-01T00:00:00+00:00", "2025-01-01T00:00:00+00:00"),
        _range("recent", "2026-01-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00"),
    )
    recent, longest = replay_range_suggestions(dataset)
    assert recent.verified_range_identity == "recent"
    assert recent.end_exclusive.isoformat() == "2026-02-01T00:00:00+00:00"
    assert recent.bars == 30 * 1440
    assert longest.verified_range_identity == "large"
    assert longest.bars == MAX_SUPPORTED_SELECTED_REPLAY_BARS


def test_suggestions_exclude_blocked_datasets_and_predevelopment_ranges():
    early = _range("early", "2022-01-01T00:00:00+00:00", "2023-01-01T00:00:00+00:00")
    current = _range("current", "2025-01-01T00:00:00+00:00", "2025-02-01T00:00:00+00:00")
    assert replay_range_suggestions(_dataset(early)) == []
    assert replay_range_suggestions(_dataset(current, status="blocked")) == []
