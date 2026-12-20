"""Prove a retiring paired exit from the coordinator's durable financial checkpoint."""

import json
from fractions import Fraction
import re

from gridlab.canonical._identity import content_identity
from gridlab.persistence.allocation_journal import _decode_batch


def retiring_checkpoint(connection, owner) -> str | None:
    if not connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_epoch_handoffs'"
    ).fetchone():
        return None
    row = connection.execute(
        """SELECT h.source,h.successor,h.phase,h.sells,h.plan,a.checkpoint,a.report,
                  a.decision,h.evidence
           FROM testnet_epoch_handoffs h LEFT JOIN testnet_epoch_assessments a
           ON a.run_id=h.run_id AND a.source=h.source
           WHERE h.run_id=? ORDER BY h.sequence DESC,a.sequence DESC LIMIT 1""",
        (owner.run_id,),
    ).fetchone()
    if not row:
        return None
    source, successor, phase, sells, plan, checkpoint, raw, decision, evidence = row
    if phase == "ACTIVE" and owner.epoch_id == successor:
        return None
    # A legacy handoff without financial evidence cannot suppress a replacement.
    if not raw:
        return None
    report = json.loads(raw)
    assessed = json.loads(plan)
    expected = assessed["checkpoint"]
    if phase == "ACTIVE":
        # The ACTIVE row carries the fresh activation safety fingerprint. Its
        # checkpoint pointer still identifies the preceding RECONCILED row.
        previous = connection.execute(
            """SELECT checkpoint,decision,report FROM testnet_epoch_assessments
            WHERE run_id=? AND source=? ORDER BY sequence DESC LIMIT 1 OFFSET 1""",
            (owner.run_id, source),
        ).fetchone()
        if not previous or expected != evidence or previous[0] != expected:
            raise ValueError("unverified active handoff")
        if "successor_safety" in assessed and not re.fullmatch(
            r"sha256:[0-9a-f]{64}", str(assessed.pop("activation_safety", ""))
        ):
            raise ValueError("invalid activation safety")
        prior = json.loads(previous[2])
        evaluation = assessed.get("evaluation", {})
        if not (
            json.dumps(assessed, sort_keys=True, allow_nan=False) == previous[1]
            and evaluation.get("active_epoch_id") == source
            and evaluation.get("proposed_epoch_id") == successor
            and prior.pop("source_checkpoint_id", None) == expected
            and content_identity("testnet-offline-source-checkpoint/v1", prior) == expected
            and prior.get("source_positions") == report["source_positions"]
        ):
            raise ValueError("unverified active handoff")
    elif expected != checkpoint:
        raise ValueError("mismatched retirement checkpoint")
    if not (
        decision == plan
        and report.pop("source_checkpoint_id") == checkpoint
        and content_identity("testnet-offline-source-checkpoint/v1", report) == checkpoint
        and report["campaign_id"] == owner.campaign_id
        and report["generation_id"] == owner.generation_id
        and report["account_scope_id"] == owner.account_scope_id
        and report["manifest_id"] == owner.manifest_id
        and owner.managed_order_id in json.loads(sells)
    ):
        raise ValueError("unverified epoch retirement checkpoint")
    (grid,) = (g for g in report["grids"] if g["grid_id"] == owner.grid_id)
    (order,) = (o for o in grid["orders"] if o["managed_order_id"] == owner.managed_order_id)
    if not (
        grid["allocation_id"] == owner.allocation_id
        and grid["run_id"] == owner.run_id
        and grid["symbol"] == owner.symbol
        and source in grid["epoch_ids"]
        and order["side"] == "SELL"
        and order["execution_state"] == "VENUE_ACKNOWLEDGED"
        and order["command_id"] == owner.command_id
        and order["client_order_id"] == owner.client_order_id
        and order["venue_order_id"] == owner.venue_order_id
        and order["epoch_id"] == owner.epoch_id
    ):
        raise ValueError("unverified retiring paired SELL")
    return checkpoint


def suppression_record(connection, projection, order):
    """Expose the exact cause for an unbound virtual BUY without inventing a venue order."""
    (cycle,) = (c for c in projection.completed_cycles if c.replacement_order_id == order.order_id)
    (fill,) = (
        f
        for f in projection.fills
        if f.paired_obligation_id == cycle.pair_obligation_id
        and f.side == "SELL"
        and f.order_state.value == "FILLED"
    )
    batch_id, raw = connection.execute(
        """SELECT batch_id,batch_json FROM testnet_admission_posting_batches
           WHERE allocation_id=? AND source_event_id=?""",
        (projection.allocation_id, fill.fill_id),
    ).fetchone()
    batch = _decode_batch(json.loads(raw))
    if not (
        batch.batch_id == batch_id
        and batch.retiring_epoch_checkpoint
        and batch.fill_evidence
        and batch.fill_evidence.paired_obligation_id == cycle.pair_obligation_id
        and batch.fill_evidence.fill_id == fill.fill_id
        and batch.fill_evidence.order_id == fill.order_id
    ):
        raise ValueError("invalid suppression posting")
    return {
        "checkpoint": batch.retiring_epoch_checkpoint,
        "fill_id": fill.fill_id,
        "cycle_id": cycle.cycle_id,
        "posting_batch_id": batch_id,
    }


def check_suppressed(order, orders, fills, cycles):
    proof = order["retirement"]
    fill = fills[proof["fill_id"]]
    sell = orders[fill["managed_order_id"]]
    pair = sell["paired_obligation"]
    origin = orders[pair["origin_order_id"]]
    cycle = cycles[proof["cycle_id"]]
    if not (
        proof["checkpoint"].startswith("sha256:")
        and len(proof["checkpoint"]) == 71
        and fill["posting_batch_id"] == proof["posting_batch_id"]
        and sell["state"] == "FILLED"
        and sell["side"] == fill["side"] == "SELL"
        and cycle["paired_obligation_id"] == pair["id"]
        and cycle["lot_id"] == pair["lot_id"] == fill["lot_id"]
        and cycle["cycle_id"] == content_identity("completed-grid-cycle/v1", pair["id"])
        and order["managed_order_id"]
        == content_identity("fixed-principal-replacement/v1", pair["id"])
        and order["state"] == order["execution_state"] == "SUPPRESSED"
        and order["side"] == "BUY"
        and order["epoch_id"] == sell["epoch_id"] == cycle["origin_epoch_id"] == origin["epoch_id"]
        and all(
            order[key] is None
            for key in (
                "command_id",
                "client_order_id",
                "venue_order_id",
                "dispatch_state",
                "paired_obligation",
            )
        )
        and not order["reservations"]
        and not Fraction(order["cumulative_base_quantity"])
        and not Fraction(order["cumulative_net_base_quantity"])
        and all(
            order[key] == origin[key]
            for key in ("symbol", "rung_id", "fixed_quote_principal", "requested_base_quantity")
        )
        and not any(f["managed_order_id"] == order["managed_order_id"] for f in fills.values())
    ):
        raise ValueError("invalid retired replacement")
