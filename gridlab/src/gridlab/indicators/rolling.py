"""Linear-time rolling indicator helpers."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator


def rolling_min_max(
    values: Iterable[float], lookback: int
) -> Iterator[tuple[float, float]]:
    """Yield causal rolling minima/maxima with expanding warmup windows.

    Equal values stay in arrival order so expiry preserves the earliest still-
    valid tie. Each index enters and leaves each monotonic deque at most once.
    """
    window = max(1, int(lookback))
    minima: deque[tuple[int, float]] = deque()
    maxima: deque[tuple[int, float]] = deque()

    for index, raw_value in enumerate(values):
        value = float(raw_value)
        first_in_window = index - window + 1
        while minima and minima[0][0] < first_in_window:
            minima.popleft()
        while maxima and maxima[0][0] < first_in_window:
            maxima.popleft()
        while minima and minima[-1][1] > value:
            minima.pop()
        while maxima and maxima[-1][1] < value:
            maxima.pop()

        minima.append((index, value))
        maxima.append((index, value))
        yield minima[0][1], maxima[0][1]
