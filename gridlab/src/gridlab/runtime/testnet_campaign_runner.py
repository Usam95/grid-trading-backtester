"""Composition of the shared Testnet campaign through injected venue I/O."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.order_decisions import OrderDecisionInput, decide_fill_reaction
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.runtime.contracts import ManagedCommandIntent, TestnetExecution
from gridlab.runtime.testnet import TestnetPlanConsequenceAuthorization, preview_plan
from gridlab.runtime.testnet_account_store import testnet_account_scope_id
from gridlab.runtime.testnet_campaign_cancellation import (
    SQLiteTestnetCampaignCancellation,
    TestnetStopCancellation,
)
from gridlab.runtime.testnet_campaign_dispatch import (
    DispatchAlreadyAttempted,
    DispatchState,
    SQLiteTestnetDispatchJournal,
    TestnetCampaignAuthorization,
    TestnetCampaignDispatchResult,
    TestnetCampaignPreviewSet,
    TestnetGridDispatchRoute,
    TestnetSymbolDispatchAuthority,
)
from gridlab.runtime.testnet_campaign_ingress import (
    TestnetPrivateObservation,
    decode_campaign_private_frames,
)
from gridlab.runtime.testnet_campaign_recovery import (
    TestnetCampaignRecoveryResult,
    resolve_campaign_ambiguous_dispatch,
)
from gridlab.runtime.testnet_campaign_session import SQLiteTestnetCampaignSession
from gridlab.runtime.testnet_campaign_settlement import (
    SQLiteTestnetCampaignSettlementStore,
    TestnetCampaignCheckpoint,
    TestnetSettlementReceipt,
)
from gridlab.runtime.testnet_reconciliation import TestnetCampaignOverlapEvidence
from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi
from gridlab.runtime.testnet_shared_admission import (
    SQLiteTestnetAdmissionStore,
    TestnetAdmissionReceipt,
    TestnetOrderOwner,
    testnet_command_for_fill_reaction,
    testnet_command_for_proposal,
)
from gridlab.runtime.testnet_symbol_decisions import TestnetGridProposal
from gridlab.runtime.testnet_user_stream import TestnetUserDataFrame, TestnetUserStreamInterrupted


@dataclass(frozen=True, slots=True)
class TestnetInitialCampaignPlan:
    preview_set: TestnetCampaignPreviewSet
    proposals: tuple[TestnetGridProposal, ...]


@dataclass(frozen=True, slots=True)
class TestnetCampaignPlacement:
    admission: TestnetAdmissionReceipt | None
    dispatch: TestnetCampaignDispatchResult | None
    refusal_reason: str | None = None


@dataclass(frozen=True, slots=True)
class TestnetCampaignReconciliation:
    overlap: TestnetCampaignOverlapEvidence
    receipts: tuple[TestnetSettlementReceipt, ...]
    checkpoint: TestnetCampaignCheckpoint


class TestnetCampaignRunner:
    """Run a pinned campaign over one shared admission and settlement database."""

    __test__ = False

    def __init__(
        self,
        path: str | Path,
        *,
        campaign_id: str,
        generation_id: str,
        clock: Callable[[], DomainTime] | None = None,
        placement_guard: Callable[[str, ManagedCommandIntent, DomainTime], None] | None = None,
    ) -> None:
        self._path = Path(path)
        self._clock = clock or (lambda: DomainTime(datetime.now(timezone.utc)))
        self.campaign_id = campaign_id
        self.generation_id = generation_id
        self._placement_guard = placement_guard
        self.admission = SQLiteTestnetAdmissionStore(self._path)
        self.settlement = SQLiteTestnetCampaignSettlementStore(self._path)
        self.manifest = self.admission.account_store.load_pinned_manifest(
            campaign_id, generation_id
        )
        self.account_scope_id = testnet_account_scope_id(self.manifest)
        self.cancellations = SQLiteTestnetCampaignCancellation(
            self._path, self.admission, self.settlement
        )
        self.dispatch_journal = SQLiteTestnetDispatchJournal(self._path)
        self.session = SQLiteTestnetCampaignSession(
            self._path,
            campaign_id=campaign_id,
            generation_id=generation_id,
        )

    def cancel_obsolete_buys(
        self,
        journal,
        authorization: TestnetCampaignAuthorization,
        routes: Sequence[TestnetGridDispatchRoute],
        *,
        at: DomainTime,
        refresh_evidence=None,
        coordinator=None,
    ) -> tuple[TestnetStopCancellation, ...]:
        """Cancel only the BUYs in a reconciled intent under the current session."""
        at = self._placement_time(authorization, at)
        self.session.require_current(authorization, at=at)
        if journal.requires_reconciliation:
            if (
                coordinator is None
                or coordinator.journal is not journal
                or refresh_evidence is None
            ):
                raise ValueError("fresh cancellation evidence required")
            coordinator.refresh_cancellation(refresh_evidence)
        return self.cancellations.dispatch_retiring_buys(
            routes,
            journal=journal,
            session=self.session,
            authorization=authorization,
            at=at,
            placement_time=self._placement_time,
        )

    def stop(
        self,
        *,
        grid_id: str | None,
        routes: Sequence[TestnetGridDispatchRoute],
        at: DomainTime,
    ) -> tuple[TestnetStopCancellation, ...]:
        self.admission.request_stop(grid_id=grid_id, requested_at=at)
        return self.cancellations.dispatch_stopped_orders(routes, at=at)

    def resume(
        self,
        authorization: TestnetCampaignAuthorization,
        reconciliation: TestnetCampaignReconciliation,
        *,
        confirmed_checkpoint_id: str,
        operator_id: str,
        at: DomainTime,
    ) -> None:
        self.session.resume(
            authorization,
            reconciliation.checkpoint,
            confirmed_checkpoint_id=confirmed_checkpoint_id,
            operator_id=operator_id,
            at=at,
        )

    def recover_command(
        self,
        command_id: str,
        rest_api_for_symbol: Mapping[str, BinanceSpotTestnetRestApi],
        *,
        at: DomainTime,
    ) -> TestnetCampaignRecoveryResult:
        return resolve_campaign_ambiguous_dispatch(
            journal=self.dispatch_journal,
            settlement=self.settlement,
            rest_api_for_symbol=rest_api_for_symbol,
            command_id=command_id,
            account_scope_id=self.account_scope_id,
            generation_id=self.generation_id,
            resolved_at=at,
            clock=self._clock,
        )

    def preview_initial_orders(
        self,
        proposals: Iterable[TestnetGridProposal],
        *,
        at: DomainTime,
        expires_at: DomainTime,
    ) -> TestnetInitialCampaignPlan:
        ordered = tuple(sorted(proposals, key=lambda proposal: proposal.grid_id))
        if tuple(item.grid_id for item in ordered) != tuple(
            grid.grid_id for grid in self.manifest.grids
        ):
            raise ValueError("initial campaign plan requires exactly one proposal per pinned grid")
        bindings = tuple(
            self.admission.account_store.load_grid_run(
                self.campaign_id, self.generation_id, grid.grid_id
            )
            for grid in self.manifest.grids
        )
        previews_by_grid = {}
        for binding, proposal in zip(bindings, ordered, strict=True):
            if (
                proposal.effective_profile_id != binding.profile.effective_profile_id
                or proposal.symbol != binding.profile.symbol
                or proposal.run_id != binding.run_id
                or proposal.allocation_id != binding.canonical_allocation_id
            ):
                raise ValueError("initial proposal differs from its pinned campaign profile")
            commands = tuple(
                testnet_command_for_proposal(proposal, intent)
                for intent in proposal.decision.intents
            )
            if not commands or any(command.side != "BUY" for command in commands):
                raise ValueError("initial grid preview requires canonical BUY commands")
            previews_by_grid[proposal.grid_id] = preview_plan(
                epoch_id=proposal.epoch.epoch_id,
                symbol=proposal.symbol,
                generation_id=self.generation_id,
                rules=proposal.epoch.venue_rules,
                rungs=commands,
                previewed_at=at,
                expires_at=expires_at,
                run_id=proposal.run_id,
                allocation_id=proposal.allocation_id,
                configuration_id=proposal.strategy_configuration.configuration_id,
                risk_limits_identity=proposal.strategy_configuration.risk_profile_id,
            )
        preview_set = TestnetCampaignPreviewSet.build(
            manifest=self.manifest,
            campaign_id=self.campaign_id,
            account_scope_id=self.account_scope_id,
            account_generation_id=self.generation_id,
            bindings=bindings,
            previews_by_grid=previews_by_grid,
        )
        return TestnetInitialCampaignPlan(preview_set, ordered)

    def dispatch_initial_orders(
        self,
        plan: TestnetInitialCampaignPlan,
        authorization: TestnetCampaignAuthorization,
        routes: Sequence[TestnetGridDispatchRoute],
        *,
        at: DomainTime,
        on_acknowledged: Callable[[], None] | None = None,
    ) -> tuple[TestnetCampaignPlacement, ...]:
        at = self._placement_time(authorization, at)
        if (
            plan.preview_set.campaign_id != self.campaign_id
            or plan.preview_set.manifest_id != self.manifest.manifest_id
            or plan.preview_set.account_scope_id != self.account_scope_id
            or plan.preview_set.account_generation_id != self.generation_id
            or not authorization.covers(plan.preview_set, confirmed_at=at)
        ):
            raise ValueError("initial placement requires confirmation of the pinned preview set")
        first_preview = plan.preview_set.grids[0].preview
        recomputed = self.preview_initial_orders(
            plan.proposals,
            at=first_preview.previewed_at,
            expires_at=first_preview.expires_at,
        )
        if recomputed.preview_set != plan.preview_set:
            raise ValueError("initial proposals differ from the confirmed preview set")
        authority = self._dispatch_authority(plan.preview_set, authorization, routes)
        if self.settlement.requires_reconciliation():
            raise ValueError("unresolved account evidence inhibits new placement")
        self.session.start(authorization, at=at)
        placements: list[TestnetCampaignPlacement] = []
        for proposal in recomputed.proposals:
            if self.admission.stop_for_grid(proposal.grid_id) is not None:
                continue
            for intent in proposal.decision.intents:
                at = self._placement_time(authorization, at)
                if self.settlement.requires_reconciliation():
                    raise ValueError("unresolved account evidence inhibits new placement")
                command = testnet_command_for_proposal(proposal, intent)
                prior = self.dispatch_journal.fact(command.command_id)
                if prior is not None:
                    if prior.state is DispatchState.ACKNOWLEDGED:
                        continue
                    raise DispatchAlreadyAttempted(
                        "initial command already has a send fact that inhibits automatic continuation"
                    )
                preview = plan.preview_set.grid(proposal.grid_id).preview
                if not authorization.grid_authorization(proposal.grid_id).covers_intent(
                    command,
                    symbol=proposal.symbol,
                    generation_id=self.generation_id,
                    rules=proposal.epoch.venue_rules,
                    aggressive_allowed=False,
                    at=at,
                    run_id=proposal.run_id,
                    allocation_id=proposal.allocation_id,
                    configuration_id=preview.configuration_id,
                    risk_limits_identity=preview.risk_limits_identity,
                ):
                    raise ValueError("initial order differs from reviewed exact terms")
                receipt = self.admission.admit(
                    proposal,
                    intent,
                    campaign_id=self.campaign_id,
                    account_generation_id=self.generation_id,
                    idempotency_key=content_identity(
                        "testnet-campaign-initial-admission/v1",
                        {
                            "preview_set": plan.preview_set.preview_set_digest,
                            "command": command.command_id,
                        },
                    ),
                    admitted_at=at,
                )
                if receipt.command is None:
                    placements.append(TestnetCampaignPlacement(receipt, None))
                    continue
                result = authority.dispatch(receipt.command.command_id, dispatched_at=at)
                placements.append(TestnetCampaignPlacement(receipt, result))
                if result.state is not DispatchState.ACKNOWLEDGED:
                    return tuple(placements)
                if on_acknowledged is not None:
                    on_acknowledged()
        return tuple(placements)

    def dispatch_paired_sell(
        self,
        plan: TestnetInitialCampaignPlan,
        authorization: TestnetCampaignAuthorization,
        routes: Sequence[TestnetGridDispatchRoute],
        *,
        grid_id: str,
        decision_input: OrderDecisionInput,
        source_execution: TestnetExecution,
        at: DomainTime,
        refreshed_venue_rules: VenueRuleEvidence | None = None,
    ) -> TestnetCampaignPlacement:
        """Compatibility wrapper for the canonical BUY-fill paired SELL path."""
        decision = decide_fill_reaction(decision_input)
        if (
            decision.refusal_reason is not None
            or len(decision.intents) != 1
            or (decision.intents[0].role != "paired_sell")
        ):
            raise ValueError("canonical fill reaction did not authorize a paired rung sell")
        return self.dispatch_fill_reaction(
            plan,
            authorization,
            routes,
            grid_id=grid_id,
            decision_input=decision_input,
            source_execution=source_execution,
            at=at,
            refreshed_venue_rules=refreshed_venue_rules,
        )

    def dispatch_fill_reaction(
        self,
        plan: TestnetInitialCampaignPlan,
        authorization: TestnetCampaignAuthorization,
        routes: Sequence[TestnetGridDispatchRoute],
        *,
        grid_id: str,
        decision_input: OrderDecisionInput,
        source_execution: TestnetExecution,
        at: DomainTime,
        refreshed_venue_rules: VenueRuleEvidence | None = None,
    ) -> TestnetCampaignPlacement:
        """Admit and dispatch one canonical consequence of a committed fill.

        The caller supplies a current canonical decision input built from fresh
        market and safety evidence. This method binds it to the latest committed
        allocation and exact settled execution before granting a venue command.
        """
        placement_time = self._placement_time(authorization, at)
        if not authorization.covers(plan.preview_set, confirmed_at=placement_time):
            raise ValueError("fill consequence requires the current confirmed campaign preview")
        if self.settlement.requires_reconciliation():
            raise ValueError("unresolved account evidence inhibits new placement")
        self.session.require_current(authorization, at=placement_time)
        authority = self._dispatch_authority(plan.preview_set, authorization, routes)
        proposal = next((item for item in plan.proposals if item.grid_id == grid_id), None)
        if proposal is None:
            raise ValueError("fill consequence grid is outside the pinned campaign plan")
        preview = plan.preview_set.grid(grid_id).preview
        grid_authorization = authorization.grid_authorization(grid_id)
        proven = self.settlement.proven_execution(source_execution.execution_identity)
        if (
            proven is None
            or proven.economic_facts_identity != source_execution.economic_facts_identity
        ):
            raise ValueError("fill consequence requires a committed source execution")
        source_execution = proven
        owners = tuple(
            owner
            for owner in self.admission.order_owners()
            if owner.managed_order_id == source_execution.managed_order_id
        )
        if len(owners) != 1:
            raise ValueError("committed fill does not have one unique durable order owner")
        owner = owners[0]
        if (
            owner.account_scope_id != self.account_scope_id
            or owner.generation_id != self.generation_id
            or owner.campaign_id != self.campaign_id
            or owner.grid_id != grid_id
            or owner.symbol != proposal.symbol
            or owner.allocation_id != proposal.allocation_id
            or owner.run_id != proposal.run_id
            or owner.epoch_id != proposal.epoch.epoch_id
        ):
            raise ValueError("committed fill owner differs from its pinned grid context")
        allocation = self.admission.allocation_projection(
            self.campaign_id,
            self.generation_id,
            grid_id,
        )
        if (
            decision_input.schema_version != "order-decision-input/v2"
            or decision_input.run_id != proposal.run_id
            or decision_input.allocation_id != proposal.allocation_id
            or decision_input.epoch != proposal.epoch
            or decision_input.allocation.fingerprint != allocation.fingerprint
            or decision_input.cause.kind.value != "FILL"
            or decision_input.cause.fill_id != source_execution.execution_identity
            or decision_input.cause.event_id != source_execution.execution_identity
            or decision_input.cause.generation_id != self.generation_id
            or decision_input.safety_evaluation is None
            or decision_input.safety_evaluation.decision_time != at
            or decision_input.transition_evaluation is None
            or decision_input.transition_evaluation.active_epoch_id != proposal.epoch.epoch_id
        ):
            raise ValueError("fill decision input is stale or unbound to committed campaign state")
        safety = decision_input.safety_evaluation
        decision = decide_fill_reaction(decision_input)
        if safety is None:
            raise ValueError("fill consequence requires current canonical safety")
        if decision.refusal_reason is not None:
            return TestnetCampaignPlacement(None, None, decision.refusal_reason)
        if len(decision.intents) != 1:
            return TestnetCampaignPlacement(None, None, "canonical_fill_reaction_not_single_intent")
        exact = decision.intents[0]
        if (exact.role, exact.side, source_execution.side) not in {
            ("paired_sell", "SELL", "BUY"),
            ("replacement_buy", "BUY", "SELL"),
        }:
            raise ValueError(
                "canonical fill reaction role does not match its committed source fill"
            )
        command = testnet_command_for_fill_reaction(
            exact,
            decision_id=decision.decision_id,
            source_execution_identity=source_execution.execution_identity,
        )
        # REDUCE_ONLY may permit replacement as a class while separately
        # forbidding placement of a new BUY. Keep the durable obligation
        # pending for a fresh safety evaluation without issuing a new proof.
        from gridlab.runtime.testnet_shared_admission import _permits_fill_command

        if (
            exact.role == "replacement_buy"
            and not safety.global_stop_latched
            and not _permits_fill_command(safety, at, source_execution.side, command)
        ):
            return TestnetCampaignPlacement(None, None, "replacement_exposure_held")
        proof = TestnetPlanConsequenceAuthorization.issue(
            grid_authorization,
            command,
            source_execution=source_execution,
            symbol=proposal.symbol,
            rules=proposal.epoch.venue_rules,
            aggressive_allowed=False,
            issued_at=at,
        )
        admission_kwargs = (
            {}
            if refreshed_venue_rules is None
            else {
                "refreshed_venue_rules": refreshed_venue_rules,
            }
        )
        receipt = self.admission.admit_fill_reaction(
            proposal,
            decision_input,
            source_execution,
            safety,
            command,
            preview,
            grid_authorization,
            proof,
            campaign_id=self.campaign_id,
            account_generation_id=self.generation_id,
            idempotency_key=content_identity(
                "testnet-campaign-fill-admission/v1",
                {
                    "preview_set": plan.preview_set.preview_set_digest,
                    "source_execution": source_execution.execution_identity,
                    "decision": decision.decision_id,
                    "command": command.command_id,
                },
            ),
            admitted_at=at,
            **admission_kwargs,
        )
        result = (
            authority.dispatch(receipt.command.command_id, dispatched_at=placement_time)
            if receipt.command is not None
            else None
        )
        return TestnetCampaignPlacement(receipt, result)

    def _placement_time(
        self, authorization: TestnetCampaignAuthorization, at: DomainTime
    ) -> DomainTime:
        observed_at = self._clock()
        if observed_at.value > at.value:
            at = observed_at
        if at.value >= authorization.expires_at.value:
            raise ValueError("original campaign placement deadline has passed")
        return at

    def _dispatch_authority(
        self,
        preview_set: TestnetCampaignPreviewSet,
        authorization: TestnetCampaignAuthorization,
        routes: Sequence[TestnetGridDispatchRoute],
    ) -> TestnetSymbolDispatchAuthority:
        if (
            preview_set.campaign_id != self.campaign_id
            or preview_set.manifest_id != self.manifest.manifest_id
            or preview_set.account_scope_id != self.account_scope_id
            or preview_set.account_generation_id != self.generation_id
        ):
            raise ValueError("preview set belongs to a different pinned campaign")
        return TestnetSymbolDispatchAuthority(
            database_path=self._path,
            admission=self.admission,
            preview_set=preview_set,
            authorization=authorization,
            routes=routes,
            order_owner_lookup=self.settlement.order_owner,
            bind_venue_order=self.settlement.bind_venue_order,
            before_dispatch=self._before_dispatch,
            transactional_dispatch_gate=partial(
                self._before_claim, authorization_id=authorization.authorization_id
            ),
            journal=self.dispatch_journal,
            clock=self._clock,
        )

    def _before_dispatch(
        self,
        command: ManagedCommandIntent,
        owner: TestnetOrderOwner,
        route: TestnetGridDispatchRoute,
        at: DomainTime,
    ) -> None:
        if self._placement_guard is not None:
            self._placement_guard(owner.grid_id, command, at)
        if self.settlement.requires_reconciliation():
            raise ValueError("unresolved account evidence inhibits new placement")

    def _before_claim(
        self,
        connection: sqlite3.Connection,
        command: ManagedCommandIntent,
        owner: TestnetOrderOwner,
        route: TestnetGridDispatchRoute,
        at: DomainTime,
        *,
        authorization_id: str,
    ) -> None:
        self.session.require_active(connection, authorization_id, at)
        self.admission.require_placement_open(
            connection, owner.grid_id, epoch_id=owner.epoch_id, paired_command=command
        )
        self.admission.require_campaign_limits(connection, command)
        if self.settlement.has_unresolved_evidence(connection):
            raise ValueError("unresolved account evidence inhibits new placement")

    def ingest_private_frames(
        self,
        frames: Iterable[TestnetUserDataFrame],
    ) -> Iterator[tuple[TestnetPrivateObservation, TestnetSettlementReceipt | None]]:
        try:
            with self.settlement.execution_batch() as settle:
                for observation in decode_campaign_private_frames(
                    frames,
                    account_scope_id=self.account_scope_id,
                    generation_id=self.generation_id,
                ):
                    receipt = None
                    if observation.reconciliation_required is not None:
                        self.settlement.require_account_reconciliation(
                            observation.reconciliation_required,
                            recorded_at=observation.received_at,
                        )
                    if observation.execution is not None:
                        receipt = settle(observation.execution, recorded_at=observation.received_at)
                    yield observation, receipt
        except TestnetUserStreamInterrupted:
            self.settlement.require_account_reconciliation(
                "authenticated_private_stream_gap",
                recorded_at=self._clock(),
            )
            raise

    def reconcile_overlap(
        self,
        overlap: TestnetCampaignOverlapEvidence,
        *,
        cutoff: DomainTime,
        on_settled=None,
    ) -> TestnetCampaignReconciliation:
        expected_symbols = tuple(sorted(grid.symbol for grid in self.manifest.grids))
        if tuple(item.symbol for item in overlap.symbols) != expected_symbols:
            raise ValueError("REST overlap must cover the complete pinned symbol set")
        account = overlap.account_state
        if (account.account_scope_id, account.generation_id) != (
            self.account_scope_id,
            self.generation_id,
        ):
            raise ValueError("REST overlap belongs to a different account generation")
        executions = tuple(execution for item in overlap.symbols for execution in item.executions)
        open_orders = tuple(order for item in overlap.symbols for order in item.open_orders)
        if any(
            (execution.account_scope_id, execution.generation_id, execution.symbol)
            != (self.account_scope_id, self.generation_id, item.symbol)
            for item in overlap.symbols
            for execution in item.executions
        ):
            raise ValueError("trade observations do not match their pinned symbol scope")
        if any(
            order.symbol != item.symbol for item in overlap.symbols for order in item.open_orders
        ):
            raise ValueError("order observations do not match their pinned symbol scope")
        received_times = [overlap.account_evidence.received_at, account.received_time]
        for item in overlap.symbols:
            received_times.append(item.open_orders_evidence.received_at)
            received_times.extend(page.received_at for page in item.my_trades_pages)
        received_times.extend(execution.received_time for execution in executions)
        received_times.extend(order.received_time for order in open_orders)
        if any(received.value > cutoff.value for received in received_times):
            raise ValueError("REST overlap contains observations received after its local cutoff")

        # As for private drains, reuse only the connection. Each execution
        # still has its own durable transaction and duplicate/conflict check.
        with self.settlement.execution_batch() as settle:
            settled = []
            for execution in sorted(
                executions,
                key=lambda execution: (
                    execution.exchange_transaction_time.value,
                    execution.trade_id,
                ),
            ):
                receipt = settle(execution, recorded_at=cutoff)
                settled.append(receipt)
                if on_settled is not None:
                    on_settled(receipt)
            receipts = tuple(settled)
        checkpoint = self.settlement.checkpoint(
            observation=account,
            cutoff=cutoff,
            source_coverage_complete=overlap.complete,
            open_orders=open_orders,
        )
        return TestnetCampaignReconciliation(overlap, receipts, checkpoint)
