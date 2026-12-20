"""Controlled multi-grid Testnet dispatch after explicit campaign review.

This module coordinates already-admitted commands. The account store remains
the ownership authority; this SQLite journal only prevents a command from
being transmitted twice after an interrupted or ambiguous attempt.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import json
from pathlib import Path
from typing import Callable, Mapping, Protocol, Sequence

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.runtime.contracts import (
    AdapterDispatchResult,
    CommandAcknowledgement,
    ManagedCommandIntent,
)
from gridlab.runtime.testnet import (
    TestnetGeneration,
    TestnetPlanAuthorization,
    TestnetPlanConsequenceAuthorization,
    TestnetPlanPreview,
    managed_client_order_id,
)
from gridlab.runtime.testnet_account_store import TestnetGridRunBinding
from gridlab.runtime.testnet_profiles import TestnetAccountManifest


class TestnetDispatchAdapter(Protocol):
    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
        follow_on_authorization: TestnetPlanConsequenceAuthorization | None = None,
    ) -> AdapterDispatchResult: ...


class TestnetAdmissionView(Protocol):
    def pending_commands(self) -> tuple[ManagedCommandIntent, ...]: ...

    def pending_command(self, command_id: str) -> ManagedCommandIntent | None: ...

    def paired_consequence_authorization(
        self,
        command_id: str,
    ) -> TestnetPlanConsequenceAuthorization | None: ...


class TestnetOrderOwnerLookup(Protocol):
    def __call__(self, command_id: str) -> object | None: ...


class TestnetVenueOrderBinder(Protocol):
    def __call__(
        self,
        command_id: str,
        venue_order_id: str,
        *,
        bound_at: DomainTime,
    ) -> object: ...


class TestnetTransactionalDispatchGate(Protocol):
    def __call__(
        self,
        *,
        connection: sqlite3.Connection,
        command: ManagedCommandIntent,
        owner: object,
        route: TestnetGridDispatchRoute,
        at: DomainTime,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class TestnetGridPreview:
    grid_id: str
    symbol: str
    run_id: str
    allocation_id: str
    effective_profile_id: str
    preview: TestnetPlanPreview


@dataclass(frozen=True, slots=True)
class TestnetCampaignPreviewSet:
    __test__ = False

    schema_version: str
    campaign_id: str
    account_scope_id: str
    account_generation_id: str
    manifest_id: str
    grids: tuple[TestnetGridPreview, ...]
    preview_set_digest: str

    @classmethod
    def build(
        cls,
        *,
        manifest: TestnetAccountManifest,
        campaign_id: str,
        account_scope_id: str,
        account_generation_id: str,
        bindings: Sequence[TestnetGridRunBinding],
        previews_by_grid: Mapping[str, TestnetPlanPreview],
    ) -> TestnetCampaignPreviewSet:
        if not campaign_id or not account_scope_id or not account_generation_id:
            raise ValueError("campaign preview requires pinned campaign and account identities")
        binding_by_grid = {binding.profile.grid_id: binding for binding in bindings}
        expected_grid_ids = {profile.grid_id for profile in manifest.grids}
        if len(binding_by_grid) != len(bindings) or set(binding_by_grid) != expected_grid_ids:
            raise ValueError("campaign preview bindings must cover every pinned grid exactly once")
        if set(previews_by_grid) != expected_grid_ids:
            raise ValueError("campaign preview set must include every pinned grid exactly once")
        entries: list[TestnetGridPreview] = []
        for profile in manifest.grids:
            binding = binding_by_grid[profile.grid_id]
            preview = previews_by_grid[profile.grid_id]
            if (
                binding.campaign_id != campaign_id
                or binding.account_scope_id != account_scope_id
                or binding.generation_id != account_generation_id
                or binding.manifest_id != manifest.manifest_id
                or binding.profile != profile
            ):
                raise ValueError("campaign preview binding is outside the pinned campaign")
            if (
                type(preview) is not TestnetPlanPreview
                or preview.schema_version != "testnet-plan-preview/v2"
                or preview.symbol != profile.symbol
                or preview.generation_id != account_generation_id
                or preview.run_id != binding.run_id
                or preview.allocation_id != binding.canonical_allocation_id
            ):
                raise ValueError("grid preview does not match its pinned run and allocation")
            if any(item.symbol != profile.symbol for item in preview.order_intents):
                raise ValueError("grid preview contains an order for another symbol")
            entries.append(
                TestnetGridPreview(
                    profile.grid_id,
                    profile.symbol,
                    binding.run_id,
                    binding.canonical_allocation_id,
                    profile.effective_profile_id,
                    preview,
                )
            )
        ordered = tuple(sorted(entries, key=lambda item: item.grid_id))
        digest = content_identity(
            "testnet-campaign-preview-set/v1",
            {
                "campaign_id": campaign_id,
                "account_scope_id": account_scope_id,
                "account_generation_id": account_generation_id,
                "manifest_id": manifest.manifest_id,
                "grids": tuple(
                    {
                        "grid_id": item.grid_id,
                        "symbol": item.symbol,
                        "run_id": item.run_id,
                        "allocation_id": item.allocation_id,
                        "effective_profile_id": item.effective_profile_id,
                        "preview_digest": item.preview.preview_digest,
                    }
                    for item in ordered
                ),
            },
        )
        return cls(
            "testnet-campaign-preview-set/v1",
            campaign_id,
            account_scope_id,
            account_generation_id,
            manifest.manifest_id,
            ordered,
            digest,
        )

    def grid(self, grid_id: str) -> TestnetGridPreview:
        for item in self.grids:
            if item.grid_id == grid_id:
                return item
        raise ValueError("grid is not part of the confirmed campaign preview set")


@dataclass(frozen=True, slots=True)
class TestnetCampaignAuthorization:
    __test__ = False

    schema_version: str
    campaign_id: str
    account_scope_id: str
    account_generation_id: str
    manifest_id: str
    preview_set_digest: str
    operator_id: str
    confirmed_at: DomainTime
    expires_at: DomainTime
    grid_authorizations: tuple[tuple[str, TestnetPlanAuthorization], ...]
    authorization_id: str

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-campaign-authorization/v1":
            raise ValueError("unsupported campaign authorization schema")
        if not self.operator_id or self.expires_at.value <= self.confirmed_at.value:
            raise ValueError("campaign authorization requires operator and positive validity")
        if not self.preview_set_digest.startswith(
            "sha256:"
        ) or not self.authorization_id.startswith("sha256:"):
            raise ValueError("campaign authorization identities must be SHA-256")
        if len({grid_id for grid_id, _ in self.grid_authorizations}) != len(
            self.grid_authorizations
        ):
            raise ValueError("campaign authorization cannot repeat a grid")
        if self._identity() != self.authorization_id:
            raise ValueError("campaign authorization identity does not match its confirmation")

    def _identity(self) -> str:
        return _campaign_authorization_identity(
            preview_set_digest=self.preview_set_digest,
            campaign_id=self.campaign_id,
            account_scope_id=self.account_scope_id,
            account_generation_id=self.account_generation_id,
            manifest_id=self.manifest_id,
            operator_id=self.operator_id,
            confirmed_at=self.confirmed_at,
            expires_at=self.expires_at,
            grid_authorizations=self.grid_authorizations,
        )

    def grid_authorization(self, grid_id: str) -> TestnetPlanAuthorization:
        for authorized_grid, authorization in self.grid_authorizations:
            if authorized_grid == grid_id:
                return authorization
        raise ValueError("grid has no exact plan authorization")

    def covers(self, preview_set: TestnetCampaignPreviewSet, *, confirmed_at: DomainTime) -> bool:
        return (
            self.confirmed_at.value <= confirmed_at.value
            and self.campaign_id == preview_set.campaign_id
            and self.account_scope_id == preview_set.account_scope_id
            and self.account_generation_id == preview_set.account_generation_id
            and self.manifest_id == preview_set.manifest_id
            and self.preview_set_digest == preview_set.preview_set_digest
            and self.expires_at.value > confirmed_at.value
        )


def _campaign_authorization_identity(
    *,
    preview_set_digest: str,
    campaign_id: str,
    account_scope_id: str,
    account_generation_id: str,
    manifest_id: str,
    operator_id: str,
    confirmed_at: DomainTime,
    expires_at: DomainTime,
    grid_authorizations: tuple[tuple[str, TestnetPlanAuthorization], ...],
) -> str:
    return content_identity(
        "testnet-campaign-authorization/v1",
        {
            "preview_set_digest": preview_set_digest,
            "campaign_id": campaign_id,
            "account_scope_id": account_scope_id,
            "account_generation_id": account_generation_id,
            "manifest_id": manifest_id,
            "operator_id": operator_id,
            "confirmed_at": confirmed_at,
            "expires_at": expires_at,
            "grid_authorizations": tuple(
                (grid_id, authorization.authorization_id)
                for grid_id, authorization in grid_authorizations
            ),
        },
    )


def authorize_campaign_preview_set(
    preview_set: TestnetCampaignPreviewSet,
    *,
    confirmed: bool,
    confirmed_preview_set_digest: str,
    operator_id: str,
    confirmed_at: DomainTime,
    expires_at: DomainTime,
) -> TestnetCampaignAuthorization:
    """Record explicit full-set consent and per-grid exact Testnet authorizations."""
    if confirmed is not True:
        raise ValueError("explicit campaign preview confirmation is required")
    if confirmed_preview_set_digest != preview_set.preview_set_digest:
        raise ValueError(
            "confirmed preview-set digest does not match the complete campaign preview"
        )
    if expires_at.value <= confirmed_at.value:
        raise ValueError("campaign authorization must expire after confirmation")
    if any(item.preview.expires_at.value <= confirmed_at.value for item in preview_set.grids):
        raise ValueError("campaign preview set contains an expired grid preview")
    if any(expires_at.value > item.preview.expires_at.value for item in preview_set.grids):
        raise ValueError("campaign authorization cannot outlive a grid preview")
    per_grid = tuple(
        (
            item.grid_id,
            TestnetPlanAuthorization.authorize(
                item.preview,
                operator_id=operator_id,
                confirmed_at=confirmed_at,
                expires_at=expires_at,
            ),
        )
        for item in preview_set.grids
    )
    authorization_id = _campaign_authorization_identity(
        preview_set_digest=preview_set.preview_set_digest,
        campaign_id=preview_set.campaign_id,
        account_scope_id=preview_set.account_scope_id,
        account_generation_id=preview_set.account_generation_id,
        manifest_id=preview_set.manifest_id,
        operator_id=operator_id,
        confirmed_at=confirmed_at,
        expires_at=expires_at,
        grid_authorizations=per_grid,
    )
    return TestnetCampaignAuthorization(
        "testnet-campaign-authorization/v1",
        preview_set.campaign_id,
        preview_set.account_scope_id,
        preview_set.account_generation_id,
        preview_set.manifest_id,
        preview_set.preview_set_digest,
        operator_id,
        confirmed_at,
        expires_at,
        per_grid,
        authorization_id,
    )


class DispatchState(StrEnum):
    IN_FLIGHT = "IN_FLIGHT"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    REJECTED = "REJECTED"
    AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class TestnetDispatchFact:
    command_id: str
    campaign_id: str
    account_generation_id: str
    grid_id: str
    symbol: str
    state: DispatchState
    claimed_at: DomainTime
    completed_at: DomainTime | None
    venue_order_id: str | None
    reason: str


class DispatchAlreadyAttempted(RuntimeError):
    """A durable prior send prevents automatic retransmission."""


class SQLiteTestnetDispatchJournal:
    """Durable one-shot claim and result facts in the admission database."""

    __test__ = False

    def __init__(self, database_path: str | Path) -> None:
        self._path = Path(database_path)
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS testnet_campaign_dispatch_facts (
                    command_id TEXT PRIMARY KEY NOT NULL,
                    campaign_id TEXT NOT NULL,
                    account_generation_id TEXT NOT NULL,
                    grid_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('IN_FLIGHT','ACKNOWLEDGED','REJECTED','AMBIGUOUS')),
                    claimed_at TEXT NOT NULL,
                    completed_at TEXT,
                    venue_order_id TEXT,
                    reason TEXT NOT NULL
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=30)
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def claim(
        self,
        *,
        command_id: str,
        campaign_id: str,
        account_generation_id: str,
        grid_id: str,
        symbol: str,
        claimed_at: DomainTime,
        transactional_gate: Callable[[sqlite3.Connection], None],
    ) -> None:
        with closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                prior = connection.execute(
                    "SELECT state FROM testnet_campaign_dispatch_facts WHERE command_id = ?",
                    (command_id,),
                ).fetchone()
                if prior is not None:
                    raise DispatchAlreadyAttempted(
                        f"command dispatch is already {prior[0].lower()} and cannot be retried"
                    )
                unresolved = connection.execute(
                    "SELECT command_id, state FROM testnet_campaign_dispatch_facts "
                    "WHERE campaign_id = ? AND account_generation_id = ? "
                    "AND state IN ('IN_FLIGHT', 'AMBIGUOUS') LIMIT 1",
                    (campaign_id, account_generation_id),
                ).fetchone()
                if unresolved is not None:
                    raise DispatchAlreadyAttempted(
                        "campaign has an in-flight or ambiguous send; reconcile before dispatching any command"
                    )
                transactional_gate(connection)
                pending = connection.execute(
                    "SELECT status FROM testnet_admission_outbox WHERE command_id = ?",
                    (command_id,),
                ).fetchone()
                if pending != ("PENDING",):
                    raise ValueError("only a durable PENDING admission command can be dispatched")
                changed = connection.execute(
                    "UPDATE testnet_admission_outbox SET status = 'DISPATCHED' "
                    "WHERE command_id = ? AND status = 'PENDING'",
                    (command_id,),
                ).rowcount
                if changed != 1:
                    raise ValueError("admission outbox command was concurrently claimed")
                connection.execute(
                    "INSERT INTO testnet_campaign_dispatch_facts VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, 'send_started')",
                    (
                        command_id,
                        campaign_id,
                        account_generation_id,
                        grid_id,
                        symbol,
                        DispatchState.IN_FLIGHT.value,
                        claimed_at.value.isoformat(),
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def complete(
        self,
        *,
        command_id: str,
        state: DispatchState,
        completed_at: DomainTime,
        venue_order_id: str | None,
        reason: str,
        rejected_before_send: bool = False,
    ) -> None:
        if state is DispatchState.IN_FLIGHT:
            raise ValueError("dispatch completion requires a terminal outcome")
        if not reason:
            raise ValueError("dispatch result reason is required")
        if rejected_before_send and (
            state is not DispatchState.REJECTED or venue_order_id is not None
        ):
            raise ValueError("a pre-send rejection cannot have a venue order")
        with closing(self._connect()) as connection, connection:
            changed = connection.execute(
                "UPDATE testnet_campaign_dispatch_facts SET state = ?, completed_at = ?, "
                "venue_order_id = ?, reason = ? WHERE command_id = ? AND state = 'IN_FLIGHT'",
                (state.value, completed_at.value.isoformat(), venue_order_id, reason, command_id),
            ).rowcount
            if changed != 1:
                raise DispatchAlreadyAttempted("dispatch fact is absent or already terminal")
            if rejected_before_send:
                # The rejection prevents redispatch. Keeping the outbox entry pending
                # lets STOP release this reservation without querying Binance.
                changed = connection.execute(
                    "UPDATE testnet_admission_outbox SET status='PENDING' "
                    "WHERE command_id=? AND status='DISPATCHED'",
                    (command_id,),
                ).rowcount
                if changed != 1:
                    raise ValueError("pre-send rejection has no claimed outbox entry")

    def record_resolution(
        self,
        *,
        command_id: str,
        state: DispatchState,
        completed_at: DomainTime,
        venue_order_id: str | None,
        reason: str,
    ) -> None:
        """Record recovery without releasing the account gate prematurely."""
        if state not in {DispatchState.ACKNOWLEDGED, DispatchState.AMBIGUOUS}:
            raise ValueError("recovery may acknowledge a command or retain ambiguity only")
        if not isinstance(completed_at, DomainTime) or not reason:
            raise ValueError("recovery requires a receipt time and evidence reason")
        if venue_order_id is not None and not venue_order_id:
            raise ValueError("recovered native order identity must be non-empty")
        with closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT state, venue_order_id, claimed_at, completed_at "
                    "FROM testnet_campaign_dispatch_facts "
                    "WHERE command_id = ?",
                    (command_id,),
                ).fetchone()
                if row is None or row[0] not in {
                    DispatchState.IN_FLIGHT.value,
                    DispatchState.AMBIGUOUS.value,
                }:
                    raise DispatchAlreadyAttempted("dispatch fact is absent or already resolved")
                prior_completed = None if row[3] is None else datetime.fromisoformat(row[3])
                if completed_at.value < datetime.fromisoformat(row[2]) or (
                    prior_completed is not None and completed_at.value < prior_completed
                ):
                    raise ValueError(
                        "recovery time cannot precede dispatch or regress prior evidence"
                    )
                if row[1] is not None and venue_order_id not in (None, row[1]):
                    raise ValueError("recovery returned a conflicting native order identity")
                resolved_order_id = row[1] or venue_order_id
                connection.execute(
                    "UPDATE testnet_campaign_dispatch_facts SET state = ?, completed_at = ?, "
                    "venue_order_id = ?, reason = ? WHERE command_id = ?",
                    (
                        state.value,
                        completed_at.value.isoformat(),
                        resolved_order_id,
                        reason,
                        command_id,
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def require_no_stop(self, grid_id: str) -> None:
        """Check committed STOP on a fresh snapshot without waiting on a busy writer."""
        from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore

        with closing(sqlite3.connect(self._path, timeout=0)) as connection:
            if SQLiteTestnetAdmissionStore.active_stop(connection, grid_id) is not None:
                raise ValueError("placement stopped after dispatch claim")

    def fact(self, command_id: str) -> TestnetDispatchFact | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT command_id, campaign_id, account_generation_id, grid_id, symbol, state, "
                "claimed_at, completed_at, venue_order_id, reason "
                "FROM testnet_campaign_dispatch_facts WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        if row is None:
            return None
        return TestnetDispatchFact(
            command_id=row[0],
            campaign_id=row[1],
            account_generation_id=row[2],
            grid_id=row[3],
            symbol=row[4],
            state=DispatchState(row[5]),
            claimed_at=DomainTime(datetime.fromisoformat(row[6])),
            completed_at=None if row[7] is None else DomainTime(datetime.fromisoformat(row[7])),
            venue_order_id=row[8],
            reason=row[9],
        )

    def unresolved_for_campaign(
        self, campaign_id: str, account_generation_id: str
    ) -> tuple[TestnetDispatchFact, ...]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT command_id, campaign_id, account_generation_id, grid_id, symbol, state, "
                "claimed_at, completed_at, venue_order_id, reason "
                "FROM testnet_campaign_dispatch_facts "
                "WHERE campaign_id = ? AND account_generation_id = ? "
                "AND state IN ('IN_FLIGHT', 'AMBIGUOUS') ORDER BY claimed_at, command_id",
                (campaign_id, account_generation_id),
            ).fetchall()
        return tuple(
            TestnetDispatchFact(
                command_id=row[0],
                campaign_id=row[1],
                account_generation_id=row[2],
                grid_id=row[3],
                symbol=row[4],
                state=DispatchState(row[5]),
                claimed_at=DomainTime(datetime.fromisoformat(row[6])),
                completed_at=None if row[7] is None else DomainTime(datetime.fromisoformat(row[7])),
                venue_order_id=row[8],
                reason=row[9],
            )
            for row in rows
        )


@dataclass(frozen=True, slots=True)
class TestnetGridDispatchRoute:
    __test__ = False

    grid_id: str
    symbol: str
    run_id: str
    allocation_id: str
    effective_profile_id: str
    venue_rules: VenueRuleEvidence
    generation: TestnetGeneration
    configuration_id: str
    risk_limits_identity: str
    adapter: TestnetDispatchAdapter


@dataclass(frozen=True, slots=True)
class TestnetCampaignDispatchResult:
    __test__ = False

    command_id: str
    state: DispatchState
    reason: str
    venue_order_id: str | None = None


@dataclass(frozen=True, slots=True)
class RestoredSellClaim:
    """Only a re-reserved exit with a separately confirmed one-order plan."""

    obligation: str
    lot: str
    source: str
    projection: str
    batch: str

    def verify(self, connection, command, preview, campaign):
        from gridlab.runtime.isolated import _encode_intent

        exact = command.exact_order_intent
        if not (
            exact
            and exact.role == "paired_sell"
            and command.side == "SELL"
            and len(campaign.grids) == len(preview.order_intents) == 1
            and preview.order_intents[0].order_type == "LIMIT_MAKER"
            and exact.cause_id == "restored-exit/" + self.source
            and exact.paired_obligation_id == self.obligation
            and exact.lot_id == self.lot
            and command.managed_order_id
            == content_identity("testnet-restored-order/v1", self.source)
        ):
            raise ValueError("invalid restored SELL identity")
        row = connection.execute(
            """SELECT lot,source,campaign,generation,batch,projection
               FROM testnet_restored_exits WHERE obligation=?""",
            (self.obligation,),
        ).fetchone()
        if row != (
            self.lot,
            self.source,
            campaign.campaign_id,
            campaign.account_generation_id,
            self.batch,
            self.projection,
        ):
            raise ValueError("missing or changed SELL reservation")
        review = connection.execute(
            """SELECT evidence,reviewed,command,preview,digest FROM testnet_restoration_reviews
               WHERE obligation=? ORDER BY sequence DESC LIMIT 1""",
            (self.obligation,),
        ).fetchone()
        if not review or not (
            review[4] == content_identity("restored-review/v1", (self.source, *review[:4]))
            and review[1] == preview.previewed_at.value.isoformat()
            and review[2] == json.dumps(_encode_intent(command), sort_keys=True)
            and review[3] == json.dumps(preview.to_payload(), sort_keys=True)
        ):
            raise ValueError("restored SELL differs from latest review")
        connection.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_transmissions(
            source TEXT PRIMARY KEY NOT NULL, command TEXT UNIQUE NOT NULL,
            owner TEXT NOT NULL, authorization TEXT NOT NULL, venue TEXT)""")
        if connection.execute(
            "SELECT 1 FROM testnet_exit_transmissions WHERE source=?", (self.source,)
        ).fetchone():
            raise DispatchAlreadyAttempted("exit already claimed under an earlier review")


class TestnetSymbolDispatchAuthority:
    """Single campaign dispatch authority over symbol-bound adapter routes."""

    __test__ = False

    def __init__(
        self,
        *,
        database_path: str | Path,
        admission: TestnetAdmissionView,
        preview_set: TestnetCampaignPreviewSet,
        authorization: TestnetCampaignAuthorization,
        routes: Sequence[TestnetGridDispatchRoute],
        order_owner_lookup: TestnetOrderOwnerLookup,
        bind_venue_order: TestnetVenueOrderBinder,
        before_dispatch: Callable[
            [ManagedCommandIntent, object, TestnetGridDispatchRoute, DomainTime], None
        ],
        transactional_dispatch_gate: TestnetTransactionalDispatchGate,
        journal: SQLiteTestnetDispatchJournal | None = None,
        restored_sell: RestoredSellClaim | None = None,
        clock: Callable[[], DomainTime] | None = None,
    ) -> None:
        if not authorization.covers(preview_set, confirmed_at=authorization.confirmed_at):
            raise ValueError("campaign authorization does not cover this complete preview set")
        self._admission = admission
        self._restored_sell = restored_sell
        self._preview_set = preview_set
        self._authorization = authorization
        self._routes = {route.grid_id: route for route in routes}
        self._owner_lookup = order_owner_lookup
        self._bind_venue_order = bind_venue_order
        self._before_dispatch = before_dispatch
        self._transactional_dispatch_gate = transactional_dispatch_gate
        self._journal = journal or SQLiteTestnetDispatchJournal(database_path)
        self._clock = clock
        expected = {item.grid_id for item in preview_set.grids}
        if len(self._routes) != len(routes) or set(self._routes) != expected:
            raise ValueError("dispatch routes must cover every confirmed grid exactly once")
        for entry in preview_set.grids:
            route = self._routes[entry.grid_id]
            if (
                route.symbol != entry.symbol
                or route.run_id != entry.run_id
                or route.allocation_id != entry.allocation_id
                or route.effective_profile_id != entry.effective_profile_id
                or route.generation.generation_id != preview_set.account_generation_id
                or route.venue_rules.evidence_id != entry.preview.venue_rules_id
                or route.configuration_id != entry.preview.configuration_id
                or route.risk_limits_identity != entry.preview.risk_limits_identity
                or authorization.grid_authorization(entry.grid_id).preview_digest
                != entry.preview.preview_digest
            ):
                raise ValueError("dispatch route differs from its reviewed profile or preview")

    def dispatch(
        self, command_id: str, *, dispatched_at: DomainTime
    ) -> TestnetCampaignDispatchResult:
        dispatched_at = self._current_time(dispatched_at)
        if not self._authorization.covers(self._preview_set, confirmed_at=dispatched_at):
            raise ValueError(
                "campaign confirmation is expired or no longer matches the preview set"
            )
        if self._journal.fact(command_id) is not None:
            raise DispatchAlreadyAttempted(
                "command has a durable prior dispatch fact; reconcile before retry"
            )
        unresolved = self._journal.unresolved_for_campaign(
            self._preview_set.campaign_id,
            self._preview_set.account_generation_id,
        )
        if unresolved:
            raise DispatchAlreadyAttempted(
                "campaign has an in-flight or ambiguous send; reconcile before dispatching any command"
            )
        command = self._admission.pending_command(command_id)
        if command is None:
            raise ValueError("command is not present in the durable admission outbox")
        owner = self._owner_lookup(command_id)
        if owner is None:
            raise ValueError("admitted command has no durable owner binding")
        route = self._routes.get(getattr(owner, "grid_id", ""))
        if route is None:
            raise ValueError("admitted command owner is outside the confirmed campaign")
        self._validate_owner(command, owner, route)
        preview = self._preview_set.grid(route.grid_id).preview
        grid_authorization = self._authorization.grid_authorization(route.grid_id)
        exact = command.exact_order_intent
        assert exact is not None
        consequence = None
        if self._restored_sell is not None:
            self._validate_preview_membership(command, preview)
        elif exact.role in {"paired_sell", "replacement_buy"}:
            consequence = self._admission.paired_consequence_authorization(command_id)
            if consequence is None:
                raise ValueError("fill consequence requires durable follow-on authorization")
        else:
            self._validate_preview_membership(command, preview)
        if not grid_authorization.covers_intent(
            command,
            symbol=route.symbol,
            generation_id=route.generation.generation_id,
            rules=route.venue_rules,
            aggressive_allowed=False,
            at=dispatched_at,
            run_id=route.run_id,
            allocation_id=route.allocation_id,
            configuration_id=route.configuration_id,
            risk_limits_identity=route.risk_limits_identity,
            consequence_authorization=consequence,
        ):
            raise ValueError(
                "command terms are not in the exact authorized grid plan or consequence"
            )
        self._before_dispatch(command, owner, route, dispatched_at)

        def guarded_claim(connection: sqlite3.Connection) -> None:
            self._transactional_dispatch_gate(
                connection=connection,
                command=command,
                owner=owner,
                route=route,
                at=self._current_time(dispatched_at),
            )
            if self._restored_sell is not None:
                self._restored_sell.verify(connection, command, preview, self._preview_set)
                if (
                    connection.execute(
                        """INSERT INTO testnet_admission_outbox(command_id,decision_sequence,command_json,status)
                       SELECT ?,sequence,command,'PENDING' FROM testnet_restoration_reviews
                       WHERE obligation=? ORDER BY sequence DESC LIMIT 1""",
                        (command_id, self._restored_sell.obligation),
                    ).rowcount
                    != 1
                ):
                    raise ValueError("restored command admission failed")
                connection.execute(
                    "INSERT INTO testnet_exit_transmissions VALUES(?,?,?,?,NULL)",
                    (
                        self._restored_sell.source,
                        command_id,
                        content_identity("exit-order-owner/v1", owner),
                        self._authorization.authorization_id,
                    ),
                )

        self._journal.claim(
            command_id=command_id,
            campaign_id=self._preview_set.campaign_id,
            account_generation_id=self._preview_set.account_generation_id,
            grid_id=route.grid_id,
            symbol=route.symbol,
            claimed_at=dispatched_at,
            transactional_gate=guarded_claim,
        )
        dispatched_at = self._current_time(dispatched_at)
        if not self._authorization.covers(self._preview_set, confirmed_at=dispatched_at):
            reason = "campaign_placement_deadline_before_transport"
            self._journal.complete(
                command_id=command_id,
                state=DispatchState.REJECTED,
                completed_at=dispatched_at,
                venue_order_id=None,
                reason=reason,
                rejected_before_send=True,
            )
            return TestnetCampaignDispatchResult(command_id, DispatchState.REJECTED, reason)
        try:
            # The first guard runs before the durable claim. Recheck after the
            # SQLite wait so freshness and maker-price gates still describe the
            # actual command about to leave the outbox.
            self._before_dispatch(command, owner, route, dispatched_at)
            # A restored exit has its own post-claim STOP guard. Its source
            # campaign must remain stopped throughout that separate authority.
            if self._restored_sell is None:
                self._journal.require_no_stop(route.grid_id)
        except Exception as exc:
            reason = f"pre_send_guard_refused:{type(exc).__name__}"
            self._journal.complete(
                command_id=command_id,
                state=DispatchState.REJECTED,
                completed_at=dispatched_at,
                venue_order_id=None,
                reason=reason,
                rejected_before_send=True,
            )
            return TestnetCampaignDispatchResult(command_id, DispatchState.REJECTED, reason)
        dispatched_at = self._current_time(dispatched_at)
        if not self._authorization.covers(self._preview_set, confirmed_at=dispatched_at):
            reason = "campaign_placement_deadline_before_transport"
            self._journal.complete(
                command_id=command_id,
                state=DispatchState.REJECTED,
                completed_at=dispatched_at,
                venue_order_id=None,
                reason=reason,
                rejected_before_send=True,
            )
            return TestnetCampaignDispatchResult(command_id, DispatchState.REJECTED, reason)
        try:
            result = route.adapter.dispatch(
                command,
                attempt_number=1,
                dispatched_at=dispatched_at,
                follow_on_authorization=consequence,
            )
        except Exception as exc:
            self._journal.complete(
                command_id=command_id,
                state=DispatchState.AMBIGUOUS,
                completed_at=self._current_time(dispatched_at),
                venue_order_id=None,
                reason=f"adapter_exception:{type(exc).__name__}",
            )
            return TestnetCampaignDispatchResult(
                command_id, DispatchState.AMBIGUOUS, "adapter_exception_requires_reconciliation"
            )
        # Completion is when the adapter returned. If the clock fails here
        # the durable claim remains unresolved and must be reconciled.
        dispatched_at = self._current_time(dispatched_at)
        if result.command_id != command_id:
            return self._finish_ambiguous(
                command_id, dispatched_at, "adapter_command_identity_mismatch"
            )
        observation = (
            result.ingress_item.command_observation if result.ingress_item is not None else None
        )
        if not result.transmitted:
            self._journal.complete(
                command_id=command_id,
                state=DispatchState.REJECTED,
                completed_at=dispatched_at,
                venue_order_id=None,
                reason=result.reason,
                rejected_before_send=True,
            )
            return TestnetCampaignDispatchResult(command_id, DispatchState.REJECTED, result.reason)
        if observation is None:
            return self._finish_ambiguous(command_id, dispatched_at, result.reason)
        if observation.acknowledgement is CommandAcknowledgement.ACCEPTED:
            if not observation.venue_order_id:
                return self._finish_ambiguous(
                    command_id, dispatched_at, "accepted_ack_missing_venue_order_id"
                )
            try:
                self._bind_venue_order(
                    command_id, observation.venue_order_id, bound_at=dispatched_at
                )
            except Exception as exc:
                self._journal.complete(
                    command_id=command_id,
                    state=DispatchState.AMBIGUOUS,
                    completed_at=dispatched_at,
                    venue_order_id=observation.venue_order_id,
                    reason=f"venue_ack_owner_binding_failed:{type(exc).__name__}",
                )
                return TestnetCampaignDispatchResult(
                    command_id,
                    DispatchState.AMBIGUOUS,
                    "venue_ack_owner_binding_failed_requires_reconciliation",
                    observation.venue_order_id,
                )
            self._journal.complete(
                command_id=command_id,
                state=DispatchState.ACKNOWLEDGED,
                completed_at=dispatched_at,
                venue_order_id=observation.venue_order_id,
                reason=result.reason,
            )
            return TestnetCampaignDispatchResult(
                command_id, DispatchState.ACKNOWLEDGED, result.reason, observation.venue_order_id
            )
        if observation.acknowledgement is CommandAcknowledgement.REJECTED:
            self._journal.complete(
                command_id=command_id,
                state=DispatchState.REJECTED,
                completed_at=dispatched_at,
                venue_order_id=observation.venue_order_id,
                reason=result.reason,
                rejected_before_send=observation.venue_order_id is None,
            )
            return TestnetCampaignDispatchResult(command_id, DispatchState.REJECTED, result.reason)
        return self._finish_ambiguous(command_id, dispatched_at, result.reason)

    def _current_time(self, at: DomainTime) -> DomainTime:
        if self._clock is None:
            return at
        observed_at = self._clock()
        return max(at, observed_at, key=lambda time: time.value)

    def _finish_ambiguous(
        self, command_id: str, at: DomainTime, reason: str
    ) -> TestnetCampaignDispatchResult:
        self._journal.complete(
            command_id=command_id,
            state=DispatchState.AMBIGUOUS,
            completed_at=at,
            venue_order_id=None,
            reason=reason or "adapter_outcome_unknown",
        )
        return TestnetCampaignDispatchResult(command_id, DispatchState.AMBIGUOUS, reason)

    def _validate_owner(
        self, command: ManagedCommandIntent, owner: object, route: TestnetGridDispatchRoute
    ) -> None:
        exact = command.exact_order_intent
        if exact is None or any(
            (
                getattr(owner, "campaign_id", None) != self._preview_set.campaign_id,
                getattr(owner, "account_scope_id", None) != self._preview_set.account_scope_id,
                getattr(owner, "generation_id", None) != self._preview_set.account_generation_id,
                getattr(owner, "manifest_id", None) != self._preview_set.manifest_id,
                getattr(owner, "grid_id", None) != route.grid_id,
                getattr(owner, "symbol", None) != route.symbol,
                getattr(owner, "run_id", None) != route.run_id,
                getattr(owner, "allocation_id", None) != route.allocation_id,
                getattr(owner, "effective_profile_id", None) != route.effective_profile_id,
                getattr(owner, "epoch_id", None) != exact.epoch_id,
                getattr(owner, "command_id", None) != command.command_id,
                getattr(owner, "managed_order_id", None) != command.managed_order_id,
                getattr(owner, "client_order_id", None) != managed_client_order_id(command),
                exact.run_id != route.run_id,
                exact.allocation_id != route.allocation_id,
                exact.epoch_id != command.active_epoch_id,
            )
        ):
            raise ValueError(
                "durable order owner differs from the admitted command and pinned grid"
            )

    @staticmethod
    def _validate_preview_membership(
        command: ManagedCommandIntent, preview: TestnetPlanPreview
    ) -> None:
        client_id = managed_client_order_id(command)
        if not any(
            item.managed_order_id == command.managed_order_id
            and item.client_order_id == client_id
            and item.command_schema_version == command.schema_version
            and item.command_kind == command.command_kind.value
            and item.side == command.side
            and item.quantity == command.quantity
            and item.price == command.price
            for item in preview.order_intents
        ):
            raise ValueError("admitted command is absent from the full confirmed preview set")


__all__ = [
    "DispatchAlreadyAttempted",
    "DispatchState",
    "SQLiteTestnetDispatchJournal",
    "TestnetCampaignAuthorization",
    "TestnetCampaignDispatchResult",
    "TestnetCampaignPreviewSet",
    "TestnetGridDispatchRoute",
    "TestnetGridPreview",
    "TestnetSymbolDispatchAuthority",
    "authorize_campaign_preview_set",
]
