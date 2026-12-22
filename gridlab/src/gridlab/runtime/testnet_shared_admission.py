"""Offline, account-wide admission over one SQLite write boundary.

This module owns only synthetic allocation bootstrap and durable BUY admission.
It has no venue transport. Pending command rows are an outbox for a later
coordinator; they do not represent venue-locked funds or accepted orders.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from threading import local
from dataclasses import dataclass, replace
from decimal import Decimal
from datetime import datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    ManagedOrderState,
    ReservationState,
    allocation_funding_batch,
    apply_posting_batch,
    managed_order_state_batch,
)
from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.canonical.events import DomainTime
from gridlab.canonical.initial_epoch import VENUE_RULE_MAX_AGE_SECONDS
from gridlab.canonical.order_decisions import (
    DecisionKind,
    ExactOrderIntent,
    OrderDecisionInput,
    decide_fill_reaction,
)
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.safety import AllowedCommandClass, SafetyEvaluation
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.allocation_journal import (
    _decode_projection,
    _encode_batch,
    _encode_projection,
)
from gridlab.runtime.contracts import (
    CommandIntentKind,
    ManagedCommandIntent,
    TestnetExecution,
    TestnetFillReactionAdmissionV1,
    testnet_managed_order_id_for_exact_intent,
)
from gridlab.runtime.isolated import _decode_intent, _encode_intent
from gridlab.accounting.order_reservations import build_order_reservation_batch
from gridlab.runtime.testnet_paired_slots import pending_slots
from gridlab.runtime.testnet import (
    TestnetPlanAuthorization,
    TestnetPlanConsequenceAuthorization,
    TestnetPlanPreview,
    managed_client_order_id,
)
from gridlab.runtime.testnet_account_store import (
    SQLiteTestnetAccountStore,
    testnet_account_scope_id,
)
from gridlab.runtime.testnet_profiles import TestnetAccountManifest
from gridlab.runtime.testnet_symbol_decisions import TestnetGridProposal


_STORE_SCHEMA = "testnet-shared-admission/v2"
_EFFECTIVE_ORDER_STATES = frozenset(
    {
        ManagedOrderState.ACTIVE,
        ManagedOrderState.PARTIALLY_FILLED,
        ManagedOrderState.CANCELLATION_PENDING,
        ManagedOrderState.OUTCOME_UNKNOWN,
    }
)
_EFFECTIVE_RESERVATION_STATES = frozenset(
    {
        ReservationState.ACTIVE,
        ReservationState.CANCELLATION_PENDING,
        ReservationState.OUTCOME_UNKNOWN,
    }
)


@dataclass(frozen=True, slots=True)
class TestnetCampaignLimits:
    """Fixed, versioned admission ceilings for an order-enabled Testnet campaign.

    Passing this policy to ``initialize_campaign`` is an explicit opt-in. The
    exact policy payload is pinned in the same SQLite database as admissions.
    """

    __test__ = False

    schema_version: str = "testnet-campaign-limits/v1"

    def __post_init__(self) -> None:
        if self.schema_version not in (
            "testnet-campaign-limits/v1",
            "testnet-five-grid-limits/v1",
            "testnet-five-grid-limits/v2",
        ):
            raise ValueError("unsupported Testnet campaign limits policy")

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "max_grid_initial_quote": "245" if self.five_grid else "150",
            "max_grid_fee_headroom": "5",
            "max_campaign_initial_quote": "1225" if self.five_grid else "750",
            "max_campaign_fee_headroom": "25",
            "max_order_notional": "25",
            "max_open_orders_per_grid": 4,
            "max_open_orders_account": 20,
            "max_placement_intents_per_grid": 60,
            "max_placement_intents_account": 300,
        }

    @property
    def five_grid(self) -> bool:
        return self.schema_version in ("testnet-five-grid-limits/v1", "testnet-five-grid-limits/v2")

    def manifest_refusal(self, manifest: TestnetAccountManifest) -> str | None:
        profiles = manifest.grids
        five_symbols = (
            {"BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT"}
            if self.schema_version == "testnet-five-grid-limits/v2"
            else {"BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT"}
        )
        if self.five_grid and (
            {g.symbol for g in profiles} != five_symbols
            or any(g.allocated_quote.decimal != 250 for g in profiles)
        ):
            return "campaign_five_grid_allocation_mismatch"
        initial_quote = sum(
            (item.allocated_quote.decimal - item.fee_reserve_quote.decimal for item in profiles),
            Decimal(0),
        )
        fee_headroom = sum((item.fee_reserve_quote.decimal for item in profiles), Decimal(0))
        if any(
            item.allocated_quote.decimal - item.fee_reserve_quote.decimal
            > (245 if self.five_grid else 150)
            for item in profiles
        ):
            return "campaign_grid_initial_quote_limit_exceeded"
        if any(item.fee_reserve_quote.decimal > 5 for item in profiles):
            return "campaign_grid_fee_headroom_limit_exceeded"
        if initial_quote > (1225 if self.five_grid else 750):
            return "campaign_initial_quote_limit_exceeded"
        if fee_headroom > 25:
            return "campaign_fee_headroom_limit_exceeded"
        if sum((item.allocated_quote.decimal for item in profiles), Decimal(0)) > (
            1250 if self.five_grid else 775
        ):
            return "campaign_total_quote_limit_exceeded"
        return None


@dataclass(frozen=True, slots=True)
class TestnetAdmissionReceipt:
    schema_version: str
    campaign_id: str
    idempotency_key: str
    request_identity: str
    decision_sequence: int
    admitted: bool
    reason: str | None
    command: ManagedCommandIntent | None
    client_order_id: str | None
    allocation_id: str
    run_id: str
    processing_position: int | None
    posting_batch_id: str | None
    remaining_shared_buy_headroom: ExactDecimal
    fill_reaction_admission: TestnetFillReactionAdmissionV1 | None = None
    consequence_authorization: TestnetPlanConsequenceAuthorization | None = None


@dataclass(frozen=True, slots=True)
class TestnetOrderOwner:
    account_scope_id: str
    generation_id: str
    symbol: str
    client_order_id: str
    venue_order_id: str | None
    managed_order_id: str
    command_id: str
    campaign_id: str
    grid_id: str
    allocation_id: str
    run_id: str
    manifest_id: str
    effective_profile_id: str
    epoch_id: str


@dataclass(frozen=True, slots=True)
class TestnetCampaignStop:
    grid_id: str | None
    requested_at: DomainTime


class SQLiteTestnetAdmissionStore:
    """One SQLite admission authority with canonical per-allocation subledgers.

    ``initialize_campaign`` creates explicitly synthetic funding from the pinned
    manifest. It is an offline development fixture, not an observed Testnet
    account snapshot. This v1 store intentionally permits one campaign lifetime
    per database; campaign handover belongs to recovery work.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._control = local()
        self._epoch_authorities: dict[str, tuple[str, str, str]] = {}
        self._account_store = SQLiteTestnetAccountStore(self._path)
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS testnet_admission_metadata (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    schema_version TEXT NOT NULL,
                    campaign_id TEXT NOT NULL,
                    generation_id TEXT NOT NULL,
                    account_scope_id TEXT NOT NULL,
                    manifest_id TEXT NOT NULL,
                    initialized_at TEXT NOT NULL,
                    synthetic_funding INTEGER NOT NULL CHECK (synthetic_funding = 1),
                    decision_sequence INTEGER NOT NULL CHECK (decision_sequence >= 0)
                );
                CREATE TABLE IF NOT EXISTS testnet_admission_allocations (
                    allocation_id TEXT PRIMARY KEY NOT NULL,
                    grid_id TEXT NOT NULL UNIQUE,
                    run_id TEXT NOT NULL UNIQUE,
                    profile_id TEXT NOT NULL,
                    projection_json TEXT NOT NULL,
                    fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS testnet_admission_posting_batches (
                    allocation_id TEXT NOT NULL,
                    processing_position INTEGER NOT NULL,
                    schema_version TEXT NOT NULL,
                    source_event_id TEXT NOT NULL UNIQUE,
                    batch_id TEXT NOT NULL UNIQUE,
                    batch_json TEXT NOT NULL,
                    projection_fingerprint TEXT NOT NULL,
                    PRIMARY KEY (allocation_id, processing_position),
                    FOREIGN KEY (allocation_id)
                        REFERENCES testnet_admission_allocations(allocation_id)
                );
                CREATE TABLE IF NOT EXISTS testnet_admission_decisions (
                    campaign_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_identity TEXT NOT NULL,
                    decision_sequence INTEGER NOT NULL,
                    receipt_json TEXT NOT NULL,
                    PRIMARY KEY (campaign_id, idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS testnet_admission_order_owners (
                    account_scope_id TEXT NOT NULL,
                    generation_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    client_order_id TEXT NOT NULL,
                    venue_order_id TEXT,
                    managed_order_id TEXT NOT NULL,
                    command_id TEXT NOT NULL UNIQUE,
                    campaign_id TEXT NOT NULL,
                    grid_id TEXT NOT NULL,
                    allocation_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    manifest_id TEXT NOT NULL,
                    effective_profile_id TEXT NOT NULL,
                    epoch_id TEXT NOT NULL,
                    PRIMARY KEY (account_scope_id, generation_id, symbol, client_order_id),
                    UNIQUE (account_scope_id, generation_id, symbol, managed_order_id)
                );
                CREATE TABLE IF NOT EXISTS testnet_admission_outbox (
                    command_id TEXT PRIMARY KEY NOT NULL,
                    decision_sequence INTEGER NOT NULL,
                    command_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('PENDING', 'DISPATCHED'))
                );
                CREATE TABLE IF NOT EXISTS testnet_admission_follow_on_proofs (
                    command_id TEXT PRIMARY KEY NOT NULL
                        REFERENCES testnet_admission_outbox(command_id),
                    admission_json TEXT NOT NULL,
                    consequence_json TEXT NOT NULL,
                    preview_json TEXT NOT NULL,
                    authorization_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS testnet_admission_venue_rule_refreshes (
                    command_id TEXT PRIMARY KEY NOT NULL
                        REFERENCES testnet_admission_outbox(command_id),
                    pinned_rules_id TEXT NOT NULL,
                    refreshed_rules_id TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS testnet_campaign_stops (
                    scope TEXT PRIMARY KEY NOT NULL,
                    grid_id TEXT REFERENCES testnet_admission_allocations(grid_id),
                    requested_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS testnet_campaign_limits (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    policy_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS testnet_campaign_paired_slots (
                    source_command_id TEXT PRIMARY KEY NOT NULL,
                    grid_id TEXT NOT NULL,
                    consumed_by_command_id TEXT UNIQUE
                );
                CREATE TABLE IF NOT EXISTS testnet_admission_epoch_configurations (
                    epoch_id TEXT PRIMARY KEY NOT NULL,
                    allocation_id TEXT NOT NULL REFERENCES testnet_admission_allocations(allocation_id),
                    configuration_id TEXT NOT NULL,
                    configuration_json TEXT NOT NULL,
                    first_decision_sequence INTEGER NOT NULL
                );
                """
            )
            schema = connection.execute(
                "SELECT schema_version FROM testnet_admission_metadata WHERE singleton = 1"
            ).fetchone()
            if schema is not None and schema != (_STORE_SCHEMA,):
                raise ValueError("incompatible Testnet shared admission schema")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=30)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _json(payload: Any) -> str:
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def initialize_campaign(
        self,
        campaign_id: str,
        account_generation_id: str,
        *,
        initialized_at: DomainTime,
        campaign_limits: TestnetCampaignLimits | None = None,
    ) -> None:
        if not isinstance(campaign_id, str) or not campaign_id.strip():
            raise ValueError("campaign identity is required")
        if not isinstance(account_generation_id, str) or not account_generation_id.strip():
            raise ValueError("authenticated account generation identity is required")
        if not isinstance(initialized_at, DomainTime):
            raise TypeError("synthetic campaign time must be DomainTime")
        if campaign_limits is not None and type(campaign_limits) is not TestnetCampaignLimits:
            raise TypeError("Testnet campaign limits require the supported pinned policy")
        with closing(self._connect()) as probe:
            existing = probe.execute(
                "SELECT campaign_id, generation_id FROM testnet_admission_metadata WHERE singleton = 1"
            ).fetchone()
        if existing is not None and existing != (campaign_id, account_generation_id):
            raise ValueError("one active campaign per admission store; handover is unsupported")
        manifest = self._account_store.load_pinned_manifest(campaign_id, account_generation_id)
        if campaign_limits is not None:
            refusal = campaign_limits.manifest_refusal(manifest)
            if refusal is not None:
                raise ValueError(refusal)
        account_scope_id = testnet_account_scope_id(manifest)
        with closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT campaign_id, generation_id, manifest_id FROM testnet_admission_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                if existing is not None:
                    if existing != (campaign_id, account_generation_id, manifest.manifest_id):
                        raise ValueError(
                            "one active campaign per admission store; handover is unsupported"
                        )
                    pinned = connection.execute(
                        "SELECT policy_json FROM testnet_campaign_limits WHERE singleton = 1"
                    ).fetchone()
                    expected = (
                        None
                        if campaign_limits is None
                        else self._json(campaign_limits.to_payload())
                    )
                    if (None if pinned is None else pinned[0]) != expected:
                        raise ValueError("reopened campaign limits differ from the pinned policy")
                    connection.commit()
                    return
                connection.execute(
                    "INSERT INTO testnet_admission_metadata VALUES (1, ?, ?, ?, ?, ?, ?, 1, 0)",
                    (
                        _STORE_SCHEMA,
                        campaign_id,
                        account_generation_id,
                        account_scope_id,
                        manifest.manifest_id,
                        initialized_at.identity_payload(),
                    ),
                )
                if campaign_limits is not None:
                    connection.execute(
                        "INSERT INTO testnet_campaign_limits VALUES (1, ?)",
                        (self._json(campaign_limits.to_payload()),),
                    )
                for profile in manifest.grids:
                    binding = self._account_store.load_grid_run(
                        campaign_id, account_generation_id, profile.grid_id
                    )
                    allocation_id = binding.canonical_allocation_id
                    projection = AllocationProjection.initial(binding.run_id, allocation_id)
                    event_id = content_identity(
                        "testnet-synthetic-allocation-funding/v1",
                        {
                            "campaign_id": campaign_id,
                            "generation_id": account_generation_id,
                            "manifest_id": manifest.manifest_id,
                            "grid_id": profile.grid_id,
                            "allocation_id": allocation_id,
                        },
                    )
                    epoch_id = content_identity(
                        "testnet-synthetic-allocation-epoch/v1",
                        {"run_id": binding.run_id, "allocation_id": allocation_id},
                    )
                    batch = allocation_funding_batch(
                        run_id=binding.run_id,
                        allocation_id=allocation_id,
                        grid_plan_epoch_id=epoch_id,
                        source_event_id=event_id,
                        event_time=initialized_at,
                        processing_position=1,
                        assets={
                            "USDT": _native(profile.allocated_quote.decimal),
                        },
                    )
                    projection = apply_posting_batch(projection, batch)
                    connection.execute(
                        "INSERT INTO testnet_admission_allocations VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            allocation_id,
                            profile.grid_id,
                            binding.run_id,
                            profile.effective_profile_id,
                            self._json(_encode_projection(projection)),
                            projection.fingerprint,
                        ),
                    )
                    connection.execute(
                        "INSERT INTO testnet_admission_posting_batches VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            allocation_id,
                            batch.processing_position,
                            batch.schema_version,
                            batch.source_event_id,
                            batch.batch_id,
                            self._json(_encode_batch(batch)),
                            projection.fingerprint,
                        ),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def admit_paired_sell(
        self,
        proposal: TestnetGridProposal,
        decision_input: OrderDecisionInput,
        source_execution: TestnetExecution,
        safety: SafetyEvaluation,
        command: ManagedCommandIntent,
        preview: TestnetPlanPreview,
        authorization: TestnetPlanAuthorization,
        consequence_authorization: TestnetPlanConsequenceAuthorization,
        *,
        campaign_id: str,
        account_generation_id: str,
        idempotency_key: str,
        admitted_at: DomainTime,
        refreshed_venue_rules: VenueRuleEvidence | None = None,
    ) -> TestnetAdmissionReceipt:
        """Compatibility entry point for the canonical BUY-fill paired SELL."""
        return self.admit_fill_reaction(
            proposal,
            decision_input,
            source_execution,
            safety,
            command,
            preview,
            authorization,
            consequence_authorization,
            campaign_id=campaign_id,
            account_generation_id=account_generation_id,
            idempotency_key=idempotency_key,
            admitted_at=admitted_at,
            refreshed_venue_rules=refreshed_venue_rules,
        )

    def admit_fill_reaction(
        self,
        proposal: TestnetGridProposal,
        decision_input: OrderDecisionInput,
        source_execution: TestnetExecution,
        safety: SafetyEvaluation,
        command: ManagedCommandIntent,
        preview: TestnetPlanPreview,
        authorization: TestnetPlanAuthorization,
        consequence_authorization: TestnetPlanConsequenceAuthorization,
        *,
        campaign_id: str,
        account_generation_id: str,
        idempotency_key: str,
        admitted_at: DomainTime,
        refreshed_venue_rules: VenueRuleEvidence | None = None,
    ) -> TestnetAdmissionReceipt:
        """Atomically admit one proven canonical fill reaction.

        A paired SELL binds the already-created virtual order. A replacement
        BUY creates its exact quote reservation and paired headroom atomically.
        The venue order binding remains a post-ack SETTLE operation.
        """
        if type(proposal) is not TestnetGridProposal:
            raise TypeError("fill-reaction admission requires a canonical Testnet grid proposal")
        if type(decision_input) is not OrderDecisionInput:
            raise TypeError("fill-reaction admission requires a canonical fill decision input")
        if (
            decision_input.schema_version != "order-decision-input/v2"
            or type(decision_input.safety_evaluation) is not SafetyEvaluation
        ):
            raise TypeError(
                "fill-reaction admission requires a formal decision input with canonical safety"
            )
        if type(source_execution) is not TestnetExecution:
            raise TypeError(
                "fill-reaction admission requires authenticated Testnet execution evidence"
            )
        if type(safety) is not SafetyEvaluation:
            raise TypeError("fill-reaction admission requires canonical safety evaluation evidence")
        if type(command) is not ManagedCommandIntent:
            raise TypeError("fill-reaction admission requires a typed managed command")
        if (
            type(preview) is not TestnetPlanPreview
            or type(authorization) is not TestnetPlanAuthorization
            or type(consequence_authorization) is not TestnetPlanConsequenceAuthorization
        ):
            raise TypeError("fill-reaction admission requires exact operator and consequence proof")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("fill-reaction admission idempotency key is required")
        if not isinstance(admitted_at, DomainTime):
            raise TypeError("fill-reaction admission time must be DomainTime")

        binding = self._account_store.load_grid_run(
            campaign_id, account_generation_id, proposal.grid_id
        )
        manifest = self._account_store.load_pinned_manifest(campaign_id, account_generation_id)
        request_identity = _paired_request_identity(
            proposal=proposal,
            decision_input=decision_input,
            execution=source_execution,
            command=command,
            preview=preview,
            authorization=authorization,
            consequence_authorization=consequence_authorization,
            campaign_id=campaign_id,
            account_generation_id=account_generation_id,
            manifest_id=manifest.manifest_id,
        )
        with closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                metadata = connection.execute(
                    "SELECT campaign_id, generation_id, account_scope_id, manifest_id, decision_sequence "
                    "FROM testnet_admission_metadata WHERE singleton = 1"
                ).fetchone()
                if metadata is None or metadata[:4] != (
                    campaign_id,
                    account_generation_id,
                    binding.account_scope_id,
                    manifest.manifest_id,
                ):
                    raise ValueError("paired admission campaign identity is stale")
                self.require_placement_open(
                    connection,
                    proposal.grid_id,
                    epoch_id=proposal.epoch.epoch_id,
                    paired_command=command,
                    source_execution=source_execution,
                )
                previous = connection.execute(
                    "SELECT request_identity, receipt_json FROM testnet_admission_decisions "
                    "WHERE campaign_id = ? AND idempotency_key = ?",
                    (campaign_id, idempotency_key),
                ).fetchone()
                if previous is not None:
                    if previous[0] == request_identity:
                        connection.commit()
                        return _decode_receipt(json.loads(previous[1]))
                    return self._conflict_receipt(
                        campaign_id=campaign_id,
                        idempotency_key=idempotency_key,
                        request_identity=request_identity,
                        proposal=proposal,
                        sequence=int(metadata[4]),
                        reason="idempotency_key_conflict",
                    )

                profile = binding.profile
                if (
                    proposal.grid_id != profile.grid_id
                    or proposal.symbol != profile.symbol
                    or proposal.allocation_id != binding.canonical_allocation_id
                    or proposal.run_id != binding.run_id
                    or proposal.effective_profile_id != profile.effective_profile_id
                    or proposal.epoch.configuration != proposal.strategy_configuration
                    or proposal.strategy_configuration.symbol != profile.symbol
                    or proposal.strategy_configuration.fixed_quote_principal
                    != profile.principal_quote
                    or proposal.strategy_configuration.maximum_quote_capital
                    != profile.allocated_quote
                    or proposal.strategy_configuration.fee_reserve != profile.fee_reserve_quote
                ):
                    raise ValueError("paired proposal differs from its pinned Testnet profile")
                allocation = self._allocation_projection(
                    connection, binding.canonical_allocation_id
                )
                shared_open_buy = _sum_active_buy_reservations(self._all_allocations(connection))
                remaining_before = max(
                    Fraction(0),
                    Fraction(manifest.max_open_buy_notional.decimal) - shared_open_buy,
                )
                if (
                    decision_input.schema_version not in {"order-decision-input/v2"}
                    or decision_input.run_id != binding.run_id
                    or decision_input.allocation_id != binding.canonical_allocation_id
                    or decision_input.epoch != proposal.epoch
                    or decision_input.allocation.fingerprint != allocation.fingerprint
                    or decision_input.cause.kind is not DecisionKind.FILL
                    or decision_input.cause.fill_id != source_execution.execution_identity
                    or decision_input.cause.event_id != source_execution.execution_identity
                    or decision_input.cause.generation_id != account_generation_id
                    or decision_input.safety_evaluation != safety
                    or decision_input.transition_evaluation is None
                ):
                    raise ValueError(
                        "paired decision input is stale or unbound to its source execution"
                    )
                # The canonical fill decision authorizes a backed paired SELL
                # separately from placement of new exposure. The exact command,
                # source fill, lot and reservation are verified below.
                if not _permits_fill_command(safety, admitted_at, source_execution.side, command):
                    raise ValueError(
                        "current safety evidence does not authorize fill-reaction placement"
                    )
                rules_age = admitted_at.value - proposal.epoch.venue_rules.observed_at.value
                if refreshed_venue_rules is None and (
                    rules_age < timedelta(0)
                    or rules_age > timedelta(seconds=VENUE_RULE_MAX_AGE_SECONDS)
                ):
                    raise ValueError("fill-reaction venue rule evidence is stale at admission")
                if refreshed_venue_rules is not None:
                    self._validate_refreshed_venue_rules(
                        proposal.epoch.venue_rules,
                        refreshed_venue_rules,
                        symbol=profile.symbol,
                        admitted_at=admitted_at,
                    )
                if (
                    source_execution.environment != "testnet"
                    or source_execution.account_scope_id != binding.account_scope_id
                    or source_execution.generation_id != account_generation_id
                    or source_execution.symbol != profile.symbol
                    or source_execution.side not in {"BUY", "SELL"}
                    or source_execution.managed_order_id is None
                    or source_execution.received_time.value > admitted_at.value
                ):
                    raise ValueError("source execution is outside the fill-reaction account scope")
                source_owner_rows = connection.execute(
                    "SELECT account_scope_id, generation_id, symbol, client_order_id, venue_order_id, "
                    "managed_order_id, command_id, campaign_id, grid_id, allocation_id, run_id, "
                    "manifest_id, effective_profile_id, epoch_id FROM testnet_admission_order_owners "
                    "WHERE account_scope_id = ? AND generation_id = ? AND symbol = ? "
                    "AND (client_order_id = ? OR venue_order_id = ?)",
                    (
                        binding.account_scope_id,
                        account_generation_id,
                        profile.symbol,
                        source_execution.client_order_id,
                        source_execution.venue_order_id,
                    ),
                ).fetchall()
                if len(source_owner_rows) != 1:
                    raise ValueError("source execution has no unique durable order owner")
                source_owner = TestnetOrderOwner(*source_owner_rows[0])
                if (
                    (
                        source_execution.client_order_id is not None
                        and source_owner.client_order_id != source_execution.client_order_id
                    )
                    or source_owner.managed_order_id != source_execution.managed_order_id
                    or source_owner.campaign_id != campaign_id
                    or source_owner.grid_id != profile.grid_id
                    or source_owner.allocation_id != binding.canonical_allocation_id
                    or source_owner.run_id != binding.run_id
                    or source_owner.manifest_id != manifest.manifest_id
                    or source_owner.epoch_id != proposal.epoch.epoch_id
                    or source_owner.venue_order_id not in {None, source_execution.venue_order_id}
                ):
                    raise ValueError(
                        "source execution ownership differs from its durable order binding"
                    )
                fill = _unique(
                    allocation.fills,
                    lambda item: item.fill_id == source_execution.execution_identity,
                )
                source_order = _unique(
                    allocation.managed_orders,
                    lambda item: item.order_id == source_owner.managed_order_id,
                )
                from gridlab.canonical.order_decisions import is_terminal_partial_buy

                if (
                    fill is None
                    or source_order is None
                    or fill.order_id != source_owner.managed_order_id
                    or fill.side != source_execution.side
                    or not (
                        (
                            fill.order_state is ManagedOrderState.FILLED
                            and source_order.state is ManagedOrderState.FILLED
                        )
                        or (
                            source_execution.side == "BUY"
                            and is_terminal_partial_buy(allocation, fill)
                            and self._retiring_owner(
                                connection,
                                proposal.grid_id,
                                proposal.epoch.epoch_id,
                                command,
                                source_execution,
                            )
                        )
                    )
                    or fill.grid_plan_epoch_id != proposal.epoch.epoch_id
                    or fill.lot_id != source_order.lot_id
                    or fill.base_quantity != source_execution.last_base_quantity.decimal
                    or fill.quote_quantity != source_execution.last_quote_quantity.decimal
                    or fill.fee_quantity != source_execution.commission_quantity.decimal
                    or (
                        source_execution.commission_asset is not None
                        and fill.fee_asset != source_execution.commission_asset
                    )
                ):
                    raise ValueError(
                        "execution does not match one unique settled BUY fill"
                        if source_execution.side == "BUY"
                        else "execution does not match one unique settled SELL fill"
                    )

                decision = decide_fill_reaction(decision_input)
                if decision.refusal_reason is not None or len(decision.intents) != 1:
                    raise ValueError("canonical fill reaction did not yield one placement intent")
                exact = decision.intents[0]
                expected_command = testnet_command_for_fill_reaction(
                    exact,
                    decision_id=decision.decision_id,
                    source_execution_identity=source_execution.execution_identity,
                )
                if (
                    exact.role not in {"paired_sell", "replacement_buy"}
                    or (
                        exact.role == "paired_sell"
                        and (exact.side != "SELL" or source_execution.side != "BUY")
                    )
                    or (
                        exact.role == "replacement_buy"
                        and (exact.side != "BUY" or source_execution.side != "SELL")
                    )
                    or (
                        exact.role == "paired_sell"
                        and exact.origin_order_id != source_owner.managed_order_id
                    )
                    or (exact.role == "paired_sell" and exact.lot_id != fill.lot_id)
                    or exact.cause_id != source_execution.execution_identity
                    or command != expected_command
                ):
                    raise ValueError("command differs from the canonical fill reaction")
                if exact.role == "replacement_buy":
                    # The canonical completed cycle already owns the replacement
                    # BUY order and its quote reservation. Prove that backing
                    # before creating the venue owner; never post a duplicate
                    # reservation for the same immutable managed order.
                    replacement_order = _unique(
                        allocation.managed_orders,
                        lambda item: item.order_id == command.managed_order_id,
                    )
                    replacement_reservation = _unique(
                        allocation.reservations,
                        lambda item: (
                            item.order_id == command.managed_order_id
                            and item.native_asset == manifest.quote_asset
                            and item.state in _EFFECTIVE_RESERVATION_STATES
                        ),
                    )
                    if (
                        replacement_order is None
                        or replacement_order.state is not ManagedOrderState.ACTIVE
                        or replacement_order.side != "BUY"
                        or replacement_order.rung_id != exact.rung_id
                        or replacement_order.fixed_quote_principal
                        != exact.fixed_quote_principal.decimal
                        or replacement_reservation is not None
                        or not allocation.last_invariants.passed
                    ):
                        raise ValueError(
                            "replacement BUY virtual order is stale or already has a quote reservation"
                        )
                max_open_orders = proposal.epoch.venue_rules.max_open_orders
                effective_order_count = (
                    sum(
                        order.state in _EFFECTIVE_ORDER_STATES
                        for order in allocation.managed_orders
                    )
                    + proposal.epoch.venue_rules.foreign_open_orders
                )
                # Both canonical fill reactions already have virtual active
                # orders in this allocation projection before venue binding.
                required_extra = 0
                if (
                    max_open_orders is None
                    or effective_order_count + required_extra > max_open_orders
                ):
                    raise ValueError(
                        "current symbol open-order evidence cannot support fill-reaction admission"
                    )
                source_command = self._owner_command(connection, source_owner.command_id)
                source_follow_on_proof = connection.execute(
                    "SELECT admission_json, consequence_json FROM testnet_admission_follow_on_proofs "
                    "WHERE command_id = ?",
                    (source_owner.command_id,),
                ).fetchone()
                source_follow_on_authorized = False
                if (
                    source_command.exact_order_intent is not None
                    and source_command.exact_order_intent.role in {"paired_sell", "replacement_buy"}
                ):
                    if source_follow_on_proof is None:
                        raise ValueError(
                            "fill-reaction source has no durable follow-on authorization"
                        )
                    source_admission = _decode_fill_reaction_admission(
                        json.loads(source_follow_on_proof[0])
                    )
                    source_consequence = TestnetPlanConsequenceAuthorization.from_payload(
                        json.loads(source_follow_on_proof[1])
                    )
                    source_role = source_command.exact_order_intent.role
                    source_side = "BUY" if source_role == "paired_sell" else "SELL"
                    if (
                        source_admission.intent != source_command
                        or source_consequence.intent_command_id != source_command.command_id
                        or source_consequence.role != source_role
                        or source_consequence.source_execution_side != source_side
                        or source_admission.consequence_proof_id != source_consequence.proof_id
                    ):
                        raise ValueError(
                            "fill-reaction source follow-on authorization is inconsistent"
                        )
                    source_follow_on_authorized = True
                self._validate_paired_plan_proof(
                    proposal=proposal,
                    binding=binding,
                    source_owner=source_owner,
                    source_command=source_command,
                    source_execution=source_execution,
                    safety=safety,
                    decision=decision,
                    command=command,
                    preview=preview,
                    authorization=authorization,
                    consequence_authorization=consequence_authorization,
                    admitted_at=admitted_at,
                    intent_role=exact.role,
                    source_follow_on_authorized=source_follow_on_authorized,
                )
                existing_pair = connection.execute(
                    "SELECT command_id FROM testnet_admission_order_owners WHERE account_scope_id = ? "
                    "AND generation_id = ? AND symbol = ? AND managed_order_id = ?",
                    (
                        binding.account_scope_id,
                        account_generation_id,
                        profile.symbol,
                        command.managed_order_id,
                    ),
                ).fetchone()
                if existing_pair is not None:
                    refusal = (
                        "paired_order_already_admitted"
                        if exact.role == "paired_sell"
                        else "fill_reaction_order_already_admitted"
                    )
                else:
                    refusal = None
                if refusal is None:
                    refusal = self._campaign_limit_refusal(
                        connection,
                        command=command,
                        profile=profile,
                        manifest=manifest,
                        reserve_paired_slot=exact.role == "replacement_buy",
                        consume_pair_source_id=(
                            source_owner.command_id if exact.role == "paired_sell" else None
                        ),
                    )
                sequence = int(metadata[4]) + 1
                client_id = managed_client_order_id(command)
                admission = None
                replacement_batch = None
                if refusal is None:
                    if exact.role == "replacement_buy":
                        source_event_id = content_identity(
                            "testnet-fill-reaction-source-event/v1",
                            {"campaign_id": campaign_id, "idempotency_key": idempotency_key},
                        )
                        replacement_batch = build_order_reservation_batch(
                            run_id=exact.run_id,
                            allocation_id=exact.allocation_id,
                            epoch_id=exact.epoch_id,
                            source_event_id=source_event_id,
                            event_time=admitted_at,
                            processing_position=allocation.processing_position + 1,
                            order_id=command.managed_order_id,
                            reservation_id=content_identity(
                                "testnet-grid-order-reservation/v1",
                                {
                                    "campaign_id": exact.run_id,
                                    "managed_order_id": command.managed_order_id,
                                },
                            ),
                            side="BUY",
                            base_asset=profile.symbol.removesuffix(manifest.quote_asset),
                            quote_asset=manifest.quote_asset,
                            requested_base_quantity=_native(exact.base_quantity.decimal),
                            fixed_quote_principal=_native(exact.fixed_quote_principal.decimal),
                            reservation_quote_amount=_native(
                                _fraction_decimal(_intent_notional(exact))
                            ),
                            fee_asset=manifest.quote_asset,
                            fee_rate=ExactDecimal.parse(
                                format(proposal.strategy_configuration.maker_fee.decimal, "f"),
                                kind="rate",
                            ),
                            lot_id=replacement_order.lot_id,
                            origin_epoch_id=exact.epoch_id,
                        )
                        next_allocation = apply_posting_batch(allocation, replacement_batch)
                        if not next_allocation.last_invariants.passed:
                            raise ValueError(
                                "replacement BUY quote reservation failed canonical allocation invariants"
                            )
                        if (
                            next_allocation.balance(manifest.quote_asset, Account.AVAILABLE)
                            < profile.fee_reserve_quote.decimal
                        ):
                            raise ValueError("replacement BUY would consume protected fee headroom")
                        self._append_batch(connection, replacement_batch, next_allocation)
                    admission = TestnetFillReactionAdmissionV1(
                        schema_version="testnet-fill-reaction-admission/v1",
                        account_scope_id=binding.account_scope_id,
                        generation_id=account_generation_id,
                        preview_digest=preview.preview_digest,
                        authorization_id=authorization.authorization_id,
                        source_execution_identity=source_execution.execution_identity,
                        source_managed_order_id=source_owner.managed_order_id,
                        decision_fingerprint=decision.decision_id,
                        safety_fingerprint=safety.fingerprint,
                        consequence_proof_id=consequence_authorization.proof_id,
                        intent=command,
                    )
                    connection.execute(
                        "INSERT INTO testnet_admission_order_owners VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            binding.account_scope_id,
                            account_generation_id,
                            profile.symbol,
                            client_id,
                            command.managed_order_id,
                            command.command_id,
                            campaign_id,
                            profile.grid_id,
                            binding.canonical_allocation_id,
                            binding.run_id,
                            manifest.manifest_id,
                            profile.effective_profile_id,
                            exact.epoch_id,
                        ),
                    )
                    connection.execute(
                        "INSERT INTO testnet_admission_outbox VALUES (?, ?, ?, 'PENDING')",
                        (command.command_id, sequence, self._json(_encode_intent(command))),
                    )
                    if refreshed_venue_rules is not None:
                        connection.execute(
                            "INSERT INTO testnet_admission_venue_rule_refreshes VALUES (?, ?, ?, ?, ?)",
                            (
                                command.command_id,
                                proposal.epoch.venue_rules.evidence_id,
                                refreshed_venue_rules.evidence_id,
                                self._json(identity_payload(refreshed_venue_rules)),
                                admitted_at.identity_payload(),
                            ),
                        )
                    connection.execute(
                        "INSERT INTO testnet_admission_follow_on_proofs VALUES (?, ?, ?, ?, ?)",
                        (
                            command.command_id,
                            self._json(_encode_fill_reaction_admission(admission)),
                            self._json(consequence_authorization.to_payload()),
                            self._json(preview.to_payload()),
                            self._json(authorization.to_payload()),
                        ),
                    )
                    if exact.role == "paired_sell":
                        consumed = connection.execute(
                            "UPDATE testnet_campaign_paired_slots SET consumed_by_command_id = ? "
                            "WHERE source_command_id = ? AND consumed_by_command_id IS NULL",
                            (command.command_id, source_owner.command_id),
                        ).rowcount
                        if (
                            consumed != 1
                            and connection.execute(
                                "SELECT 1 FROM testnet_campaign_limits WHERE singleton = 1"
                            ).fetchone()
                            is not None
                        ):
                            raise ValueError("paired SELL lacks its reserved campaign intent slot")
                    else:
                        connection.execute(
                            "INSERT INTO testnet_campaign_paired_slots VALUES (?, ?, NULL)",
                            (command.command_id, profile.grid_id),
                        )
                receipt = TestnetAdmissionReceipt(
                    schema_version="testnet-admission-receipt/v1",
                    campaign_id=campaign_id,
                    idempotency_key=idempotency_key,
                    request_identity=request_identity,
                    decision_sequence=sequence,
                    admitted=refusal is None,
                    reason=refusal,
                    command=command if refusal is None else None,
                    client_order_id=client_id if refusal is None else None,
                    allocation_id=binding.canonical_allocation_id,
                    run_id=binding.run_id,
                    processing_position=(
                        None if replacement_batch is None else replacement_batch.processing_position
                    ),
                    posting_batch_id=(
                        None if replacement_batch is None else replacement_batch.batch_id
                    ),
                    remaining_shared_buy_headroom=_quote(remaining_before),
                    fill_reaction_admission=admission,
                    consequence_authorization=consequence_authorization if admission else None,
                )
                connection.execute(
                    "INSERT INTO testnet_admission_decisions VALUES (?, ?, ?, ?, ?)",
                    (
                        campaign_id,
                        idempotency_key,
                        request_identity,
                        sequence,
                        self._json(_encode_receipt(receipt)),
                    ),
                )
                connection.execute(
                    "UPDATE testnet_admission_metadata SET decision_sequence = ? WHERE singleton = 1",
                    (sequence,),
                )
                connection.commit()
                return receipt
            except Exception:
                connection.rollback()
                raise

    @staticmethod
    def _validate_refreshed_venue_rules(
        pinned: VenueRuleEvidence,
        refreshed: VenueRuleEvidence,
        *,
        symbol: str,
        admitted_at: DomainTime,
    ) -> None:
        if type(refreshed) is not VenueRuleEvidence:
            raise TypeError("refreshed venue rules must be canonical venue-rule evidence")
        normalized = replace(refreshed, observed_at=pinned.observed_at, source=pinned.source)
        if normalized != pinned:
            raise ValueError("refreshed venue rules differ from the pinned epoch filters or status")
        age = admitted_at.value - refreshed.observed_at.value
        if age < timedelta(0) or age > timedelta(seconds=VENUE_RULE_MAX_AGE_SECONDS):
            raise ValueError("refreshed venue rule evidence is stale at admission")
        stream = refreshed.source.stream.casefold()
        if (
            refreshed.environment != "testnet"
            or refreshed.source.system != "binance-testnet"
            or "exchangeinfo" not in stream
            or symbol.casefold() not in stream
        ):
            raise ValueError(
                "refreshed venue rule evidence lacks current Binance Testnet exchangeInfo provenance"
            )

    @staticmethod
    def _validate_paired_plan_proof(
        *,
        proposal,
        binding,
        source_owner,
        source_command,
        source_execution,
        safety,
        decision,
        command,
        preview,
        authorization,
        consequence_authorization,
        admitted_at,
        intent_role="paired_sell",
        source_follow_on_authorized=False,
    ) -> None:
        rules = proposal.epoch.venue_rules
        profile = binding.profile
        if (
            preview.schema_version != "testnet-plan-preview/v2"
            or preview.preview_digest != authorization.preview_digest
            or preview.epoch_id != proposal.epoch.epoch_id
            or preview.symbol != profile.symbol
            or preview.generation_id != binding.generation_id
            or preview.venue_rules_id != rules.evidence_id
            or preview.run_id != binding.run_id
            or preview.allocation_id != binding.canonical_allocation_id
            or preview.configuration_id != proposal.strategy_configuration.configuration_id
            or preview.risk_limits_identity != authorization.risk_limits_identity
            or authorization.schema_version != "testnet-plan-authorization/v2"
            or authorization.generation_id != binding.generation_id
            or authorization.epoch_id != proposal.epoch.epoch_id
            or authorization.run_id != binding.run_id
            or authorization.allocation_id != binding.canonical_allocation_id
        ):
            raise ValueError(
                "paired order operator preview and authorization are stale or mismatched"
            )
        if (
            intent_role == "paired_sell"
            and source_command.exact_order_intent is not None
            and source_command.exact_order_intent.role == "initial_buy"
        ):
            original_order = next(
                (
                    item
                    for item in preview.order_intents
                    if item.managed_order_id == source_owner.managed_order_id
                    and item.client_order_id == source_owner.client_order_id
                ),
                None,
            )
            if (
                original_order is None
                or original_order.intent_fingerprint
                not in authorization.allowed_intent_fingerprints
            ):
                raise ValueError("source BUY is not a member of the operator-authorized plan")
            if not authorization.covers_intent(
                source_command,
                symbol=profile.symbol,
                generation_id=binding.generation_id,
                rules=rules,
                aggressive_allowed=False,
                at=admitted_at,
                run_id=binding.run_id,
                allocation_id=binding.canonical_allocation_id,
                configuration_id=proposal.strategy_configuration.configuration_id,
                risk_limits_identity=preview.risk_limits_identity,
            ):
                raise ValueError("source BUY is not covered by the original operator authorization")
        elif (
            intent_role == "paired_sell"
            and source_follow_on_authorized
            and (
                source_command.side == "BUY"
                and source_command.exact_order_intent is not None
                and source_command.exact_order_intent.role == "replacement_buy"
                and source_execution.side == "BUY"
            )
        ):
            pass
        elif intent_role == "replacement_buy":
            if (
                source_command.side != "SELL"
                or source_command.exact_order_intent is None
                or source_command.exact_order_intent.role != "paired_sell"
                or source_execution.side != "SELL"
                or not source_follow_on_authorized
            ):
                raise ValueError("replacement BUY must follow an owned paired SELL execution")
        else:
            raise ValueError(
                "paired SELL source BUY lacks its original or durable replacement authorization"
            )
        if (
            consequence_authorization.source_execution_identity
            != source_execution.execution_identity
            or consequence_authorization.source_managed_order_id != source_owner.managed_order_id
            or consequence_authorization.source_execution_side != source_execution.side
            or consequence_authorization.source_symbol != profile.symbol
            or consequence_authorization.intent_command_id != command.command_id
            or decision.intents[0].cause_id != source_execution.execution_identity
            or consequence_authorization.role != intent_role
        ):
            raise ValueError(
                "paired SELL consequence proof does not bind the settled BUY source"
                if intent_role == "paired_sell"
                else "replacement BUY consequence proof does not bind the settled SELL source"
            )
        if not authorization.covers_intent(
            command,
            symbol=profile.symbol,
            generation_id=binding.generation_id,
            rules=rules,
            aggressive_allowed=False,
            at=admitted_at,
            run_id=binding.run_id,
            allocation_id=binding.canonical_allocation_id,
            configuration_id=proposal.strategy_configuration.configuration_id,
            risk_limits_identity=preview.risk_limits_identity,
            consequence_authorization=consequence_authorization,
        ):
            raise ValueError(
                "operator authorization does not cover the fill-reaction consequence proof"
            )

    @staticmethod
    def _owner_command(connection: sqlite3.Connection, command_id: str) -> ManagedCommandIntent:
        row = connection.execute(
            "SELECT command_json FROM testnet_admission_outbox WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        if row is None:
            raise ValueError("durable source owner has no command in the Testnet outbox")
        return _decode_intent(json.loads(row[0]))

    @property
    def account_store(self) -> SQLiteTestnetAccountStore:
        """The pinned identity store sharing this SQLite database."""
        return self._account_store

    def request_stop(self, *, grid_id: str | None, requested_at: DomainTime) -> TestnetCampaignStop:
        if not isinstance(requested_at, DomainTime):
            raise TypeError("Testnet STOP requires its operator request time")
        scope = "account" if grid_id is None else f"grid:{grid_id}"
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (
                connection.execute(
                    "SELECT 1 FROM testnet_admission_metadata WHERE singleton=1"
                ).fetchone()
                is None
            ):
                raise ValueError("Testnet STOP requires an initialized campaign")
            if (
                grid_id is not None
                and connection.execute(
                    "SELECT 1 FROM testnet_admission_allocations WHERE grid_id=?", (grid_id,)
                ).fetchone()
                is None
            ):
                raise ValueError("Testnet STOP grid is outside the pinned campaign")
            connection.execute(
                "INSERT OR IGNORE INTO testnet_campaign_stops VALUES (?, ?, ?)",
                (scope, grid_id, requested_at.identity_payload()),
            )
            row = connection.execute(
                "SELECT grid_id, requested_at FROM testnet_campaign_stops WHERE scope=?",
                (scope,),
            ).fetchone()
            return self._decode_stop(row)

    @staticmethod
    def _decode_stop(row: tuple[str | None, str]) -> TestnetCampaignStop:
        return TestnetCampaignStop(
            row[0], DomainTime(datetime.fromisoformat(row[1].replace("Z", "+00:00")))
        )

    @contextmanager
    def control_reads(self):
        """One read-only owner connection. Every SELECT sees the latest committed STOP."""
        if getattr(self._control, "reader", None) is not None:
            raise RuntimeError("control reader already active")
        with closing(self._connect()) as reader:
            reader.isolation_level = None
            reader.execute("PRAGMA query_only=ON")
            self._control.reader = reader
            try:
                yield reader
            finally:
                del self._control.reader

    def _stop_reader(self):
        reader = getattr(self._control, "reader", None)
        return nullcontext(reader) if reader is not None else closing(self._connect())

    def stopped_grids(self, grid_ids: tuple[str, ...]) -> frozenset[str]:
        """One coherent telemetry snapshot. Admission still checks within its transaction."""
        with self._stop_reader() as connection:
            rows = connection.execute(
                "SELECT scope, grid_id, requested_at FROM testnet_campaign_stops"
            ).fetchall()
        scopes = set()
        for scope, grid_id, requested_at in rows:
            self._decode_stop((grid_id, requested_at))
            scopes.add(scope)
        if "account" in scopes:
            return frozenset(grid_ids)
        return frozenset(grid_id for grid_id in grid_ids if f"grid:{grid_id}" in scopes)

    def stop_for_grid(self, grid_id: str) -> TestnetCampaignStop | None:
        with self._stop_reader() as connection:
            return self.active_stop(connection, grid_id)

    @staticmethod
    def active_stop(connection: sqlite3.Connection, grid_id: str) -> TestnetCampaignStop | None:
        row = connection.execute(
            "SELECT grid_id, requested_at FROM testnet_campaign_stops "
            "WHERE scope IN ('account', ?) ORDER BY scope LIMIT 1",
            (f"grid:{grid_id}",),
        ).fetchone()
        return None if row is None else SQLiteTestnetAdmissionStore._decode_stop(row)

    def bind_reconciled_epoch(self, journal) -> None:
        """Bind only a locally activated, financially assessed successor. Lost on reopen."""
        from gridlab.runtime.testnet_epoch_journal import SQLiteEpochJournal

        if type(journal) is not SQLiteEpochJournal or journal._path != self._path.resolve():
            raise ValueError("foreign epoch authority")
        with journal._transaction() as db:
            current = journal._latest(db)
            if (
                not current
                or current.phase != "ACTIVE"
                or current != journal._owned
                or not current.evidence_id
                or not journal._assessment(db, current)
            ):
                raise ValueError("fresh coordinated epoch activation required")
            journal._guard(db)
            _, grid_id, run_id = journal._scope
            self._epoch_authorities[grid_id] = (
                run_id,
                current.successor_epoch_id,
                current.evidence_id,
            )

    @staticmethod
    def _retiring_owner(
        connection: sqlite3.Connection,
        grid_id: str,
        epoch_id: str,
        command: ManagedCommandIntent,
        execution: TestnetExecution | None,
    ) -> bool:
        exact = command.exact_order_intent
        if not (
            exact
            and exact.role == "paired_sell"
            and command.side == "SELL"
            and exact.side == "SELL"
        ):
            return False
        args: tuple[str, ...]
        if execution is None:
            clause = "slot.consumed_by_command_id=?"
            args = (command.command_id,)
        else:
            if execution.side != "BUY":
                return False
            clause = "slot.consumed_by_command_id IS NULL AND o.symbol=? AND o.venue_order_id=?"
            args = (execution.symbol, execution.venue_order_id)
        rows = connection.execute(
            """SELECT o.managed_order_id, h.buys FROM testnet_admission_order_owners o
               JOIN testnet_epoch_handoffs h ON h.run_id=o.run_id AND h.source=o.epoch_id
               JOIN testnet_campaign_paired_slots slot ON slot.source_command_id=o.command_id
               JOIN testnet_campaign_cancellations c ON c.placement_command_id=o.command_id
               JOIN testnet_retiring_buys b ON b.placement_command_id=o.command_id
               WHERE h.phase='CANCELLING' AND c.state='RECONCILED' AND b.source_epoch=o.epoch_id
                 AND o.grid_id=? AND slot.grid_id=o.grid_id AND o.epoch_id=? AND """
            + clause,
            (grid_id, epoch_id, *args),
        ).fetchall()
        return (
            len(rows) == 1
            and rows[0][0] == exact.origin_order_id
            and rows[0][0] in json.loads(rows[0][1])
        )

    def require_placement_open(
        self,
        connection: sqlite3.Connection,
        grid_id: str,
        *,
        epoch_id: str | None = None,
        paired_command: ManagedCommandIntent | None = None,
        source_execution: TestnetExecution | None = None,
    ) -> None:
        stop = self.active_stop(connection, grid_id)
        if stop is not None:
            scope = "account" if stop.grid_id is None else "grid"
            raise ValueError(f"{scope} STOP inhibits Testnet placement")
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_epoch_handoffs'"
        ).fetchone():
            transition = connection.execute(
                """SELECT h.phase,h.successor,h.run_id,h.evidence,h.source,h.plan FROM testnet_epoch_handoffs h
                   JOIN testnet_admission_allocations a ON a.run_id=h.run_id
                   WHERE a.grid_id=? ORDER BY h.sequence DESC LIMIT 1""",
                (grid_id,),
            ).fetchone()
            if transition is not None:
                phase, successor, run, evidence, source, plan = transition
                if (
                    phase == "CANCELLING"
                    and epoch_id
                    and source == epoch_id
                    and paired_command
                    and self._retiring_owner(
                        connection, grid_id, epoch_id, paired_command, source_execution
                    )
                ):
                    return
                if (
                    phase != "ACTIVE"
                    or successor != epoch_id
                    or not evidence
                    or self._epoch_authorities.get(grid_id) != (run, successor, evidence)
                ):
                    raise ValueError("unreconciled or obsolete epoch inhibits Testnet placement")
                assessment = connection.execute(
                    """SELECT decision FROM testnet_epoch_assessments
                       WHERE run_id=? AND source=? ORDER BY sequence DESC LIMIT 1""",
                    (run, source),
                ).fetchone()
                decision = json.loads(plan)
                if (
                    not assessment
                    or assessment[0] != plan
                    or decision.get("checkpoint") != evidence
                    or decision.get("evaluation", {}).get("proposed_epoch_id") != successor
                ):
                    raise ValueError("epoch has no matching financial decision")

    def admit(
        self,
        proposal: TestnetGridProposal,
        exact_intent: ExactOrderIntent,
        *,
        campaign_id: str,
        account_generation_id: str,
        idempotency_key: str,
        admitted_at: DomainTime,
    ) -> TestnetAdmissionReceipt:
        if type(proposal) is not TestnetGridProposal or type(exact_intent) is not ExactOrderIntent:
            raise TypeError("Testnet admission requires a canonical grid proposal and exact intent")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("admission idempotency key is required")
        if not isinstance(admitted_at, DomainTime):
            raise TypeError("Testnet admission time must be DomainTime")
        binding = self._account_store.load_grid_run(
            campaign_id, account_generation_id, proposal.grid_id
        )
        manifest = self._account_store.load_pinned_manifest(campaign_id, account_generation_id)
        profile = binding.profile
        request_identity = _request_identity(
            proposal=proposal,
            exact_intent=exact_intent,
            campaign_id=campaign_id,
            account_generation_id=account_generation_id,
            manifest_id=manifest.manifest_id,
        )
        with closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                metadata = connection.execute(
                    "SELECT campaign_id, generation_id, account_scope_id, manifest_id, decision_sequence "
                    "FROM testnet_admission_metadata WHERE singleton = 1"
                ).fetchone()
                if metadata is None or metadata[:4] != (
                    campaign_id,
                    account_generation_id,
                    binding.account_scope_id,
                    manifest.manifest_id,
                ):
                    raise ValueError("admission campaign identity is not initialized or is stale")
                self.require_placement_open(
                    connection, proposal.grid_id, epoch_id=proposal.epoch.epoch_id
                )
                previous = connection.execute(
                    "SELECT request_identity, receipt_json FROM testnet_admission_decisions "
                    "WHERE campaign_id = ? AND idempotency_key = ?",
                    (campaign_id, idempotency_key),
                ).fetchone()
                if previous is not None:
                    if previous[0] == request_identity:
                        connection.commit()
                        return _decode_receipt(json.loads(previous[1]))
                    return self._conflict_receipt(
                        campaign_id=campaign_id,
                        idempotency_key=idempotency_key,
                        request_identity=request_identity,
                        proposal=proposal,
                        sequence=int(metadata[4]),
                        reason="idempotency_key_conflict",
                    )
                self._validate_proposal(
                    proposal=proposal,
                    exact_intent=exact_intent,
                    binding=binding,
                    manifest=manifest,
                    admitted_at=admitted_at,
                )
                allocation = self._allocation_projection(
                    connection, binding.canonical_allocation_id
                )
                all_allocations = self._all_allocations(connection)
                sequence = int(metadata[4]) + 1
                self._record_epoch_configuration(connection, proposal, sequence)
                shared_open_buy = _sum_active_buy_reservations(all_allocations)
                cap = Fraction(manifest.max_open_buy_notional.decimal)
                remaining_before = max(Fraction(0), cap - shared_open_buy)
                remaining = _quote(remaining_before)
                prior_order = connection.execute(
                    "SELECT command_id FROM testnet_admission_order_owners "
                    "WHERE account_scope_id = ? AND generation_id = ? AND symbol = ? AND managed_order_id = ?",
                    (
                        binding.account_scope_id,
                        account_generation_id,
                        proposal.symbol,
                        testnet_managed_order_id_for_exact_intent(exact_intent),
                    ),
                ).fetchone()
                command = testnet_command_for_proposal(proposal, exact_intent)
                refusal = (
                    "exact_intent_already_admitted"
                    if prior_order
                    else self._admission_refusal(
                        proposal=proposal,
                        exact_intent=exact_intent,
                        profile=profile,
                        allocation=allocation,
                        manifest=manifest,
                        shared_open_buy=shared_open_buy,
                    )
                )
                if refusal is None:
                    refusal = self._campaign_limit_refusal(
                        connection,
                        command=command,
                        profile=profile,
                        manifest=manifest,
                        reserve_paired_slot=exact_intent.side == "BUY",
                    )
                client_id = None
                position = None
                batch_id = None
                if refusal is None:
                    client_id = managed_client_order_id(command)
                    source_event_id = content_identity(
                        "testnet-admission-source-event/v1",
                        {"campaign_id": campaign_id, "idempotency_key": idempotency_key},
                    )
                    position = allocation.processing_position + 1
                    batch = _reservation_batch(
                        proposal=proposal,
                        profile=profile,
                        intent=exact_intent,
                        managed_order_id=command.managed_order_id,
                        source_event_id=source_event_id,
                        event_time=admitted_at,
                        processing_position=position,
                    )
                    next_allocation = apply_posting_batch(allocation, batch)
                    if not next_allocation.last_invariants.passed:
                        raise ValueError(
                            "Testnet admission reservation failed canonical allocation invariants"
                        )
                    if (
                        next_allocation.balance("USDT", Account.AVAILABLE)
                        < profile.fee_reserve_quote.decimal
                    ):
                        raise ValueError(
                            "canonical reservation would consume protected fee headroom"
                        )
                    batch_id = batch.batch_id
                    connection.execute(
                        "INSERT INTO testnet_admission_order_owners VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            binding.account_scope_id,
                            account_generation_id,
                            proposal.symbol,
                            client_id,
                            command.managed_order_id,
                            command.command_id,
                            campaign_id,
                            profile.grid_id,
                            binding.canonical_allocation_id,
                            binding.run_id,
                            manifest.manifest_id,
                            profile.effective_profile_id,
                            exact_intent.epoch_id,
                        ),
                    )
                    self._append_batch(connection, batch, next_allocation)
                    remaining = _quote(
                        max(Fraction(0), cap - shared_open_buy - _intent_notional(exact_intent))
                    )
                    connection.execute(
                        "INSERT INTO testnet_admission_outbox VALUES (?, ?, ?, 'PENDING')",
                        (
                            command.command_id,
                            sequence,
                            self._json(_encode_intent(command)),
                        ),
                    )
                    if exact_intent.side == "BUY":
                        connection.execute(
                            "INSERT INTO testnet_campaign_paired_slots VALUES (?, ?, NULL)",
                            (command.command_id, profile.grid_id),
                        )
                receipt = TestnetAdmissionReceipt(
                    schema_version="testnet-admission-receipt/v1",
                    campaign_id=campaign_id,
                    idempotency_key=idempotency_key,
                    request_identity=request_identity,
                    decision_sequence=sequence,
                    admitted=refusal is None,
                    reason=refusal,
                    command=command if refusal is None else None,
                    client_order_id=client_id,
                    allocation_id=binding.canonical_allocation_id,
                    run_id=binding.run_id,
                    processing_position=position,
                    posting_batch_id=batch_id,
                    remaining_shared_buy_headroom=remaining,
                )
                connection.execute(
                    "INSERT INTO testnet_admission_decisions VALUES (?, ?, ?, ?, ?)",
                    (
                        campaign_id,
                        idempotency_key,
                        request_identity,
                        sequence,
                        self._json(_encode_receipt(receipt)),
                    ),
                )
                connection.execute(
                    "UPDATE testnet_admission_metadata SET decision_sequence = ? WHERE singleton = 1",
                    (sequence,),
                )
                connection.commit()
                return receipt
            except Exception:
                connection.rollback()
                raise

    def _record_epoch_configuration(
        self,
        connection: sqlite3.Connection,
        proposal: TestnetGridProposal,
        sequence: int,
    ) -> None:
        configuration = proposal.strategy_configuration
        configuration_json = self._json(identity_payload(configuration))
        connection.execute(
            "INSERT OR IGNORE INTO testnet_admission_epoch_configurations VALUES (?, ?, ?, ?, ?)",
            (
                proposal.epoch.epoch_id,
                proposal.allocation_id,
                configuration.configuration_id,
                configuration_json,
                sequence,
            ),
        )
        stored = connection.execute(
            "SELECT allocation_id, configuration_id, configuration_json "
            "FROM testnet_admission_epoch_configurations WHERE epoch_id=?",
            (proposal.epoch.epoch_id,),
        ).fetchone()
        if stored != (proposal.allocation_id, configuration.configuration_id, configuration_json):
            raise ValueError("pinned Testnet epoch configuration conflicts with admitted proposal")

    @staticmethod
    def _validate_proposal(
        *,
        proposal: TestnetGridProposal,
        exact_intent: ExactOrderIntent,
        binding,
        manifest: TestnetAccountManifest,
        admitted_at: DomainTime,
    ) -> None:
        profile = binding.profile
        if (
            proposal.decision.refusal_reason is not None
            or exact_intent not in proposal.decision.intents
        ):
            raise ValueError("admission intent is not a member of an accepted canonical decision")
        if (
            proposal.grid_id != profile.grid_id
            or proposal.symbol != profile.symbol
            or proposal.allocation_id != binding.canonical_allocation_id
            or proposal.run_id != binding.run_id
            or proposal.effective_profile_id != profile.effective_profile_id
            or exact_intent.run_id != binding.run_id
            or exact_intent.allocation_id != binding.canonical_allocation_id
            or exact_intent.epoch_id != proposal.epoch.epoch_id
            or exact_intent.venue_rules_id != proposal.epoch.venue_rules.evidence_id
            or proposal.epoch.configuration != proposal.strategy_configuration
            or proposal.strategy_configuration.symbol != profile.symbol
            or proposal.strategy_configuration.base_asset != profile.symbol.removesuffix("USDT")
            or proposal.strategy_configuration.quote_asset != manifest.quote_asset
            or proposal.strategy_configuration.rung_count != profile.level_count_including_bounds
            or proposal.strategy_configuration.spacing != profile.spacing
            or proposal.strategy_configuration.fixed_quote_principal != profile.principal_quote
            or proposal.strategy_configuration.maximum_quote_capital != profile.allocated_quote
            or proposal.strategy_configuration.fee_reserve != profile.fee_reserve_quote
            or proposal.local_max_open_buy_notional != profile.local_max_open_buy_notional
            or exact_intent.cause_id != proposal.cause.event_id
            or proposal.epoch.derivation_causation_id != proposal.cause.event_id
            or proposal.cause.kind.value != "INITIAL"
            or proposal.cause.generation_id == ""
            or proposal.cause.source_sequence != proposal.epoch.observation.sequence_end
        ):
            raise ValueError(
                "canonical proposal does not match the pinned grid identity and profile"
            )
        freshness_limit = proposal.strategy_configuration.adaptation_policy.maximum_observation_age
        observation_time = proposal.epoch.observation.event_time.value
        if (
            observation_time > admitted_at.value
            or admitted_at.value - observation_time > freshness_limit
        ):
            raise ValueError("canonical proposal market observation is stale at admission")
        if exact_intent.side != "BUY" or exact_intent.role != "initial_buy":
            raise ValueError("v1 shared admission supports only canonical initial BUY intents")
        if exact_intent.fixed_quote_principal != profile.principal_quote:
            raise ValueError("canonical BUY principal differs from the pinned profile")
        rules = proposal.epoch.venue_rules
        if (
            rules.environment != "testnet"
            or not rules.spot_trading_allowed
            or not rules.limit_maker_supported
        ):
            raise ValueError("venue evidence does not authorize the supported Testnet Spot order")
        venue_rules_age = admitted_at.value - rules.observed_at.value
        if venue_rules_age < timedelta(0) or venue_rules_age > timedelta(
            seconds=VENUE_RULE_MAX_AGE_SECONDS
        ):
            raise ValueError("venue rule evidence is stale at admission")
        if not _is_increment(
            exact_intent.price.decimal, rules.minimum_price.decimal, rules.tick_size.decimal
        ):
            raise ValueError("canonical order price is not quantized to current venue rules")
        if not _is_increment(
            exact_intent.base_quantity.decimal,
            rules.minimum_quantity.decimal,
            rules.step_size.decimal,
        ):
            raise ValueError("canonical order quantity is not quantized to current venue rules")
        notional = Fraction(exact_intent.price.decimal) * Fraction(
            exact_intent.base_quantity.decimal
        )
        if (
            exact_intent.price.decimal < rules.minimum_price.decimal
            or rules.maximum_price is not None
            and exact_intent.price.decimal > rules.maximum_price.decimal
            or exact_intent.base_quantity.decimal < rules.minimum_quantity.decimal
            or rules.maximum_quantity is not None
            and exact_intent.base_quantity.decimal > rules.maximum_quantity.decimal
            or notional < Fraction(rules.minimum_notional.decimal)
            or rules.maximum_notional is not None
            and notional > Fraction(rules.maximum_notional.decimal)
            or notional > Fraction(exact_intent.fixed_quote_principal.decimal)
        ):
            raise ValueError("canonical BUY terms violate pinned principal or current venue bounds")
        if manifest.manifest_id != binding.manifest_id:
            raise ValueError("pinned campaign manifest changed during admission")

    @staticmethod
    def _admission_refusal(
        *,
        proposal: TestnetGridProposal,
        exact_intent: ExactOrderIntent,
        profile,
        allocation: AllocationProjection,
        manifest: TestnetAccountManifest,
        shared_open_buy: Fraction,
    ) -> str | None:
        notional = _intent_notional(exact_intent)
        local_open_buy = _sum_active_buy_reservations((allocation,))
        if local_open_buy + notional > Fraction(profile.local_max_open_buy_notional.decimal):
            return "local_open_buy_cap_exceeded"
        if shared_open_buy + notional > Fraction(manifest.max_open_buy_notional.decimal):
            return "shared_open_buy_cap_exceeded"
        after_reservation = (
            Fraction(allocation.balance(manifest.quote_asset, Account.AVAILABLE)) - notional
        )
        if after_reservation < 0:
            return "grid_quote_allocation_insufficient"
        if after_reservation < Fraction(profile.fee_reserve_quote.decimal):
            return "fee_reserve_headroom_insufficient"
        max_open_orders = proposal.epoch.venue_rules.max_open_orders
        if max_open_orders is None:
            return "symbol_open_order_limit_unknown"
        effective_orders = tuple(
            order for order in allocation.managed_orders if order.state in _EFFECTIVE_ORDER_STATES
        )
        venue_open_orders = len(effective_orders) + proposal.epoch.venue_rules.foreign_open_orders
        if venue_open_orders >= max_open_orders:
            return "symbol_open_order_headroom_exceeded"
        return None

    def _allocation_projection(
        self, connection: sqlite3.Connection, allocation_id: str
    ) -> AllocationProjection:
        row = connection.execute(
            "SELECT projection_json, fingerprint FROM testnet_admission_allocations "
            "WHERE allocation_id = ?",
            (allocation_id,),
        ).fetchone()
        if row is None:
            raise ValueError("grid allocation is not initialized in this campaign")
        projection = _decode_projection(json.loads(row[0]))
        if projection.fingerprint != row[1]:
            raise RuntimeError("canonical allocation projection fingerprint diverged")
        return projection

    def _all_allocations(self, connection: sqlite3.Connection) -> tuple[AllocationProjection, ...]:
        rows = connection.execute(
            "SELECT projection_json, fingerprint FROM testnet_admission_allocations ORDER BY grid_id"
        ).fetchall()
        projections = tuple(_decode_projection(json.loads(row[0])) for row in rows)
        if any(
            projection.fingerprint != row[1]
            for projection, row in zip(projections, rows, strict=True)
        ):
            raise RuntimeError("canonical allocation projection fingerprint diverged")
        return projections

    def _campaign_limit_refusal(
        self,
        connection: sqlite3.Connection,
        *,
        command: ManagedCommandIntent,
        profile,
        manifest: TestnetAccountManifest,
        reserve_paired_slot: bool = False,
        consume_pair_source_id: str | None = None,
        dispatch: bool = False,
    ) -> str | None:
        pinned = connection.execute(
            "SELECT policy_json FROM testnet_campaign_limits WHERE singleton = 1"
        ).fetchone()
        if pinned is None:
            return None
        try:
            policy = TestnetCampaignLimits(json.loads(pinned[0])["schema_version"])
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(
                "pinned Testnet campaign limits policy is corrupt or unsupported"
            ) from exc
        if pinned[0] != self._json(policy.to_payload()):
            raise RuntimeError("pinned Testnet campaign limits policy is corrupt or unsupported")
        exact = command.exact_order_intent
        if exact is None:
            return "campaign_limit_exact_intent_required"
        notional = Fraction(exact.price.decimal) * Fraction(exact.base_quantity.decimal)
        if notional > 25:
            return "campaign_order_notional_limit_exceeded"

        refusal = policy.manifest_refusal(manifest)
        if refusal is not None:
            return refusal

        allocation_rows = connection.execute(
            "SELECT grid_id, projection_json, fingerprint FROM testnet_admission_allocations ORDER BY grid_id"
        ).fetchall()
        projections: dict[str, AllocationProjection] = {}
        for grid_id, encoded, fingerprint in allocation_rows:
            projection = _decode_projection(json.loads(encoded))
            if projection.fingerprint != fingerprint:
                raise RuntimeError("canonical allocation projection fingerprint diverged")
            projections[str(grid_id)] = projection
        if profile.grid_id not in projections:
            raise RuntimeError("pinned grid is absent from campaign allocations")
        grid_active = sum(
            order.state in _EFFECTIVE_ORDER_STATES
            for order in projections[profile.grid_id].managed_orders
        )
        account_active = sum(
            order.state in _EFFECTIVE_ORDER_STATES
            for projection in projections.values()
            for order in projection.managed_orders
        )
        slots = pending_slots(connection, projections)
        grid_slots = sum(grid_id == profile.grid_id for grid_id in slots.values())
        account_slots = len(slots)
        consumes = 0
        if consume_pair_source_id is not None:
            if slots.get(consume_pair_source_id) != profile.grid_id:
                return "campaign_paired_intent_headroom_missing"
            consumes = 1
        has_virtual_order = any(
            order.order_id == command.managed_order_id and order.state in _EFFECTIVE_ORDER_STATES
            for order in projections[profile.grid_id].managed_orders
        )
        additional_order = 0 if dispatch or has_virtual_order else 1
        if grid_active + additional_order + grid_slots - consumes + int(reserve_paired_slot) > 4:
            return "campaign_grid_open_order_limit_exceeded"
        if (
            account_active + additional_order + account_slots - consumes + int(reserve_paired_slot)
            > 20
        ):
            return "campaign_account_open_order_limit_exceeded"

        grid_intents, account_intents = connection.execute(
            "SELECT SUM(CASE WHEN grid_id = ? THEN 1 ELSE 0 END), COUNT(*) "
            "FROM testnet_admission_order_owners",
            (profile.grid_id,),
        ).fetchone()
        grid_intents = int(grid_intents or 0)
        account_intents = int(account_intents or 0)
        additional_intent = 0 if dispatch else 1
        if grid_intents + additional_intent + grid_slots - consumes + int(reserve_paired_slot) > 60:
            return "campaign_grid_placement_intent_limit_exceeded"
        if (
            account_intents
            + additional_intent
            + account_slots
            - consumes
            + int(reserve_paired_slot)
            > 300
        ):
            return "campaign_account_placement_intent_limit_exceeded"
        return None

    def require_campaign_limits(
        self, connection: sqlite3.Connection, command: ManagedCommandIntent
    ) -> None:
        """Recheck the pinned limits inside the dispatch claim transaction."""
        metadata = connection.execute(
            "SELECT campaign_id, generation_id FROM testnet_admission_metadata WHERE singleton = 1"
        ).fetchone()
        if metadata is None:
            raise ValueError("campaign limits cannot be checked before campaign initialization")
        manifest = self._account_store.load_pinned_manifest(*metadata)
        owner = connection.execute(
            "SELECT grid_id FROM testnet_admission_order_owners WHERE command_id = ?",
            (command.command_id,),
        ).fetchone()
        if owner is None:
            raise ValueError("campaign limit dispatch command has no durable owner")
        profile = next((item for item in manifest.grids if item.grid_id == owner[0]), None)
        if profile is None:
            raise ValueError("campaign limit dispatch owner has no pinned grid profile")
        if (
            connection.execute(
                "SELECT 1 FROM testnet_campaign_limits WHERE singleton = 1"
            ).fetchone()
            is not None
        ):
            exact = command.exact_order_intent
            if exact is None:
                raise ValueError("campaign limits require canonical order provenance")
            if exact.role in {"initial_buy", "replacement_buy"}:
                slot = connection.execute(
                    "SELECT grid_id, consumed_by_command_id FROM testnet_campaign_paired_slots "
                    "WHERE source_command_id = ?",
                    (command.command_id,),
                ).fetchone()
                if slot != (profile.grid_id, None):
                    raise ValueError(
                        "campaign BUY dispatch lacks its durable paired-order headroom"
                    )
            elif exact.role == "paired_sell":
                consumed = connection.execute(
                    "SELECT 1 FROM testnet_campaign_paired_slots WHERE consumed_by_command_id = ?",
                    (command.command_id,),
                ).fetchone()
                if consumed is None:
                    raise ValueError("campaign paired SELL dispatch lacks its reserved intent slot")
        refusal = self._campaign_limit_refusal(
            connection,
            command=command,
            profile=profile,
            manifest=manifest,
            dispatch=True,
        )
        if refusal is not None:
            raise ValueError(refusal)

    def _append_batch(
        self, connection: sqlite3.Connection, batch, projection: AllocationProjection
    ) -> None:
        connection.execute(
            "INSERT INTO testnet_admission_posting_batches VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                batch.allocation_id,
                batch.processing_position,
                batch.schema_version,
                batch.source_event_id,
                batch.batch_id,
                self._json(_encode_batch(batch)),
                projection.fingerprint,
            ),
        )
        connection.execute(
            "UPDATE testnet_admission_allocations SET projection_json = ?, fingerprint = ? "
            "WHERE allocation_id = ?",
            (
                self._json(_encode_projection(projection)),
                projection.fingerprint,
                batch.allocation_id,
            ),
        )

    def allocation_projection(
        self, campaign_id: str, account_generation_id: str, grid_id: str
    ) -> AllocationProjection:
        binding = self._account_store.load_grid_run(campaign_id, account_generation_id, grid_id)
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT campaign_id, generation_id FROM testnet_admission_metadata WHERE singleton = 1"
            ).fetchone()
            if row != (campaign_id, account_generation_id):
                raise ValueError("grid allocation is outside the initialized campaign")
            return self._allocation_projection(connection, binding.canonical_allocation_id)

    def pending_commands(self) -> tuple[ManagedCommandIntent, ...]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT command_json FROM testnet_admission_outbox WHERE status = 'PENDING' "
                "ORDER BY decision_sequence"
            ).fetchall()
        return tuple(_decode_intent(json.loads(row[0])) for row in rows)

    def recorded_order_intent(self, command_id: str) -> ManagedCommandIntent:
        """Read an existing outbox intent for reporting regardless of dispatch state."""
        with closing(self._connect()) as connection:
            command = self._owner_command(connection, command_id)
        if command.command_id != command_id:
            raise ValueError("recorded Testnet command identity mismatch")
        return command

    def pending_command(self, command_id: str) -> ManagedCommandIntent | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT command_json FROM testnet_admission_outbox "
                "WHERE command_id = ? AND status = 'PENDING'",
                (command_id,),
            ).fetchone()
        return None if row is None else _decode_intent(json.loads(row[0]))

    def order_owners(self) -> tuple[TestnetOrderOwner, ...]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT account_scope_id, generation_id, symbol, client_order_id, venue_order_id, "
                "managed_order_id, command_id, campaign_id, grid_id, allocation_id, run_id, "
                "manifest_id, effective_profile_id, epoch_id FROM testnet_admission_order_owners "
                "ORDER BY symbol, client_order_id"
            ).fetchall()
        return tuple(TestnetOrderOwner(*row) for row in rows)

    def admission_decision(
        self, campaign_id: str, idempotency_key: str
    ) -> TestnetAdmissionReceipt | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT receipt_json FROM testnet_admission_decisions "
                "WHERE campaign_id = ? AND idempotency_key = ?",
                (campaign_id, idempotency_key),
            ).fetchone()
        return None if row is None else _decode_receipt(json.loads(row[0]))

    def fill_reaction_admission(self, command_id: str) -> TestnetFillReactionAdmissionV1 | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT admission_json FROM testnet_admission_follow_on_proofs WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        return None if row is None else _decode_fill_reaction_admission(json.loads(row[0]))

    def paired_consequence_authorization(
        self, command_id: str
    ) -> TestnetPlanConsequenceAuthorization | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT consequence_json FROM testnet_admission_follow_on_proofs WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        return (
            None
            if row is None
            else TestnetPlanConsequenceAuthorization.from_payload(json.loads(row[0]))
        )

    def paired_plan_evidence(
        self, command_id: str
    ) -> (
        tuple[
            TestnetFillReactionAdmissionV1,
            TestnetPlanConsequenceAuthorization,
            TestnetPlanPreview,
            TestnetPlanAuthorization,
        ]
        | None
    ):
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT admission_json, consequence_json, preview_json, authorization_json "
                "FROM testnet_admission_follow_on_proofs WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        if row is None:
            return None
        return (
            _decode_fill_reaction_admission(json.loads(row[0])),
            TestnetPlanConsequenceAuthorization.from_payload(json.loads(row[1])),
            TestnetPlanPreview.from_payload(json.loads(row[2])),
            TestnetPlanAuthorization.from_payload(json.loads(row[3])),
        )

    def _conflict_receipt(
        self,
        *,
        campaign_id: str,
        idempotency_key: str,
        request_identity: str,
        proposal: TestnetGridProposal,
        sequence: int,
        reason: str,
    ) -> TestnetAdmissionReceipt:
        return TestnetAdmissionReceipt(
            schema_version="testnet-admission-receipt/v1",
            campaign_id=campaign_id,
            idempotency_key=idempotency_key,
            request_identity=request_identity,
            decision_sequence=sequence,
            admitted=False,
            reason=reason,
            command=None,
            client_order_id=None,
            allocation_id=proposal.allocation_id,
            run_id=proposal.run_id,
            processing_position=None,
            posting_batch_id=None,
            remaining_shared_buy_headroom=_quote(Decimal("0")),
        )


def _permits_fill_command(
    safety: SafetyEvaluation,
    admitted_at: DomainTime,
    source_side: str,
    command: ManagedCommandIntent,
) -> bool:
    if safety.decision_time != admitted_at or safety.global_stop_latched:
        return False
    intent = command.exact_order_intent
    if intent is None:
        return False
    allowed = safety.allowed_command_classes
    if (source_side, command.side, intent.role) == ("BUY", "SELL", "paired_sell"):
        return AllowedCommandClass.INVENTORY_REDUCING in allowed
    return (
        (source_side, command.side, intent.role) == ("SELL", "BUY", "replacement_buy")
        and safety.placement_allowed
        and AllowedCommandClass.PLACEMENT in allowed
        and safety.replacement_allowed
        and AllowedCommandClass.REPLACEMENT in allowed
    )


def _request_identity(
    *,
    proposal: TestnetGridProposal,
    exact_intent: ExactOrderIntent,
    campaign_id: str,
    account_generation_id: str,
    manifest_id: str,
) -> str:
    return content_identity(
        "testnet-grid-admission-request/v1",
        {
            "campaign_id": campaign_id,
            "account_generation_id": account_generation_id,
            "manifest_id": manifest_id,
            "grid_id": proposal.grid_id,
            "symbol": proposal.symbol,
            "allocation_id": proposal.allocation_id,
            "run_id": proposal.run_id,
            "effective_profile_id": proposal.effective_profile_id,
            "decision_id": proposal.decision.decision_id,
            "epoch_id": proposal.epoch.epoch_id,
            "venue_rules_id": proposal.epoch.venue_rules.evidence_id,
            "exact_order_intent": exact_intent.to_payload(),
        },
    )


def _paired_request_identity(
    *,
    proposal,
    decision_input,
    execution,
    command,
    preview,
    authorization,
    consequence_authorization,
    campaign_id,
    account_generation_id,
    manifest_id,
) -> str:
    return content_identity(
        "testnet-paired-sell-admission/v1",
        {
            "campaign_id": campaign_id,
            "account_generation_id": account_generation_id,
            "manifest_id": manifest_id,
            "grid_id": proposal.grid_id,
            "symbol": proposal.symbol,
            "allocation_id": proposal.allocation_id,
            "run_id": proposal.run_id,
            "effective_profile_id": proposal.effective_profile_id,
            "epoch_id": proposal.epoch.epoch_id,
            "decision_input_fingerprint": decision_input.fingerprint,
            "execution_identity": execution.execution_identity,
            "source_managed_order_id": execution.managed_order_id,
            "safety_fingerprint": decision_input.safety_evaluation.fingerprint,
            "command": _encode_intent(command),
            "preview_digest": preview.preview_digest,
            "authorization_id": authorization.authorization_id,
            "consequence_proof_id": consequence_authorization.proof_id,
        },
    )


def _unique(items, predicate):
    matches = tuple(item for item in items if predicate(item))
    return matches[0] if len(matches) == 1 else None


def _encode_fill_reaction_admission(
    admission: TestnetFillReactionAdmissionV1,
) -> dict[str, Any]:
    return {
        "schema_version": admission.schema_version,
        "account_scope_id": admission.account_scope_id,
        "generation_id": admission.generation_id,
        "preview_digest": admission.preview_digest,
        "authorization_id": admission.authorization_id,
        "source_execution_identity": admission.source_execution_identity,
        "source_managed_order_id": admission.source_managed_order_id,
        "decision_fingerprint": admission.decision_fingerprint,
        "safety_fingerprint": admission.safety_fingerprint,
        "consequence_proof_id": admission.consequence_proof_id,
        "intent": _encode_intent(admission.intent),
    }


def _decode_fill_reaction_admission(
    payload: dict[str, Any],
) -> TestnetFillReactionAdmissionV1:
    return TestnetFillReactionAdmissionV1(
        schema_version=str(payload["schema_version"]),
        account_scope_id=str(payload["account_scope_id"]),
        generation_id=str(payload["generation_id"]),
        preview_digest=str(payload["preview_digest"]),
        authorization_id=str(payload["authorization_id"]),
        source_execution_identity=str(payload["source_execution_identity"]),
        source_managed_order_id=str(payload["source_managed_order_id"]),
        decision_fingerprint=str(payload["decision_fingerprint"]),
        safety_fingerprint=str(payload["safety_fingerprint"]),
        consequence_proof_id=str(payload["consequence_proof_id"]),
        intent=_decode_intent(payload["intent"]),
    )


def _native(value: Decimal) -> ExactDecimal:
    return ExactDecimal.parse(format(value, "f"), kind="native_asset_quantity")


def _quote(value: Decimal | Fraction) -> ExactDecimal:
    exact = value if isinstance(value, Fraction) else Fraction(value)
    return ExactDecimal.parse(_fraction_string(exact), kind="quote_quantity")


def _fraction_string(value: Fraction) -> str:
    numerator = value.numerator
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise ValueError("expected a finite base-10 exact amount")
    scale = max(twos, fives)
    scaled = numerator * (2 ** (scale - twos)) * (5 ** (scale - fives))
    if scale == 0:
        return str(scaled)
    sign = "-" if scaled < 0 else ""
    digits = str(abs(scaled)).rjust(scale + 1, "0")
    whole, fraction = digits[:-scale], digits[-scale:].rstrip("0")
    return f"{sign}{whole}" if not fraction else f"{sign}{whole}.{fraction}"


def _fraction_decimal(value: Fraction) -> Decimal:
    return Decimal(_fraction_string(value))


def _is_increment(value: Decimal, minimum: Decimal, increment: Decimal) -> bool:
    return increment > 0 and (Fraction(value) - Fraction(minimum)) % Fraction(increment) == 0


def _sum_active_buy_reservations(
    allocations: tuple[AllocationProjection, ...],
) -> Fraction:
    return sum(
        (
            Fraction(reservation.quantity)
            for allocation in allocations
            for reservation in allocation.reservations
            if reservation.native_asset == "USDT"
            and reservation.state in _EFFECTIVE_RESERVATION_STATES
            and any(
                order.order_id == reservation.order_id
                and order.side == "BUY"
                and order.state in _EFFECTIVE_ORDER_STATES
                for order in allocation.managed_orders
            )
        ),
        Fraction(0),
    )


def _intent_notional(intent: ExactOrderIntent) -> Fraction:
    return Fraction(intent.price.decimal) * Fraction(intent.base_quantity.decimal)


def testnet_command_for_proposal(
    proposal: TestnetGridProposal, exact: ExactOrderIntent
) -> ManagedCommandIntent:
    return ManagedCommandIntent(
        schema_version="runtime-command-intent/v3",
        environment="testnet",
        command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
        causation_id=exact.cause_id,
        correlation_id=content_identity(
            "testnet-shared-admission-correlation/v1",
            {"decision_id": proposal.decision.decision_id, "epoch_id": exact.epoch_id},
        ),
        active_epoch_id=exact.epoch_id,
        proposed_epoch_id=None,
        managed_order_id=testnet_managed_order_id_for_exact_intent(exact),
        side=exact.side,
        quantity=exact.base_quantity,
        price=exact.price,
        order_style="LIMIT",
        strategy_intent_id=exact.strategy_intent_id,
        exact_order_intent=exact,
    )


def testnet_command_for_fill_reaction(
    exact: ExactOrderIntent,
    *,
    decision_id: str,
    source_execution_identity: str,
) -> ManagedCommandIntent:
    """Map one canonical fill consequence to a stable Testnet command."""
    if (exact.role, exact.side) not in {("paired_sell", "SELL"), ("replacement_buy", "BUY")}:
        raise ValueError("Testnet fill-reaction mapper requires a paired SELL or replacement BUY")
    return ManagedCommandIntent(
        schema_version="runtime-command-intent/v3",
        environment="testnet",
        command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
        causation_id=exact.cause_id,
        correlation_id=content_identity(
            "testnet-fill-reaction-correlation/v1",
            {
                "run_id": exact.run_id,
                "epoch_id": exact.epoch_id,
                "source_execution_identity": source_execution_identity,
                "decision_id": decision_id,
            },
        ),
        active_epoch_id=exact.epoch_id,
        proposed_epoch_id=None,
        managed_order_id=testnet_managed_order_id_for_exact_intent(exact),
        side=exact.side,
        quantity=exact.base_quantity,
        price=exact.price,
        order_style="LIMIT",
        strategy_intent_id=exact.strategy_intent_id,
        exact_order_intent=exact,
    )


def _reservation_batch(
    *,
    proposal: TestnetGridProposal,
    profile,
    intent: ExactOrderIntent,
    managed_order_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
):
    rules = proposal.epoch.venue_rules
    lot_id = content_identity(
        "testnet-provisional-order-lot/v1", {"managed_order_id": managed_order_id}
    )
    state_batch = managed_order_state_batch(
        run_id=intent.run_id,
        allocation_id=intent.allocation_id,
        grid_plan_epoch_id=intent.epoch_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        order_id=managed_order_id,
        rung_id=intent.rung_id,
        side=intent.side,
        state=ManagedOrderState.ACTIVE,
        base_asset=profile.symbol.removesuffix("USDT"),
        quote_asset="USDT",
        requested_base_quantity=_native(intent.base_quantity.decimal),
        fixed_quote_principal=_native(intent.fixed_quote_principal.decimal),
        paired_rung_id=intent.paired_rung_id,
        paired_price=_native(intent.paired_price.decimal),
        venue_quantity_step=_native(rules.step_size.decimal),
        venue_minimum_quantity=_native(rules.minimum_quantity.decimal),
        lot_id=lot_id,
        paired_obligation_id=intent.paired_obligation_id,
    )
    reservation = build_order_reservation_batch(
        run_id=intent.run_id,
        allocation_id=intent.allocation_id,
        epoch_id=intent.epoch_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        order_id=managed_order_id,
        reservation_id=content_identity(
            "testnet-grid-order-reservation/v1",
            {"campaign_id": intent.run_id, "managed_order_id": managed_order_id},
        ),
        side=intent.side,
        base_asset=profile.symbol.removesuffix("USDT"),
        quote_asset="USDT",
        requested_base_quantity=_native(intent.base_quantity.decimal),
        fixed_quote_principal=_native(intent.fixed_quote_principal.decimal),
        reservation_quote_amount=_native(_fraction_decimal(_intent_notional(intent))),
        fee_asset="USDT",
        fee_rate=ExactDecimal.parse(
            format(proposal.strategy_configuration.maker_fee.decimal, "f"), kind="rate"
        ),
        lot_id=lot_id,
        origin_epoch_id=intent.epoch_id,
    )
    return replace(state_batch, postings=(*state_batch.postings, *reservation.postings))


def _encode_receipt(receipt: TestnetAdmissionReceipt) -> dict[str, Any]:
    return {
        "schema_version": receipt.schema_version,
        "campaign_id": receipt.campaign_id,
        "idempotency_key": receipt.idempotency_key,
        "request_identity": receipt.request_identity,
        "decision_sequence": receipt.decision_sequence,
        "admitted": receipt.admitted,
        "reason": receipt.reason,
        "command": None if receipt.command is None else _encode_intent(receipt.command),
        "client_order_id": receipt.client_order_id,
        "allocation_id": receipt.allocation_id,
        "run_id": receipt.run_id,
        "processing_position": receipt.processing_position,
        "posting_batch_id": receipt.posting_batch_id,
        "remaining_shared_buy_headroom": receipt.remaining_shared_buy_headroom.to_payload(),
        "fill_reaction_admission": (
            None
            if receipt.fill_reaction_admission is None
            else _encode_fill_reaction_admission(receipt.fill_reaction_admission)
        ),
        "consequence_authorization": (
            None
            if receipt.consequence_authorization is None
            else receipt.consequence_authorization.to_payload()
        ),
    }


def _decode_receipt(payload: dict[str, Any]) -> TestnetAdmissionReceipt:
    command_payload = payload["command"]
    return TestnetAdmissionReceipt(
        schema_version=str(payload["schema_version"]),
        campaign_id=str(payload["campaign_id"]),
        idempotency_key=str(payload["idempotency_key"]),
        request_identity=str(payload["request_identity"]),
        decision_sequence=int(payload["decision_sequence"]),
        admitted=bool(payload["admitted"]),
        reason=payload["reason"],
        command=_decode_intent(command_payload) if command_payload is not None else None,
        client_order_id=payload["client_order_id"],
        allocation_id=str(payload["allocation_id"]),
        run_id=str(payload["run_id"]),
        processing_position=(
            int(payload["processing_position"])
            if payload["processing_position"] is not None
            else None
        ),
        posting_batch_id=payload["posting_batch_id"],
        remaining_shared_buy_headroom=ExactDecimal.from_payload(
            dict(payload["remaining_shared_buy_headroom"])
        ),
        fill_reaction_admission=(
            None
            if payload.get("fill_reaction_admission") is None
            else _decode_fill_reaction_admission(payload["fill_reaction_admission"])
        ),
        consequence_authorization=(
            None
            if payload.get("consequence_authorization") is None
            else TestnetPlanConsequenceAuthorization.from_payload(
                payload["consequence_authorization"]
            )
        ),
    )
