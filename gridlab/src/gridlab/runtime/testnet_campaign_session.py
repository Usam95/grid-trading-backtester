"""Pinned placement authority and explicit offline Testnet continuation."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet import TestnetPlanAuthorization, preview_plan
from gridlab.runtime.testnet_account_store import TestnetGridRunBinding, testnet_account_scope_id
from gridlab.runtime.testnet_campaign_dispatch import (
    TestnetCampaignAuthorization,
    TestnetCampaignPreviewSet,
    _campaign_authorization_identity,
)
from gridlab.runtime.testnet_campaign_settlement import (
    SQLiteTestnetCampaignSettlementStore,
    TestnetCampaignCheckpoint,
)
from gridlab.runtime.testnet_epoch_coordinator import TestnetEpochCoordinator
from gridlab.runtime.testnet_epoch_journal import SQLiteEpochJournal
from gridlab.runtime.testnet_report_checkpoint import _read_manifest
from gridlab.runtime.testnet_shared_admission import testnet_command_for_proposal
from gridlab.runtime.testnet_symbol_decisions import TestnetGridProposal


ADAPTATION_POLICY = "testnet-canonical-buy-successor/v1"
_CHECKPOINT_AGE = timedelta(seconds=5)


def _grid_authority(
    preview, authorization: TestnetCampaignAuthorization
) -> TestnetPlanAuthorization:
    return TestnetPlanAuthorization.authorize(
        preview,
        operator_id=authorization.operator_id,
        confirmed_at=authorization.confirmed_at,
        expires_at=authorization.expires_at,
    )


def _verify_successor(old, new, proposal: TestnetGridProposal, profile) -> None:
    epoch = proposal.epoch
    plan = epoch.plan
    config = epoch.configuration
    if (
        epoch.predecessor_epoch_id != old.epoch_id
        or epoch.epoch_id != new.epoch_id
        or epoch.venue_rules.environment != "testnet"
        or config != proposal.strategy_configuration
        or config.configuration_id != old.configuration_id
        or config.risk_profile_id != old.risk_limits_identity
        or proposal.local_max_open_buy_notional != profile.local_max_open_buy_notional
        or proposal.effective_profile_id != profile.effective_profile_id
        or proposal.symbol != profile.symbol
        or proposal.run_id != old.run_id
        or proposal.allocation_id != old.allocation_id
        or not proposal.decision.intents
    ):
        raise ValueError("successor changes pinned configuration, limits or grid identity")
    obligations = {f"rung:{o.rung_index}": o for o in plan.obligations if o.role == "BUY"}
    for intent in proposal.decision.intents:
        obligation = obligations.pop(intent.rung_id, None)
        if obligation is None:
            raise ValueError("invalid or duplicate successor BUY")
        index = obligation.rung_index
        if (
            intent.side != "BUY"
            or intent.role != "initial_buy"
            or intent.epoch_id != epoch.epoch_id
            or intent.venue_rules_id != epoch.venue_rules.evidence_id
            or intent.fixed_quote_principal != obligation.fixed_quote_principal
            or intent.base_quantity != obligation.base_quantity
            or intent.price != plan.rungs[index].buy_price
            or index + 1 >= len(plan.rungs)
            or intent.paired_rung_id != f"rung:{index + 1}"
            or intent.paired_price != plan.rungs[index + 1].sell_price
        ):
            raise ValueError("successor order differs from activated BUY obligation")
    exact = preview_plan(
        epoch_id=epoch.epoch_id,
        symbol=proposal.symbol,
        generation_id=old.generation_id,
        rules=epoch.venue_rules,
        rungs=tuple(
            testnet_command_for_proposal(proposal, item) for item in proposal.decision.intents
        ),
        previewed_at=old.previewed_at,
        expires_at=old.expires_at,
        run_id=old.run_id,
        allocation_id=old.allocation_id,
        configuration_id=old.configuration_id,
        risk_limits_identity=old.risk_limits_identity,
    )
    if exact != new:
        raise ValueError("successor preview differs from canonical commands")


class SQLiteTestnetCampaignSession:
    """Keep campaign authority on one coordinator until explicit reconciled transfer."""

    def __init__(self, path: str | Path, *, campaign_id: str, generation_id: str) -> None:
        self._path = Path(path)
        self._campaign_id = campaign_id
        self._generation_id = generation_id
        self._coordinator_id = uuid4().hex
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS testnet_campaign_placement_session (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
                    campaign_id TEXT NOT NULL,
                    generation_id TEXT NOT NULL,
                    authorization_id TEXT NOT NULL,
                    coordinator_id TEXT NOT NULL,
                    deadline TEXT NOT NULL,
                    last_resume_checkpoint TEXT,
                    last_resume_at TEXT
                )"""
            )

            connection.execute(
                """CREATE TABLE IF NOT EXISTS testnet_campaign_adaptation_consent (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    policy TEXT NOT NULL, operator_id TEXT NOT NULL, confirmed_at TEXT NOT NULL,
                    enrolled_at TEXT NOT NULL, deadline TEXT NOT NULL, manifest_id TEXT NOT NULL,
                    original_preview TEXT NOT NULL, original_authorization TEXT NOT NULL,
                    limits_json TEXT
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS testnet_campaign_epoch_rotations (
                    previous_authorization TEXT PRIMARY KEY NOT NULL,
                    successor_authorization TEXT UNIQUE NOT NULL, successor_preview TEXT NOT NULL,
                    grid_id TEXT NOT NULL, source_epoch TEXT NOT NULL, successor_epoch TEXT NOT NULL,
                    checkpoint TEXT UNIQUE NOT NULL, rotated_at TEXT NOT NULL,
                    UNIQUE(grid_id, source_epoch)
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=30)

    @staticmethod
    def _load(connection: sqlite3.Connection):
        return connection.execute(
            "SELECT campaign_id,generation_id,authorization_id,coordinator_id,deadline,last_resume_checkpoint,last_resume_at "
            "FROM testnet_campaign_placement_session WHERE singleton=1"
        ).fetchone()

    def start(self, authorization: TestnetCampaignAuthorization, *, at: DomainTime) -> None:
        """Enroll the first confirmed coordinator, preserving its original deadline."""
        self._check_authorization(authorization, at)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT OR IGNORE INTO testnet_campaign_placement_session VALUES (1,?,?,?,?,?,NULL,NULL)",
                (
                    self._campaign_id,
                    self._generation_id,
                    authorization.authorization_id,
                    self._coordinator_id,
                    authorization.expires_at.identity_payload(),
                ),
            )
            self.require_active(connection, authorization.authorization_id, at)

    def _check_authorization(
        self, authorization: TestnetCampaignAuthorization, at: DomainTime
    ) -> None:
        if (
            authorization.campaign_id != self._campaign_id
            or authorization.account_generation_id != self._generation_id
            or not authorization.confirmed_at.value <= at.value < authorization.expires_at.value
        ):
            raise ValueError("campaign placement authorization is out of scope or expired")

    def require_active(
        self,
        connection: sqlite3.Connection,
        authorization_id: str,
        at: DomainTime,
    ) -> None:
        row = self._load(connection)
        if row is None or row[:3] != (self._campaign_id, self._generation_id, authorization_id):
            raise ValueError(
                "placement requires the pinned campaign session and original authorization"
            )
        if row[3] != self._coordinator_id:
            raise ValueError("reopened campaign is frozen pending explicit reconciled continuation")
        if at.value >= datetime.fromisoformat(row[4].replace("Z", "+00:00")):
            raise ValueError("original campaign placement deadline has passed")

    def require_current(
        self, authorization: TestnetCampaignAuthorization, *, at: DomainTime
    ) -> None:
        self._check_authorization(authorization, at)
        with closing(self._connect()) as connection:
            self.require_active(connection, authorization.authorization_id, at)

    def _checked_preview(self, db, preview, authorization, at):
        self._check_authorization(authorization, at)
        self.require_active(db, authorization.authorization_id, at)
        manifest = _read_manifest(db, self._campaign_id, self._generation_id)
        scope = testnet_account_scope_id(manifest)
        if (
            self._load(db)[4] != authorization.expires_at.identity_payload()
            or authorization.account_scope_id != scope
            or authorization.manifest_id != manifest.manifest_id
            or not authorization.covers(preview, confirmed_at=at)
            or db.execute("SELECT 1 FROM testnet_campaign_stops LIMIT 1").fetchone()
            or self._uncertain_dispatch(db)
            or SQLiteTestnetCampaignSettlementStore.has_unresolved_evidence(db)
        ):
            raise ValueError("STOP, uncertainty or invalid placement scope")
        allocations = {
            gid: (allocation, run)
            for gid, allocation, run in db.execute(
                "SELECT grid_id,allocation_id,run_id FROM testnet_admission_allocations"
            )
        }
        bindings = tuple(
            TestnetGridRunBinding(
                scope,
                self._generation_id,
                self._campaign_id,
                manifest.manifest_id,
                *allocations[g.grid_id],
                g,
            )
            for g in manifest.grids
        )
        rebuilt = TestnetCampaignPreviewSet.build(
            manifest=manifest,
            campaign_id=self._campaign_id,
            account_scope_id=scope,
            account_generation_id=self._generation_id,
            bindings=bindings,
            previews_by_grid={item.grid_id: item.preview for item in preview.grids},
        )
        if (
            rebuilt != preview
            or authorization.grid_authorizations
            != tuple(
                (item.grid_id, _grid_authority(item.preview, authorization))
                for item in preview.grids
            )
            or any(
                not item.preview.previewed_at.value <= authorization.confirmed_at.value
                or item.preview.expires_at.value < authorization.expires_at.value
                for item in preview.grids
            )
        ):
            raise ValueError("preview differs from pinned authorization")
        return manifest, bindings

    @staticmethod
    def _limits(db):
        limits = db.execute(
            "SELECT policy_json FROM testnet_campaign_limits WHERE singleton=1"
        ).fetchone()
        return limits[0] if limits else None

    def enroll_adaptation(
        self,
        preview: TestnetCampaignPreviewSet,
        authorization: TestnetCampaignAuthorization,
        *,
        at: DomainTime,
    ) -> None:
        """Record explicit START opt-in. Never infer consent from session.start()."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._checked_preview(db, preview, authorization, at)
            if (
                self._load(db)[5] is not None
                or db.execute("SELECT 1 FROM testnet_campaign_adaptation_consent").fetchone()
            ):
                raise ValueError("adaptation requires a unique original START opt-in")
            db.execute(
                "INSERT INTO testnet_campaign_adaptation_consent VALUES (1,?,?,?,?,?,?,?,?,?)",
                (
                    ADAPTATION_POLICY,
                    authorization.operator_id,
                    authorization.confirmed_at.identity_payload(),
                    at.identity_payload(),
                    authorization.expires_at.identity_payload(),
                    authorization.manifest_id,
                    preview.preview_set_digest,
                    authorization.authorization_id,
                    self._limits(db),
                ),
            )

    def rotate(
        self,
        old_preview: TestnetCampaignPreviewSet,
        authorization: TestnetCampaignAuthorization,
        successor_preview: TestnetCampaignPreviewSet,
        journal: SQLiteEpochJournal,
        *,
        at: DomainTime,
        proposal: TestnetGridProposal,
    ) -> TestnetCampaignAuthorization:
        """Derive exact BUY authority from consent and an activated in-process financial decision."""
        if journal._path != self._path.resolve() or journal._scope != (
            self._campaign_id,
            proposal.grid_id,
            proposal.run_id,
        ):
            raise ValueError("foreign epoch journal")
        with journal._transaction() as db:
            manifest, bindings = self._checked_preview(db, old_preview, authorization, at)
            consent = db.execute(
                """SELECT policy,operator_id,confirmed_at,deadline,manifest_id,limits_json,
                          original_authorization,original_preview,enrolled_at
                   FROM testnet_campaign_adaptation_consent WHERE singleton=1"""
            ).fetchone()
            if not consent or consent[:6] != (
                ADAPTATION_POLICY,
                authorization.operator_id,
                authorization.confirmed_at.identity_payload(),
                authorization.expires_at.identity_payload(),
                authorization.manifest_id,
                self._limits(db),
            ):
                raise ValueError("adaptation consent missing or policy changed")
            latest = (
                db.execute(
                    """SELECT successor_authorization,successor_preview,rotated_at
                   FROM testnet_campaign_epoch_rotations ORDER BY rowid DESC LIMIT 1"""
                ).fetchone()
                or consent[6:]
            )
            if latest[:2] != (authorization.authorization_id, old_preview.preview_set_digest):
                raise ValueError("adaptation consent chain mismatch")
            gid = proposal.grid_id
            old = old_preview.grid(gid).preview
            new = successor_preview.grid(gid).preview
            expected = TestnetCampaignPreviewSet.build(
                manifest=manifest,
                campaign_id=self._campaign_id,
                account_scope_id=authorization.account_scope_id,
                account_generation_id=self._generation_id,
                bindings=bindings,
                previews_by_grid={
                    g.grid_id: new if g.grid_id == gid else g.preview for g in old_preview.grids
                },
            )
            if expected != successor_preview or new.epoch_id == old.epoch_id:
                raise ValueError("exactly one enrolled grid must change epoch")
            coordinator = TestnetEpochCoordinator(
                journal, source_revision="", maximum_age=_CHECKPOINT_AGE
            )
            current, report = coordinator._prior(db)
            journal._guard(db, current)
            cutoff = datetime.fromisoformat(report["cutoff"])
            received = datetime.fromisoformat(report["source_times"]["received"])
            if (
                current.phase != "ACTIVE"
                or current != journal._owned
                or current.source_epoch_id != old.epoch_id
                or current.successor_epoch_id != new.epoch_id
                or current.plan["evaluation"]["active_epoch_id"] != old.epoch_id
                or report["campaign_id"] != self._campaign_id
                or report["generation_id"] != self._generation_id
                or report["manifest_id"] != manifest.manifest_id
                or report["account_scope_id"] != authorization.account_scope_id
                or datetime.fromisoformat(current.plan["requested_at"])
                < datetime.fromisoformat(latest[2])
                or not timedelta(0) <= at.value - cutoff <= _CHECKPOINT_AGE
                or not timedelta(0) <= at.value - received <= _CHECKPOINT_AGE
                or at.value > datetime.fromisoformat(current.plan["expires_at"])
            ):
                raise ValueError("matching fresh in-process ACTIVE decision required")
            positions = db.execute(
                """SELECT decision_sequence,(SELECT COUNT(*) FROM testnet_campaign_executions)
                   FROM testnet_admission_metadata WHERE singleton=1"""
            ).fetchone()
            prior = report["source_positions"]
            posting_positions = dict(
                db.execute(
                    "SELECT allocation_id,MAX(processing_position) FROM testnet_admission_posting_batches "
                    "GROUP BY allocation_id"
                )
            )
            fingerprints = dict(
                db.execute("SELECT grid_id,fingerprint FROM testnet_admission_allocations")
            )
            if (
                positions != (prior["campaign_decision_sequence"], prior["execution_count"])
                or fingerprints
                != {grid["grid_id"]: grid["projection_fingerprint"] for grid in report["grids"]}
                or any(
                    posting_positions.get(g["allocation_id"], 0) != prior[g["allocation_id"]]
                    for g in report["grids"]
                )
            ):
                raise ValueError("ledger changed after activation")
            _verify_successor(
                old, new, proposal, next(g for g in manifest.grids if g.grid_id == gid)
            )
            grants = tuple(
                (key, _grid_authority(new, authorization) if key == gid else grant)
                for key, grant in authorization.grid_authorizations
            )
            digest = successor_preview.preview_set_digest
            identity = _campaign_authorization_identity(
                preview_set_digest=digest,
                campaign_id=self._campaign_id,
                account_scope_id=authorization.account_scope_id,
                account_generation_id=self._generation_id,
                manifest_id=manifest.manifest_id,
                operator_id=authorization.operator_id,
                confirmed_at=authorization.confirmed_at,
                expires_at=authorization.expires_at,
                grid_authorizations=grants,
            )
            successor = replace(
                authorization,
                preview_set_digest=digest,
                grid_authorizations=grants,
                authorization_id=identity,
            )
            db.execute(
                "INSERT INTO testnet_campaign_epoch_rotations VALUES (?,?,?,?,?,?,?,?)",
                (
                    authorization.authorization_id,
                    identity,
                    digest,
                    gid,
                    old.epoch_id,
                    new.epoch_id,
                    report["source_checkpoint_id"],
                    at.identity_payload(),
                ),
            )
            db.execute(
                "UPDATE testnet_campaign_placement_session SET authorization_id=? WHERE singleton=1",
                (identity,),
            )
            return successor

    def resume(
        self,
        authorization: TestnetCampaignAuthorization,
        checkpoint: TestnetCampaignCheckpoint,
        *,
        confirmed_checkpoint_id: str,
        operator_id: str,
        at: DomainTime,
    ) -> None:
        self._check_authorization(authorization, at)
        if (
            operator_id != authorization.operator_id
            or checkpoint.checkpoint_id != confirmed_checkpoint_id
            or checkpoint.generation_id != self._generation_id
            or checkpoint.account_scope_id != authorization.account_scope_id
            or checkpoint.cutoff.value > at.value
            or not checkpoint.ready_for_admission
        ):
            raise ValueError(
                "continuation requires explicit confirmation of the reconciled account"
            )
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._load(connection)
            if row is None or row[:3] != (
                self._campaign_id,
                self._generation_id,
                authorization.authorization_id,
            ):
                raise ValueError("continuation differs from the original pinned campaign authority")
            if at.value >= datetime.fromisoformat(row[4].replace("Z", "+00:00")):
                raise ValueError("original campaign placement deadline has passed")
            if row[3] != self._coordinator_id and row[6] is not None:
                resumed_at = datetime.fromisoformat(row[6].replace("Z", "+00:00"))
                if checkpoint.cutoff.value <= resumed_at:
                    raise ValueError("continuation requires a fresh reconciled checkpoint")
            projections = tuple(
                connection.execute(
                    "SELECT grid_id, fingerprint FROM testnet_admission_allocations ORDER BY grid_id"
                )
            )
            if projections != checkpoint.allocation_fingerprints:
                raise ValueError("ledger changed after the confirmed checkpoint")
            if self._uncertain_dispatch(
                connection
            ) or SQLiteTestnetCampaignSettlementStore.has_unresolved_evidence(connection):
                raise ValueError("unresolved campaign evidence inhibits continuation")
            connection.execute(
                "UPDATE testnet_campaign_placement_session SET coordinator_id=?, "
                "last_resume_checkpoint=?, last_resume_at=? WHERE singleton=1",
                (self._coordinator_id, confirmed_checkpoint_id, at.identity_payload()),
            )

    @staticmethod
    def _uncertain_dispatch(connection: sqlite3.Connection) -> bool:
        return any(
            connection.execute(statement).fetchone() is not None
            for statement in (
                "SELECT 1 FROM testnet_campaign_dispatch_facts WHERE state IN ('IN_FLIGHT','AMBIGUOUS') LIMIT 1",
                "SELECT 1 FROM testnet_campaign_cancellations WHERE state IN ('IN_FLIGHT','AMBIGUOUS') LIMIT 1",
            )
        )
