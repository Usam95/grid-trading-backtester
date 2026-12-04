from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import _ticket22_fixtures as f
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.epoch_transition import LateFillPosting
from gridlab.runtime import (
    CommandAcknowledgement,
    CommandIntentKind,
    DeterministicFakeVenueAdapter,
    FakeVenuePlan,
    ReconciliationScope,
    ReconciliationSectionKind,
    ReconciliationState,
    ReconciliationStopState,
    SQLiteModeIsolatedRuntime,
    VenueOrderState,
    OperatorCommandKind,
    OperatorCommandRequest,
)
from gridlab.runtime.reconciliation import ReconciliationMateriality, ReconciliationResolution
from gridlab.runtime.isolated import RuntimePhase


def make_runtime(tmp_path, *, seed=None, **policy_changes):
    return SQLiteModeIsolatedRuntime(
        tmp_path / "ticket24-runtime.db",
        seed=seed or f.runtime_seed(),
        ingress_policy=f.ingress_policy(**policy_changes),
    )


def test_operator_command_reconciliation_retains_persisted_idempotency_facts(tmp_path):
    isolated = make_runtime(tmp_path)
    requested_at = DomainTime(f.BOUNDARY + timedelta(seconds=2))
    request = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.PAUSE,
        operator_id="operator-reconcile",
        environment="fake",
        run_id=isolated.projection().run_id,
        idempotency_key="reconcile-key-1",
        nonce="reconcile-nonce-1",
        requested_at=requested_at,
        expires_at=DomainTime(requested_at.value + timedelta(minutes=1)),
    )
    receipt = isolated.admit_operator_command(request, admitted_at=requested_at)
    assert receipt.admitted

    record = isolated.operator_commands()[0]
    assert record.idempotency_key == "reconcile-key-1"
    assert record.nonce == "reconcile-nonce-1"

    case = isolated.reconciliation_case(
        evaluated_at=DomainTime(requested_at.value + timedelta(seconds=1))
    )
    commands = next(
        section for section in case.sections
        if section.kind is ReconciliationSectionKind.COMMANDS
    )
    facts = dict(commands.items[0].expected_fact)
    assert facts["idempotency_key"] == "reconcile-key-1"
    assert facts["nonce"] == "reconcile-nonce-1"


def test_reconciliation_case_exposes_complete_sections_and_structured_item_fields(tmp_path):
    seed = replace(
        f.runtime_seed(),
        late_fill_postings=(
            LateFillPosting(
                fill_id=content_identity("ticket24-fill/v1", {"case": "late-fill"}),
                order_id=content_identity("ticket24-order/v1", {"case": "late-fill"}),
                original_epoch_id=f.runtime_seed().active_epoch.epoch_id,
                posting_epoch_id=f.runtime_seed().active_epoch.epoch_id,
            ),
        ),
    )
    isolated = make_runtime(tmp_path, seed=seed)
    isolated.admit_transport_observation(
        f.adaptation_item(),
        committed_at=DomainTime(f.BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(committed_at=DomainTime(f.BOUNDARY + timedelta(seconds=3)))
    adapter = DeterministicFakeVenueAdapter(
        {
            CommandIntentKind.BOOTSTRAP_BUY: FakeVenuePlan(
                acknowledgement=CommandAcknowledgement.ACCEPTED,
                venue_order_state=VenueOrderState.OPEN,
                reason="timeout",
                transmitted=False,
            )
        }
    )
    isolated.dispatch_next(adapter, dispatched_at=DomainTime(f.BOUNDARY + timedelta(seconds=4)))

    case = isolated.reconciliation_case(evaluated_at=DomainTime(f.BOUNDARY + timedelta(seconds=5)))

    assert case.scope is ReconciliationScope.PERIODIC
    assert case.complete is False
    assert case.requires_operator_choice is True
    assert {section.kind for section in case.sections} == set(ReconciliationSectionKind)

    orders = next(section for section in case.sections if section.kind is ReconciliationSectionKind.ORDERS)
    unknown_order = next(item for item in orders.items if item.state is ReconciliationState.PENDING_EVIDENCE)
    assert unknown_order.managed_identity.startswith("sha256:")
    assert unknown_order.materiality is ReconciliationMateriality.DECISION_MATERIAL
    assert unknown_order.resolution is ReconciliationResolution.RESOLVE_BY_ORIGINAL_MANAGED_IDENTITY
    assert unknown_order.expected_fact
    assert unknown_order.observed_fact
    assert unknown_order.difference
    assert unknown_order.processing_boundary.startswith("processing_sequence=")

    fills = next(section for section in case.sections if section.kind is ReconciliationSectionKind.FILLS)
    fill_item = fills.items[0]
    assert fill_item.state is ReconciliationState.RECONCILED
    assert fill_item.source == "seed.late_fill_postings"
    assert fill_item.processing_boundary.startswith("original_epoch=")
    assert fill_item.resolution is ReconciliationResolution.APPEND_AUTHORITATIVE_EVIDENCE

    payload = case.to_payload()
    first_item = payload["sections"][0]["items"][0]
    assert payload["case_id"].startswith("sha256:")
    assert first_item["observed_at"]
    assert "resolution" in first_item
    assert "deadline" in first_item


def test_reconciliation_case_marks_foreign_activity_as_material_and_requires_operator_approval(tmp_path):
    seed = replace(
        f.runtime_seed(),
        venue_rules=replace(f.runtime_seed().venue_rules, foreign_open_orders=2),
    )
    isolated = make_runtime(tmp_path, seed=seed)

    case = isolated.reconciliation_case(evaluated_at=DomainTime(f.BOUNDARY + timedelta(seconds=1)))
    foreign_activity = next(
        section for section in case.sections if section.kind is ReconciliationSectionKind.FOREIGN_ACTIVITY
    ).items[0]

    assert foreign_activity.state is ReconciliationState.VENUE_AHEAD
    assert foreign_activity.materiality is ReconciliationMateriality.DECISION_MATERIAL
    assert foreign_activity.operator_approval_required is True
    assert foreign_activity.resolution is ReconciliationResolution.OPERATOR_APPROVAL_REQUIRED


def test_reconciliation_case_reports_shutdown_as_incomplete_and_not_clean(tmp_path):
    isolated = make_runtime(tmp_path)

    planned = isolated.reconciliation_case(
        evaluated_at=DomainTime(f.BOUNDARY + timedelta(seconds=1)),
        runtime_phase=RuntimePhase.SHUTTING_DOWN,
    )
    forced = isolated.reconciliation_case(
        evaluated_at=DomainTime(f.BOUNDARY + timedelta(seconds=2)),
        operator_emergency_latched=True,
        dispatch_interlock_active=True,
    )

    assert planned.scope is ReconciliationScope.PLANNED_SHUTDOWN
    assert planned.stop_state is ReconciliationStopState.INCOMPLETE
    assert planned.clean_stop is False
    assert forced.scope is ReconciliationScope.FORCED_TERMINATION
    assert forced.stop_state is ReconciliationStopState.INCOMPLETE
    assert forced.clean_stop is False


def test_reconciliation_case_keeps_recent_history_and_terminal_history_distinct(tmp_path):
    isolated = make_runtime(tmp_path)
    isolated.admit_transport_observation(
        f.adaptation_item(),
        committed_at=DomainTime(f.BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(committed_at=DomainTime(f.BOUNDARY + timedelta(seconds=3)))
    case = isolated.reconciliation_case(evaluated_at=DomainTime(f.BOUNDARY + timedelta(seconds=4)))

    recent_history = next(
        section for section in case.sections if section.kind is ReconciliationSectionKind.RECENT_HISTORY
    ).items[0]
    terminal_history = next(
        section for section in case.sections if section.kind is ReconciliationSectionKind.TERMINAL_HISTORY
    ).items[0]

    assert recent_history.state is ReconciliationState.RECONCILED
    assert terminal_history.state is ReconciliationState.PENDING_EVIDENCE
    assert terminal_history.operator_approval_required is True
    assert recent_history.source == "runtime_journal"
    assert terminal_history.source == "runtime_outbox"
