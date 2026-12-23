"""One SQLite transaction boundary for simulated Spot grid allocations."""

from __future__ import annotations

from contextlib import closing, contextmanager
from decimal import Decimal, Inexact, localcontext
import json
from pathlib import Path
import sqlite3

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    PostingBatch,
    PostingCause,
    apply_posting_batch,
)
from gridlab.persistence.allocation_journal import (
    _decode_batch,
    _decode_projection,
    _encode_batch,
    _encode_projection,
)
from gridlab.runtime.paper_campaign_preflight import SUPPORTED_SYMBOLS


class PaperCampaignAccount:
    def __init__(self, path: Path, campaign: str):
        self.path = path
        self.campaign = campaign

    @classmethod
    def create(cls, path: Path, campaign: str, quote: Decimal, runs: dict[str, str]):
        if not campaign or not quote.is_finite() or quote <= 0:
            raise ValueError("invalid Paper campaign funding")
        if (
            len(runs) not in (1, 2, 5)
            or not runs.keys() <= SUPPORTED_SYMBOLS
            or len(set(runs.values())) != len(runs)
            or not all(runs.values())
        ):
            raise ValueError("invalid Paper grid mapping")
        with path.open("xb"):
            pass
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE paper_account(campaign TEXT PRIMARY KEY, opening TEXT, "
                "unallocated TEXT, frozen INTEGER, runs TEXT)"
            )
            db.execute(
                "INSERT INTO paper_account VALUES(?,?,?,0,?)",
                (campaign, str(quote), str(quote), json.dumps(runs)),
            )
            db.execute(
                "CREATE TABLE paper_grids(symbol TEXT PRIMARY KEY, state TEXT, fingerprint TEXT)"
            )
            db.execute(
                "CREATE TABLE paper_control(version INTEGER PRIMARY KEY, checkpoint TEXT, reason TEXT)"
            )
            db.execute(
                "CREATE TABLE paper_postings(symbol TEXT, event TEXT, payload TEXT, "
                "fill_id TEXT, PRIMARY KEY(symbol,event), UNIQUE(symbol,fill_id))"
            )
            for symbol, run in runs.items():
                state = AllocationProjection.initial(run, symbol)
                db.execute(
                    "INSERT INTO paper_grids VALUES(?,?,?)",
                    (symbol, json.dumps(_encode_projection(state)), state.fingerprint),
                )
        return cls(path, campaign)

    @contextmanager
    def _transaction(self):
        with (
            closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True)) as db,
            db,
        ):
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT opening,unallocated,frozen,runs FROM paper_account WHERE campaign=?",
                (self.campaign,),
            ).fetchone()
            if row is None:
                raise ValueError("wrong Paper campaign")
            with localcontext() as ctx:
                ctx.traps[Inexact] = True
                yield db, Decimal(row[0]), Decimal(row[1]), row[2], json.loads(row[3])

    @staticmethod
    def _state(db, symbol, run):
        row = db.execute(
            "SELECT state,fingerprint FROM paper_grids WHERE symbol=?", (symbol,)
        ).fetchone()
        if row is None:
            raise ValueError("missing Paper grid")
        state = _decode_projection(json.loads(row[0]))
        if state.fingerprint != row[1] or state.run_id != run or state.allocation_id != symbol:
            raise ValueError("Paper grid identity mismatch")
        return state

    @staticmethod
    def _apply(state, batch, remaining):
        assets = {"USDT", state.allocation_id[:-4]}
        if any(p.native_asset not in assets for p in batch.postings):
            raise ValueError("foreign asset")
        funding = [p for p in batch.postings if p.cause == PostingCause.ALLOCATION_FUNDING]
        if state.processing_position == 0:
            if (
                not funding
                or len(funding) != len(batch.postings)
                or any(
                    p.native_asset != "USDT"
                    or p.account not in (Account.EXTERNAL, Account.AVAILABLE)
                    for p in funding
                )
            ):
                raise ValueError("initial grid allocation requires USDT funding")
        elif funding:
            raise ValueError("grid already funded")
        result = apply_posting_batch(state, batch)
        if funding:
            amount = result.balance("USDT")
            if not 0 < amount <= remaining:
                raise ValueError("insufficient unallocated USDT")
            remaining -= amount
        return result, remaining

    def post(self, batch: PostingBatch) -> AllocationProjection:
        return self.post_many((batch,))[0]

    def post_many(self, batches: tuple[PostingBatch, ...]) -> tuple[AllocationProjection, ...]:
        """Commit a complete activation or group of effects, or none of them."""
        with self._transaction() as (db, _, remaining, frozen, runs):
            if frozen:
                raise ValueError("Paper recovery frozen")
            if db.execute("SELECT 1 FROM paper_control LIMIT 1").fetchone():
                raise ValueError("controlled account requires campaign admission")
            return tuple(self._post(db, runs, batch) for batch in batches)

    @staticmethod
    def _fill_id(batch):
        ids = {p.fill_id for p in batch.postings if p.fill_id is not None}
        if batch.fill_evidence is not None:
            ids.add(batch.fill_evidence.fill_id)
        if len(ids) > 1:
            raise ValueError("conflicting fill identity")
        return next(iter(ids), None)

    def _post(self, db, runs, batch):
        symbol = batch.allocation_id
        remaining = Decimal(db.execute("SELECT unallocated FROM paper_account").fetchone()[0])
        if runs.get(symbol) != batch.run_id:
            raise ValueError("unknown Paper grid")
        state = self._state(db, symbol, batch.run_id)
        key = (symbol, batch.source_event_id)
        prior = db.execute(
            "SELECT payload FROM paper_postings WHERE symbol=? AND event=?", key
        ).fetchone()
        payload = json.dumps(_encode_batch(batch), sort_keys=True)
        if prior:
            if prior[0] != payload:
                raise ValueError("conflicting Paper event")
            return state
        fill_id = self._fill_id(batch)
        if (
            fill_id is not None
            and db.execute(
                "SELECT 1 FROM paper_postings WHERE symbol=? AND fill_id=?", (symbol, fill_id)
            ).fetchone()
        ):
            raise ValueError("duplicate fill identity under a new source event")
        result, remaining = self._apply(state, batch, remaining)
        db.execute("INSERT INTO paper_postings VALUES(?,?,?,?)", (*key, payload, fill_id))
        db.execute(
            "UPDATE paper_grids SET state=?,fingerprint=? WHERE symbol=?",
            (json.dumps(_encode_projection(result)), result.fingerprint, symbol),
        )
        db.execute("UPDATE paper_account SET unallocated=?", (str(remaining),))
        return result

    def holdings(self) -> dict[str, Decimal]:
        with self._transaction() as (db, _, remaining, _, runs):
            totals = {"USDT": remaining}
            for symbol, run in runs.items():
                state = self._state(db, symbol, run)
                totals["USDT"] += state.balance("USDT")
                if base := state.balance(symbol[:-4]):
                    totals[symbol[:-4]] = base
            return totals

    @classmethod
    def recover(cls, path: Path, campaign: str):
        account = cls(path, campaign)
        # Freeze first so even failed reconciliation fences existing writers.
        with account._transaction() as (db, *_):
            db.execute("UPDATE paper_account SET frozen=1")
        with account._transaction() as (db, opening, remaining, _, runs):
            states = {s: AllocationProjection.initial(r, s) for s, r in runs.items()}
            for symbol, event, payload, fill_id in db.execute(
                "SELECT symbol,event,payload,fill_id FROM paper_postings ORDER BY rowid"
            ):
                batch = _decode_batch(json.loads(payload))
                if (
                    symbol not in runs
                    or event != batch.source_event_id
                    or fill_id != account._fill_id(batch)
                ):
                    raise ValueError("Paper replay identity mismatch")
                states[symbol], opening = account._apply(states[symbol], batch, opening)
            if opening != remaining or any(
                state.fingerprint != account._state(db, s, runs[s]).fingerprint
                for s, state in states.items()
            ):
                raise ValueError("Paper replay diverged")
        return account
