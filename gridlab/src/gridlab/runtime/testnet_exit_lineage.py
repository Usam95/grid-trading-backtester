"""Carry unfilled, authenticated STOPs through subsequent exit-only reviews."""

from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import sqlite3

from gridlab.accounting.allocation import apply_posting_batch
from gridlab.canonical._identity import content_identity
from gridlab.persistence.allocation_journal import _decode_batch
from gridlab.runtime.isolated import _decode_intent
from gridlab.runtime.testnet import managed_client_order_id


@dataclass(frozen=True, slots=True)
class ReleasedExit:
    placement: str
    native: str
    client: str
    reported_client: str
    order: str
    reserved: str
    released: str
    fingerprint: str
    campaign: str
    generation: str
    parent: "ReleasedExit | None" = None

    def replay(self, state, lot):
        reserve = _decode_batch(json.loads(self.reserved))
        release = _decode_batch(json.loads(self.released))
        if self.parent:
            state = self.parent.replay(state, lot)
        if reserve.source_event_id != source_identity(lot, self.parent):
            raise ValueError("foreign restored reservation")
        state = apply_posting_batch(apply_posting_batch(state, reserve), release)
        order = state.managed_order(self.order)
        (pair,) = [p for p in state.pair_obligations if p.obligation_id == lot.pair.obligation_id]
        if not (
            state.last_invariants.passed
            and state.fingerprint == self.fingerprint
            and order.state.value == "CANCELLED"
            and not order.cumulative_base_quantity
            and pair.paired_order_id == self.order
            and pair.lot_id == lot.pair.lot_id
            and pair.cumulative_sold_base_quantity == lot.pair.cumulative_sold_base_quantity
        ):
            raise ValueError("unverified successor custody")
        return state


def source_identity(lot, prior):
    if prior is None:
        return content_identity("testnet-restored-pair/v1", lot)
    return content_identity("testnet-reconciled-stop-successor/v1", (lot, prior))


def journal_path(marker: Path, prior, lot):
    # Preserve the first supervised campaign's immutable journal locations.
    # New campaigns own a separate journal for each lot and restoration leg.
    if lot.campaign_id != "9c49bd22f3634bbc9317245613705611":
        digest = content_identity("exit-lot-leg/v1", (lot.campaign_id, lot.pair.lot_id, prior))
        return marker.with_suffix("." + digest[7:] + ".restoration.sqlite3")
    if prior is None:
        return marker.with_suffix(".restoration.sqlite3")
    return marker.with_suffix(
        "." + content_identity("exit-chain/v1", prior)[7:] + ".restoration.sqlite3"
    )


def origin_marker(previous):
    while previous.get("stage") == "RESTORED_EXIT":
        if previous.get("active") is not False:
            raise ValueError("predecessor still active")
        previous = previous["predecessor"]
    return previous


def previous_exit(marker: Path, previous, lot):
    chain = []
    while previous.get("stage") == "RESTORED_EXIT":
        chain.append(previous)
        previous = previous["predecessor"]
    if not chain:
        return None
    if not (
        previous.get("campaign_id") == lot.campaign_id
        and previous.get("qualified") is True
        and previous.get("readiness_passed") is True
        and previous.get("active") is False
    ):
        raise ValueError("unverified exit predecessor")
    prior = None
    seen = {lot.sell_venue_order_id, lot.buy_venue_order_id}
    campaigns = {lot.campaign_id}
    for step in reversed(chain):
        prior = _read_exit(marker, step, lot, prior)
        if prior.native in seen or prior.campaign in campaigns:
            raise ValueError("repeated restoration history")
        seen.add(prior.native)
        campaigns.add(prior.campaign)
    return prior


def _read_exit(marker, previous, lot, parent):
    if not (
        previous.get("active") is False
        and previous.get("qualified") is False
        and previous.get("status") == "CANCELED"
        and Decimal(previous["remaining"]) == lot.quantity
        and previous["obligation"] == lot.pair.obligation_id
        and previous["predecessor"]["campaign_id"]
        == (parent.campaign if parent else lot.campaign_id)
    ):
        raise ValueError("predecessor exit lacks terminal zero-fill proof")
    key = previous["command_id"]
    native = previous["venue_order_id"]
    with closing(
        sqlite3.connect(journal_path(marker, parent, lot).resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        ((reserved, raw),) = db.execute(
            """SELECT e.batch,o.command_json FROM testnet_restored_exits e
            JOIN testnet_exit_transmissions t ON t.source=e.source
            JOIN testnet_admission_outbox o ON t.command=o.command_id
            JOIN testnet_campaign_dispatch_facts f ON f.command_id=t.command
            JOIN testnet_exit_stops s ON s.placement=f.command_id
            WHERE e.source=? AND e.obligation=? AND t.command=? AND t.authorization=? AND o.status='DISPATCHED'
            AND e.generation=f.account_generation_id AND e.campaign=f.campaign_id
            AND e.generation=? AND e.campaign=? AND f.state='ACKNOWLEDGED'
            AND t.venue=? AND f.venue_order_id=t.venue AND s.venue=t.venue""",
            (
                source_identity(lot, parent),
                lot.pair.obligation_id,
                key,
                previous["authorization_id"],
                previous["generation_id"],
                previous["campaign_id"],
                native,
            ),
        )
        (row,) = db.execute("SELECT * FROM testnet_exit_settlements WHERE command=?", (key,))
        receipts = db.execute(
            "SELECT digest,evidence FROM testnet_exit_receipts WHERE command=?", (key,)
        ).fetchall()
        if db.execute(
            "SELECT 1 FROM testnet_exit_trade_owners WHERE obligation=?", (lot.pair.obligation_id,)
        ).fetchone():
            raise ValueError("prior restored SELL has executions")
    cmd = _decode_intent(json.loads(raw))
    client = managed_client_order_id(cmd)
    if not (
        cmd.command_id == key
        and cmd.side == "SELL"
        and cmd.price.decimal == lot.target
        and cmd.quantity.decimal == lot.quantity
        and row[:5] == (lot.pair.obligation_id, key, lot.symbol, native, "CANCELED")
        and row[5] == previous["cutoff"]
        and row[7] == previous["projection"]
        and row[8] == content_identity("testnet-exit-settlement/v1", row[:8])
    ):
        raise ValueError("prior exit ledger mismatch")
    (release,) = json.loads(row[6])
    matches = []
    for digest, raw in receipts:
        evidence = json.loads(raw)
        if (
            digest != content_identity("testnet-restored-receipts/v1", evidence)
            or evidence["unexpected_fee"] is not False
        ):
            raise ValueError("inconsistent receipt evidence")
        if (
            evidence["status"] == "CANCELED"
            and evidence["projection"] == row[7]
            and evidence["observed"] == row[5]
        ):
            if not (
                evidence["client"] == client
                and evidence["venue"] == native
                and evidence["command"] == key
                and evidence["campaign"] == previous["campaign_id"]
                and evidence["generation"] == previous["generation_id"]
                and len(evidence["receipts"]) == 4
                and [r["path"] for r in evidence["receipts"]]
                == ["/api/v3/order", "/api/v3/myTrades", "/api/v3/openOrders", "/api/v3/account"]
                and all(
                    r["signed"] is True
                    and r["status_code"] == 200
                    and r["method"] == "GET"
                    and len(r["sha256"]) == 64
                    for r in evidence["receipts"]
                )
            ):
                raise ValueError("incomplete terminal exit receipts")
            matches.append(evidence["reported_client"])
    (reported,) = matches
    return ReleasedExit(
        key,
        native,
        client,
        reported,
        cmd.managed_order_id,
        reserved,
        json.dumps(release, sort_keys=True),
        row[7],
        previous["campaign_id"],
        previous["generation_id"],
        parent,
    )
