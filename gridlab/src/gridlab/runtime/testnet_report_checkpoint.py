"""Read-only, single-snapshot extraction for offline Testnet reports."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    ManagedOrderState,
    ValuationObservation,
    apply_posting_batch,
    current_grid_equity,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.persistence.allocation_journal import _decode_batch, _decode_projection
from gridlab.runtime.testnet_account_store import testnet_account_scope_id
from gridlab.runtime.testnet_campaign_settlement import _decode_execution
from gridlab.runtime.testnet_epoch_retirement import suppression_record
from gridlab.runtime.testnet_profiles import TestnetAccountManifest


_MAX_GRID_HISTORY_ITEMS = 100
_MAX_ADMISSION_DECISIONS = 256
_MAX_REPORT_PAYLOAD_BYTES = 4 * 1024 * 1024
_OWNED_ACCOUNTS = frozenset(
    {Account.AVAILABLE, Account.INVENTORY, Account.RESERVED, Account.RETAINED}
)
_OPEN_ORDER_STATES = frozenset(
    {
        ManagedOrderState.ACTIVE,
        ManagedOrderState.PARTIALLY_FILLED,
        ManagedOrderState.CANCELLATION_PENDING,
        ManagedOrderState.OUTCOME_UNKNOWN,
    }
)


def _time(value: str) -> DomainTime:
    return DomainTime(datetime.fromisoformat(value.replace("Z", "+00:00")))


def _decimal(value: Decimal) -> str:
    return format(value, "f")


def _fraction_string(value: Fraction) -> str:
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        twos += 1
        denominator //= 2
    while denominator % 5 == 0:
        fives += 1
        denominator //= 5
    if denominator != 1:
        raise ValueError("native quantity is not a finite decimal")
    scale = max(twos, fives)
    scaled = value.numerator * (2 ** (scale - twos)) * (5 ** (scale - fives))
    sign = "-" if scaled < 0 else ""
    digits = str(abs(scaled)).rjust(scale + 1, "0")
    return sign + digits if scale == 0 else sign + digits[:-scale] + "." + digits[-scale:]


def _read_manifest(connection: sqlite3.Connection, campaign_id: str, generation_id: str):
    row = connection.execute(
        """SELECT campaign.generation_id, campaign.manifest_id, manifest.payload_json,
                  account.logical_account_id
           FROM testnet_campaigns AS campaign
           JOIN testnet_manifest_snapshots AS manifest USING (manifest_id)
           JOIN testnet_account_metadata AS account ON account.singleton=1
           WHERE campaign.campaign_id=?""",
        (campaign_id,),
    ).fetchone()
    if row is None:
        raise ValueError("campaign has no pinned account manifest")
    pinned_generation, manifest_id, payload, logical_account_id = row
    if pinned_generation != generation_id:
        raise ValueError("generation differs from pinned campaign")
    manifest = TestnetAccountManifest.from_payload(json.loads(payload))
    if manifest.manifest_id != manifest_id or manifest.logical_account_id != logical_account_id:
        raise ValueError("pinned manifest content or account identity diverged")
    canonical = json.dumps(manifest.to_payload(), separators=(",", ":"), sort_keys=True)
    if payload != canonical:
        raise ValueError("pinned manifest payload is not canonical JSON")
    return manifest


@dataclass(frozen=True, slots=True)
class TestnetReportCheckpoint:
    """Sanitized JSON-ready facts observed from one committed SQLite snapshot."""

    payload: dict[str, Any]

    def to_payload(self) -> dict[str, Any]:
        # Return a detached JSON-compatible value so callers cannot mutate the stored snapshot.
        return json.loads(json.dumps(self.payload, sort_keys=True, separators=(",", ":")))


@dataclass(frozen=True, slots=True)
class TestnetReportMark:
    observation: ValuationObservation
    observed_at: DomainTime
    received_at: DomainTime
    source_identity: str

    __test__ = False

    def __post_init__(self) -> None:
        if self.observed_at.value > self.received_at.value or not self.source_identity:
            raise ValueError("report mark requires ordered observation times and source identity")

    def to_payload(self) -> dict[str, Any]:
        return {
            "native_asset": self.observation.native_asset,
            "quote_asset": self.observation.quote_asset,
            "current_rate": _decimal(self.observation.current_rate.decimal),
            "conservative_liquidation_rate": _decimal(
                self.observation.conservative_liquidation_rate.decimal
            ),
            "observed_at": self.observed_at.identity_payload(),
            "received_at": self.received_at.identity_payload(),
            "source_identity": self.source_identity,
        }


def _inventory_lots(projection: AllocationProjection, orders, stop_state, reactions, posting_refs):
    """Keep lots with inventory first, even when the order history is truncated."""
    pairs = {item.lot_id: item for item in projection.pair_obligations}
    cycles = {item.lot_id: item.cycle_id for item in projection.completed_cycles}
    # Projection tuples are sorted by hash. Ledger positions order even tied timestamps.
    buys = {fill.fill_id: fill.lot_id for fill in projection.fills if fill.side == "BUY"}
    latest = {}
    for _, _, source_id, _, _ in posting_refs:
        if source_id in buys:
            latest[buys.pop(source_id)] = source_id
    if buys:
        raise ValueError("BUY fill has no ledger posting in this allocation")
    lots = sorted(
        projection.lots,
        key=lambda lot: (
            not (lot.inventory_quantity or lot.retained_quantity),
            lot.lot_id,
        ),
    )
    rows = []
    for lot in lots[:_MAX_GRID_HISTORY_ITEMS]:
        pair = pairs.get(lot.lot_id)
        paired_order = orders.get(pair.paired_order_id) if pair else None
        fill_id = latest.get(lot.lot_id)
        reaction = reactions.get(fill_id, {})
        rows.append(
            {
                "lot_id": lot.lot_id,
                "asset": lot.native_asset,
                "origin_epoch_id": lot.origin_epoch_id,
                "inventory": _decimal(lot.inventory_quantity),
                "retained": _decimal(lot.retained_quantity),
                "latest_buy_fill_id": fill_id,
                "cycle_id": cycles.get(lot.lot_id),
                "paired_order_id": pair.paired_order_id if pair else None,
                "paired_order_state": paired_order.state.value if paired_order else None,
                "reaction_state": reaction.get("state"),
                "reaction_reason": reaction.get("reason"),
                "last_deferral": reaction.get("last_deferral"),
                "stop_latched": None if stop_state == "UNKNOWN" else stop_state == "STOPPED",
            }
        )
    return rows


def read_testnet_report_checkpoint(
    database_path: str | Path,
    *,
    observation: Any,
    cutoff: DomainTime,
    source_revision: str,
    source_coverage_complete: bool,
    market_marks: tuple[TestnetReportMark, ...] = (),
    opening_market_marks: tuple[TestnetReportMark, ...] = (),
    fee_conversion_marks: dict[str, TestnetReportMark] | None = None,
    maximum_mark_age: timedelta = timedelta(minutes=2),
    fill_reactions: dict[str, dict[str, object]] | None = None,
) -> TestnetReportCheckpoint:
    """Read the campaign, all projections and source observations in one read-only transaction."""
    from gridlab.runtime.contracts import TestnetAccountState

    if (
        type(observation) is not TestnetAccountState
        or observation.observation_kind != "account_snapshot"
    ):
        raise TypeError("report checkpoint requires a typed account snapshot")
    if not isinstance(cutoff, DomainTime):
        raise TypeError("report checkpoint cutoff must be DomainTime")
    if not isinstance(source_revision, str) or not source_revision.strip():
        raise ValueError("source revision is required")
    if type(source_coverage_complete) is not bool:
        raise TypeError("source coverage completeness must be boolean")
    if maximum_mark_age <= timedelta(0):
        raise ValueError("maximum report mark age must be positive")
    if observation.received_time.value > cutoff.value:
        raise ValueError("account snapshot was received after checkpoint cutoff")
    if observation.exchange_update_time.value > observation.received_time.value:
        raise ValueError("account snapshot exchange time is after receipt")

    path = Path(database_path).resolve()
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        metadata = connection.execute(
            "SELECT campaign_id,generation_id,account_scope_id,manifest_id,initialized_at "
            "FROM testnet_admission_metadata WHERE singleton=1"
        ).fetchone()
        if metadata is None:
            raise ValueError("campaign admission store is not initialized")
        campaign_id, generation_id, account_scope_id, manifest_id, initialized_at = metadata
        if (observation.account_scope_id, observation.generation_id) != (
            account_scope_id,
            generation_id,
        ):
            raise ValueError("account observation identity differs from campaign")
        manifest = _read_manifest(connection, campaign_id, generation_id)
        if (
            manifest.manifest_id != manifest_id
            or testnet_account_scope_id(manifest) != account_scope_id
        ):
            raise ValueError("campaign metadata differs from pinned account manifest")
        current_marks = {}
        mark_evidence: list[dict[str, Any]] = []
        for mark in market_marks:
            asset = mark.observation.native_asset
            if asset in current_marks or any(
                item["native_asset"] == asset for item in mark_evidence
            ):
                raise ValueError("report market marks must be unique per native asset")
            fresh = (
                mark.received_at.value <= cutoff.value
                and cutoff.value - mark.observed_at.value <= maximum_mark_age
            )
            if mark.observation.quote_asset != manifest.quote_asset:
                raise ValueError("report market mark quote asset differs from the campaign")
            mark_evidence.append({**mark.to_payload(), "fresh": fresh})
            if fresh:
                current_marks[asset] = mark.observation
        initial_marks = {}
        initial_mark_evidence: list[dict[str, Any]] = []
        opened_at = _time(initialized_at).value
        for mark in opening_market_marks:
            asset = mark.observation.native_asset
            if mark.observation.quote_asset != manifest.quote_asset:
                raise ValueError("opening market mark quote asset differs from the campaign")
            if any(item["native_asset"] == asset for item in initial_mark_evidence):
                raise ValueError("opening report marks must be unique per native asset")
            fresh = (
                mark.observed_at.value <= opened_at
                and opened_at - mark.observed_at.value <= maximum_mark_age
                and mark.received_at.value <= cutoff.value
            )
            initial_mark_evidence.append({**mark.to_payload(), "fresh": fresh})
            if fresh:
                initial_marks[asset] = mark.observation
        campaign_digest = content_identity(
            "testnet-campaign-registration/v1",
            {
                "campaign_id": campaign_id,
                "generation_id": generation_id,
                "account_scope_id": account_scope_id,
                "manifest_id": manifest_id,
            },
        )

        latest = _time(initialized_at).value
        for (recorded,) in connection.execute(
            "SELECT recorded_at FROM testnet_campaign_executions"
        ):
            latest = max(latest, _time(recorded).value)
        for (raw,) in connection.execute(
            "SELECT batch_json FROM testnet_admission_posting_batches"
        ):
            batch = json.loads(raw)
            latest = max(latest, _time(batch["event_time"]).value)
        if latest > cutoff.value:
            raise ValueError("checkpoint cutoff predates a committed ledger effect")

        profiles = {profile.grid_id: profile for profile in manifest.grids}
        grid_records: list[dict[str, Any]] = []
        totals: dict[str, Fraction] = {}
        posting_refs: list[dict[str, Any]] = []
        fees: dict[str, Fraction] = {}
        executions: list[dict[str, Any]] = []
        source_positions: dict[str, int] = {}
        unsettled: dict[str, Fraction] = {}
        execution_postings = {
            identity: posting_id
            for identity, posting_id in connection.execute(
                "SELECT execution_identity,posting_batch_id FROM testnet_campaign_executions "
                "WHERE status='APPLIED' AND posting_batch_id IS NOT NULL"
            )
        }
        dispatch = {}
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_campaign_dispatch_facts'"
        ).fetchone():
            dispatch = dict(
                connection.execute("SELECT command_id,state FROM testnet_campaign_dispatch_facts")
            )
        stop_table_available = (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_campaign_stops'"
            ).fetchone()
            is not None
        )
        account_stop = None
        grid_stops: dict[str, str] = {}
        if stop_table_available:
            stop_rows = connection.execute(
                "SELECT scope,grid_id,requested_at FROM testnet_campaign_stops ORDER BY scope"
            ).fetchall()
            account_stop = next((row[2] for row in stop_rows if row[0] == "account"), None)
            grid_stops = {row[1]: row[2] for row in stop_rows if row[1] is not None}
        for grid_id, allocation_id, run_id, raw, fingerprint in connection.execute(
            "SELECT grid_id,allocation_id,run_id,projection_json,fingerprint "
            "FROM testnet_admission_allocations ORDER BY grid_id"
        ):
            profile = profiles.get(grid_id)
            if profile is None:
                raise ValueError("stored grid is outside the pinned manifest")
            projection = _decode_projection(json.loads(raw))
            if (
                projection.fingerprint != fingerprint
                or projection.run_id != run_id
                or projection.allocation_id != allocation_id
            ):
                raise ValueError("allocation projection identity or fingerprint diverged")
            equity = current_grid_equity(
                projection,
                quote_asset=manifest.quote_asset,
                observations=current_marks.values(),
            )
            funding = connection.execute(
                "SELECT batch_json FROM testnet_admission_posting_batches "
                "WHERE allocation_id=? AND processing_position=1",
                (allocation_id,),
            ).fetchone()
            if funding is None:
                raise ValueError("report grid has no opening allocation posting")
            initial = apply_posting_batch(
                AllocationProjection.initial(run_id, allocation_id),
                _decode_batch(json.loads(funding[0])),
            )
            opening_equity = current_grid_equity(
                initial,
                quote_asset=manifest.quote_asset,
                observations=initial_marks.values(),
            )
            equity_change = (
                None
                if equity.amount is None or opening_equity.amount is None
                else _fraction_string(Fraction(equity.amount) - Fraction(opening_equity.amount))
            )
            balances = {
                asset: _decimal(projection.balance(asset))
                for asset in sorted({item.native_asset for item in projection.balances})
                if projection.balance(asset) != 0
            }
            for asset, quantity in balances.items():
                totals[asset] = totals.get(asset, Fraction(0)) + Fraction(projection.balance(asset))
            account_balances: dict[tuple[str, Account], Fraction] = {}
            for entry in projection.balances:
                account_balances[(entry.native_asset, entry.account)] = account_balances.get(
                    (entry.native_asset, entry.account), Fraction(0)
                ) + Fraction(entry.quantity)
            balance_breakdown = {}
            for asset in sorted({item.native_asset for item in projection.balances}):
                by_account = {
                    account: account_balances.get((asset, account), Fraction(0))
                    for account in _OWNED_ACCOUNTS
                }
                balance_breakdown[asset] = {
                    "available": _fraction_string(by_account[Account.AVAILABLE]),
                    "reserved": _fraction_string(by_account[Account.RESERVED]),
                    "inventory": _fraction_string(by_account[Account.INVENTORY]),
                    "retained": _fraction_string(by_account[Account.RETAINED]),
                    "owned": _fraction_string(sum(by_account.values(), Fraction(0))),
                }
            owner_rows = connection.execute(
                "SELECT managed_order_id,client_order_id,venue_order_id,symbol,epoch_id,command_id "
                "FROM testnet_admission_order_owners WHERE allocation_id=? ORDER BY managed_order_id",
                (allocation_id,),
            ).fetchall()
            order_owners = {row[0]: row[1:] for row in owner_rows}
            reservations_by_order: dict[str, list[Any]] = {}
            for reservation in projection.reservations:
                reservations_by_order.setdefault(reservation.order_id, []).append(reservation)
            ordered_orders = sorted(
                projection.managed_orders,
                key=lambda order: (order.state not in _OPEN_ORDER_STATES, order.order_id),
            )
            orders = []
            pairs = {pair.paired_order_id: pair for pair in projection.pair_obligations}
            origins = {order.order_id: order for order in projection.managed_orders}
            origin_fills = {}
            for fill in projection.fills:
                if fill.side == "BUY" and fill.order_state == ManagedOrderState.FILLED:
                    origin_fills[fill.order_id] = fill.fill_id
            for order in ordered_orders[:_MAX_GRID_HISTORY_ITEMS]:
                pair = pairs.get(order.order_id)
                owner = order_owners.get(order.order_id)
                dispatch_state = None if owner is None else dispatch.get(owner[4])
                if order.state in (
                    ManagedOrderState.OUTCOME_UNKNOWN,
                    ManagedOrderState.CANCELLATION_PENDING,
                ):
                    execution_state = order.state.value
                elif order.state not in _OPEN_ORDER_STATES:
                    execution_state = order.state.value
                elif owner is None:
                    execution_state = "INTERNAL_OBLIGATION"
                elif owner[1] is not None:
                    execution_state = "VENUE_ACKNOWLEDGED"
                else:
                    execution_state = dispatch_state or "AWAITING_DISPATCH"
                orders.append(
                    {
                        **(
                            {"retirement": suppression_record(connection, projection, order)}
                            if order.state is ManagedOrderState.SUPPRESSED
                            else {}
                        ),
                        "paired_obligation": None
                        if pair is None
                        else {
                            "id": pair.obligation_id,
                            "lot_id": pair.lot_id,
                            "origin_order_id": pair.origin_order_id,
                            "origin_fill_id": origin_fills.get(pair.origin_order_id),
                            "acquired_base": _decimal(
                                origins[pair.origin_order_id].cumulative_base_quantity
                            ),
                            "intended_price": _decimal(order.paired_price),
                            "age_seconds": None,
                            "net_base": _decimal(pair.cumulative_net_base_quantity),
                            "paired_base": _decimal(pair.paired_base_quantity),
                            "residual_base": _decimal(pair.residual_base_quantity),
                            "sold_base": _decimal(pair.cumulative_sold_base_quantity),
                        },
                        "execution_state": execution_state,
                        "dispatch_state": dispatch_state,
                        "command_id": None if owner is None else owner[4],
                        "managed_order_id": order.order_id,
                        "client_order_id": None if owner is None else owner[0],
                        "venue_order_id": None if owner is None else owner[1],
                        "symbol": profile.symbol if owner is None else owner[2],
                        "epoch_id": order.grid_plan_epoch_id,
                        "rung_id": order.rung_id,
                        "side": order.side,
                        "state": order.state.value,
                        "requested_base_quantity": _decimal(order.requested_base_quantity),
                        "cumulative_base_quantity": _decimal(order.cumulative_base_quantity),
                        "cumulative_net_base_quantity": _decimal(
                            order.cumulative_net_base_quantity
                        ),
                        "fixed_quote_principal": _decimal(order.fixed_quote_principal),
                        "reservations": [
                            {
                                "asset": item.native_asset,
                                "quantity": _decimal(item.quantity),
                                "state": item.state.value,
                            }
                            for item in reservations_by_order.get(order.order_id, ())
                        ],
                    }
                )
            fill_contexts = {
                fill_id: position for fill_id, position, _, _ in projection.fill_event_contexts
            }
            ordered_fills = sorted(
                projection.fills,
                key=lambda fill: (fill_contexts.get(fill.fill_id, -1), fill.fill_id),
            )
            fills = [
                {
                    "fill_id": fill.fill_id,
                    "posting_batch_id": execution_postings.get(fill.fill_id),
                    "managed_order_id": fill.order_id,
                    "epoch_id": fill.grid_plan_epoch_id,
                    "side": fill.side,
                    "base_asset": fill.base_asset,
                    "base_quantity": _decimal(fill.base_quantity),
                    "quote_asset": fill.quote_asset,
                    "quote_quantity": _decimal(fill.quote_quantity),
                    "fee_asset": fill.fee_asset,
                    "fee_quantity": _decimal(fill.fee_quantity),
                    "lot_id": fill.lot_id,
                }
                for fill in ordered_fills[-_MAX_GRID_HISTORY_ITEMS:]
            ]
            if any(fill["posting_batch_id"] is None for fill in fills):
                raise ValueError("canonical fill is missing its durable posting batch reference")
            cycle_records = sorted(projection.completed_cycles, key=lambda cycle: cycle.cycle_id)
            completed_cycles = [
                {
                    "cycle_id": cycle.cycle_id,
                    "paired_obligation_id": cycle.pair_obligation_id,
                    "origin_epoch_id": cycle.origin_epoch_id,
                    "lot_id": cycle.lot_id,
                    "acquisition_quote_quantity": _decimal(cycle.acquisition_quote_quantity),
                    "proceeds_quote_quantity": _decimal(cycle.proceeds_quote_quantity),
                    "realized_quote_result": _decimal(cycle.realized_quote_result),
                    "attributable_fees": [
                        {"asset": asset, "quantity": _decimal(amount)}
                        for asset, amount in cycle.attributable_fees
                    ],
                }
                for cycle in cycle_records[-_MAX_GRID_HISTORY_ITEMS:]
            ]
            grid_stop_time = grid_stops.get(grid_id)
            if not stop_table_available:
                stop_state = {"status": "UNKNOWN", "scope": None, "requested_at": None}
            elif account_stop is not None:
                stop_state = {"status": "STOPPED", "scope": "account", "requested_at": account_stop}
            elif grid_stop_time is not None:
                stop_state = {"status": "STOPPED", "scope": "grid", "requested_at": grid_stop_time}
            else:
                stop_state = {"status": "RUNNING", "scope": None, "requested_at": None}
            grid_fees: dict[str, Fraction] = {}
            for fill in projection.fills:
                grid_fees[fill.fee_asset] = grid_fees.get(fill.fee_asset, Fraction(0)) + Fraction(
                    fill.fee_quantity
                )
            epochs = sorted(
                {fill.grid_plan_epoch_id for fill in projection.fills}
                | {
                    order.grid_plan_epoch_id
                    for order in projection.managed_orders
                    if order.grid_plan_epoch_id
                }
            )
            position = connection.execute(
                "SELECT COALESCE(MAX(processing_position),0) FROM testnet_admission_posting_batches WHERE allocation_id=?",
                (allocation_id,),
            ).fetchone()[0]
            source_positions[allocation_id] = int(position)
            refs = connection.execute(
                "SELECT processing_position,batch_id,source_event_id,schema_version,projection_fingerprint "
                "FROM testnet_admission_posting_batches WHERE allocation_id=? ORDER BY processing_position",
                (allocation_id,),
            ).fetchall()
            retired = {
                item["retirement"]["posting_batch_id"]: item["retirement"]["checkpoint"]
                for item in orders
                if "retirement" in item
            }
            posting_refs.extend(
                {
                    **({"retiring_epoch_checkpoint": retired[row[1]]} if row[1] in retired else {}),
                    "allocation_id": allocation_id,
                    "processing_position": row[0],
                    "batch_id": row[1],
                    "source_event_id": row[2],
                    "schema_version": row[3],
                    "projection_fingerprint": row[4],
                }
                for row in refs
            )
            grid_records.append(
                {
                    "inventory_lots": _inventory_lots(
                        projection, origins, stop_state["status"], fill_reactions or {}, refs
                    ),
                    "grid_id": grid_id,
                    "symbol": profile.symbol,
                    "effective_profile_id": profile.effective_profile_id,
                    "profile": profile.to_payload(),
                    "allocation_id": allocation_id,
                    "run_id": run_id,
                    "epoch_ids": epochs,
                    "projection_fingerprint": projection.fingerprint,
                    "processing_position": int(position),
                    "balances": balances,
                    "balance_breakdown": balance_breakdown,
                    "fees_by_asset": {
                        asset: _fraction_string(amount)
                        for asset, amount in sorted(grid_fees.items())
                    },
                    "orders": orders,
                    "fills": fills,
                    "completed_cycles": completed_cycles,
                    "stop_state": stop_state,
                    "placement_eligibility": {
                        "status": "NOT_EVALUATED",
                        "reason_code": "report_does_not_authorize_placement",
                    },
                    "history_limits": {
                        "max_items_per_section": _MAX_GRID_HISTORY_ITEMS,
                        "inventory_lots_total": len(projection.lots),
                        "inventory_lots_truncated": len(projection.lots) > _MAX_GRID_HISTORY_ITEMS,
                        "orders_total": len(projection.managed_orders),
                        "orders_truncated": len(projection.managed_orders) > len(orders),
                        "fills_total": len(projection.fills),
                        "fills_truncated": len(projection.fills) > len(fills),
                        "completed_cycles_total": len(projection.completed_cycles),
                        "completed_cycles_truncated": len(projection.completed_cycles)
                        > len(completed_cycles),
                    },
                    "current_equity_quote": _decimal(equity.amount)
                    if equity.amount is not None
                    else None,
                    "opening_equity_quote": _decimal(opening_equity.amount)
                    if opening_equity.amount is not None
                    else None,
                    "equity_change_net_of_flows_quote": equity_change,
                    "unvalued_assets": list(equity.unavailable_assets),
                }
            )
            for fill in projection.fills:
                fees[fill.fee_asset] = fees.get(fill.fee_asset, Fraction(0)) + Fraction(
                    fill.fee_quantity
                )

        unallocated = {manifest.quote_asset: _decimal(manifest.unallocated_quote.decimal)}
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_campaign_opening_custody'"
        ).fetchone():
            opening = connection.execute(
                "SELECT native_balances_json FROM testnet_campaign_opening_custody"
            ).fetchone()
            if opening is not None:
                unallocated.update(json.loads(opening[0]))
        for asset, quantity in unallocated.items():
            totals[asset] = totals.get(asset, Fraction(0)) + Fraction(quantity)
        observed = {
            item.asset: Fraction(item.free.decimal) + Fraction(item.locked.decimal)
            for item in observation.balances
        }
        for (raw,) in connection.execute(
            "SELECT execution_json FROM testnet_campaign_executions WHERE status='UNRESOLVED'"
        ):
            pending_execution = _decode_execution(json.loads(raw))
            if (pending_execution.account_scope_id, pending_execution.generation_id) != (
                account_scope_id,
                generation_id,
            ):
                continue
            base_asset = pending_execution.symbol.removesuffix("USDT")
            signed = {
                base_asset: Fraction(pending_execution.last_base_quantity.decimal),
                manifest.quote_asset: -Fraction(pending_execution.last_quote_quantity.decimal),
            }
            if pending_execution.side == "SELL":
                signed = {asset: -quantity for asset, quantity in signed.items()}
            if pending_execution.commission_asset and pending_execution.commission_quantity.decimal:
                fee_asset = pending_execution.commission_asset
                signed[fee_asset] = signed.get(fee_asset, Fraction(0)) - Fraction(
                    pending_execution.commission_quantity.decimal
                )
            for asset, delta in signed.items():
                unsettled[asset] = unsettled.get(asset, Fraction(0)) + delta
        unexplained = {
            asset: observed.get(asset, Fraction(0))
            - totals.get(asset, Fraction(0))
            - unsettled.get(asset, Fraction(0))
            for asset in sorted(set(observed) | set(totals) | set(unsettled))
        }
        obligations = {
            pair["origin_fill_id"]: pair
            for grid in grid_records
            for order in grid["orders"]
            if (pair := order["paired_obligation"]) is not None and pair["origin_fill_id"]
        }
        for identity, raw, status, posting_id, recorded_at in connection.execute(
            "SELECT execution_identity,execution_json,status,posting_batch_id,recorded_at "
            "FROM testnet_campaign_executions ORDER BY recorded_at,execution_identity"
        ):
            execution = _decode_execution(json.loads(raw))
            if (
                identity in obligations
                and execution.exchange_transaction_time.value <= cutoff.value
            ):
                obligations[identity]["age_seconds"] = (
                    cutoff.value - execution.exchange_transaction_time.value
                ).total_seconds()
            fee_value = None
            fee_source = None
            if execution.commission_quantity.decimal == 0:
                fee_value = "0"
            elif execution.commission_asset == manifest.quote_asset:
                fee_value = _decimal(execution.commission_quantity.decimal)
            elif (fee_mark := (fee_conversion_marks or {}).get(identity)) is not None:
                if (
                    fee_mark.observation.native_asset != execution.commission_asset
                    or fee_mark.observation.quote_asset != manifest.quote_asset
                ):
                    raise ValueError("fee conversion mark assets differ from the execution")
                if (
                    fee_mark.received_at.value <= cutoff.value
                    and fee_mark.observed_at.value <= execution.exchange_transaction_time.value
                    and execution.exchange_transaction_time.value - fee_mark.observed_at.value
                    <= maximum_mark_age
                ):
                    fee_value = _fraction_string(
                        Fraction(execution.commission_quantity.decimal)
                        * Fraction(fee_mark.observation.current_rate.decimal)
                    )
                    fee_source = fee_mark.to_payload()
            executions.append(
                {
                    "execution_identity": identity,
                    "status": status,
                    "symbol": execution.symbol,
                    "side": execution.side,
                    "trade_id": execution.trade_id,
                    "exchange_time": execution.exchange_transaction_time.identity_payload(),
                    "received_time": execution.received_time.identity_payload(),
                    "recorded_at": recorded_at,
                    "base_quantity": _decimal(execution.last_base_quantity.decimal),
                    "quote_quantity": _decimal(execution.last_quote_quantity.decimal),
                    "fee_asset": execution.commission_asset,
                    "fee_quantity": _decimal(execution.commission_quantity.decimal),
                    "fee_value_quote": fee_value,
                    "fee_conversion_mark": fee_source,
                    "posting_batch_id": posting_id,
                }
            )
        pending = [
            row[0]
            for row in connection.execute(
                "SELECT execution_identity FROM testnet_campaign_executions "
                "WHERE status='UNRESOLVED' ORDER BY execution_identity"
            )
        ]
        conflicts = [
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT execution_identity FROM testnet_campaign_execution_conflicts "
                "ORDER BY execution_identity"
            )
        ]
        quarantines = [
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT command_id FROM testnet_campaign_settlement_quarantines ORDER BY command_id"
            )
        ]
        holds = [
            row[0]
            for row in connection.execute(
                "SELECT reason FROM testnet_campaign_reconciliation_holds WHERE cleared_at IS NULL "
                "ORDER BY recorded_at,hold_id"
            )
        ]
        fee_map = {asset: _fraction_string(amount) for asset, amount in sorted(fees.items())}
        managed_totals = {
            asset: sum(
                (
                    Fraction(value)
                    for grid in grid_records
                    for key, value in grid["balances"].items()
                    if key == asset
                ),
                Fraction(0),
            )
            for asset in sorted(set(observed) | set(totals))
        }
        outside = {
            asset: _fraction_string(
                observed.get(asset, Fraction(0))
                - managed_totals.get(asset, Fraction(0))
                - unsettled.get(asset, Fraction(0))
            )
            for asset in sorted(set(observed) | set(managed_totals) | set(unsettled))
            if observed.get(asset, Fraction(0))
            - managed_totals.get(asset, Fraction(0))
            - unsettled.get(asset, Fraction(0))
            != 0
        }
        source_positions["execution_count"] = len(executions)
        source_positions["campaign_decision_sequence"] = connection.execute(
            "SELECT decision_sequence FROM testnet_admission_metadata WHERE singleton=1"
        ).fetchone()[0]
        epoch_configurations = []
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_admission_epoch_configurations'"
            ).fetchone()
            is not None
        ):
            for epoch_id, allocation_id, config_id, config_json, sequence in connection.execute(
                "SELECT epoch_id,allocation_id,configuration_id,configuration_json,first_decision_sequence "
                "FROM testnet_admission_epoch_configurations ORDER BY first_decision_sequence,epoch_id"
            ):
                configuration = json.loads(config_json)
                if content_identity("strategy-configuration/v1", configuration) != config_id:
                    raise ValueError("stored epoch configuration digest mismatch")
                epoch_configurations.append(
                    {
                        "epoch_id": epoch_id,
                        "allocation_id": allocation_id,
                        "configuration_id": config_id,
                        "configuration": configuration,
                        "first_decision_sequence": sequence,
                    }
                )
        admission_count = connection.execute(
            "SELECT COUNT(*) FROM testnet_admission_decisions WHERE campaign_id=?", (campaign_id,)
        ).fetchone()[0]
        admissions = [
            {
                "decision_sequence": decision["decision_sequence"],
                "allocation_id": decision["allocation_id"],
                "request_identity": decision["request_identity"],
                "admitted": decision["admitted"],
                "reason": decision["reason"],
                "posting_batch_id": decision["posting_batch_id"],
            }
            for (raw,) in reversed(
                connection.execute(
                    "SELECT receipt_json FROM testnet_admission_decisions WHERE campaign_id=? "
                    "ORDER BY decision_sequence DESC LIMIT ?",
                    (campaign_id, _MAX_ADMISSION_DECISIONS),
                ).fetchall()
            )
            for decision in (json.loads(raw),)
        ]
        reasons = []
        if not source_coverage_complete:
            reasons.append("source_coverage_incomplete")
        if any(value != 0 for value in unexplained.values()):
            reasons.append("native_balance_difference")
        if pending:
            reasons.append("unresolved_execution_evidence")
        if conflicts:
            reasons.append("conflicting_execution_evidence")
        if quarantines:
            reasons.append("quarantined_execution_evidence")
        reasons.extend(f"reconciliation_hold:{reason}" for reason in holds)
        checkpoint_consistent = not (
            not source_coverage_complete
            or pending
            or conflicts
            or quarantines
            or holds
            or any(value != 0 for value in unexplained.values())
        )
        if not stop_table_available:
            account_stop_state = {"status": "UNKNOWN", "requested_at": None}
        elif account_stop is None:
            account_stop_state = {"status": "RUNNING", "requested_at": None}
        else:
            account_stop_state = {"status": "STOPPED", "requested_at": account_stop}
        missing_assets = sorted(
            {asset for item in grid_records for asset in item["unvalued_assets"]}
        )
        account_equity = None
        account_change = None
        if (
            source_coverage_complete
            and not missing_assets
            and not any(unexplained.values())
            and not any(unsettled.values())
        ):
            account_equity = _fraction_string(
                Fraction(manifest.unallocated_quote.decimal)
                + sum(Fraction(item["current_equity_quote"]) for item in grid_records)
            )
            if all(item["equity_change_net_of_flows_quote"] is not None for item in grid_records):
                account_change = _fraction_string(
                    sum(
                        (
                            Fraction(item["equity_change_net_of_flows_quote"])
                            for item in grid_records
                        ),
                        Fraction(0),
                    )
                )
        missing_fee_conversions = [
            item["execution_identity"]
            for item in executions
            if item["status"] == "APPLIED" and item["fee_value_quote"] is None
        ]
        payload = {
            "schema_version": "testnet-offline-checkpoint/v1",
            "account_id": manifest.logical_account_id,
            "account_scope_id": account_scope_id,
            "generation_id": generation_id,
            "campaign_id": campaign_id,
            "campaign_digest": campaign_digest,
            "manifest_id": manifest.manifest_id,
            "manifest_digest": manifest.manifest_id,
            "manifest": manifest.to_payload(),
            "source_revision": source_revision,
            "source_positions": source_positions,
            "cutoff": cutoff.identity_payload(),
            "source_times": {
                "exchange_update": observation.exchange_update_time.identity_payload(),
                "received": observation.received_time.identity_payload(),
                "source_channel": observation.source_channel,
                "source_event_identity": observation.source_event_identity,
                "source_payload_sha256": observation.source_payload_sha256,
            },
            "source_coverage_complete": source_coverage_complete,
            "valuation": {
                "complete": not missing_assets,
                "missing_assets": missing_assets,
                "market_marks": sorted(mark_evidence, key=lambda mark: mark["native_asset"]),
                "opening_market_marks": sorted(
                    initial_mark_evidence, key=lambda mark: mark["native_asset"]
                ),
                "account_current_equity_quote": account_equity,
                "equity_change_net_of_flows_quote": account_change,
                "fee_conversion_complete": not missing_fee_conversions,
                "missing_fee_conversion_execution_ids": missing_fee_conversions,
            },
            "fees": {
                "complete": not pending and not conflicts,
                "by_asset": fee_map,
                "reason": None
                if not pending and not conflicts
                else "unsettled_or_conflicting_executions",
            },
            "executions": executions,
            "unresolved_execution_ids": pending,
            "conflict_execution_ids": conflicts,
            "quarantined_command_ids": quarantines,
            "reconciliation_hold_reasons": holds,
            "grids": grid_records,
            "posting_references": posting_refs,
            "epoch_configurations": epoch_configurations,
            "admission_decisions": admissions,
            "admission_decision_history": {
                "limit": _MAX_ADMISSION_DECISIONS,
                "included": len(admissions),
                "total": int(admission_count),
                "truncated": admission_count > len(admissions),
                "keyed_by": "allocation_id",
            },
            "report_readiness": {
                "status": "CONSISTENT" if checkpoint_consistent else "INCOMPLETE",
                "consistent": checkpoint_consistent,
                "reason_codes": reasons,
            },
            "placement_eligibility": {
                "status": "NOT_EVALUATED",
                "reason_code": "report_does_not_authorize_placement",
            },
            "account_stop_state": account_stop_state,
            "expected_unallocated_balances": unallocated,
            "outside_account_balances": outside,
            "unsettled_native_deltas": {
                asset: _fraction_string(amount)
                for asset, amount in sorted(unsettled.items())
                if amount
            },
            "observed_account_balances": {
                asset: _fraction_string(amount) for asset, amount in sorted(observed.items())
            },
            "canonical_account_balances": {
                asset: _fraction_string(amount) for asset, amount in sorted(totals.items())
            },
            "unexplained_native_differences": {
                asset: _fraction_string(amount)
                for asset, amount in sorted(unexplained.items())
                if amount
            },
            "reason_codes": reasons,
        }
        if fill_reactions is not None:
            payload["fill_reactions"] = json.loads(json.dumps(fill_reactions, allow_nan=False))
        payload["source_checkpoint_id"] = content_identity(
            "testnet-offline-source-checkpoint/v1", payload
        )
        if (
            len(
                json.dumps(
                    payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True
                ).encode("utf-8")
            )
            > _MAX_REPORT_PAYLOAD_BYTES
        ):
            raise ValueError("report checkpoint exceeds the supported 4 MiB spool payload bound")
        connection.commit()
    return TestnetReportCheckpoint(payload)
