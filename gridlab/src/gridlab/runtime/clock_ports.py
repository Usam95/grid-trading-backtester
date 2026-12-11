"""Small clock ports used by online runtime adapters.

The canonical strategy and accounting engine does not depend on these ports.
Each runtime composition can supply its own clock policy.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from gridlab.canonical.events import DomainTime


@runtime_checkable
class ClockSource(Protocol):
    """The effective time source for one runtime composition."""

    def now(self) -> DomainTime: ...


@runtime_checkable
class PlacementClock(ClockSource, Protocol):
    """Clock source that can fail closed before creating new exposure."""

    def require_placement_ready(self) -> None: ...


class ClockCalibration(PlacementClock, Protocol):
    """Application-side controls for a clock that must be calibrated online."""

    @property
    def refresh_due(self) -> bool: ...

    @property
    def early_recalibration_due(self) -> bool: ...

    @property
    def validation_retry_due(self) -> bool: ...

    def synchronize(self) -> object: ...

    def refresh_if_due(self) -> bool: ...

    def renew(self) -> tuple[DomainTime, object, Any]: ...

    def observe(self, response: object, *, request_started_at: DomainTime) -> Any: ...

    def report(self) -> dict[str, Any]: ...


__all__ = ["ClockCalibration", "ClockSource", "PlacementClock"]
