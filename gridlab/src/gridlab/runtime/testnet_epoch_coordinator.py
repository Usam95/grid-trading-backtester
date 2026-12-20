"""Offline owner-side epoch coordination. No dispatch or placement authority.

The caller supplies authenticated observations and complete source coverage.
The journal transaction excludes account writers while the canonical checkpoint
reader takes a separate, read-only snapshot of that same database.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
import json

from gridlab.canonical._identity import content_identity
from gridlab.canonical.epoch_transition import (
    EpochTransitionFacts,
    ReservedExit,
    TransitionPhase,
    evaluate_flat_transition,
    evaluate_reserved_transition,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.plan import GridPlanEpoch
from gridlab.canonical.safety import SafetyEvaluation
from gridlab.runtime.contracts import TestnetAccountState, TestnetOrderUpdate
from gridlab.runtime.testnet_epoch_facts import (
    SuccessorReview,
    range_retirement_allowed,
    successor_authority,
)
from gridlab.runtime.testnet_epoch_finance import _audit, _same, validate_transition
from gridlab.runtime.testnet_epoch_journal import SQLiteEpochJournal, Transition
from gridlab.runtime.testnet_report_checkpoint import read_testnet_report_checkpoint


@dataclass(frozen=True)
class EpochEvidence:
    observation: TestnetAccountState
    open_orders: tuple[TestnetOrderUpdate, ...]
    cutoff: DomainTime
    source_coverage_complete: bool


def _working(grid, side):
    return tuple(
        sorted(
            o["managed_order_id"]
            for o in grid["orders"]
            if o["side"] == side and o["execution_state"] == "VENUE_ACKNOWLEDGED"
        )
    )


def _check_observation(evidence, report, earliest, age):
    cutoff = evidence.cutoff.value
    for item in (evidence.observation, *evidence.open_orders):
        if not (
            earliest < item.received_time.value <= cutoff
            and cutoff - item.received_time.value <= age
            and item.exchange_update_time.value <= item.received_time.value
            and item.account_scope_id == report["account_scope_id"]
            and item.generation_id == report["generation_id"]
        ):
            raise ValueError("stale or foreign reconciliation evidence")
    expected = {}
    locked: defaultdict[str, Fraction] = defaultdict(Fraction)
    for grid in report["grids"]:
        quotes: defaultdict[str, Fraction] = defaultdict(Fraction)
        for fill in grid["fills"]:
            quotes[fill["managed_order_id"]] += Fraction(fill["quote_quantity"])
        for order in grid["orders"]:
            if order["execution_state"] == "VENUE_ACKNOWLEDGED":
                key = (grid["symbol"], order["venue_order_id"])
                expected[key] = (
                    order["client_order_id"],
                    "NEW" if order["state"] == "ACTIVE" else "PARTIALLY_FILLED",
                    Decimal(order["requested_base_quantity"]),
                    Decimal(order["cumulative_base_quantity"]),
                    quotes[order["managed_order_id"]],
                )
                (reservation,) = order["reservations"]
                locked[reservation["asset"]] += Fraction(reservation["quantity"])
    for row in evidence.open_orders:
        if type(row) is not TestnetOrderUpdate or expected.pop(
            (row.symbol, row.venue_order_id), None
        ) != (
            row.client_order_id,
            row.order_status,
            row.original_base_quantity.decimal,
            row.cumulative_base_quantity.decimal,
            Fraction(row.cumulative_quote_quantity.decimal),
        ):
            raise ValueError("open order mismatch")
    if expected:
        raise ValueError("missing open orders")
    for row in evidence.observation.balances:
        if locked.pop(row.asset, 0) != Fraction(row.locked.decimal):
            raise ValueError("venue reservation mismatch")
    if locked:
        raise ValueError("missing locked asset")


def _check_fill_history(previous, current):
    """Checkpoint rows sort by identity when live fills have no replay bar."""
    updates = {fill["fill_id"]: fill for fill in current}
    if len(updates) != len(current) or any(
        updates.get(fill["fill_id"]) != fill for fill in previous
    ):
        raise ValueError("prior fills changed")


def _check_cancellation_refresh(prior, report, grid_id):
    """Keep immutable evidence and order owners while late fills change quantities."""
    _same(
        prior,
        report,
        (
            "account_id",
            "account_scope_id",
            "generation_id",
            "campaign_id",
            "campaign_digest",
            "manifest_id",
            "source_revision",
            "expected_unallocated_balances",
        ),
    )
    previous, old_orders, old_refs = _audit(prior, cancellation_grid=grid_id)
    current, orders, refs = _audit(report, cancellation_grid=grid_id)
    if previous.keys() != current.keys() or any(refs.get(k) != row for k, row in old_refs.items()):
        raise ValueError("cancellation history changed")
    events = {e["execution_identity"]: e for e in report["executions"]}
    if any(events.get(e["execution_identity"]) != e for e in prior["executions"]):
        raise ValueError("prior execution changed")
    for key, old in previous.items():
        new = current[key]
        _same(
            old,
            new,
            ("symbol", "run_id", "allocation_id", "effective_profile_id", "profile", "epoch_ids"),
        )
        if key != grid_id:
            _same(old, new, ("processing_position", "projection_fingerprint"))
        _check_fill_history(old["fills"], new["fills"])
        current_retired = {
            o["managed_order_id"]: o for o in new["orders"] if o["state"] == "SUPPRESSED"
        }
        if any(
            current_retired.get(o["managed_order_id"]) != o
            for o in old["orders"]
            if o["state"] == "SUPPRESSED"
        ):
            raise ValueError("prior retirement changed")
        if not old_orders[key].keys() <= orders[key].keys():
            raise ValueError("missing prior order")
        for oid, row in orders[key].items():
            if oid not in old_orders[key]:
                if key != grid_id or row["execution_state"] != "INTERNAL_OBLIGATION":
                    raise ValueError("new venue order during cancellation")
                continue
            prior_order = old_orders[key][oid]
            _same(
                prior_order,
                row,
                (
                    "command_id",
                    "client_order_id",
                    "venue_order_id",
                    "side",
                    "epoch_id",
                    "fixed_quote_principal",
                    "rung_id",
                ),
            )
            if prior_order["execution_state"] != "INTERNAL_OBLIGATION":
                _same(prior_order, row, ("requested_base_quantity",))
            if prior_order["state"] in ("CANCELLED", "FILLED"):
                _same(
                    prior_order,
                    row,
                    ("state", "cumulative_base_quantity", "cumulative_net_base_quantity"),
                )
            if row["side"] == "SELL":
                _same(
                    prior_order["paired_obligation"],
                    row["paired_obligation"],
                    ("id", "lot_id", "origin_fill_id", "origin_order_id", "intended_price"),
                )


def _checked_decision(facts, grid, source, requested, at, *, committed=False, reviewed=False):
    safety = facts.safety
    config = facts.active_epoch.configuration
    if not (
        facts.active_epoch.epoch_id == source
        and config.symbol == grid["symbol"]
        and facts.decision_time == safety.decision_time == at
        and facts.activation_committed is committed
        and facts.transition_requested_at
        and facts.transition_requested_at.value == requested
        and facts.venue_rules.environment == "testnet"
        and (successor_authority(safety) or (reviewed and range_retirement_allowed(safety)))
        and facts.inventory_basis.quantity.decimal
        == Decimal(grid["balances"].get(config.base_asset, "0"))
    ):
        raise ValueError("fresh authorized canonical transition facts required")
    old = {o.order_id: o for o in facts.old_orders}
    fills = {(f["fill_id"], f["managed_order_id"], f["epoch_id"]) for f in grid["fills"]}
    intervening = set()
    seen = set()
    for posting in facts.late_fill_postings:
        if (
            posting.fill_id in seen
            or (posting.fill_id, posting.order_id, posting.original_epoch_id) not in fills
        ):
            raise ValueError("late fill differs from reconciliation")
        seen.add(posting.fill_id)
        intervening.add(posting.order_id)
    exits = []
    for order in grid["orders"]:
        # Already validated by the financial snapshot audit, never venue orders.
        if order["state"] == "SUPPRESSED":
            continue
        terminal = order["state"] in ("FILLED", "CANCELLED")
        oid = order["managed_order_id"]
        if order["epoch_id"] != source and terminal:
            if oid not in intervening:
                continue
            if order["side"] != "SELL" or order["state"] != "FILLED":
                raise ValueError("invalid prior epoch terminal fill")
        claimed = old.pop(oid, None)
        if not (
            claimed
            and claimed.side == order["side"]
            and claimed.epoch_id == order["epoch_id"]
            and claimed.terminal_proven == terminal
            and claimed.state.value == (order["state"] if terminal else "OPEN")
        ):
            raise ValueError("canonical order scope differs")
        if not terminal:
            pair = order["paired_obligation"]
            (lot,) = (lot for lot in grid["inventory_lots"] if lot["lot_id"] == pair["lot_id"])
            (reservation,) = order["reservations"]
            reservation_id = content_identity(
                "testnet-grid-order-reservation/v1",
                {"command_id": order["command_id"]},
            )
            if Fraction(lot["inventory"]) + Fraction(lot["retained"]):
                raise ValueError("unreserved inventory at transition")
            exits.append(
                ReservedExit(
                    oid,
                    order["epoch_id"],
                    pair["lot_id"],
                    reservation_id,
                    reservation["asset"],
                    Decimal(order["requested_base_quantity"])
                    - Decimal(order["cumulative_base_quantity"]),
                    Decimal(reservation["quantity"]),
                    Decimal(pair["net_base"]) - Decimal(pair["sold_base"]),
                )
            )
    if old or len(facts.old_orders) != len({o.order_id for o in facts.old_orders}):
        raise ValueError("unmatched canonical order")
    quote = Decimal(grid["balance_breakdown"]["USDT"]["available"])
    decision = (
        evaluate_reserved_transition(facts, tuple(exits), available_quote=quote)
        if exits
        else evaluate_flat_transition(facts, available_quote=quote)
    )
    if (
        decision.refusal_reason
        or decision.current_phase
        is not (TransitionPhase.ACTIVE if committed else TransitionPhase.ACTIVATING)
        or decision.proposed_epoch is None
        or decision.posture is not safety.posture
        or decision.replacement_activation is None
        or not decision.replacement_activation.ladder_placement_allowed
        or decision.proposed_epoch_id in grid["epoch_ids"]
    ):
        raise ValueError(decision.refusal_reason or "no admissible successor")
    return decision


class TestnetEpochCoordinator:
    """Store decisions only. A journal ACTIVE record never authorizes an order."""

    __test__ = False

    def __init__(
        self, journal: SQLiteEpochJournal, *, source_revision: str, maximum_age: timedelta
    ):
        if maximum_age <= timedelta(0):
            raise ValueError("positive evidence lifetime required")
        self.journal = journal
        self.source_revision = source_revision
        self.maximum_age = maximum_age
        self._candidate: GridPlanEpoch | None = None
        self._assessment_safety: SafetyEvaluation | None = None

    def _review(self, review: SuccessorReview, epoch: GridPlanEpoch, grid, evidence: EpochEvidence):
        at = evidence.cutoff
        if (
            type(review) is not SuccessorReview
            or review.profile.grid_id != self.journal._scope[1]
            or review.profile.effective_profile_id != grid["effective_profile_id"]
            or review.allocation.fingerprint != grid["projection_fingerprint"]
            or review.checkpoint.cutoff != at
            or review.checkpoint.account_scope_id != evidence.observation.account_scope_id
            or review.checkpoint.generation_id != evidence.observation.generation_id
            or review.checkpoint.account_state_identity != evidence.observation.state_identity
            or not timedelta(0) <= review.at.value - at.value <= self.maximum_age
        ):
            raise ValueError("successor safety evidence does not bind this checkpoint")
        return review.evaluate(epoch)

    def _snapshot(
        self,
        db,
        evidence,
        prior=None,
        *,
        successor_epoch_id=None,
        cancelling=False,
        retiring=False,
        reassessing=False,
    ):
        journal = self.journal
        count = journal._guard(db)
        report = read_testnet_report_checkpoint(
            journal._path,
            observation=evidence.observation,
            cutoff=evidence.cutoff,
            source_revision=self.source_revision,
            source_coverage_complete=evidence.source_coverage_complete,
        ).to_payload()
        grid_id = journal._scope[1]
        if prior is None:
            _audit(report, cancellation_grid=grid_id)
        elif cancelling:
            _check_cancellation_refresh(prior, report, grid_id)
        else:
            if reassessing:
                # Only one handoff may be in progress. Peer trades may settle,
                # but a concurrent peer rotation cannot be explained by them.
                for peer in prior["grids"]:
                    if peer["grid_id"] != grid_id:
                        (now,) = (g for g in report["grids"] if g["grid_id"] == peer["grid_id"])
                        _same(peer, now, ("epoch_ids",))
            validate_transition(
                prior,
                report,
                grid_id=grid_id,
                successor_epoch_id=successor_epoch_id,
                rotation_db=db if successor_epoch_id is not None else None,
                progress_db=db if retiring or reassessing else None,
            )
        (grid,) = [g for g in report["grids"] if g["grid_id"] == grid_id]
        if grid["run_id"] != journal._scope[2] or grid["allocation_id"] != journal._allocation:
            raise ValueError("wrong account allocation")
        earliest = evidence.cutoff.value - self.maximum_age - timedelta(microseconds=1)
        if prior is not None:
            earliest = max(earliest, datetime.fromisoformat(prior["cutoff"]))
        for event in report["executions"]:
            earliest = max(earliest, datetime.fromisoformat(event["recorded_at"]))
        for (raw,) in db.execute("SELECT batch_json FROM testnet_admission_posting_batches"):
            earliest = max(earliest, datetime.fromisoformat(json.loads(raw)["event_time"]))
        _check_observation(evidence, report, earliest, self.maximum_age)
        return report, grid, count

    def retire_expired(self, epoch: GridPlanEpoch, evidence: EpochEvidence) -> Transition:
        """Close a request without activating or restoring any placement authority."""
        journal = self.journal
        with journal._transaction() as db:
            current, prior = self._prior(db)
            requested = datetime.fromisoformat(current.plan["requested_at"])
            if (
                current != journal._owned
                or current.phase not in ("CANCELLING", "RECONCILED")
                or current.source_epoch_id != epoch.epoch_id
                or current.plan.get("retired_at")
                or current.plan.get("unbound_pairs")
                or evidence.cutoff.value
                < requested + epoch.configuration.adaptation_policy.transition_expiry
            ):
                raise ValueError("unverified or unexpired handoff")
            report, grid, count = self._snapshot(db, evidence, prior, retiring=True)
            if _working(grid, "BUY") or epoch.epoch_id not in grid["epoch_ids"]:
                raise ValueError("retirement requires terminal source BUYs")
            marker = dict(
                source=current.source_epoch_id,
                requested_at=current.plan["requested_at"],
                expired_request=current.successor_epoch_id,
                retired_at=report["cutoff"],
                checkpoint=report["source_checkpoint_id"],
            )
            # Keep the CANCELLING admission fence in place. The unique source
            # row may be reused only after a new trigger; assessments append.
            retired = Transition(
                current.source_epoch_id,
                content_identity("retired-epoch-request/v1", marker),
                (),
                _working(grid, "SELL"),
                marker,
                "CANCELLING",
                None,
                count,
            )
            result = journal._record_assessment(db, retired, report)
        journal._owned = result
        self._candidate = self._assessment_safety = None
        return result

    def begin(
        self, source_epoch_id: str, evidence: EpochEvidence, *, trigger_closes=()
    ) -> Transition:
        journal = self.journal
        with journal._transaction() as db:
            last = journal._latest(db)
            retired = bool(last and last.phase == "CANCELLING" and last.plan.get("retired_at"))
            if last and last != journal._owned:
                raise ValueError("previous handoff incomplete or restart required")
            prior = self._prior(db)[1] if last else None
            if retired:
                if (
                    prior is None
                    or last.source_epoch_id != source_epoch_id
                    or last.successor_epoch_id
                    != content_identity("retired-epoch-request/v1", last.plan)
                    or last.plan["retired_at"] != prior["cutoff"]
                    or len(trigger_closes) != 2
                    or not datetime.fromisoformat(prior["cutoff"]) < trigger_closes[0].value
                    or trigger_closes[1].value - trigger_closes[0].value != timedelta(minutes=1)
                    or not timedelta(0)
                    <= evidence.cutoff.value - trigger_closes[1].value
                    <= timedelta(seconds=75)
                ):
                    raise ValueError("retired source requires two new closed candles")
            elif last and (last.phase != "ACTIVE" or last.successor_epoch_id != source_epoch_id):
                raise ValueError("previous handoff incomplete or restart required")
            report, grid, count = self._snapshot(
                db,
                evidence,
                prior,
                successor_epoch_id=source_epoch_id if last and not retired else None,
                retiring=retired,
            )
            if source_epoch_id not in grid["epoch_ids"] or (
                not last and len(grid["epoch_ids"]) != 1
            ):
                raise ValueError("unknown source epoch")
            request = {
                "source": source_epoch_id,
                "requested_at": report["cutoff"],
                "checkpoint": report["source_checkpoint_id"],
                "unbound_pairs": sorted(
                    o["managed_order_id"]
                    for o in grid["orders"]
                    if o["execution_state"] == "INTERNAL_OBLIGATION"
                ),
            }
            pending = Transition(
                source_epoch_id,
                content_identity("pending-epoch-request/v1", request),
                _working(grid, "BUY"),
                _working(grid, "SELL"),
                request,
                "CANCELLING",
                None,
                count,
            )
            result = journal._record_assessment(db, pending, report, starting=not retired)
        journal._owned = result
        return result

    def _prior(self, db):
        current = self.journal._latest(db)
        saved = self.journal._assessment(db, current)
        if not saved or json.loads(saved[1]) != current.plan:
            raise ValueError("missing or inconsistent coordinator checkpoint")
        prior = json.loads(saved[0])
        body = {k: v for k, v in prior.items() if k != "source_checkpoint_id"}
        if (
            content_identity("testnet-offline-source-checkpoint/v1", body)
            != prior["source_checkpoint_id"]
        ):
            raise ValueError("stored financial checkpoint changed")
        if (
            current.phase != "ACTIVE"
            and prior["source_checkpoint_id"] != current.plan["checkpoint"]
        ):
            raise ValueError("checkpoint and decision disagree")
        if current.phase != "CANCELLING" and (
            current.evidence_id != current.plan["checkpoint"]
            or current.successor_epoch_id != current.plan["evaluation"]["proposed_epoch_id"]
        ):
            raise ValueError("decision and journal disagree")
        return current, prior

    def refresh_cancellation(self, evidence: EpochEvidence) -> Transition:
        """Recover only the remaining original BUY cancellations after fills or restart."""
        journal = self.journal
        with journal._transaction() as db:
            current, prior = self._prior(db)
            if (
                current.plan.get("retired_at")
                or current.phase != "CANCELLING"
                or (journal._owned is not None and current != journal._owned)
            ):
                raise ValueError("stale or non-cancelling transition")
            report, grid, count = self._snapshot(db, evidence, prior, cancelling=True)
            buys = _working(grid, "BUY")
            sells = _working(grid, "SELL")
            if not set(buys) <= set(current.buy_ids) or not set(sells) <= set(current.sell_ids):
                raise ValueError("working order outside original cancellation scope")
            request = dict(
                current.plan,
                checkpoint=report["source_checkpoint_id"],
                unbound_pairs=sorted(
                    o["managed_order_id"]
                    for o in grid["orders"]
                    if o["execution_state"] == "INTERNAL_OBLIGATION"
                ),
            )
            updated = replace(
                current,
                buy_ids=buys,
                sell_ids=sells,
                execution_count=count,
                plan=request,
                successor_epoch_id=content_identity("pending-epoch-request/v1", request),
            )
            result = journal._record_assessment(db, updated, report)
        journal._owned = result
        return result

    def reassess(
        self,
        facts: EpochTransitionFacts,
        evidence: EpochEvidence,
        *,
        review: SuccessorReview | None = None,
    ) -> Transition:
        """Reconcile after cancellation, restart or fills. Always derive a fresh successor."""
        journal = self.journal
        with journal._transaction() as db:
            current, prior = self._prior(db)
            if current.plan.get("retired_at"):
                raise ValueError("retired request has no successor authority")
            if current.plan.get("unbound_pairs"):
                raise ValueError(
                    "cancellation only: unbound paired SELL requires independent reconciliation"
                )
            if current.phase == "ACTIVE" or (
                journal._owned is not None and journal._owned != current
            ):
                raise ValueError("stale coordinator or completed transition")
            report, grid, count = self._snapshot(db, evidence, prior, reassessing=True)
            requested = current.plan["requested_at"]
            decision = _checked_decision(
                facts,
                grid,
                current.source_epoch_id,
                datetime.fromisoformat(requested),
                evidence.cutoff,
                reviewed=review is not None,
            )
            if facts.transition_requested_at is None:
                raise ValueError("missing request time")
            expiry = (
                facts.transition_requested_at.value
                + facts.active_epoch.configuration.adaptation_policy.transition_expiry
            )
            plan = dict(
                requested_at=requested,
                expires_at=expiry.isoformat(),
                evaluation=decision.to_payload(),
                checkpoint=report["source_checkpoint_id"],
            )
            successor_safety = None
            if review is not None:
                if review.at != facts.decision_time:
                    raise ValueError("successor assessment time differs")
                successor_safety = self._review(review, decision.proposed_epoch, grid, evidence)
                plan.update(
                    source_safety=facts.safety.fingerprint,
                    successor_safety=successor_safety.fingerprint,
                    source_reasons=list(facts.safety.reason_codes),
                )
            assessed = replace(
                current,
                phase="RECONCILED",
                execution_count=count,
                successor_epoch_id=decision.proposed_epoch_id,
                plan=plan,
                sell_ids=_working(grid, "SELL"),
                evidence_id=report["source_checkpoint_id"],
            )
            result = journal._record_assessment(db, assessed, report)
        self._candidate = decision.proposed_epoch
        self._assessment_safety = successor_safety
        journal._owned = result
        return result

    def successor_proposal(self, prior, facts: EpochTransitionFacts, admission, *, at: DomainTime):
        """Reproduce the assessed plan from a committed checkpoint before a fresh preview."""
        from gridlab.canonical.order_decisions import (
            OrderDecisionInput,
            decide_reconciled_successor,
        )

        journal = self.journal
        with journal._transaction() as db:
            current, report = self._prior(db)
            journal._guard(db)
            campaign, grid_id, run = journal._scope
            (grid,) = (g for g in report["grids"] if g["grid_id"] == grid_id)
            if (
                current.phase != "ACTIVE"
                or current != journal._owned
                or current.source_epoch_id != prior.epoch.epoch_id
                or prior.epoch != facts.active_epoch
                or prior.grid_id != grid_id
                or prior.run_id != run
                or prior.allocation_id != grid["allocation_id"]
                or prior.effective_profile_id != grid["effective_profile_id"]
                or at.value > datetime.fromisoformat(current.plan["expires_at"])
                or not timedelta(0)
                <= at.value - datetime.fromisoformat(report["cutoff"])
                <= self.maximum_age
            ):
                raise ValueError("unavailable or expired successor assessment")
            allocation = admission.allocation_projection(campaign, report["generation_id"], grid_id)
            if allocation.fingerprint != grid["projection_fingerprint"]:
                raise ValueError("allocation changed since activation")
            requested = datetime.fromisoformat(current.plan["requested_at"])
            safety = self._assessment_safety
            if "successor_safety" in current.plan and (
                safety is None
                or safety.fingerprint != current.plan["successor_safety"]
                or facts.safety.fingerprint != current.plan["source_safety"]
                or not successor_authority(safety)
            ):
                raise ValueError("successor safety assessment changed")
            decision = _checked_decision(
                facts,
                grid,
                current.source_epoch_id,
                requested,
                facts.decision_time,
                reviewed=safety is not None,
            )
            if decision.to_payload()["fingerprint"] != current.plan["evaluation"]["fingerprint"]:
                raise ValueError("assessment changed")
            committed = _checked_decision(
                replace(facts, activation_committed=True),
                grid,
                current.source_epoch_id,
                requested,
                facts.decision_time,
                committed=True,
                reviewed=safety is not None,
            )
            epoch = committed.proposed_epoch
            if epoch.epoch_id != current.successor_epoch_id:
                raise ValueError("successor epoch identity changed")
            (fee_id,) = {intent.fee_policy_id for intent in prior.decision.intents}
            cause = replace(
                prior.cause,
                event_id=facts.derivation_causation_id,
                source_sequence=facts.observation.sequence_end,
                source_stream=facts.observation.source.stream,
            )
            orders = decide_reconciled_successor(
                OrderDecisionInput(
                    schema_version="order-decision-input/v2",
                    run_id=run,
                    allocation_id=prior.allocation_id,
                    epoch=epoch,
                    allocation=allocation,
                    cause=cause,
                    fee_policy_id=fee_id,
                    initial_roles=("BUY",),
                    transition_evaluation=committed,
                    safety_evaluation=safety if safety is not None else facts.safety,
                )
            )
            if (
                orders.refusal_reason
                or not orders.intents
                or any(i.side != "BUY" for i in orders.intents)
            ):
                raise ValueError(orders.refusal_reason or "no successor BUY")
            return replace(
                prior, epoch=epoch, decision=orders, cause=cause, economic_diagnostic=None
            )

    def activate(
        self, evidence_id: str, evidence: EpochEvidence, *, review: SuccessorReview | None = None
    ) -> Transition:
        """Commit a reviewed decision only if its ledger and fresh observations still agree."""
        journal = self.journal
        with journal._transaction() as db:
            current, prior = self._prior(db)
            if (
                current != journal._owned
                or current.phase != "RECONCILED"
                or current.evidence_id != evidence_id
            ):
                raise ValueError("restart or fresh assessment required")
            journal._guard(db, current)
            report, grid, _ = self._snapshot(db, evidence, prior)
            if (
                evidence.cutoff.value > datetime.fromisoformat(current.plan["expires_at"])
                or evidence.cutoff.value - datetime.fromisoformat(prior["cutoff"])
                > self.maximum_age
                or report["source_positions"] != prior["source_positions"]
                or _working(grid, "SELL") != current.sell_ids
            ):
                raise ValueError("new assessment required before activation")
            if "successor_safety" in current.plan:
                epoch = self._candidate
                if (
                    review is None
                    or epoch is None
                    or epoch.epoch_id != current.successor_epoch_id
                    or review.at.value >= datetime.fromisoformat(current.plan["expires_at"])
                ):
                    raise ValueError("fresh successor safety required before activation")
                fresh = self._review(review, epoch, grid, evidence)
                current = replace(
                    current, plan={**current.plan, "activation_safety": fresh.fingerprint}
                )
            result = journal._record_assessment(db, replace(current, phase="ACTIVE"), report)
        journal._owned = result
        return result
