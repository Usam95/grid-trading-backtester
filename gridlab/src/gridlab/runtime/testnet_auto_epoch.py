"""Single-owner, opt-in Testnet adaptation driven by signed overlap checkpoints."""

from datetime import datetime, timedelta
from decimal import Decimal
from gridlab.canonical.plan import GridPlanEpoch
from gridlab.canonical.events import DomainTime

from gridlab.runtime.testnet_campaign_control import CampaignBlocked
from gridlab.runtime.testnet_campaign_strategy import build_campaign_decision_safety
from gridlab.runtime.testnet_epoch_coordinator import (
    EpochEvidence,
    TestnetEpochCoordinator,
    _working,
)
from gridlab.runtime.testnet_epoch_facts import (
    SuccessorEvidenceHold,
    SuccessorRangeExhausted,
    SuccessorReview,
    build_epoch_facts,
    range_retirement_allowed,
    successor_authority,
    successor_fits,
)
from gridlab.runtime.testnet_epoch_journal import SQLiteEpochJournal
from gridlab.runtime.testnet_recenter import direction
from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules


def _same_window(window, assessed):
    return (
        window is not None
        and assessed is not None
        and window.symbol == assessed.symbol
        and window.generation_identity == assessed.generation_identity
        and window.interval == assessed.interval
        and window.candles == assessed.candles
    )


def _hold_five_grid_inventory(app, projection):
    """Keep paired SELL capacity intact in the five-grid observation."""
    return getattr(app, "private_identity", (None,))[0] == "stage-b-followon" and any(
        lot.inventory_quantity or lot.retained_quantity for lot in projection.lots
    )


def _safe_successor_fits(proposal, market, projection, at, *, refusal):
    try:
        return successor_fits(proposal, market, projection, at, refusal=refusal)
    except ValueError as exc:
        if str(exc) != "immutable policy limits collapse the derived bounds":
            raise
        refusal.clear()
        refusal.update(
            at=at.identity_payload(),
            gate="bounds",
            gate_reason="immutable_policy_limits_collapse_derived_bounds",
        )
        return False


def _activation_preflight(ctrl, evidence, now):
    """Recheck the original financial assessment before spending an account slot."""
    with ctrl.journal._transaction() as db:
        current, prior = ctrl._prior(db)
        if current != ctrl.journal._owned or current.phase != "RECONCILED":
            raise CampaignBlocked("successor assessment lost ownership")
        cutoff = datetime.fromisoformat(prior["cutoff"])
        if not cutoff < evidence.cutoff.value <= now.value <= cutoff + ctrl.maximum_age:
            return None
        report, grid, _ = ctrl._snapshot(db, evidence, prior, reassessing=True)
        if (
            report["source_positions"] != prior["source_positions"]
            or _working(grid, "SELL") != current.sell_ids
        ):
            return None
        return current


class AdaptiveCampaign:
    """One transition at a time. Never reuse an overlap to advance two phases."""

    def __init__(self, app, plan, authorization):
        self.app = app
        if app.epoch_budget is None:
            raise ValueError("account epoch budget required")
        self.budget = app.epoch_budget
        self.started = {p.grid_id: authorization.confirmed_at for p in plan.proposals}
        self.history: dict[str, list[GridPlanEpoch]] = {p.grid_id: [] for p in plan.proposals}
        self.completed: dict[str, list[DomainTime]] = {p.grid_id: [] for p in plan.proposals}
        self.retired_at: dict[str, DomainTime] = {}
        self.controllers = {}
        self.pending = None
        self.events = []
        self.pending_facts = None
        self.assessed_window = None
        self.range_holds = set()
        self.request_fills: frozenset[str] = frozenset()
        self.requested = None
        self.direction = None
        self.last_cut = None
        self.deadline = authorization.expires_at

    def _record(self, grid, phase, at, **details):
        event = dict(grid_id=grid, phase=phase, at=at.identity_payload(), **details)
        self.events.append(event)
        self.app.status["adaptation_history"] = list(self.events)
        self.app._event(self.app.path / "events.jsonl", "epoch_transition", **event)

    def _hold_range(self, grid, review, phase, exc):
        # The coordinator transaction rolled back. Preserve the source SELLs,
        # original deadline and any consumed slot. Require a new assessment.
        self.pending_facts = None
        refusal = dict(
            grid_id=grid,
            reason="pending_transition_hold",
            gate="successor_safety",
            gate_reason="range_exhausted",
            phase=phase,
            at=review.at.identity_payload(),
            bid=exc.bid,
        )
        self.app.status["adaptation_refusal"] = refusal
        key = grid, self.requested, phase
        if key not in self.range_holds:
            self.app._event(self.app.path / "events.jsonl", "successor_range_hold", **refusal)
            self.range_holds.add(key)

    def _hold_evidence(self, grid, review, phase, exc):
        # A refused successor has no placement authority. Preserve the source
        # obligations and require a fresh assessment before trying again.
        self.pending_facts = None
        refusal = dict(
            grid_id=grid,
            reason="pending_transition_hold",
            gate="successor_safety",
            gate_reason="evidence_hold",
            phase=phase,
            at=review.at.identity_payload(),
            codes=exc.reasons,
        )
        self.app.status["adaptation_refusal"] = refusal
        key = grid, self.requested, phase, exc.reasons
        if key not in self.range_holds:
            self.app._event(self.app.path / "events.jsonl", "successor_evidence_hold", **refusal)
            self.range_holds.add(key)

    def _candidate(self, proposal, market, safety, at):
        grid = proposal.grid_id
        policy = proposal.epoch.configuration.adaptation_policy
        prior = self.completed[grid]
        predecessor = self.app.status.get("predecessor") or {}
        inherited = len(predecessor.get("epochs", ()))
        if (
            len(prior) + inherited >= policy.maximum_transitions_per_day
            or at.value - self.started[grid].value < policy.minimum_epoch_residence
            or (prior and at.value - prior[-1].value < policy.transition_cooldown)
            or self.deadline.value - at.value <= policy.transition_expiry
            or not (
                successor_authority(safety.safety)
                or (
                    range_retirement_allowed(safety.safety)
                    and safety.adaptation.state is proposal.epoch.decision.state
                )
            )
            or not safety.adaptation.permits_exposure_increasing_buy
        ):
            return None
        bars = market.candles.candles[-2:]
        if len(bars) != 2 or not all(b.complete for b in bars):
            return None
        first, last = bars
        if (
            last.sequence != first.sequence + 1
            or first.closed_at.value <= self.started[grid].value
            or (grid in self.retired_at and first.closed_at.value <= self.retired_at[grid].value)
            or last.closed_at.value - first.closed_at.value != timedelta(minutes=1)
            or not timedelta(0) <= at.value - last.closed_at.value <= timedelta(seconds=75)
        ):
            return None
        move = direction(
            proposal.epoch.plan.reference_price.decimal,
            [b.close.decimal for b in bars],
            safety.adaptation.state.value,
        )
        reference = proposal.epoch.plan.reference_price.decimal
        hysteresis = policy.hysteresis.decimal
        if (
            hysteresis <= 0
            or (move == "up" and min(b.close.decimal for b in bars) < reference * (1 + hysteresis))
            or (
                move == "down" and max(b.close.decimal for b in bars) > reference * (1 - hysteresis)
            )
        ):
            return None
        return move

    def _guard_authority(self, proposal, checkpoint):
        app = self.app
        now = app.io.clock()
        if (
            self.requested is None
            or now.value >= self.deadline.value
            or now.value - self.requested.value
            >= proposal.epoch.configuration.adaptation_policy.transition_expiry
            or not timedelta(0) <= now.value - checkpoint.cutoff.value <= timedelta(seconds=5)
            or app.runner.admission.stop_for_grid(proposal.grid_id)
            or app.pending_reactions
            or app.account_recheck_requested
            or not app.shared_ready(now)
        ):
            raise ValueError("successor authority expired or suspended")
        return now

    def _fresh_review(self, profile, proposal, checkpoint):
        app = self.app
        grid = profile.grid_id
        now = self._guard_authority(proposal, checkpoint)
        projection = app.runner.admission.allocation_projection(
            app.campaign_id, app.runner.generation_id, grid
        )
        market = app.active_market(grid, now)
        return SuccessorReview(
            profile, projection, market, checkpoint, now, **app.safety_inputs(grid, now)
        )

    def _controller(self, p):
        app = self.app
        if p.grid_id not in self.controllers:
            journal = SQLiteEpochJournal(
                app.database, campaign_id=app.campaign_id, grid_id=p.grid_id, run_id=p.run_id
            )
            self.controllers[p.grid_id] = TestnetEpochCoordinator(
                journal, source_revision=app.source_revision, maximum_age=timedelta(seconds=5)
            )
        return self.controllers[p.grid_id]

    def _cancel(self, ctrl, evidence, auth, routes):
        app = self.app
        cancellations = app.runner.cancel_obsolete_buys(
            ctrl.journal,
            auth,
            routes,
            at=app.io.clock(),
            coordinator=ctrl,
            refresh_evidence=evidence,
        )
        for receipt in cancellations:
            app.sample_readiness()
            result = app.runner.cancellations.reconcile_retiring_buy(
                receipt.placement_command_id,
                {g.symbol: app.io.rest for g in app.runner.manifest.grids},
                at=app.io.clock(),
                clock=app.io.clock,
                on_execution=app.schedule_reaction,
            )
            if result.status not in ("RECONCILED", "ALREADY_RECONCILED"):
                raise ValueError("BUY cancellation outcome unresolved")
            # A private partial fill may already have been observed before the
            # cancellation. Revisit its exact execution only after terminal proof.
            owner = app.runner.settlement.order_owner(receipt.placement_command_id)
            if owner is None:
                raise ValueError("retiring BUY lost durable ownership")
            projection = app.runner.admission.allocation_projection(
                app.campaign_id, app.runner.generation_id, owner.grid_id
            )
            for fill in projection.fills:
                if fill.order_id != owner.managed_order_id:
                    continue
                from gridlab.canonical.order_decisions import is_terminal_partial_buy

                if is_terminal_partial_buy(projection, fill):
                    app.pending_reactions[fill.fill_id] = owner.command_id
                    app.reaction_not_before.pop(fill.fill_id, None)
        app.account_recheck_requested = True

    def advance(self, result, plan, auth, routes):
        app = self.app
        checkpoint = result.checkpoint
        at = checkpoint.cutoff
        prior_state = (plan, auth, routes)
        expired = False
        if self.pending:
            (source,) = (p for p in plan.proposals if p.grid_id == self.pending)
            expiry = source.epoch.configuration.adaptation_policy.transition_expiry
            now = app.io.clock()
            if self.requested is None:
                raise CampaignBlocked("missing transition request")
            expired = max(at.value, now.value) >= self.requested.value + expiry
            if expired and (
                (self.last_cut and at.value <= self.last_cut.value)
                or not timedelta(0) <= now.value - at.value <= timedelta(seconds=5)
                or now.value >= self.deadline.value
                or app.pending_reactions
                or app.runner.admission.stop_for_grid(self.pending)
            ):
                raise CampaignBlocked("pending grid transition expired before activation")
            if expired and at.value < self.requested.value + expiry:
                # Only a checkpoint at or beyond expiry can discharge this request.
                return prior_state
        if self.last_cut and at.value <= self.last_cut.value:
            return prior_state
        self.last_cut = at
        if (
            not checkpoint.ready_for_admission
            or not result.overlap.complete
            or not checkpoint.source_coverage_complete
            or app.account_recheck_requested
            or not app.shared_ready(app.io.clock())
        ):
            if expired:
                raise CampaignBlocked("expired transition lacks fresh reconciliation")
            return prior_state
        # A cancellation response can be the first evidence of an execution.
        # Give react() a fresh overlap to bind the paired sell before reassessment.
        if app.pending_reactions:
            return prior_state
        evidence = EpochEvidence(
            result.overlap.account_state,
            tuple(o for symbol in result.overlap.symbols for o in symbol.open_orders),
            at,
            True,
        )
        if expired:
            grid = self.pending
            if not grid:
                raise CampaignBlocked("expired transition lacks grid identity")
            retired = self._controller(source).retire_expired(source.epoch, evidence)
            self._record(
                grid,
                "RETIRED",
                at,
                source=retired.source_epoch_id,
                checkpoint=retired.plan["checkpoint"],
                sells=retired.sell_ids,
            )
            self.retired_at[grid] = at
            self.pending = self.pending_facts = self.assessed_window = None
            self.direction = self.requested = None
            self.request_fills = frozenset()
            app.account_recheck_requested = True
            return prior_state
        for profile, p in zip(app.runner.manifest.grids, plan.proposals, strict=True):
            grid = p.grid_id
            if (self.pending and self.pending != grid) or app.runner.admission.stop_for_grid(grid):
                continue
            market = app.active_market(grid, at)
            if (
                market.candles is None
                or market.best_bid_offer is None
                or market.refusal_reason is not None
            ):
                continue
            projection = app.runner.admission.allocation_projection(
                app.campaign_id, app.runner.generation_id, grid
            )
            if _hold_five_grid_inventory(app, projection):
                app.status["adaptation_refusal"] = dict(
                    grid_id=grid, reason="paired_inventory_capacity_hold"
                )
                continue
            safety = build_campaign_decision_safety(
                profile,
                projection,
                market,
                checkpoint,
                epoch=p.epoch,
                at=at,
                **app.safety_inputs(grid, at),
            )
            app.loss_by_grid[grid] = safety.loss_baselines
            if safety.safety.global_stop_latched:
                raise ValueError("canonical safety latched STOP during adaptation")
            if not self.pending and not safety.adaptation.permits_exposure_increasing_buy:
                app.status["adaptation_refusal"] = dict(
                    grid_id=grid, reason="regime_ineligible", regime=safety.adaptation.state.value
                )
                continue
            last_refusal = app.status.get("adaptation_refusal")
            if (
                last_refusal
                and last_refusal.get("grid_id") == grid
                and last_refusal.get("reason") == "regime_ineligible"
            ):
                del app.status["adaptation_refusal"]
            move = self._candidate(p, market, safety, at)
            refusal: dict[str, object] = {}
            if not self.pending:
                if not move:
                    continue
                if not self.budget.available(at):
                    app.status["adaptation_refusal"] = dict(
                        grid_id=grid, reason="account_transition_budget"
                    )
                    continue
                if not _safe_successor_fits(p, market, projection, at, refusal=refusal):
                    app.status["adaptation_refusal"] = dict(
                        grid_id=grid, reason="successor_admission", **refusal
                    )
                    continue
                ctrl = self._controller(p)
                intent = ctrl.begin(
                    p.epoch.epoch_id,
                    evidence,
                    trigger_closes=tuple(bar.closed_at for bar in market.candles.candles[-2:]),
                )
                self.pending, self.requested, self.direction = grid, at, move
                self.request_fills = frozenset(f.fill_id for f in projection.fills)
                self._record(
                    grid,
                    "CANCELLING",
                    at,
                    direction=move,
                    source_reference=format(p.epoch.plan.reference_price.decimal, "f"),
                    regime=safety.adaptation.state.value,
                    hysteresis=format(
                        p.epoch.configuration.adaptation_policy.hysteresis.decimal, "f"
                    ),
                    trigger_closes=[
                        dict(
                            at=bar.closed_at.identity_payload(),
                            close=format(bar.close.decimal, "f"),
                        )
                        for bar in market.candles.candles[-2:]
                    ],
                    source=p.epoch.epoch_id,
                    buys=intent.buy_ids,
                    sells=intent.sell_ids,
                )
                self._cancel(ctrl, evidence, auth, routes)
                return prior_state
            ctrl = self._controller(p)
            # A late BUY can leave a newly backed paired sell. Preserve that
            # obligation even if the remaining inventory ceiling no longer
            # admits the successor. A stale request never gains new authority.
            if move != self.direction or not _safe_successor_fits(
                p, market, projection, at, refusal=refusal
            ):
                self.pending_facts = None
                app.status["adaptation_refusal"] = dict(
                    grid_id=grid, reason="pending_transition_hold", **refusal
                )
                return prior_state
            if not self.budget.available(at):
                self.pending_facts = None
                return prior_state
            assessed = None
            if (
                self.pending_facts is not None
                and not ctrl.journal.requires_reconciliation
                and _same_window(market.candles, self.assessed_window)
            ):
                assessed = _activation_preflight(ctrl, evidence, app.io.clock())
            if assessed is None:
                prior = self.completed[grid]
                facts = build_epoch_facts(
                    proposal=p,
                    allocation=projection,
                    market=market,
                    decision_safety=safety,
                    checkpoint=checkpoint,
                    request_fill_ids=self.request_fills,
                    at=at,
                    requested_at=self.requested,
                    started_at=self.started[grid],
                    last_completed_at=prior[-1] if prior else None,
                    transitions_today=len(prior),
                    previous_epochs=tuple(reversed(self.history[grid])),
                )
                review = SuccessorReview(
                    profile, projection, market, checkpoint, at, **app.safety_inputs(grid, at)
                )
                try:
                    assessed = ctrl.reassess(facts, evidence, review=review)
                except SuccessorRangeExhausted as exc:
                    self._hold_range(grid, review, "assessment", exc)
                    return prior_state
                except SuccessorEvidenceHold as exc:
                    self._hold_evidence(grid, review, "assessment", exc)
                    return prior_state
                self.pending_facts = facts
                self.assessed_window = market.candles
                self._record(
                    grid,
                    "RECONCILED",
                    at,
                    successor=assessed.successor_epoch_id,
                    evidence_id=assessed.evidence_id,
                    source_reasons=assessed.plan["source_reasons"],
                    source_safety=assessed.plan["source_safety"],
                    successor_safety=assessed.plan["successor_safety"],
                )
                return prior_state
            if self.pending_facts is None:
                raise CampaignBlocked("successor activation lacks assessed transition facts")
            if any(row["successor"] == assessed.successor_epoch_id for row in self.budget.records):
                # A rolled-back activation still owns its durable reservation.
                self.pending_facts = None
                return prior_state
            review = self._fresh_review(profile, p, checkpoint)
            if (
                not _same_window(review.market.candles, self.assessed_window)
                or review.at.value - self.pending_facts.decision_time.value > ctrl.maximum_age
            ):
                self.pending_facts = None
                return prior_state
            self.budget.reserve(
                app.campaign_id,
                assessed.source_epoch_id,
                assessed.successor_epoch_id,
                app.io.clock(),
            )
            review = self._fresh_review(profile, p, checkpoint)
            self.budget.check_activation_day(app.io.clock())
            if (
                not _same_window(review.market.candles, self.assessed_window)
                or review.at.value - self.pending_facts.decision_time.value > ctrl.maximum_age
            ):
                # Reservation remains consumed even if the market rolled during fsync.
                self.pending_facts = None
                return prior_state
            try:
                active = ctrl.activate(assessed.evidence_id, evidence, review=review)
            except SuccessorRangeExhausted as exc:
                self._hold_range(grid, review, "activation", exc)
                return prior_state
            except SuccessorEvidenceHold as exc:
                self._hold_evidence(grid, review, "activation", exc)
                return prior_state
            successor = ctrl.successor_proposal(
                p, self.pending_facts, app.runner.admission, at=app.io.clock()
            )
            if any(
                i.price.decimal >= Decimal(market.best_bid_offer.ask_price)
                for i in successor.decision.intents
            ):
                raise ValueError("successor would cross current ask")
            first = plan.preview_set.grids[0].preview
            new = app.runner.preview_initial_orders(
                tuple(successor if other.grid_id == grid else other for other in plan.proposals),
                at=first.previewed_at,
                expires_at=first.expires_at,
            )
            rotated = app.runner.session.rotate(
                plan.preview_set,
                auth,
                new.preview_set,
                ctrl.journal,
                at=app.io.clock(),
                proposal=successor,
            )
            app.runner.admission.bind_reconciled_epoch(ctrl.journal)
            preview_rules = {
                r.grid_id: TestnetSymbolVenueRules(r.symbol, r.venue_rules) for r in routes
            }
            preview_rules[grid] = TestnetSymbolVenueRules(p.symbol, successor.epoch.venue_rules)
            updated_routes = app.io.make_routes(
                new.preview_set, rotated, preview_rules=preview_rules
            )
            dispatch = self._fresh_review(profile, p, checkpoint)
            dispatch_safety = dispatch.evaluate(successor.epoch)
            if dispatch.market.best_bid_offer is None or any(
                i.price.decimal >= Decimal(dispatch.market.best_bid_offer.ask_price)
                for i in successor.decision.intents
            ):
                raise ValueError("successor would cross fresh dispatch ask")
            receipts = app.runner.dispatch_initial_orders(
                new,
                rotated,
                updated_routes,
                at=self._guard_authority(p, checkpoint),
                on_acknowledged=app.sample_readiness,
            )
            if len(receipts) != len(successor.decision.intents) or any(
                r.dispatch is None or r.dispatch.state.value != "ACKNOWLEDGED" for r in receipts
            ):
                raise ValueError("successor admission or acknowledgement incomplete")
            self._record(
                grid,
                "ACTIVE",
                at,
                source=p.epoch.epoch_id,
                successor=active.successor_epoch_id,
                successor_reference=format(successor.epoch.plan.reference_price.decimal, "f"),
                acknowledged_at=app.io.clock().identity_payload(),
                authorization_id=rotated.authorization_id,
                activation_safety=active.plan["activation_safety"],
                dispatch_safety=dispatch_safety.fingerprint,
                preview_digest=new.preview_set.preview_set_digest,
            )
            self.completed[grid].append(at)
            self.history[grid].append(p.epoch)
            self.started[grid] = at
            self.pending = self.pending_facts = None
            app.market_sequences.pop(grid, None)
            app.account_recheck_requested = True
            return new, rotated, updated_routes
        return prior_state
