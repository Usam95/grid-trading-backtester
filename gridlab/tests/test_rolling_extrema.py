from __future__ import annotations

from gridlab.indicators.rolling import rolling_min_max


def _slice_min_max(values: list[float], lookback: int) -> list[tuple[float, float]]:
    window_size = max(1, int(lookback))
    closes: list[float] = []
    result: list[tuple[float, float]] = []
    for value in values:
        closes.append(float(value))
        window = closes[-window_size:]
        result.append((min(window), max(window)))
    return result


def test_rolling_min_max_matches_slice_values_for_ties_warmup_and_bounds() -> None:
    periodic = [100.0 + ((index * 37) % 211) / 100.0 for index in range(1024)]
    fixtures = (
        [],
        [7.0],
        [5.0, 5.0, 5.0, 1.0, 1.0, 7.0, 7.0, 0.0],
        [float(index) for index in range(257)],
        [float(index) for index in range(257, 0, -1)],
        periodic,
    )

    for values in fixtures:
        for lookback in (0, 1, 2, 5, 25, 100, 1000):
            assert list(rolling_min_max(values, lookback)) == _slice_min_max(
                values, lookback
            )
