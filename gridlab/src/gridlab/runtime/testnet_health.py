"""Bounded observation statistics. Never used to authorize an order."""

from collections import deque
from dataclasses import dataclass, field
import math


@dataclass
class HealthDurations:
    totals: dict[str, float] = field(default_factory=dict)
    reasons: dict[str, float] = field(default_factory=dict)
    incidents: int = 0
    longest: float = 0
    _since: float | None = None
    _recoveries: deque = field(default_factory=lambda: deque(maxlen=1024))
    _count: int = 0
    _recovered_seconds: float = 0
    _max_recovery: float = 0

    def add(self, start: float, end: float, state: str, reasons: tuple[str, ...]) -> None:
        if end <= start:
            return
        self.totals[state] = self.totals.get(state, 0.0) + (end - start)
        if state != "ready":
            reason = reasons[0] if reasons else "unspecified"
            if reason not in self.reasons and len(self.reasons) >= 32:
                reason = "other"
            self.reasons[reason] = self.reasons.get(reason, 0.0) + (end - start)
        if state == "refused":
            if self._since is None:
                self._since = start
                self.incidents += 1
            self.longest = max(self.longest, end - self._since)
        elif self._since is not None:
            # Unknown interrupts evidence. Only a directly observed recovery
            # counts toward time-to-recovery statistics.
            if state == "ready":
                duration = start - self._since
                self._recoveries.append(duration)
                self._count += 1
                self._recovered_seconds += duration
                self._max_recovery = max(duration, self._max_recovery)
            self._since = None

    def payload(self) -> dict:
        values = sorted(self._recoveries)
        total = sum(self.totals.values())
        return {
            **{
                name: round(self.totals.get(name, 0.0), 6)
                for name in ("ready", "refused", "unknown")
            },
            "known_percent": round(100 * (total - self.totals.get("unknown", 0.0)) / total, 6)
            if total
            else None,
            "reason_seconds": {key: round(value, 6) for key, value in self.reasons.items()},
            "incidents": self.incidents,
            "longest_refusal_seconds": round(self.longest, 6),
            "observed_recoveries": self._count,
            "recent_recovery_count": len(values),
            "mean_recovery_seconds": round(self._recovered_seconds / self._count, 6)
            if self._count
            else None,
            "maximum_recovery_seconds": round(self._max_recovery, 6) if self._count else None,
            **{
                f"recovery_p{p}_seconds": round(values[math.ceil(p * len(values) / 100) - 1], 6)
                if values
                else None
                for p in (50, 95, 99)
            },
        }
