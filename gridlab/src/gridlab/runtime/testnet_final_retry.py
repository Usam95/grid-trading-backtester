"""Permit one reviewed dual STOP to retry without granting a qualification pass."""

from contextlib import closing
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from gridlab.accounting.allocation import AllocationProjection, apply_posting_batch
from gridlab.canonical._identity import content_identity
from gridlab.persistence.allocation_journal import _decode_batch, _decode_projection
from gridlab.runtime import testnet_private_policy, testnet_recenter
from gridlab.runtime.testnet_retained_handoff import _check_snapshot, verify_retained
from gridlab.runtime.testnet_stopped_exit import _inspect_lot, _orders


_FILES = {
    "opening.json": "ac8595c83667b6bc820d1c8e5bf25227d070465d8db9bf5889cdd2bf563a0b17",
    "status.json": "5b5294ecb23f38bb996cc5673e123e5a00f796f95f3431bf19391b29f1dc5b69",
    "campaign.sqlite3": "78d49867863edb992407f754df0ee30192874ee55732ae6b8b1e44d6d5f59ae3",
    "retained-custody.json": "038c5ba50500845346ae2b1a55692f61c06d75707f4112a648b7232b0c2aa900",
    "financial-terminal.json": "a1e99cec8e68cb7254a404df00302b5603cfae2857c0c2be6005a4ff1a338de1",
    "readiness.json": "be83ac780e528b1f588309804a503e30cd4dfaa4ec48f9ef7b45f25d730e1497",
    "readiness.terminal.json": "be83ac780e528b1f588309804a503e30cd4dfaa4ec48f9ef7b45f25d730e1497",
}


def verify_retry(evidence: Path, campaign_id: str, owner: str) -> dict:
    """Verify both generations of inventory. The caller must compare live opening facts."""
    try:
        for suffix in ("-wal", "-journal"):
            journal = evidence / ("campaign.sqlite3" + suffix)
            if journal.exists() and journal.stat().st_size:
                raise ValueError("uncheckpointed retry journal")
        for name, digest in _FILES.items():
            if sha256((evidence / name).read_bytes()).hexdigest() != digest:
                raise ValueError(f"unreviewed retry evidence {name}")
        return _verify(evidence, campaign_id, owner)
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("invalid halted dual evidence") from exc


def _verify(evidence, campaign_id, owner):
    def read(name):
        return json.loads((evidence / (name + ".json")).read_bytes())

    opening, status, ledger, retained = map(
        read, ("opening", "status", "financial-terminal", "retained-custody")
    )
    prior = verify_retained(
        evidence.parent / "private-t07auto5-r1-eth-20261216", retained["source_campaign"], owner
    )
    (original,) = prior["grids"]
    if not (
        status["retained_custody"] == retained
        and retained["order_authority"] is False
        and retained["outside_new_grids"] is True
        and retained["trade_cursors"] == opening["opening_trade_cursors"]
        and retained["source_checkpoint_id"] == prior["source_checkpoint_id"]
        and retained["inventory_lots"] == original["inventory_lots"]
        and retained["allocation_id"] == original["allocation_id"]
        and all(g["allocation_id"] != original["allocation_id"] for g in ledger["grids"])
    ):
        raise ValueError("original stopped inventory missing")
    if not (
        owner == opening["account_owner"]
        and campaign_id == opening["campaign_id"] == status["campaign_id"] == ledger["campaign_id"]
        and opening["manifest"] == ledger["manifest"]
        and status["state"] == ledger["account_stop_state"]["status"] == "STOPPED"
        and status["reason"] == "ValueError"
        and status["order_authority"] is False
        and status["private_handoff_pending"] is False
        and status["reconciled"] is True
        and status["readiness_passed"] is False
        and testnet_private_policy.review(evidence, "t07final", campaign_id, owner)
        == status["qualification_failures"]
        == ["readiness_or_gap", "incomplete_monitor", "closeout"]
        and ledger["report_readiness"]
        == dict(consistent=True, reason_codes=[], status="CONSISTENT")
        and ledger["source_coverage_complete"] is True
        and ledger["unexplained_native_differences"] == ledger["unsettled_native_deltas"] == {}
        and ledger["fees"]["complete"] is True
        and len(ledger["grids"]) == len(ledger["executions"]) == 2
        and {g["symbol"] for g in ledger["grids"]} == {"BTCUSDT", "ETHUSDT"}
        and all(
            ledger[key] == []
            for key in (
                "conflict_execution_ids",
                "quarantined_command_ids",
                "unresolved_execution_ids",
                "reconciliation_hold_reasons",
                "reason_codes",
            )
        )
    ):
        raise ValueError("unreconciled dual attempt")
    uri = (evidence / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        _check_snapshot(db, ledger)
        exits = [_replay(db, opening, ledger, status, grid) for grid in ledger["grids"]]
        cancelled = db.execute(
            "SELECT placement_command_id,state FROM testnet_campaign_cancellations"
        ).fetchall()
        if sorted(cancelled) != sorted((x.sell_command_id, "RECONCILED") for x in exits):
            raise ValueError("unreconciled SELLs")
        _custody(db, ledger, prior)
    return ledger


def _replay(db, opening, ledger, status, grid):
    executions = [x for x in ledger["executions"] if x["symbol"] == grid["symbol"]]
    testnet_recenter.protected_lot(grid, executions, grid["balances"]["USDT"])
    state, commands = _projection_and_commands(db, ledger, status, grid)
    (lot,) = state.lots
    return _inspect_lot(opening, ledger, grid, state, commands, lot)


def _projection_and_commands(db, ledger, status, grid, *, recovered_eth=False):
    allocation = grid["allocation_id"]
    state = AllocationProjection.initial(grid["run_id"], allocation)
    rows = db.execute(
        """SELECT batch_json,batch_id,projection_fingerprint FROM testnet_admission_posting_batches
           WHERE allocation_id=? ORDER BY processing_position""",
        (allocation,),
    )
    refs = [x for x in ledger["posting_references"] if x["allocation_id"] == allocation]
    for (payload, identity, fingerprint), ref in zip(rows, refs, strict=True):
        batch = _decode_batch(json.loads(payload))
        state = apply_posting_batch(state, batch)
        if not (
            batch.batch_id == identity == ref["batch_id"]
            and state.fingerprint == fingerprint == ref["projection_fingerprint"]
            and batch.processing_position == ref["processing_position"]
            and batch.source_event_id == ref["source_event_id"]
            and batch.allocation_id == ref["allocation_id"] == allocation
            and state.last_invariants.passed
        ):
            raise ValueError("unverified dual posting")
    ((saved, digest),) = db.execute(
        "SELECT projection_json,fingerprint FROM testnet_admission_allocations WHERE allocation_id=?",
        (allocation,),
    )
    if not (
        state == _decode_projection(json.loads(saved))
        and state.fingerprint == digest == grid["projection_fingerprint"]
        and state.processing_position
        == grid["processing_position"]
        == ledger["source_positions"][allocation]
        and grid["stop_state"]["status"] == "STOPPED"
        and all(
            r.state.value == "RECONCILED_TERMINAL" and not r.quantity for r in state.reservations
        )
        and all(state.balance(a) == Fraction(v) for a, v in grid["balances"].items())
    ):
        raise ValueError("unverified dual projection")
    orders = [x for x in status["orders"] if x["grid_id"] == grid["grid_id"]]
    if recovered_eth:
        commands = _verify_retirement(db, ledger, grid, orders, state)
    else:
        commands = _orders(db, ledger, grid, {"orders": orders}, state)
    return state, commands


def _custody(db, ledger, prior):
    ((raw,),) = db.execute("SELECT native_balances_json FROM testnet_campaign_opening_custody")
    opening = json.loads(raw)
    opening["USDT"] = ledger["manifest"]["total_quote"]["value"]
    previous = prior["observed_account_balances"]
    outside = ledger["expected_unallocated_balances"]
    observed = ledger["observed_account_balances"]
    canonical = ledger["canonical_account_balances"]
    for asset in (
        opening.keys() | previous.keys() | outside.keys() | observed.keys() | canonical.keys()
    ):
        owned = sum(Fraction(g["balances"].get(asset, 0)) for g in ledger["grids"])
        if not (
            Fraction(opening.get(asset, 0))
            == Fraction(previous.get(asset, 0))
            == Fraction(outside.get(asset, 0)) + (90 if asset == "USDT" else 0)
            and Fraction(outside.get(asset, 0)) + owned
            == Fraction(observed.get(asset, 0))
            == Fraction(canonical.get(asset, 0))
        ):
            raise ValueError("dual custody mismatch")


_FLAT_FILES = {
    "retained-custody.json": "e1bb1ca72bb3680f4920df52534bcb4447c5e444378f43af0b25ea4981313e51",
    "opening.json": "30baecbe5911423c430d06b777618001eb8ae4fab73182c73c6864270736e7ec",
    "status.json": "2060a016cb0830431bbb0233fa69e809ee4c8036472cb5ba5adec5a4e1047b66",
    "financial-terminal.json": "1e3b81e69847c76a2cf21f8965987930aec5cbb557ecab562e1511e7449000a5",
    "campaign.sqlite3": "333291f35bf037c208ed503901e4a4c30f05cccfbe0407097a4abe1f5dbcad2b",
    "readiness.json": "f251c71234195a75fa5d9fa26c87b79f8ee007542771ff669c42fa3b4054be2d",
    "readiness.terminal.json": "f251c71234195a75fa5d9fa26c87b79f8ee007542771ff669c42fa3b4054be2d",
}


def verify_flat_retry(evidence: Path, campaign_id: str, owner: str) -> dict:
    """Verify a zero-fill attempt against the unchanged four-lot custody anchor."""
    try:
        for suffix in ("-wal", "-journal"):
            journal = evidence / ("campaign.sqlite3" + suffix)
            if journal.exists() and journal.stat().st_size:
                raise ValueError("uncheckpointed retry journal")
        for name, digest in _FLAT_FILES.items():
            if name == "retained-custody.json" or campaign_id == "8a4badbfa9a3421aa638663119752a15":
                if sha256((evidence / name).read_bytes()).hexdigest() != digest:
                    raise ValueError(f"unreviewed zero-fill evidence {name}")
        return _verify_flat(evidence, campaign_id, owner)
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("invalid zero-fill retry evidence") from exc


def _verify_flat(evidence, campaign_id, owner):
    def read(name):
        return json.loads((evidence / (name + ".json")).read_bytes())

    opening, status, ledger, retained = map(
        read, ("opening", "status", "financial-terminal", "retained-custody")
    )
    source = evidence.parent / "private-t07final-dual-20261216"
    prior = verify_retry(source, retained["source_campaign"], owner)
    inherited = json.loads((source / "retained-custody.json").read_bytes())
    lots = inherited["inventory_lots"] + [
        lot for grid in prior["grids"] for lot in grid["inventory_lots"]
    ]
    if not (
        retained["source_checkpoint_id"] == prior["source_checkpoint_id"]
        and retained["inherited"] == inherited
        and retained["inventory_lots"] == lots
        and retained["order_authority"] is False
        and retained["outside_new_grids"] is True
        and retained["trade_cursors"]
        == opening["opening_trade_cursors"]
        == {x["symbol"]: x["trade_id"] for x in prior["executions"]}
        and retained == status["retained_custody"]
        and owner == opening["account_owner"]
        and campaign_id == opening["campaign_id"] == status["campaign_id"] == ledger["campaign_id"]
        and ledger["campaign_id"] != prior["campaign_id"]
        and ledger["generation_id"] == opening["generation_id"] == status["generation_id"]
        and ledger["account_scope_id"] == prior["account_scope_id"]
        and ledger["account_id"] == prior["account_id"]
        and ledger["source_revision"] == status["source_revision"]
        and datetime.fromisoformat(status["started_at"]) > datetime.fromisoformat(prior["cutoff"])
        and ledger["manifest"] == opening["manifest"]
        and ledger["manifest_id"] == status["manifest_id"] == ledger["manifest"]["manifest_id"]
        and ledger["manifest"]["grids"]
        == prior["manifest"]["grids"]
        == [grid["profile"] for grid in ledger["grids"]]
        and ledger["observed_account_balances"] == prior["observed_account_balances"]
        and status["financial_checkpoint"]["cutoff"] == ledger["cutoff"]
    ):
        raise ValueError("zero-fill predecessor custody changed")
    if not (
        testnet_private_policy.review(evidence, "t07final", campaign_id, owner)
        == status["qualification_failures"]
        == ["readiness_or_gap", "incomplete_monitor", "closeout"]
        and status["state"] == ledger["account_stop_state"]["status"] == "STOPPED"
        and status["reason"] == "ValueError"
        and status["order_authority"] is False
        and status["private_handoff_pending"] is False
        and status["reconciled"] is True
        and status["readiness_passed"] is False
        and ledger["report_readiness"]
        == dict(consistent=True, reason_codes=[], status="CONSISTENT")
        and ledger["source_coverage_complete"] is True
        and ledger["unexplained_native_differences"] == ledger["unsettled_native_deltas"] == {}
        and ledger["fees"]["complete"] is True
        and ledger["fees"]["by_asset"] == {}
        and ledger["source_positions"]["execution_count"] == 0
        and len(ledger["posting_references"]) == 6
        and len(status["orders"]) == 2
        and all(
            ledger[key] == []
            for key in (
                "executions",
                "conflict_execution_ids",
                "quarantined_command_ids",
                "unresolved_execution_ids",
                "reconciliation_hold_reasons",
                "reason_codes",
            )
        )
    ):
        raise ValueError("zero-fill reconciliation required")
    uri = (evidence / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        _check_snapshot(db, ledger)
        _custody(db, ledger, prior)
        commands = [_flat_buy(db, ledger, status, grid) for grid in ledger["grids"]]
        cancelled = db.execute(
            "SELECT placement_command_id,state FROM testnet_campaign_cancellations"
        ).fetchall()
        if not (
            sorted(cancelled) == sorted((command, "RECONCILED") for command in commands)
            and db.execute("SELECT scope,requested_at FROM testnet_campaign_stops").fetchall()
            == [("account", ledger["account_stop_state"]["requested_at"])]
            and all(
                db.execute(f"SELECT count(*) FROM {table}").fetchone() == (count,)
                for table, count in (
                    ("testnet_campaign_executions", 0),
                    ("testnet_campaign_execution_conflicts", 0),
                    ("testnet_campaign_epoch_rotations", 0),
                    ("testnet_campaign_dispatch_facts", 2),
                    ("testnet_admission_allocations", 2),
                    ("testnet_admission_posting_batches", 6),
                )
            )
        ):
            raise ValueError("unreconciled zero-fill STOP")
    return ledger


def _flat_buy(db, ledger, status, grid):
    testnet_recenter.audit(grid, [])
    state, _ = _projection_and_commands(db, ledger, status, grid)
    (order,) = grid["orders"]
    if not (
        order["state"] == "CANCELLED"
        and order["side"] == "BUY"
        and grid["fills"] == grid["inventory_lots"] == grid["completed_cycles"] == []
        and not state.lots
        and not state.fills
        and not state.pair_obligations
        and not state.residuals
        and state.balance("USDT") == 45
        and state.balance(grid["symbol"].removesuffix("USDT")) == 0
    ):
        raise ValueError("zero-fill BUY required")
    return order["command_id"]


_CYCLE_FILES = {
    "retained-custody.json": _FLAT_FILES["retained-custody.json"],
    "opening.json": "a921b3d5cd9814956c2ebea8e0f6e0dd66c8f4bcf75912d11a47d2b6f8be8cad",
    "status.json": "c681faa3c7b081642f64a6d7973f0857aa733406acd58c8c103c04175a8d7493",
    "financial-terminal.json": "e7a37b853a63456ddca3d6a29c3f92767e03e2badb09806608144b856fe449ee",
    "campaign.sqlite3": "9d8a61fd75a16fdd1f45af42f1346361bbbbedfcdd5d94da3e20ffd4d2182b1d",
    "readiness.json": "1040d708f0557ea77bdfa6185beda691227d47ef3cfb8a20dbbb886a04c8c62a",
    "readiness.terminal.json": "1040d708f0557ea77bdfa6185beda691227d47ef3cfb8a20dbbb886a04c8c62a",
}


def verify_cycle_retry(evidence: Path, campaign_id: str, owner: str) -> dict:
    """Reconcile both closed cycles and the unchanged four-lot custody before retry."""
    try:
        for suffix in ("-wal", "-journal"):
            journal = evidence / ("campaign.sqlite3" + suffix)
            if journal.exists() and journal.stat().st_size:
                raise ValueError("uncheckpointed retry journal")
        for name, digest in _CYCLE_FILES.items():
            if sha256((evidence / name).read_bytes()).hexdigest() != digest:
                raise ValueError(f"unreviewed cycle evidence {name}")
        return _verify_cycles(evidence, campaign_id, owner)
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("invalid closed cycle evidence") from exc


_EXPIRY_FILES = {
    "retained-custody.json": "e02d070108c07c81a85fb91a6e5bfb6a55822c79a47d7317c16700a17ffafbb5",
    "opening.json": "a885623e3700d52143cbf8cb3c6713fe0f918c0eb304b0d50c85ec16920817a0",
    "status.json": "0ab10cd007e62d3881db13e8cd2d2c2cdb5723191e099625fb8153c2845db097",
    "financial-terminal.json": "3aa9dac1f3016e933f7988a8cc7417bc2fdcccd1382bad97c146c7a1e9b02cbf",
    "campaign.sqlite3": "bea97bc1dbf1bf58565ba111025112db143ed3026cfc4fc428e8d1479ecdbfed",
    "readiness.json": "69ad1c8ae7fa9ea95722f2454fc5d650f1b1b61669d9fc8f071c30a73ceb3367",
    "readiness.terminal.json": "69ad1c8ae7fa9ea95722f2454fc5d650f1b1b61669d9fc8f071c30a73ceb3367",
}


def verify_expiry_retry(evidence: Path, campaign_id: str, owner: str) -> dict:
    """Review the stopped expiry attempt without releasing any of its five obligations."""
    try:
        for suffix in ("-wal", "-journal"):
            journal = evidence / ("campaign.sqlite3" + suffix)
            if journal.exists() and journal.stat().st_size:
                raise ValueError("uncheckpointed retry journal")
        for name, digest in _EXPIRY_FILES.items():
            if sha256((evidence / name).read_bytes()).hexdigest() != digest:
                raise ValueError(f"unreviewed expiry evidence {name}")
        return _verify_cycles(evidence, campaign_id, owner, expiry=True)
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("invalid expiry evidence") from exc


def _verify_cycles(evidence, campaign_id, owner, *, expiry=False, peer=False):
    def read(name):
        return json.loads((evidence / (name + ".json")).read_bytes())

    opening, status, ledger, retained = map(
        read, ("opening", "status", "financial-terminal", "retained-custody")
    )
    if peer:
        source = evidence.parent / "private-t07final-dual-20261216-r4b"
        prior = verify_recovered_retry(source, "bad004a7da7249ea93e8b105c4490983", owner)
        inherited = json.loads((source / "retained-custody.json").read_bytes())
        expected = dict(
            source_campaign=prior["campaign_id"],
            source_checkpoint_id=prior["source_checkpoint_id"],
            inherited=inherited,
            inventory_lots=inherited["inventory_lots"]
            + [
                lot
                for grid in prior["grids"]
                for lot in grid["inventory_lots"]
                if Fraction(lot["inventory"])
            ],
            outside_new_grids=True,
            order_authority=False,
            trade_cursors={"BTCUSDT": 1144539, "ETHUSDT": 229741},
        )
        fills, postings, orders = 4, 14, 6
    elif expiry:
        source = evidence.parent / "private-t07final-dual-20261216-r2"
        prior = verify_cycle_retry(source, "4a41328ac5e84982be8c2e7731a3b673", owner)
        expected = json.loads((source / "retained-custody.json").read_bytes())
        expected.update(
            closed_cycle_campaign=prior["campaign_id"],
            closed_cycle_checkpoint=prior["source_checkpoint_id"],
            trade_cursors={
                x["symbol"]: x["trade_id"] for x in prior["executions"] if x["side"] == "SELL"
            },
        )
        fills, postings, orders = 7, 24, 11
        if status["detail"] != "pending grid transition expired before activation":
            raise ValueError("unexpected transition refusal")
    else:
        source = evidence.parent / "private-t07final-dual-20261216-r1"
        prior = verify_flat_retry(source, "8a4badbfa9a3421aa638663119752a15", owner)
        expected = json.loads((source / "retained-custody.json").read_bytes())
        fills, postings, orders = 4, 18, 8
    if not (
        retained == status["retained_custody"] == expected
        and retained["trade_cursors"] == opening["opening_trade_cursors"]
        and len(retained["inventory_lots"]) == (7 if peer else 4)
        and owner == opening["account_owner"]
        and campaign_id == opening["campaign_id"] == status["campaign_id"] == ledger["campaign_id"]
        and opening["manifest"] == ledger["manifest"]
        and (expiry or peer or ledger["manifest"] == prior["manifest"])
        and ledger["manifest"]["grids"] == prior["manifest"]["grids"]
        and ledger["account_scope_id"] == prior["account_scope_id"]
        and ledger["account_id"] == prior["account_id"]
        and ledger["generation_id"] == opening["generation_id"] == status["generation_id"]
        and ledger["source_revision"] == status["source_revision"]
        and datetime.fromisoformat(status["started_at"]) > datetime.fromisoformat(prior["cutoff"])
        and status["financial_checkpoint"]["cutoff"] == ledger["cutoff"]
        and testnet_private_policy.review(evidence, "t07final", campaign_id, owner)
        == status["qualification_failures"]
        == ["readiness_or_gap", "incomplete_monitor", "closeout"]
        and status["reason"] == ("CampaignBlocked" if expiry else "ValueError")
        and status["state"] == ledger["account_stop_state"]["status"] == "STOPPED"
        and status["order_authority"] is False
        and status["private_handoff_pending"] is False
        and status["reconciled"] is True
        and status["readiness_passed"] is False
        and ledger["report_readiness"]
        == dict(consistent=True, reason_codes=[], status="CONSISTENT")
        and ledger["source_coverage_complete"] is True
        and ledger["unexplained_native_differences"] == ledger["unsettled_native_deltas"] == {}
        and ledger["fees"]["complete"] is True
        and not any(Fraction(v) for v in ledger["fees"]["by_asset"].values())
        and ledger["source_positions"]["execution_count"] == len(ledger["executions"]) == fills
        and len(ledger["posting_references"]) == postings
        and len(status["orders"]) == orders
        and all(
            ledger[key] == []
            for key in (
                "conflict_execution_ids",
                "quarantined_command_ids",
                "unresolved_execution_ids",
                "reconciliation_hold_reasons",
                "reason_codes",
            )
        )
    ):
        raise ValueError("unverified closed cycle STOP or lineage")
    uri = (evidence / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        _check_snapshot(db, ledger)
        _custody(db, ledger, prior)
        cancellations = []
        if expiry and sorted(db.execute("SELECT phase,executions FROM testnet_epoch_handoffs")) != [
            ("ACTIVE", 0),
            ("ACTIVE", 0),
            ("CANCELLING", 6),
        ]:
            raise ValueError("unexpected expiry handoff state")
        if peer:
            cancellations.extend(_peer_cancellations(db, ledger, status, retained))
        for grid in () if peer else ledger["grids"]:
            if expiry and grid["symbol"] == "ETHUSDT":
                cancellations.extend(_expiry_lot(db, ledger, status, grid, opening, retained))
            else:
                cancellations.extend(_closed_grid(db, ledger, status, grid, 3 if expiry else 1))
        if not (
            len(cancellations) == (2 if peer else 4)
            and sorted(
                db.execute("SELECT placement_command_id,state FROM testnet_campaign_cancellations")
            )
            == sorted((command, "RECONCILED") for command in cancellations)
            and db.execute("SELECT scope,requested_at FROM testnet_campaign_stops").fetchall()
            == [("account", ledger["account_stop_state"]["requested_at"])]
            and db.execute("SELECT count(*) FROM testnet_campaign_executions").fetchone()
            == (fills,)
            and db.execute("SELECT count(*) FROM testnet_campaign_dispatch_facts").fetchone()
            == (orders,)
            and not db.execute("SELECT 1 FROM testnet_campaign_execution_conflicts").fetchone()
        ):
            raise ValueError("invalid cancellation or execution coverage")
    return ledger


def _successor(db, grid):
    ((source, successor),) = db.execute(
        "SELECT source_epoch,successor_epoch FROM testnet_campaign_epoch_rotations WHERE grid_id=?",
        (grid["grid_id"],),
    )
    if set(grid["epoch_ids"]) != {source, successor}:
        raise ValueError("unverified epoch rotation")
    return successor


def _expiry_lot(db, ledger, status, grid, opening, retained):
    state, commands = _projection_and_commands(db, ledger, status, grid)
    (lot,) = state.lots
    (fill,) = grid["fills"]
    held = _inspect_lot(opening, ledger, grid, state, commands, lot)
    cost = _native_fill(db, ledger, grid, fill)
    if not (
        held.pair.origin_epoch_id == _successor(db, grid)
        and held.pair.lot_id not in {x["lot_id"] for x in retained["inventory_lots"]}
        and held.quantity == state.balance("ETH") == Fraction("0.0072")
        and held.target == Fraction("1379.29")
        and not held.pair.cumulative_sold_base_quantity
        and not held.pair.residual_base_quantity
        and not state.completed_cycles
        and fill["side"] == "BUY"
        and cost == Fraction("9.920952") == 45 - Fraction(state.balance("USDT"))
    ):
        raise ValueError("unverified fifth obligation")
    return [o["command_id"] for o in grid["orders"] if o["state"] == "CANCELLED"]


def _closed_grid(db, ledger, status, grid, count):
    successor = _successor(db, grid)
    return _settled_cycles(db, ledger, status, grid, count, successor)


def _settled_cycles(db, ledger, status, grid, count, successor):
    state, _ = _projection_and_commands(db, ledger, status, grid)
    if not (
        len(state.completed_cycles)
        == len(state.pair_obligations)
        == len(grid["inventory_lots"])
        == len(grid["completed_cycles"])
        == count
        and len(grid["fills"]) == len(state.fills) == 2 * count
        and not state.residuals
        and state.balance(grid["symbol"].removesuffix("USDT")) == 0
        and sum(Fraction(c.realized_quote_result) for c in state.completed_cycles)
        == Fraction(state.balance("USDT")) - 45
    ):
        raise ValueError("closed grid coverage differs")
    for cycle in state.completed_cycles:
        (pair,) = [p for p in state.pair_obligations if p.lot_id == cycle.lot_id]
        _closed_cycle(db, ledger, grid, cycle, pair, successor)
    return [
        o["command_id"] for o in grid["orders"] if o["side"] == "BUY" and o["state"] == "CANCELLED"
    ]


def _closed_cycle(db, ledger, grid, cycle, pair, successor):
    (lot,) = [x for x in grid["inventory_lots"] if x["lot_id"] == cycle.lot_id]
    (report,) = [x for x in grid["completed_cycles"] if x["lot_id"] == cycle.lot_id]
    facts = {
        f["side"]: _native_fill(db, ledger, grid, f)
        for f in grid["fills"]
        if f["lot_id"] == cycle.lot_id
    }
    if not (
        cycle.origin_epoch_id == report["origin_epoch_id"] == lot["origin_epoch_id"] == successor
        and cycle.lot_id == lot["lot_id"] == report["lot_id"] == pair.lot_id
        and cycle.pair_obligation_id == report["paired_obligation_id"] == pair.obligation_id
        and cycle.cycle_id == report["cycle_id"] == lot["cycle_id"]
        and lot["paired_order_state"] == "FILLED"
        and Fraction(lot["inventory"]) == Fraction(lot["retained"]) == 0
        and not cycle.attributable_fees
        and not report["attributable_fees"]
        and len(facts) == 2
        and cycle.acquisition_quote_quantity
        == facts["BUY"]
        == Fraction(report["acquisition_quote_quantity"])
        and cycle.proceeds_quote_quantity
        == facts["SELL"]
        == Fraction(report["proceeds_quote_quantity"])
        and cycle.realized_quote_result
        == Fraction(report["realized_quote_result"])
        == facts["SELL"] - facts["BUY"]
    ):
        raise ValueError("closed cycle economics differ")


def _native_fill(db, ledger, grid, fill):
    (execution,) = [x for x in ledger["executions"] if x["execution_identity"] == fill["fill_id"]]
    (order,) = [o for o in grid["orders"] if o["managed_order_id"] == fill["managed_order_id"]]
    ((raw, command, batch, allocation),) = db.execute(
        """SELECT execution_json,command_id,posting_batch_id,allocation_id
           FROM testnet_campaign_executions WHERE status='APPLIED' AND execution_identity=?""",
        (fill["fill_id"],),
    )
    native = json.loads(raw)
    if not (
        command == order["command_id"]
        and order["state"] == "FILLED"
        and batch == fill["posting_batch_id"] == execution["posting_batch_id"]
        and allocation == grid["allocation_id"]
        and native["environment"] == "testnet"
        and native["generation_id"] == ledger["generation_id"]
        and native["account_scope_id"] == ledger["account_scope_id"]
        and native["venue_order_id"] == order["venue_order_id"]
        and native["client_order_id"] == order["client_order_id"]
        and native["symbol"] == grid["symbol"] == execution["symbol"]
        and native["trade_id"] == execution["trade_id"]
        and native["side"] == fill["side"] == execution["side"] == order["side"]
        and native["commission_asset"] == fill["fee_asset"] == execution["fee_asset"]
        and Fraction(native["commission_quantity"]["value"])
        == Fraction(fill["fee_quantity"])
        == Fraction(execution["fee_quantity"])
        == 0
        and Fraction(native["last_base_quantity"]["value"])
        == Fraction(fill["base_quantity"])
        == Fraction(execution["base_quantity"])
        and Fraction(native["last_quote_quantity"]["value"])
        == Fraction(fill["quote_quantity"])
        == Fraction(execution["quote_quantity"])
        == Fraction(native["last_price"]["value"]) * Fraction(fill["base_quantity"])
    ):
        raise ValueError("receipt or execution economics differ")
    return Fraction(fill["quote_quantity"])


_FROZEN_FILES = {
    "retained-custody.json": "0de69905e60221dc95517ab4a9b9fb86f2fe25ce82bb7b7cefda43993841c1c6",
    "opening.json": "e3ddf79ad4bcb7e1be32f727025c79ce69c68b30d9b253369749ba63b664fb73",
    "status.json": "55f2d2461a75a0cd032a14a21fb5b68fadb4a1ae2d7497a9bdcabd4b417008e8",
    "financial-terminal.json": "449b002c4022977ca27bf41826b1f44240a0caf769bfb985c6e99a0891a35a0d",
    "campaign.sqlite3": "f361c664d01918552f21f9b6a3e5a860228c51e1275841dfafe701355b6aa696",
    "readiness.json": "4a5417250c61e2bdf685c1fc7c4d3ee595e0dd00ef0b945a1b98ea2cbc3ba39c",
    "readiness.terminal.json": "4a5417250c61e2bdf685c1fc7c4d3ee595e0dd00ef0b945a1b98ea2cbc3ba39c",
}


def _pinned_stop(directory, pins):
    for suffix in ("-wal", "-journal"):
        journal = directory / ("campaign.sqlite3" + suffix)
        if journal.exists() and journal.stat().st_size:
            raise ValueError("uncheckpointed STOP journal")
    for name, digest in pins.items():
        if sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"unreviewed STOP evidence {name}")
    return tuple(
        json.loads((directory / (name + ".json")).read_bytes())
        for name in ("opening", "status", "financial-terminal", "retained-custody")
    )


def _unresolved_stop(evidence, campaign_id, owner):
    frozen = evidence / "frozen-unresolved"
    opening, status, ledger, retained = _pinned_stop(frozen, _FROZEN_FILES)
    if not (
        owner == opening["account_owner"]
        and campaign_id == opening["campaign_id"] == status["campaign_id"] == ledger["campaign_id"]
        and status["state"] == "RECONCILIATION_REQUIRED"
        and status["reconciled"] is False
        and status["order_authority"] is False
        and status["readiness_passed"] is False
        and ledger["account_stop_state"]["status"] == "STOPPED"
        and testnet_private_policy.review(frozen, "t07final", campaign_id, owner)
        == status["qualification_failures"]
        == ["readiness_or_gap", "incomplete_monitor", "closeout", "financial_inconsistency"]
        and ledger["unsettled_native_deltas"] == {"ETH": "-0.0072", "USDT": "9.9288"}
    ):
        raise ValueError("missing reviewed unresolved STOP")
    (pending,) = [x for x in ledger["executions"] if x["status"] != "APPLIED"]
    (sell,) = [o for g in ledger["grids"] for o in g["orders"] if o["state"] == "ACTIVE"]
    if not (
        pending["status"] == "UNRESOLVED"
        and pending["trade_id"] == 229741
        and ledger["unresolved_execution_ids"] == [pending["execution_identity"]]
        and pending["side"] == sell["side"] == "SELL"
        and pending["symbol"] == sell["symbol"] == "ETHUSDT"
        and sell["venue_order_id"] == "3337474"
        and pending["posting_batch_id"] is None
    ):
        raise ValueError("unverified pending SELL")
    uri = (frozen / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        _check_snapshot(db, ledger)
        if db.execute(
            "SELECT placement_command_id FROM testnet_campaign_cancellations WHERE state='AMBIGUOUS'"
        ).fetchall() != [(sell["command_id"],)]:
            raise ValueError("missing ambiguous cancellation")
    source = evidence.parent / "private-t07final-dual-20261216-r3"
    prior = verify_expiry_retry(source, "e2e674339f194f3899c2ffedb49ccf42", owner)
    inherited = json.loads((source / "retained-custody.json").read_bytes())
    lots = inherited["inventory_lots"] + [
        lot
        for grid in prior["grids"]
        for lot in grid["inventory_lots"]
        if Fraction(lot["inventory"])
    ]
    if not (
        retained["source_campaign"] == prior["campaign_id"]
        and retained["source_checkpoint_id"] == prior["source_checkpoint_id"]
        and retained["inherited"] == inherited
        and retained["inventory_lots"] == lots
        and len(lots) == 5
        and retained["outside_new_grids"] is True
        and retained["order_authority"] is False
        and retained["trade_cursors"]
        == opening["opening_trade_cursors"]
        == {"BTCUSDT": 1141995, "ETHUSDT": 229270}
        and retained == status["retained_custody"]
        and ledger["account_scope_id"] == prior["account_scope_id"]
        and ledger["account_id"] == prior["account_id"]
        and ledger["manifest"]["grids"] == prior["manifest"]["grids"]
        and datetime.fromisoformat(status["started_at"]) > datetime.fromisoformat(prior["cutoff"])
    ):
        raise ValueError("five-lot predecessor differs")
    return prior, ledger, sell


def _recovery_delta(before, after):
    identity = content_identity(
        "testnet-offline-source-checkpoint/v1",
        {key: value for key, value in after.items() if key != "source_checkpoint_id"},
    )
    if not (
        after["source_checkpoint_id"] == identity != before["source_checkpoint_id"]
        and datetime.fromisoformat(after["cutoff"]) > datetime.fromisoformat(before["cutoff"])
        and all(
            after[key] == before[key]
            for key in (
                "account_id",
                "account_scope_id",
                "account_stop_state",
                "campaign_id",
                "generation_id",
                "manifest",
                "manifest_id",
                "observed_account_balances",
                "expected_unallocated_balances",
            )
        )
        and after["report_readiness"] == dict(consistent=True, reason_codes=[], status="CONSISTENT")
        and after["source_coverage_complete"] is True
        and after["unexplained_native_differences"] == after["unsettled_native_deltas"] == {}
        and after["fees"]["complete"] is True
        and not any(Fraction(v) for v in after["fees"]["by_asset"].values())
        and after["source_positions"]["execution_count"] == len(after["executions"]) == 7
        and len(after["posting_references"]) == len(before["posting_references"]) + 1
        and all(
            after[key] == []
            for key in (
                "conflict_execution_ids",
                "quarantined_command_ids",
                "unresolved_execution_ids",
                "reconciliation_hold_reasons",
                "reason_codes",
            )
        )
    ):
        raise ValueError("incomplete or inconsistent recovery")
    old = {x["execution_identity"]: x for x in before["executions"]}
    for trade in after["executions"]:
        original = old.pop(trade["execution_identity"])
        if trade["status"] != "APPLIED" or not trade["posting_batch_id"]:
            raise ValueError("unsettled recovered execution")
        if original["status"] == "UNRESOLVED":
            original = original | dict(status="APPLIED", posting_batch_id=trade["posting_batch_id"])
        if original != trade:
            raise ValueError("recovery changed native execution evidence")
    if old:
        raise ValueError("missing recovered execution")
    for grid in before["grids"]:
        key = grid["allocation_id"]
        previous = [p for p in before["posting_references"] if p["allocation_id"] == key]
        current = [p for p in after["posting_references"] if p["allocation_id"] == key]
        if previous != current[: len(previous)] or len(current) != len(previous) + (
            grid["symbol"] == "ETHUSDT"
        ):
            raise ValueError("recovery changed historical postings")


def _recovered_inventory(db, opening, status, ledger, inherited):
    btc, eth = ledger["grids"]
    state, commands = _projection_and_commands(db, ledger, status, btc)
    pairs = [_inspect_lot(opening, ledger, btc, state, commands, lot) for lot in state.lots]
    cost = sum(_native_fill(db, ledger, btc, fill) for fill in btc["fills"])
    if not (
        btc["symbol"] == "BTCUSDT"
        and len(state.fills) == len(btc["fills"]) == 3
        and len(pairs) == 2
        and sorted(len(p.fill_ids) for p in pairs) == [1, 2]
        and len({p.pair.lot_id for p in pairs} | {lot["lot_id"] for lot in inherited}) == 7
        and len({p.pair.origin_epoch_id for p in pairs}) == 2
        and all(p.quantity == Fraction("0.00022") for p in pairs)
        and state.balance("BTC") == Fraction("0.00044")
        and cost == Fraction("19.4610768") == 45 - Fraction(state.balance("USDT"))
        and not state.completed_cycles
        and not state.residuals
    ):
        raise ValueError("recovered BTC lot coverage differs")
    state, _ = _projection_and_commands(db, ledger, status, eth, recovered_eth=True)
    if not (
        eth["symbol"] == "ETHUSDT"
        and len(state.fills) == len(eth["fills"]) == 4
        and len(state.completed_cycles) == len(state.pair_obligations) == len(state.lots) == 2
        and len({c.origin_epoch_id for c in state.completed_cycles}) == 2
        and not state.residuals
        and state.balance("ETH") == 0
        and state.balance("USDT") == Fraction("45.019872")
    ):
        raise ValueError("recovered ETH cycles differ")
    for cycle in state.completed_cycles:
        (pair,) = [p for p in state.pair_obligations if p.lot_id == cycle.lot_id]
        _closed_cycle(db, ledger, eth, cycle, pair, cycle.origin_epoch_id)


_RECOVERED_FILES = {
    **_FROZEN_FILES,
    "status.json": "62f944b1616bfcee5626ea9d659eba55f8968a64262525cb7dfe38a4896d21e7",
    "campaign.sqlite3": "7734e5f8d6e2c36ff90bc157c7464969daafb9c215383b15f8c5de5ddec70d2e",
    "financial-terminal.json": "6f8a5f10dda009098685cc21def46bff2a5102d2900d1e8036d67cc7725e5489",
}


def verify_recovered_retry(evidence: Path, campaign_id: str, owner: str) -> dict:
    """Check recovery of the original unresolved STOP without promoting that attempt."""
    try:
        prior, before, sell = _unresolved_stop(evidence, campaign_id, owner)
        opening, status, ledger, retained = _pinned_stop(evidence, _RECOVERED_FILES)
        if not (
            owner == opening["account_owner"]
            and opening["stage"] == "t07final"
            and status["campaign_id"]
            == ledger["campaign_id"]
            == opening["campaign_id"]
            == campaign_id
            and status["generation_id"] == ledger["generation_id"] == opening["generation_id"]
            and status["manifest_id"] == ledger["manifest_id"] == opening["manifest"]["manifest_id"]
            and status["reason"] == "recovered_stop"
            and status["retained_custody"] == retained
            and testnet_private_policy.review(evidence, "t07final", campaign_id, owner)
            == status["qualification_failures"]
            == ["readiness_or_gap", "incomplete_monitor", "closeout"]
            and status["state"] == "STOPPED"
            and status["order_authority"] is False
            and status["reconciled"] is True
            and status["private_handoff_pending"] is False
            and status["readiness_passed"] is False
            and status["financial_checkpoint"]["cutoff"] == ledger["cutoff"]
            and len(status["orders"])
            == ledger["source_positions"]["campaign_decision_sequence"]
            == 10
        ):
            raise ValueError("reviewed reconciliation of stopped account required")
        _recovery_delta(before, ledger)
        uri = (evidence / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            _check_snapshot(db, ledger)
            _custody(db, ledger, prior)
            _recovered_inventory(db, opening, status, ledger, retained["inventory_lots"])
            _recovered_stop_facts(db, ledger, sell)
        return ledger
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("invalid recovery evidence") from exc


def _recovered_stop_facts(db, ledger, sell):
    orders = {o["command_id"]: o for g in ledger["grids"] for o in g["orders"] if o["command_id"]}
    cancelled = [key for key, order in orders.items() if order["state"] == "CANCELLED"]
    recovered = orders[sell["command_id"]]
    if not (
        len(orders) == 10
        and len(cancelled) == 4
        and recovered["state"] == "FILLED"
        and recovered["venue_order_id"] == sell["venue_order_id"]
        and recovered["client_order_id"] == sell["client_order_id"]
        and sorted(
            db.execute("SELECT placement_command_id,state FROM testnet_campaign_cancellations")
        )
        == sorted((command, "RECONCILED") for command in [*cancelled, sell["command_id"]])
        and db.execute("SELECT scope,requested_at FROM testnet_campaign_stops").fetchall()
        == [("account", ledger["account_stop_state"]["requested_at"])]
        and db.execute("SELECT count(*) FROM testnet_campaign_executions").fetchone() == (7,)
        and db.execute("SELECT count(*) FROM testnet_campaign_dispatch_facts").fetchone() == (10,)
        and not db.execute("SELECT 1 FROM testnet_campaign_execution_conflicts").fetchone()
    ):
        raise ValueError("recovered account lacks complete execution and cancellation coverage")
    for grid in ledger["grids"]:
        rotations = db.execute(
            """SELECT source_epoch,successor_epoch FROM testnet_campaign_epoch_rotations
               WHERE grid_id=? ORDER BY rotated_at""",
            (grid["grid_id"],),
        ).fetchall()
        if not (
            len(rotations) == (1 if grid["symbol"] == "BTCUSDT" else 2)
            and all(a[1] == b[0] for a, b in zip(rotations, rotations[1:]))
            and {epoch for pair in rotations for epoch in pair} == set(grid["epoch_ids"])
            and len(grid["epoch_ids"]) == len(rotations) + 1
        ):
            raise ValueError("recovered epoch history differs")


def _verify_retirement(db, ledger, grid, orders, state):
    """The carried SELL closes its old cycle, suppressing the retired epoch's replacement BUY."""
    (suppressed,) = [x for x in state.managed_orders if x.state.value == "SUPPRESSED"]
    (row,) = [x for x in grid["orders"] if x["state"] == "SUPPRESSED"]
    (trade,) = [x for x in ledger["executions"] if x["trade_id"] == 229741]
    (fill,) = [x for x in grid["fills"] if x["fill_id"] == trade["execution_identity"]]
    (cycle,) = [x for x in state.completed_cycles if x.lot_id == fill["lot_id"]]
    if not (
        row["execution_state"] == "SUPPRESSED"
        and row["side"] == suppressed.side == "BUY"
        and row["managed_order_id"] == suppressed.order_id
        and row["epoch_id"] == suppressed.grid_plan_epoch_id == cycle.origin_epoch_id
        and row["reservations"] == []
        and suppressed.cumulative_base_quantity == 0
        and row["retirement"]["cycle_id"] == cycle.cycle_id
        and row["retirement"]["fill_id"] == trade["execution_identity"]
        and row["retirement"]["posting_batch_id"] == trade["posting_batch_id"]
        and all(
            row[k] is None
            for k in ("command_id", "client_order_id", "venue_order_id", "dispatch_state")
        )
        and not db.execute(
            "SELECT 1 FROM testnet_admission_order_owners WHERE managed_order_id=?",
            (suppressed.order_id,),
        ).fetchone()
        and not db.execute(
            "SELECT 1 FROM testnet_admission_outbox WHERE instr(command_json,?)",
            (suppressed.order_id,),
        ).fetchone()
    ):
        raise ValueError("unverified suppression of retired epoch BUY")
    # Keep the replayed state intact. Only dispatched orders can have a native acknowledgement.
    dispatched = SimpleNamespace(
        run_id=state.run_id,
        allocation_id=state.allocation_id,
        managed_orders=tuple(x for x in state.managed_orders if x != suppressed),
    )
    placed = grid | {"orders": [x for x in grid["orders"] if x != row]}
    return _orders(db, ledger, placed, {"orders": orders}, dispatched)


_PEER_FILES = {
    "retained-custody.json": "0477ee0e05e3ef13dc58aba3cab413e52f7a1de3f3329653ba3f4e22f678f76d",
    "opening.json": "4d24cc877215f22fb35ea5fbc46919617f3e5ec39ab7386d69a7da99f359fa2b",
    "status.json": "7d9425982810a25a975a0a56c03a57a38c3c32c43ffecad5a83cc8cc16bf9f49",
    "financial-terminal.json": "7f6d6c34acf71daece043c57eb13aa9ba103eeac7440132f212013e0f1b3d905",
    "campaign.sqlite3": "cf4fba6c3ac54e87aa275894f653548c58b68355deb960cf7f842d38f696d7e3",
    "readiness.json": "6c4e90364d6629c36bde598ecadc5f2330a44138dc93f62b3416fc20f6ee3f0c",
    "readiness.terminal.json": "6c4e90364d6629c36bde598ecadc5f2330a44138dc93f62b3416fc20f6ee3f0c",
}


def verify_peer_retry(evidence: Path, campaign_id: str, owner: str) -> dict:
    """Verify peer fills during a pending ETH handoff, preserving all prior custody."""
    try:
        _pinned_stop(evidence, _PEER_FILES)
        return _verify_cycles(evidence, campaign_id, owner, peer=True)
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("invalid peer retry evidence") from exc


def _peer_cancellations(db, ledger, status, retained):
    btc, eth = ledger["grids"]
    (epoch,) = btc["epoch_ids"]
    (retiring,) = eth["orders"]
    trigger, reconciliation = status["adaptation_history"]
    ((run, source, successor, buys, sells, phase, executions),) = db.execute(
        "SELECT run_id,source,successor,buys,sells,phase,executions FROM testnet_epoch_handoffs"
    )
    lots = retained["inventory_lots"]
    if not (
        btc["symbol"] == "BTCUSDT"
        and eth["symbol"] == "ETHUSDT"
        and run == eth["run_id"]
        and eth["epoch_ids"] == [source]
        and source == trigger["source"]
        and successor == reconciliation["successor"]
        and successor != source
        and trigger["grid_id"] == reconciliation["grid_id"] == eth["grid_id"]
        and trigger["phase"] == "CANCELLING"
        and reconciliation["phase"] == phase == "RECONCILED"
        and json.loads(buys) == trigger["buys"] == [retiring["managed_order_id"]]
        and json.loads(sells) == trigger["sells"] == []
        and executions == 0
        and not db.execute("SELECT 1 FROM testnet_campaign_epoch_rotations").fetchone()
        and not db.execute("SELECT 1 FROM testnet_campaign_reconciliation_holds").fetchone()
        and db.execute("SELECT count(*) FROM testnet_admission_order_owners").fetchone() == (6,)
        and len({lot["lot_id"] for lot in lots}) == 7
        and all(
            lot["stop_latched"] is True and lot["paired_order_state"] == "CANCELLED" for lot in lots
        )
        and not {x["lot_id"] for x in btc["inventory_lots"]}.intersection(x["lot_id"] for x in lots)
        and Fraction(btc["balances"]["USDT"]) == Fraction("45.019316")
        and ledger["source_positions"]["campaign_decision_sequence"] == 6
    ):
        raise ValueError("peer transition or protected lots differ")
    (btc_cancel,) = _settled_cycles(db, ledger, status, btc, 2, epoch)
    return [btc_cancel, _flat_buy(db, ledger, status, eth)]
