"""Exclusive fixed grid allocations for concurrent Ticket 108 runtime journals.

The control database stores grants and STOP decisions only. Each underlying
runtime owns its grid's postings. No economic effect is copied or re-applied.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
from decimal import Decimal, Inexact, localcontext
import sqlite3
from pathlib import Path
from threading import Event, RLock
import time

from gridlab.canonical.events import DomainTime
from gridlab.runtime.paper_campaign import CampaignPreview


class PaperRuntimeSession:
    def __init__(self, directory, preview, *, clock):
        self.directory = directory
        self.preview = preview
        self._digest = preview.digest
        self._grants = {g.symbol: (g.grid_id, str(g.allocation)) for g in preview.preflight.grids}
        self._clock = clock
        self._deadline = clock() + preview.duration_ms / 1000
        self._lock = RLock()
        self.stops = {p.symbol: Event() for p in preview.plans}
        self.runtimes = {}
        self._run_ids = {}
        self._started = False

    def remaining(self):
        return self._deadline - self._clock()

    @property
    def path(self):
        return self.directory / "grants.sqlite3"

    @classmethod
    def create(
        cls,
        directory: Path,
        preview: CampaignPreview,
        *,
        confirmation: str,
        source_identity: str,
        build_identity: str,
        now: DomainTime,
        clock=time.monotonic,
    ):
        from gridlab.runtime.paper_campaign_runtime import open_grid_runtime
        from gridlab.runtime.paper_campaign_checkpoint import write_preview

        preview.validate_start(confirmation, now)
        directory.mkdir(exist_ok=False)
        write_preview(directory / "preview.json", preview)
        session = cls(directory, preview, clock=clock)
        session._binding = (
            session._digest,
            source_identity,
            build_identity,
            str(preview.preflight.capital),
            str(preview.preflight.unallocated),
        )
        with closing(sqlite3.connect(session.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE campaign(digest TEXT PRIMARY KEY, source TEXT, build TEXT, "
                "capital TEXT, unallocated TEXT, phase TEXT)"
            )
            db.execute(
                "CREATE TABLE grants(symbol TEXT PRIMARY KEY, grid_id TEXT UNIQUE, "
                "amount TEXT, run_id TEXT UNIQUE, stopped INTEGER DEFAULT 0)"
            )
            db.execute("CREATE TABLE stops(symbol TEXT, reason TEXT, at_ns INTEGER)")
            db.execute(
                "INSERT INTO campaign VALUES(?,?,?,?,?,'opening')",
                (
                    preview.digest,
                    source_identity,
                    build_identity,
                    str(preview.preflight.capital),
                    str(preview.preflight.unallocated),
                ),
            )
            db.executemany(
                "INSERT INTO grants(symbol,grid_id,amount) VALUES(?,?,?)",
                [(g.symbol, g.grid_id, str(g.allocation)) for g in preview.preflight.grids],
            )
        try:
            for g in preview.preflight.grids:
                grid = open_grid_runtime(
                    directory / (g.symbol + ".sqlite3"),
                    preview=preview,
                    symbol=g.symbol,
                    source_identity=source_identity,
                    build_identity=build_identity,
                    now=preview.decision_time,
                )
                session.runtimes[g.symbol] = grid
                session._run_ids[g.symbol] = grid.seed.run_id
                with session._transaction() as db:
                    db.execute(
                        "UPDATE grants SET run_id=? WHERE symbol=?", (grid.seed.run_id, g.symbol)
                    )
            if session.holdings() != {"USDT": preview.preflight.capital}:
                raise ValueError("opening campaign holdings do not reconcile")
            with session._transaction() as db:
                db.execute("UPDATE campaign SET phase='ready' WHERE phase='opening'")
            session._started = True
        except BaseException:
            session.stop(reason="opening_failed")
            raise
        return session

    @contextmanager
    def _transaction(self):
        with (
            self._lock,
            closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True)) as db,
            db,
        ):
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT digest,source,build,capital,unallocated FROM campaign"
            ).fetchall()
            if rows != [self._binding]:
                raise ValueError("Paper campaign binding changed")
            yield db

    def holdings(self):
        """Reconcile at a quiescent boundary. Include reserved holdings exactly once."""
        with self._transaction() as db, localcontext() as ctx:
            ctx.traps[Inexact] = True
            capital, remainder = db.execute("SELECT capital,unallocated FROM campaign").fetchone()
            grants = db.execute("SELECT symbol,grid_id,amount,run_id FROM grants").fetchall()
            by_symbol = {g.symbol: g for g in self.preview.preflight.grids}
            if (
                {g[0] for g in grants} != set(by_symbol)
                or Decimal(capital) != self.preview.preflight.capital
                or Decimal(remainder) != self.preview.preflight.unallocated
                or sum(Decimal(g[2]) for g in grants) + Decimal(remainder) != Decimal(capital)
            ):
                raise ValueError("Paper grants do not reconcile")
            totals = {"USDT": Decimal(remainder)}
            for symbol, grid_id, amount, run in grants:
                grid = self.runtimes[symbol]
                target = by_symbol[symbol]
                state = grid.runtime.allocation_projection()
                if (
                    grid_id != target.grid_id
                    or Decimal(amount) != target.allocation
                    or run != state.run_id
                    or grid.context.allocation_id != state.allocation_id
                    or not state.last_invariants.passed
                    or grid.context.initial_quote_holdings.decimal != target.allocation
                    or grid.context.symbol != symbol
                ):
                    raise ValueError("Paper grid binding or allocation mismatch")
                totals["USDT"] += state.balance("USDT")
                if base := state.balance(target.base_asset):
                    totals[target.base_asset] = base
            return totals

    def reconcile_stop(self, clock):
        """Only after all writers exit, settle locally proven orders and audit the journals."""
        from gridlab.runtime.paper_campaign_reconciliation import compare_paper_runtime_journal

        with self._transaction() as db:
            if db.execute("SELECT phase FROM campaign").fetchone() != ("stopped",):
                raise ValueError("account STOP is required before settlement")
            rows = db.execute("SELECT symbol,run_id,stopped FROM grants").fetchall()
            if {s: run for s, run, stopped in rows if stopped == 1} != self._run_ids:
                raise ValueError("Paper STOP grant binding mismatch")
        self.holdings()
        errors = []
        for symbol, grid in self.runtimes.items():
            try:
                grid.runtime.recover(recovered_at=clock())
                grid.runtime.settle_frozen_paper_stop(stopped_at=clock())
                path = (self.directory / (symbol + ".sqlite3")).resolve()
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                    db.execute("BEGIN")
                    comparison = compare_paper_runtime_journal(
                        db, symbol=symbol, run_id=grid.seed.run_id
                    )
                if not comparison.reconciled:
                    raise ValueError(f"unresolved Paper orders {comparison}")
            except Exception as exc:
                exc.add_note(f"Paper grid {symbol}")
                errors.append(exc)
        if errors:
            raise ExceptionGroup("Paper STOP reconciliation incomplete", errors)
        return self.holdings()

    def stop(self, symbol=None, *, reason="operator"):
        if symbol is not None and symbol not in self.stops:
            raise ValueError("unknown Paper grid")
        with self._lock:
            for key, event in self.stops.items():
                if symbol is None or symbol == key:
                    event.set()
            with self._transaction() as db:
                if symbol is None:
                    db.execute("UPDATE campaign SET phase='stopped'")
                    db.execute("UPDATE grants SET stopped=1")
                else:
                    db.execute("UPDATE grants SET stopped=1 WHERE symbol=?", (symbol,))
                db.execute("INSERT INTO stops VALUES(?,?,?)", (symbol, reason, time.monotonic_ns()))

    @contextmanager
    def dispatch_guard(self, symbol):
        """Serialize the last STOP check and local simulator acceptance."""
        with self._lock:
            if self._clock() >= self._deadline:
                self.stop(reason="deadline")
            if not self._started or self.stops[symbol].is_set():
                raise RuntimeError("Paper dispatch fenced")
            with self._transaction() as db:
                rows = db.execute(
                    "SELECT symbol,phase,stopped,run_id,grid_id,amount FROM campaign CROSS JOIN grants"
                ).fetchall()
                if len(rows) != len(self._grants) or any(
                    key not in self._grants
                    or phase != "ready"
                    or (key == symbol and stopped != 0)
                    or run != self._run_ids[key]
                    or (grid_id, amount) != self._grants[key]
                    for key, phase, stopped, run, grid_id, amount in rows
                ):
                    raise RuntimeError("Paper dispatch fenced")
                if self.stops[symbol].is_set() or self.remaining() <= 0:
                    raise RuntimeError("Paper dispatch fenced")
                yield
