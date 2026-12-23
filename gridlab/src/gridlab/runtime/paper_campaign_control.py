"""Offline interlocks for a bounded simulated Paper campaign.

The caller supplies trusted monotonic milliseconds and receipt-bound input times
on the same clock, persists checkpoints with runtime state, and enforces the
gate immediately before simulated dispatch. Restores never grant authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

FRESHNESS_MS = 3000
MAX_DURATION_MS = 86_400_000


def _integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("expected nonnegative integer milliseconds")
    return value


def _name(value: object) -> str:
    if type(value) is not str or not value or value.strip() != value:
        raise ValueError("expected a nonempty identifier")
    return value


class PaperCampaignPhase(str, Enum):
    FROZEN = "frozen"
    ACTIVE = "active"
    PAUSED = "paused"
    STOPPED = "stopped"
    EXPIRED = "expired"


@dataclass
class PaperGridControl:
    symbol: str
    generation: str
    phase: PaperCampaignPhase = field(default=PaperCampaignPhase.FROZEN, init=False)
    last_input_ms: int | None = field(default=None, init=False)
    quiet: bool = field(default=True, init=False)
    active_ms: int = field(default=0, init=False)
    paused_ms: int = field(default=0, init=False)
    unready_ms: int = field(default=0, init=False)


@dataclass
class PaperCampaignControl:
    grids: dict[str, PaperGridControl]
    duration_ms: int
    phase: PaperCampaignPhase = field(default=PaperCampaignPhase.FROZEN, init=False)
    deadline_ms: int | None = field(default=None, init=False)
    last_clock_ms: int | None = field(default=None, init=False)
    stopped_grids: set[str] = field(default_factory=set, init=False)

    def __post_init__(self) -> None:
        if not 1 <= _integer(self.duration_ms) <= MAX_DURATION_MS:
            raise ValueError("duration outside campaign bounds")
        if type(self.grids) is not dict or len(self.grids) not in (1, 2, 5):
            raise ValueError("require one, two or five identified grids")
        for key, grid in self.grids.items():
            if type(grid) is not PaperGridControl or _name(key) != _name(grid.symbol):
                raise ValueError("invalid grid")
            _name(grid.generation)
        if len({g.generation for g in self.grids.values()}) != len(self.grids):
            raise ValueError("market generations must be distinct")

    def _grid(self, symbol: str) -> PaperGridControl:
        if _name(symbol) not in self.grids:
            raise ValueError("unknown grid")
        return self.grids[symbol]

    def advance(self, now_ms: int) -> None:
        """Accumulate elapsed coverage, including silence and deadline crossings."""
        now = _integer(now_ms)
        previous = self.last_clock_ms
        if previous is not None and now < previous:
            if self.phase not in (PaperCampaignPhase.STOPPED, PaperCampaignPhase.EXPIRED):
                self.phase = PaperCampaignPhase.FROZEN
                for grid in self.grids.values():
                    grid.last_input_ms = None
                    grid.quiet = True
            raise ValueError("campaign clock regressed")
        if previous is not None and self.deadline_ms is not None:
            end = min(now, self.deadline_ms)
            begin = min(previous, end)
            for grid in self.grids.values():
                elapsed = end - begin
                if (
                    self.phase is not PaperCampaignPhase.ACTIVE
                    or grid.phase is not PaperCampaignPhase.ACTIVE
                ):
                    grid.paused_ms += elapsed
                else:
                    # The inclusive freshness boundary covers [input, input+3001).
                    fresh_end = (
                        min(end, grid.last_input_ms + FRESHNESS_MS + 1)
                        if (not grid.quiet and grid.last_input_ms is not None)
                        else begin
                    )
                    ready = max(0, fresh_end - begin)
                    grid.active_ms += ready
                    grid.unready_ms += elapsed - ready
            if now >= self.deadline_ms and self.phase not in (
                PaperCampaignPhase.STOPPED,
                PaperCampaignPhase.EXPIRED,
            ):
                self.phase = PaperCampaignPhase.EXPIRED
        self.last_clock_ms = now

    def start(self, now_ms: int, *, confirmed: bool, preflight_passed: bool) -> None:
        if confirmed is not True or preflight_passed is not True:
            raise ValueError("explicit confirmation and preflight required")
        if (
            self.phase is not PaperCampaignPhase.FROZEN
            or self.deadline_ms is not None
            or self.stopped_grids
        ):
            raise ValueError("campaign cannot start")
        self.advance(now_ms)
        self.deadline_ms = now_ms + self.duration_ms
        self.phase = PaperCampaignPhase.ACTIVE
        for grid in self.grids.values():
            grid.phase = PaperCampaignPhase.ACTIVE

    def observe(
        self, symbol: str, generation: str, input_ms: int, *, quiet: bool, now_ms: int
    ) -> None:
        grid = self._grid(symbol)
        if _name(generation) != grid.generation or type(quiet) is not bool:
            raise ValueError("invalid market observation")
        if _integer(input_ms) > _integer(now_ms):
            raise ValueError("future market input")
        if grid.last_input_ms is not None and input_ms < grid.last_input_ms:
            raise ValueError("market input time regressed")
        self.advance(now_ms)
        grid.last_input_ms = input_ms
        grid.quiet = quiet

    def can_dispatch(self, symbol: str, now_ms: int) -> bool:
        grid = self._grid(symbol)
        self.advance(now_ms)
        return (
            self.phase is PaperCampaignPhase.ACTIVE
            and grid.phase is PaperCampaignPhase.ACTIVE
            and symbol not in self.stopped_grids
            and not grid.quiet
            and grid.last_input_ms is not None
            and 0 <= now_ms - grid.last_input_ms <= FRESHNESS_MS
        )

    def coverage(self, symbol: str, now_ms: int) -> str:
        ready = self.can_dispatch(symbol, now_ms)
        if (
            self.phase is not PaperCampaignPhase.ACTIVE
            or self.grids[symbol].phase is not PaperCampaignPhase.ACTIVE
        ):
            return "paused"
        return "active" if ready else "unready"

    def coverage_totals(self, symbol: str, now_ms: int) -> dict[str, int]:
        grid = self._grid(symbol)
        self.advance(now_ms)
        return {
            "active_ms": grid.active_ms,
            "paused_ms": grid.paused_ms,
            "unready_ms": grid.unready_ms,
        }

    def pause(self, symbol: str, now_ms: int) -> None:
        grid = self._grid(symbol)
        self.advance(now_ms)
        if self.phase is PaperCampaignPhase.ACTIVE and symbol not in self.stopped_grids:
            grid.phase = PaperCampaignPhase.PAUSED

    def resume(self, symbol: str, now_ms: int, *, confirmed: bool) -> None:
        grid = self._grid(symbol)
        self.advance(now_ms)
        if not (
            confirmed is True
            and self.phase is PaperCampaignPhase.ACTIVE
            and symbol not in self.stopped_grids
            and grid.phase is PaperCampaignPhase.PAUSED
            and not grid.quiet
            and grid.last_input_ms is not None
            and 0 <= now_ms - grid.last_input_ms <= FRESHNESS_MS
        ):
            raise ValueError("grid cannot resume")
        grid.phase = PaperCampaignPhase.ACTIVE

    def stop_grid(self, symbol: str, now_ms: int) -> None:
        grid = self._grid(symbol)
        self.advance(now_ms)
        grid.phase = PaperCampaignPhase.STOPPED
        self.stopped_grids.add(symbol)

    def stop_account(self, now_ms: int) -> None:
        self.advance(now_ms)
        self.phase = PaperCampaignPhase.STOPPED
        for symbol in self.grids:
            self.stop_grid(symbol, now_ms)

    def freeze_for_restart(self, now_ms: int) -> None:
        self.advance(now_ms)
        if self.phase in (PaperCampaignPhase.STOPPED, PaperCampaignPhase.EXPIRED):
            return
        self.phase = PaperCampaignPhase.FROZEN
        for symbol, grid in self.grids.items():
            if symbol not in self.stopped_grids and grid.phase is not PaperCampaignPhase.PAUSED:
                grid.phase = PaperCampaignPhase.FROZEN
            grid.last_input_ms = None
            grid.quiet = True

    def incident(self, now_ms: int, symbol: str | None = None) -> None:
        if symbol is None:
            self.freeze_for_restart(now_ms)
        else:
            self.pause(symbol, now_ms)

    def checkpoint(self) -> dict:
        return {
            "version": 1,
            "duration_ms": self.duration_ms,
            "deadline_ms": self.deadline_ms,
            "last_clock_ms": self.last_clock_ms,
            "phase": self.phase.value,
            "stopped_grids": sorted(self.stopped_grids),
            "grids": {
                s: {
                    "generation": g.generation,
                    "phase": g.phase.value,
                    "active_ms": g.active_ms,
                    "paused_ms": g.paused_ms,
                    "unready_ms": g.unready_ms,
                }
                for s, g in self.grids.items()
            },
        }

    @classmethod
    def restore(cls, checkpoint: dict) -> PaperCampaignControl:
        try:
            if (
                type(checkpoint) is not dict
                or checkpoint["version"] != 1
                or type(checkpoint["version"]) is not int
            ):
                raise ValueError("invalid checkpoint version")
            raw = checkpoint["grids"]
            if type(raw) is not dict:
                raise ValueError("invalid checkpoint grids")
            result = cls(
                {s: PaperGridControl(s, g["generation"]) for s, g in raw.items()},
                checkpoint["duration_ms"],
            )
            deadline, clock = checkpoint["deadline_ms"], checkpoint["last_clock_ms"]
            if deadline is not None:
                _integer(deadline)
                _integer(clock)
                if deadline < result.duration_ms:
                    raise ValueError("invalid deadline")
            elif clock is not None:
                _integer(clock)
            phase = PaperCampaignPhase(checkpoint["phase"])
            if (
                deadline is None
                and phase in (PaperCampaignPhase.ACTIVE, PaperCampaignPhase.EXPIRED)
            ) or (phase is PaperCampaignPhase.EXPIRED and (clock is None or clock < deadline)):
                raise ValueError("inconsistent campaign phase")
            stopped = checkpoint["stopped_grids"]
            if (
                type(stopped) is not list
                or any(type(s) is not str or s not in raw for s in stopped)
                or len(set(stopped)) != len(stopped)
            ):
                raise ValueError("invalid stopped grids")
            result.deadline_ms, result.last_clock_ms = deadline, clock
            result.stopped_grids = set(stopped)
            for s, g in raw.items():
                prior = PaperCampaignPhase(g["phase"])
                if (prior is PaperCampaignPhase.STOPPED) != (s in result.stopped_grids):
                    raise ValueError("inconsistent stopped grid")
                grid = result.grids[s]
                grid.active_ms = _integer(g["active_ms"])
                grid.paused_ms = _integer(g["paused_ms"])
                grid.unready_ms = _integer(g["unready_ms"])
                if sum((grid.active_ms, grid.paused_ms, grid.unready_ms)) > result.duration_ms:
                    raise ValueError("invalid coverage")
                if s in result.stopped_grids:
                    grid.phase = PaperCampaignPhase.STOPPED
                elif prior is PaperCampaignPhase.PAUSED:
                    grid.phase = PaperCampaignPhase.PAUSED
            if phase is PaperCampaignPhase.STOPPED:
                if len(result.stopped_grids) != len(raw):
                    raise ValueError("inconsistent account stop")
                result.phase = phase
            elif phase is PaperCampaignPhase.EXPIRED:
                if deadline is None:
                    raise ValueError("missing deadline")
                result.phase = phase
            return result
        except (KeyError, TypeError) as exc:
            raise ValueError("malformed checkpoint") from exc

    def continue_after_reconciliation(
        self, now_ms: int, *, confirmed: bool, reconciled: bool
    ) -> None:
        self.advance(now_ms)
        if not (
            confirmed is True
            and reconciled is True
            and self.phase is PaperCampaignPhase.FROZEN
            and self.deadline_ms is not None
            and not self.stopped_grids == set(self.grids)
        ):
            raise ValueError("frozen campaign cannot continue")
        self.phase = PaperCampaignPhase.ACTIVE
        for symbol, grid in self.grids.items():
            if symbol not in self.stopped_grids:
                grid.phase = PaperCampaignPhase.PAUSED
