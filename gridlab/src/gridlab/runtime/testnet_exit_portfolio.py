"""Recover all stopped paired obligations from one cutoff without dispatch authority."""

from contextlib import closing
from dataclasses import dataclass, replace
from fractions import Fraction
import json
from pathlib import Path
import sqlite3

from gridlab.accounting.allocation import (
    AllocationProjection,
    apply_posting_batch,
    restore_paired_sell_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.isolated import _decode_intent
from gridlab.runtime.testnet_exit_restore import ExitReview, RestoredExit, _check, _preview
from gridlab.runtime.testnet_stopped_exit import _projection, stopped_exits


@dataclass(frozen=True, slots=True)
class RecoveredPairs:
    allocation: AllocationProjection
    exits: tuple[RestoredExit, ...]

    @property
    def order_authority(self) -> bool:
        return False


def recover_stopped_pairs(
    source: Path, reviews: tuple[ExitReview, ...], at: DomainTime
) -> RecoveredPairs:
    """Derive a single reservation projection. Never publish a partial set or change STOP."""
    lots = sorted(stopped_exits(source), key=lambda x: x.pair.obligation_id)
    by_order = {r.cancelled_order: r for r in reviews}
    if (
        len(lots) != len(reviews)
        or len(by_order) != len(lots)
        or by_order.keys() != {lot.sell_venue_order_id for lot in lots}
    ):
        raise ValueError("one review per stopped SELL required")
    first = reviews[0]
    asset = lots[0].pair.base_asset
    limit = first.rules.evidence.max_open_orders
    if (
        first.prior is not None
        or (limit is not None and limit < len(lots))
        or Fraction(first.free_base) < sum(Fraction(x.quantity) for x in lots)
    ):
        raise ValueError("insufficient capacity or unsupported restoration history")
    ledger = json.loads((source / "financial-terminal.json").read_bytes())
    uri = (source / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    exits = []
    with closing(sqlite3.connect(uri, uri=True)) as db:
        state = _projection(db, ledger, ledger["grids"][0])
        original = state.fingerprint
        for lot in lots:
            review = by_order[lot.sell_venue_order_id]
            if (
                review
                != replace(first, cancelled_order=review.cancelled_order, executed=review.executed)
                or lot.projection_fingerprint != original
                or lot.pair.base_asset != asset
            ):
                raise ValueError("inconsistent stopped pair cutoff")
            _check(lot, ledger, review, at)
            ((raw,),) = db.execute(
                "SELECT command_json FROM testnet_admission_outbox WHERE command_id=?",
                (lot.sell_command_id,),
            )
            identity = content_identity("testnet-portfolio-obligation/v1", lot)
            order = content_identity("testnet-restored-order/v1", identity)
            command, preview = _preview(
                source,
                lot,
                _decode_intent(json.loads(raw)),
                review,
                identity,
                order,
                review.observed_at,
            )
            batch = restore_paired_sell_batch(
                allocation=state,
                cancelled_order_id=lot.pair.paired_order_id,
                order_id=order,
                reservation_id=content_identity("testnet-restored-reservation/v1", identity),
                source_event_id=identity,
                event_time=review.observed_at,
            )
            state = apply_posting_batch(state, batch)
            if not state.last_invariants.passed:
                raise ValueError("multi-lot reservation invariant failed")
            exits.append(
                RestoredExit(
                    lot.pair.obligation_id,
                    lot.pair.lot_id,
                    order,
                    lot.quantity,
                    lot.target,
                    state.processing_position,
                    state.fingerprint,
                    command,
                    preview,
                )
            )
    if sum(Fraction(x.quantity) for x in exits) + sum(
        Fraction(x.pair.residual_base_quantity) for x in lots
    ) != Fraction(state.balance(asset)):
        raise ValueError("aggregate custody mismatch")
    return RecoveredPairs(state, tuple(exits))
