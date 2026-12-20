"""Persist Testnet epoch handoffs in the coordinator's account database.

The owner supplies authenticated cancellation and reconciliation evidence.
This journal neither dispatches orders nor grants independent trading authority.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3


def _identity(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing transition identity")
    return value


def _ids(values):
    if isinstance(values, str):
        raise ValueError("expected order identities")
    result = tuple(sorted(_identity(item) for item in values))
    if len(set(result)) != len(result):
        raise ValueError("duplicate order")
    return result


@dataclass(frozen=True)
class Transition:
    source_epoch_id: str
    successor_epoch_id: str
    buy_ids: tuple[str, ...]
    sell_ids: tuple[str, ...]
    plan: dict
    phase: str
    evidence_id: str | None
    execution_count: int


class SQLiteEpochJournal:
    """One instance per owning coordinator and grid. Reopen always freezes a handoff."""

    def __init__(self, path: str | Path, *, campaign_id: str, grid_id: str, run_id: str):
        self._path = Path(path).resolve()
        self._uri = self._path.as_uri() + "?mode=rw"
        self._scope = tuple(map(_identity, (campaign_id, grid_id, run_id)))
        self._owned = None
        with self._transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS testnet_epoch_handoffs (
                    sequence INTEGER PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES testnet_admission_allocations(run_id),
                    source TEXT NOT NULL, successor TEXT NOT NULL,
                    buys TEXT NOT NULL, sells TEXT NOT NULL, plan TEXT NOT NULL,
                    phase TEXT NOT NULL CHECK(phase IN ('CANCELLING','RECONCILED','ACTIVE')),
                    evidence TEXT, executions INTEGER NOT NULL,
                    UNIQUE(run_id, source), UNIQUE(run_id, successor)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS testnet_epoch_recoveries (
                    run_id TEXT NOT NULL, source TEXT NOT NULL, evidence TEXT NOT NULL,
                    PRIMARY KEY(run_id, evidence),
                    FOREIGN KEY(run_id, source) REFERENCES testnet_epoch_handoffs(run_id, source)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS testnet_epoch_assessments (
                    sequence INTEGER PRIMARY KEY,
                    run_id TEXT NOT NULL, source TEXT NOT NULL,
                    receipt TEXT NOT NULL, checkpoint TEXT NOT NULL,
                    report TEXT NOT NULL, decision TEXT NOT NULL,
                    UNIQUE(run_id, receipt), UNIQUE(run_id, checkpoint),
                    FOREIGN KEY(run_id, source) REFERENCES testnet_epoch_handoffs(run_id, source)
                )
            """)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self._uri, uri=True)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """
                SELECT allocation_id FROM testnet_admission_metadata, testnet_admission_allocations
                WHERE singleton=1 AND campaign_id=? AND grid_id=? AND run_id=?
            """,
                self._scope,
            ).fetchone()
            if row is None:
                raise ValueError("campaign grid run mismatch")
            self._allocation = row[0]
            yield db

    def _latest(self, db):
        row = db.execute(
            """
            SELECT source, successor, buys, sells, plan, phase, evidence, executions
            FROM testnet_epoch_handoffs WHERE run_id=? ORDER BY sequence DESC LIMIT 1
        """,
            (self._scope[2],),
        ).fetchone()
        if row is None:
            return None
        return Transition(
            row[0],
            row[1],
            tuple(json.loads(row[2])),
            tuple(json.loads(row[3])),
            json.loads(row[4]),
            *row[5:],
        )

    def latest(self) -> Transition | None:
        with self._transaction() as db:
            return self._latest(db)

    def _assessment(self, db, current):
        if current is None:
            return None
        return db.execute(
            """SELECT report,decision FROM testnet_epoch_assessments
               WHERE run_id=? AND source=? ORDER BY sequence DESC LIMIT 1""",
            (self._scope[2], current.source_epoch_id),
        ).fetchone()

    def _legacy_only(self, db, current):
        if self._assessment(db, current):
            raise ValueError("financial checkpoint coordinator required")

    def _record_assessment(self, db, transition, report, *, starting=False):
        """Only the coordinator calls this after its checks under the same write lock."""
        run = self._scope[2]
        source = transition.source_epoch_id
        if (
            db.execute(
                """SELECT 1 FROM testnet_epoch_handoffs
               WHERE run_id=? AND (source=? OR (successor=? AND source<>?))""",
                (run, transition.successor_epoch_id, transition.successor_epoch_id, source),
            ).fetchone()
            or transition.successor_epoch_id == source
        ):
            raise ValueError("epoch reuse")
        plan = json.dumps(transition.plan, sort_keys=True, allow_nan=False)
        terms = (
            transition.successor_epoch_id,
            json.dumps(transition.buy_ids),
            json.dumps(transition.sell_ids),
            plan,
            transition.phase,
            transition.evidence_id,
            transition.execution_count,
            run,
            source,
        )
        if starting:
            db.execute(
                """INSERT INTO testnet_epoch_handoffs
                   (successor,buys,sells,plan,phase,evidence,executions,run_id,source)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                terms,
            )
        else:
            db.execute(
                """UPDATE testnet_epoch_handoffs
                   SET successor=?,buys=?,sells=?,plan=?,phase=?,evidence=?,executions=?
                   WHERE run_id=? AND source=?""",
                terms,
            )
        inserted = db.execute(
            """INSERT OR IGNORE INTO testnet_epoch_assessments
               (run_id,source,receipt,checkpoint,report,decision) VALUES (?,?,?,?,?,?)""",
            (
                run,
                source,
                report["source_times"]["received"],
                report["source_checkpoint_id"],
                json.dumps(report, sort_keys=True, allow_nan=False),
                plan,
            ),
        )
        if not inserted.rowcount:
            raise ValueError("reused financial checkpoint")
        return self._latest(db)

    @property
    def requires_reconciliation(self) -> bool:
        with self._transaction() as db:
            current = self._latest(db)
            if current is None or current != self._owned:
                return current is not None
            try:
                self._guard(db, current)
            except ValueError:
                return True
            return False

    def _guard(self, db, current=None):
        if db.execute(
            """
            SELECT 1 FROM testnet_campaign_stops WHERE grid_id IS NULL OR grid_id=?
            UNION ALL SELECT 1 FROM testnet_campaign_executions WHERE status!='APPLIED'
            UNION ALL SELECT 1 FROM testnet_campaign_execution_conflicts
            UNION ALL SELECT 1 FROM testnet_campaign_settlement_quarantines
            UNION ALL SELECT 1 FROM testnet_campaign_reconciliation_holds WHERE cleared_at IS NULL
            LIMIT 1
        """,
            (self._scope[1],),
        ).fetchone():
            raise ValueError("STOP or unresolved settlement")
        count = db.execute(
            "SELECT COUNT(*) FROM testnet_campaign_executions WHERE allocation_id=?",
            (self._allocation,),
        ).fetchone()[0]
        if current and current.phase != "ACTIVE" and count != current.execution_count:
            raise ValueError("execution during transition requires a new inventory assessment")
        return count

    def begin(self, source_epoch_id, successor_epoch_id, *, buy_ids, sell_ids, plan) -> Transition:
        source, successor = _identity(source_epoch_id), _identity(successor_epoch_id)
        buys, sells = _ids(buy_ids), _ids(sell_ids)
        if source == successor or set(buys) & set(sells) or not isinstance(plan, dict) or not plan:
            raise ValueError("invalid epoch handoff")
        encoded = json.dumps(plan, sort_keys=True, allow_nan=False)
        with self._transaction() as db:
            last = self._latest(db)
            self._legacy_only(db, last)
            if last != self._owned:
                raise ValueError("restart reconciliation required")
            count = self._guard(db, last)
            if last and last.source_epoch_id == source:
                if (successor, buys, sells, encoded) != (
                    last.successor_epoch_id,
                    last.buy_ids,
                    last.sell_ids,
                    json.dumps(last.plan, sort_keys=True),
                ):
                    raise ValueError("conflicting replay")
                return last
            if last and (last.phase != "ACTIVE" or source != last.successor_epoch_id):
                raise ValueError("predecessor not active")
            if db.execute(
                "SELECT 1 FROM testnet_epoch_handoffs WHERE run_id=? AND source=?",
                (self._scope[2], successor),
            ).fetchone():
                raise ValueError("epoch reuse")
            db.execute(
                """
                INSERT INTO testnet_epoch_handoffs
                (run_id,source,successor,buys,sells,plan,phase,executions)
                VALUES (?,?,?,?,?,?,'CANCELLING',?)
            """,
                (
                    self._scope[2],
                    source,
                    successor,
                    json.dumps(buys),
                    json.dumps(sells),
                    encoded,
                    count,
                ),
            )
            result = self._latest(db)
        self._owned = result
        return result

    def recover(self, source_epoch_id, *, evidence_id, consistent) -> Transition:
        with self._transaction() as db:
            current = self._latest(db)
            self._legacy_only(db, current)
            if (
                not current
                or current.source_epoch_id != source_epoch_id
                or consistent is not True
                or current.evidence_id == _identity(evidence_id)
            ):
                raise ValueError("fresh recovery evidence required")
            self._guard(db, current)
            inserted = db.execute(
                "INSERT OR IGNORE INTO testnet_epoch_recoveries VALUES (?,?,?)",
                (self._scope[2], source_epoch_id, evidence_id),
            )
            if not inserted.rowcount:
                raise ValueError("reused recovery evidence")
        self._owned = current
        return current

    def reconcile(
        self, source_epoch_id, *, cancelled_ids, preserved_sell_ids, evidence_id, consistent
    ) -> Transition:
        if consistent is not True:
            raise ValueError("inconsistent evidence")
        return self._advance(
            source_epoch_id, evidence_id, (_ids(cancelled_ids), _ids(preserved_sell_ids))
        )

    def activate(self, source_epoch_id, *, evidence_id) -> Transition:
        return self._advance(source_epoch_id, evidence_id, None)

    def _advance(self, source, evidence, orders):
        _identity(evidence)
        with self._transaction() as db:
            current = self._latest(db)
            self._legacy_only(db, current)
            if not current or current.source_epoch_id != source or self._owned != current:
                raise ValueError("missing transition or restart reconciliation required")
            self._guard(db, current)
            if orders is not None and orders != (current.buy_ids, current.sell_ids):
                raise ValueError("order reconciliation mismatch")
            if current.evidence_id != evidence and (
                orders is None or current.phase != "CANCELLING"
            ):
                raise ValueError("reconciliation evidence mismatch")
            if current.phase == "ACTIVE" or (orders is not None and current.phase == "RECONCILED"):
                return current
            phase = "ACTIVE" if orders is None else "RECONCILED"
            db.execute(
                "UPDATE testnet_epoch_handoffs SET phase=?, evidence=? WHERE run_id=? AND source=?",
                (phase, evidence, self._scope[2], source),
            )
            result = self._latest(db)
        self._owned = result
        return result
