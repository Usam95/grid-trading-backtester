"""Replay historical account postings and exercise exit reservations without an adapter."""

from contextlib import closing
from datetime import datetime
from fractions import Fraction
import json
from pathlib import Path
import sqlite3
import sys

from gridlab.accounting.allocation import (
    AllocationProjection,
    apply_posting_batch,
    bind_paired_order_batch,
    reservation_release_batch,
    restore_paired_sell_batch,
)
from gridlab.accounting.order_reservations import build_order_reservation_batch
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.allocation_journal import _decode_batch, _decode_projection
from tools.audit_testnet_custody import audit, require


def rebuild(db, row):
    ((raw, digest),) = db.execute(
        "SELECT projection_json, fingerprint FROM testnet_admission_allocations WHERE allocation_id=? AND run_id=?",
        (row["allocation"], row["run"]),
    )
    state = AllocationProjection.initial(row["run"], row["allocation"])
    entries = db.execute(
        """SELECT batch_json,batch_id,projection_fingerprint,processing_position,
                          source_event_id FROM testnet_admission_posting_batches
                          WHERE allocation_id=? ORDER BY processing_position""",
        (row["allocation"],),
    )
    for payload, identity, fingerprint, position, source in entries:
        batch = _decode_batch(json.loads(payload))
        state = apply_posting_batch(state, batch)
        require(
            batch.batch_id == identity
            and batch.source_event_id == source
            and batch.processing_position == position
            and state.last_invariants.passed
            and state.fingerprint == fingerprint,
            "posting replay differs",
        )
    require(
        state == _decode_projection(json.loads(raw)) and state.fingerprint == digest,
        "projection replay differs",
    )
    return state


def reserve(state, row, at):
    (pair,) = (
        p for p in state.pair_obligations if p.obligation_id == row["obligation"]
    )
    qty = pair.paired_base_quantity - pair.cumulative_sold_base_quantity
    require(
        qty > 0
        and pair.lot_id == row["lot"]
        and pair.origin_epoch_id == row["epoch"]
        and Fraction(qty) + Fraction(pair.residual_base_quantity)
        == Fraction(row["quantity"]),
        "pair economics differ",
    )
    order = state.managed_order(pair.paired_order_id)
    require(
        Fraction(order.paired_price) == Fraction(row["paired_target"]), "target differs"
    )
    event = content_identity("testnet-offline-rehearsal/v1", row)
    successor = content_identity("rehearsal-order/v1", event)
    reservation = content_identity("rehearsal-reservation/v1", event)
    if row["sell"]:
        batch = restore_paired_sell_batch(
            allocation=state,
            cancelled_order_id=order.order_id,
            order_id=successor,
            reservation_id=reservation,
            source_event_id=event,
            event_time=at,
        )
    else:
        state = apply_posting_batch(
            state,
            bind_paired_order_batch(
                run_id=state.run_id,
                allocation_id=state.allocation_id,
                grid_plan_epoch_id=pair.origin_epoch_id,
                source_event_id=event,
                event_time=at,
                processing_position=state.processing_position + 1,
                obligation_id=pair.obligation_id,
                accepted_order_id=successor,
            ),
        )
        batch = build_order_reservation_batch(
            run_id=state.run_id,
            allocation_id=state.allocation_id,
            epoch_id=pair.origin_epoch_id,
            source_event_id=reservation,
            event_time=at,
            processing_position=state.processing_position + 1,
            order_id=successor,
            reservation_id=reservation,
            side="SELL",
            base_asset=pair.base_asset,
            quote_asset=pair.quote_asset,
            requested_base_quantity=ExactDecimal.parse(
                format(qty, "f"), kind="native_asset_quantity"
            ),
            fixed_quote_principal=ExactDecimal.parse(
                format(pair.fixed_quote_principal, "f"), kind="native_asset_quantity"
            ),
            fee_asset=pair.quote_asset,
            fee_rate=ExactDecimal.parse("0", kind="rate"),
            lot_id=pair.lot_id,
            origin_epoch_id=pair.origin_epoch_id,
        )
    active = apply_posting_batch(state, batch)
    require(
        active.last_invariants.passed
        and active.reservation(reservation).quantity == qty
        and active.managed_order(successor).lot_id == pair.lot_id,
        "reservation mismatch",
    )
    return active, successor


def rehearse(root):
    history = audit(root)
    results = []
    for row in history["protected"]:
        directory = root / row["campaign"]
        at = DomainTime(
            datetime.fromisoformat(
                json.loads((directory / "financial-terminal.json").read_bytes())[
                    "cutoff"
                ]
            )
        )
        uri = (
            directory / "campaign.sqlite3"
        ).resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            state = rebuild(db, row)
        active, order = reserve(state, row, at)
        released = apply_posting_batch(
            active,
            reservation_release_batch(
                allocation=active,
                order_id=order,
                source_event_id=content_identity("rehearsal-release/v1", order),
                event_time=at,
            ),
        )
        require(
            released.last_invariants.passed
            and released.lots == state.lots
            and released.fills == state.fills
            and released.completed_cycles == state.completed_cycles
            and not any(r.quantity for r in released.reservations)
            and all(
                released.balance(asset) == state.balance(asset) == active.balance(asset)
                for asset in (row["asset"], "USDT")
            ),
            "non-conserving release",
        )
        results.append(
            dict(
                campaign=row["campaign"],
                lot=row["lot"],
                prior=state.fingerprint,
                kind="cancelled" if row["sell"] else "internal",
                reserved=active.fingerprint,
                released=released.fingerprint,
            )
        )
    return dict(
        order_authority=False,
        scope="offline reservation and release only",
        lots=results,
    )


if __name__ == "__main__":
    print(json.dumps(rehearse(Path(sys.argv[1])), indent=2, sort_keys=True))
