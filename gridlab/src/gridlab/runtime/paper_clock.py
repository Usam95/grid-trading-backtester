"""Production Binance time calibration for one bounded Engineering Paper run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import time

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import BinancePublicProtocolError
from gridlab.runtime.binance_safety_source import BinanceServerTimeEvidenceV1


_MAX_HOST_OFFSET = timedelta(seconds=60)
_MAX_ROUND_TRIP = timedelta(seconds=1)
_MAX_SAMPLE_SPREAD = timedelta(milliseconds=500)
_MAX_WALL_MONOTONIC_DISAGREEMENT = timedelta(milliseconds=100)


@dataclass(frozen=True, slots=True)
class PaperClock:
    server_time: DomainTime
    midpoint: float
    uncertainty: timedelta
    offset: timedelta
    sample_identities: tuple[str, ...]
    monotonic: Callable[[], float]

    def now(self) -> DomainTime:
        return DomainTime(
            self.server_time.value + timedelta(seconds=self.monotonic() - self.midpoint)
        )

    def report(self) -> dict[str, object]:
        return {
            "policy": "binance-spot-engineering-paper-clock/v1",
            "source": "https://api.binance.com/api/v3/time",
            "sample_identities": self.sample_identities,
            "host_correction_seconds": self.offset.total_seconds(),
            "uncertainty_seconds": self.uncertainty.total_seconds(),
        }


def calibrate_paper_clock(
    sample_time: Callable[[], BinanceServerTimeEvidenceV1],
    *,
    monotonic: Callable[[], float] = time.monotonic,
) -> PaperClock:
    # As in Testnet, require agreement across samples and anchor to the
    # midpoint of the shortest round trip. Paper has its own host-offset bound.
    samples = []
    for _ in range(3):
        started = monotonic()
        evidence = sample_time()
        ended = monotonic()
        elapsed = timedelta(seconds=ended - started)
        wall_elapsed = evidence.received_at.value - evidence.request_started_at.value
        if abs(elapsed - wall_elapsed) > _MAX_WALL_MONOTONIC_DISAGREEMENT:
            raise BinancePublicProtocolError("host clock changed during Paper calibration")
        offset = evidence.server_time.value - (evidence.request_started_at.value + wall_elapsed / 2)
        if elapsed <= _MAX_ROUND_TRIP and abs(offset) <= _MAX_HOST_OFFSET:
            samples.append((elapsed, offset, (started + ended) / 2, evidence))
    if len(samples) < 2:
        raise BinancePublicProtocolError("insufficient usable production time samples for Paper")
    offsets = [sample[1] for sample in samples]
    spread = max(offsets) - min(offsets)
    if spread > _MAX_SAMPLE_SPREAD:
        raise BinancePublicProtocolError("production time samples disagree during Paper calibration")
    elapsed, offset, midpoint, evidence = min(samples, key=lambda sample: sample[0])
    return PaperClock(
        evidence.server_time,
        midpoint,
        elapsed / 2 + spread + _MAX_WALL_MONOTONIC_DISAGREEMENT + timedelta(milliseconds=1),
        offset,
        tuple(sample[3].identity for sample in samples),
        monotonic,
    )
