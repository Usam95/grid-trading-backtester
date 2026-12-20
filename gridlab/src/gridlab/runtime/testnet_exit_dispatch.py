"""Single restored exit under the existing campaign dispatch and account lock."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3

from gridlab.accounting.allocation import (
    apply_posting_batch,
    restore_paired_sell_batch,
    reservation_release_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.persistence.allocation_journal import _encode_batch
from gridlab.runtime.testnet import managed_client_order_id
from gridlab.runtime.testnet_account_store import TestnetGridRunBinding, testnet_account_scope_id
from gridlab.runtime.testnet_campaign_control import _account_authority, _account_owner
from gridlab.runtime.testnet_campaign_dispatch import (
    DispatchState,
    RestoredSellClaim,
    TestnetCampaignPreviewSet,
    TestnetGridDispatchRoute,
    TestnetSymbolDispatchAuthority,
)
from gridlab.runtime.testnet_exit_restore import RestoredExit
from gridlab.runtime.testnet_exit_lineage import (
    previous_exit,
    source_identity,
    journal_path,
    origin_marker,
)
from gridlab.runtime.testnet_observation import _write_json
from gridlab.runtime.testnet_profiles import TestnetAccountManifest
from gridlab.runtime.testnet_shared_admission import TestnetOrderOwner, SQLiteTestnetAdmissionStore
from gridlab.runtime.testnet_stopped_exit import stopped_exit, _projection
from datetime import datetime


def restored_campaign_preview(source: Path, restored: RestoredExit, campaign: str):
    lot = stopped_exit(source)
    manifest = TestnetAccountManifest.from_payload(
        json.loads((source / "opening.json").read_bytes())["manifest"]
    )
    (profile,) = manifest.grids
    preview = restored.preview
    if not (
        campaign.strip()
        and campaign != lot.campaign_id
        and profile.grid_id == lot.grid_id
        and testnet_account_scope_id(manifest) == lot.account_scope_id
        and preview.generation_id != lot.generation_id
        and lot.pair.obligation_id == restored.obligation
        and lot.pair.lot_id == restored.lot
        and lot.quantity == restored.quantity
        and lot.target == restored.price
        and restored.command.quantity.decimal == lot.quantity
        and restored.command.price.decimal == lot.target
    ):
        raise ValueError("restored plan lost original custody")
    binding = TestnetGridRunBinding(
        lot.account_scope_id,
        preview.generation_id,
        campaign,
        manifest.manifest_id,
        lot.allocation_id,
        lot.run_id,
        profile,
    )
    return TestnetCampaignPreviewSet.build(
        manifest=manifest,
        campaign_id=campaign,
        account_scope_id=lot.account_scope_id,
        account_generation_id=preview.generation_id,
        bindings=(binding,),
        previews_by_grid={lot.grid_id: preview},
    )


class _ExitOutbox:
    def __init__(self, restored, db):
        self.restored = restored
        self.db = db

    def pending_command(self, command_id):
        cmd = self.restored.command
        if cmd.command_id != command_id:
            return None
        with closing(sqlite3.connect(self.db)) as con:
            row = con.execute(
                "SELECT command FROM testnet_restoration_reviews WHERE obligation=? ORDER BY sequence DESC LIMIT 1",
                (self.restored.obligation,),
            ).fetchone()
        from gridlab.runtime.isolated import _decode_intent

        return cmd if row and _decode_intent(json.loads(row[0])) == cmd else None

    def pending_commands(self):
        cmd = self.pending_command(self.restored.command.command_id)
        return (cmd,) if cmd else ()

    def paired_consequence_authorization(self, command_id):
        return None

    def bind(self, command_id, venue_order_id, *, bound_at):
        if not str(venue_order_id).isdigit() or int(venue_order_id) <= 0:
            raise ValueError("invalid restored venue ID")
        with closing(sqlite3.connect(self.db)) as db, db:
            if (
                db.execute(
                    "UPDATE testnet_exit_transmissions SET venue=? WHERE command=? AND venue IS NULL",
                    (venue_order_id, command_id),
                ).rowcount
                != 1
            ):
                raise ValueError("unclaimed or already bound SELL")


def _claim(source, db, restored, lot):
    identity = source_identity(lot, restored.prior)
    ledger = json.loads((source / "financial-terminal.json").read_bytes())
    with closing(
        sqlite3.connect(
            (source / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
    ) as prior:
        state = _projection(prior, ledger, ledger["grids"][0])
    if restored.prior:
        state = restored.prior.replay(state, lot)
    with closing(sqlite3.connect(db)) as con:
        ((stamp,),) = con.execute(
            "SELECT recorded FROM testnet_restored_exits WHERE obligation=?", (restored.obligation,)
        )
    batch = restore_paired_sell_batch(
        allocation=state,
        cancelled_order_id=restored.prior.order if restored.prior else lot.pair.paired_order_id,
        order_id=restored.order_id,
        reservation_id=content_identity("testnet-restored-reservation/v1", identity),
        source_event_id=identity,
        event_time=DomainTime(datetime.fromisoformat(stamp)),
    )
    successor = apply_posting_batch(state, batch)
    if successor.fingerprint != restored.fingerprint or not successor.last_invariants.passed:
        raise ValueError("restored posting cannot be reproduced")
    return successor, RestoredSellClaim(
        restored.obligation,
        restored.lot,
        identity,
        restored.fingerprint,
        json.dumps(_encode_batch(batch), sort_keys=True),
    )


def _close_rejection(marker, active, db, restored, successor):
    """Release only a definitive refusal without a native venue binding."""
    key = restored.command.command_id
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        proof = con.execute(
            """SELECT f.completed_at,f.reason FROM testnet_campaign_dispatch_facts f
            JOIN testnet_exit_transmissions t ON f.command_id=t.command
            JOIN testnet_admission_outbox o ON o.command_id=t.command
            WHERE f.command_id=? AND f.campaign_id=? AND f.account_generation_id=?
            AND f.state='REJECTED' AND f.venue_order_id IS NULL AND t.venue IS NULL
            AND t.authorization=? AND o.status='PENDING'""",
            (key, active["campaign_id"], active["generation_id"], active["authorization_id"]),
        ).fetchone()
        if not proof or json.loads(marker.read_bytes()) != active:
            raise ValueError("exit rejection lacks an unbound durable refusal")
        stamp, reason = proof
        release = reservation_release_batch(
            allocation=successor,
            order_id=restored.order_id,
            source_event_id=content_identity("restored-exit-refusal/v1", (key, stamp, reason)),
            event_time=DomainTime(datetime.fromisoformat(stamp)),
        )
        closed = apply_posting_batch(successor, release)
        if not closed.last_invariants.passed:
            raise ValueError("rejected SELL release failed")
        con.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_refusals(
            command TEXT PRIMARY KEY NOT NULL, release TEXT NOT NULL, fingerprint TEXT NOT NULL)""")
        values = (key, json.dumps(_encode_batch(release), sort_keys=True), closed.fingerprint)
        prior = con.execute(
            "SELECT * FROM testnet_exit_refusals WHERE command=?", (key,)
        ).fetchone()
        if prior is None:
            con.execute("INSERT INTO testnet_exit_refusals VALUES(?,?,?)", values)
        elif prior != values:
            raise ValueError("inconsistent rejection release")
    _write_json(
        marker,
        dict(
            active,
            active=False,
            qualified=False,
            readiness_passed=False,
            status="REJECTED",
            remaining=str(restored.quantity),
            projection=closed.fingerprint,
            cutoff=stamp,
        ),
    )


def dispatch_restored_exit(
    *,
    source: Path,
    owner_root: Path,
    restored: RestoredExit,
    authorization,
    io,
    rules,
    adapter,
    stop_requested,
    placement_guard,
):
    """Claim exclusive custody before transport. Only reconciled closeout can release it."""
    campaign = authorization.campaign_id
    plan = restored_campaign_preview(source, restored, campaign)
    lot = stopped_exit(source)
    (entry,) = plan.grids
    cmd = restored.command
    owner = TestnetOrderOwner(
        plan.account_scope_id,
        plan.account_generation_id,
        lot.symbol,
        managed_client_order_id(cmd),
        None,
        restored.order_id,
        cmd.command_id,
        campaign,
        lot.grid_id,
        lot.allocation_id,
        lot.run_id,
        plan.manifest_id,
        entry.effective_profile_id,
        cmd.active_epoch_id,
    )
    route = TestnetGridDispatchRoute(
        lot.grid_id,
        lot.symbol,
        lot.run_id,
        lot.allocation_id,
        entry.effective_profile_id,
        rules,
        io.generation,
        entry.preview.configuration_id,
        entry.preview.risk_limits_identity,
        adapter,
    )
    with _account_authority(lot.account_owner, campaign, root=owner_root) as marker:
        current = json.loads(marker.read_bytes())
        if previous_exit(marker, current, lot) != restored.prior:
            raise ValueError("exit predecessor changed")
        previous = origin_marker(current)
        if not (
            previous.get("active") is False
            and previous.get("qualified") is True
            and previous.get("readiness_passed") is True
            and previous["campaign_id"] == lot.campaign_id
            and Path(previous["evidence_directory"]).resolve() == source.resolve()
        ):
            raise ValueError("predecessor no longer owns stopped exit")
        db = journal_path(marker, restored.prior, lot)
        successor, claim = _claim(source, db, restored, lot)
        SQLiteTestnetAdmissionStore(db)
        outbox = _ExitOutbox(restored, db)
        active = dict(
            active=True,
            campaign_id=campaign,
            stage="RESTORED_EXIT",
            qualified=False,
            source_directory=str(source.resolve()),
            command_id=cmd.command_id,
            obligation=restored.obligation,
            generation_id=plan.account_generation_id,
            generation=io.generation.to_payload(),
            confirmed_at=authorization.confirmed_at.value.isoformat(),
            expires_at=authorization.expires_at.value.isoformat(),
            operator_id=authorization.operator_id,
            preview_digest=plan.preview_set_digest,
            authorization_id=authorization.authorization_id,
            predecessor=current,
        )

        def guard(command, owner, route, at):
            if not (
                io.clock_ready
                and io.generation == route.generation
                and not io.generation.reset_detected
                and _account_owner(io.account_evidence) == lot.account_owner
                and stop_requested() is False
                and authorization.covers(plan, confirmed_at=at)
                and entry.preview.previewed_at.value <= at.value < entry.preview.expires_at.value
                and placement_guard(command, owner, route, at) is True
            ):
                raise ValueError("restored placement gate refused")

        def before(command, owner, route, at):
            if json.loads(marker.read_bytes()) != active:
                raise ValueError("lost restoration ownership")
            guard(command, owner, route, at)

        def transaction(*, connection, command, owner, route, at):
            before(command, owner, route, at)
            if connection.execute(
                "SELECT 1 FROM testnet_campaign_dispatch_facts WHERE state IN ('IN_FLIGHT','AMBIGUOUS')"
            ).fetchone():
                raise ValueError("another unresolved exit")

        authority = TestnetSymbolDispatchAuthority(
            database_path=db,
            admission=outbox,
            preview_set=plan,
            authorization=authorization,
            routes=(route,),
            order_owner_lookup=lambda key: owner if key == cmd.command_id else None,
            bind_venue_order=outbox.bind,
            before_dispatch=before,
            transactional_dispatch_gate=transaction,
            restored_sell=claim,
            clock=io.clock,
        )
        guard(cmd, owner, route, io.clock())
        _write_json(marker, active)
        try:
            result = authority.dispatch(cmd.command_id, dispatched_at=io.clock())
            if result.state == DispatchState.REJECTED:
                _close_rejection(marker, active, db, restored, successor)
            return result
        except Exception:
            # Only a proven pre-claim failure permits the previous stopped
            # marker to be restored. An ambiguous send remains exclusive.
            with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True)) as con:
                con.execute("BEGIN IMMEDIATE")
                if (
                    json.loads(marker.read_bytes()) == active
                    and not con.execute(
                        "SELECT 1 FROM testnet_campaign_dispatch_facts WHERE command_id=?",
                        (cmd.command_id,),
                    ).fetchone()
                ):
                    _write_json(marker, current)
            raise
