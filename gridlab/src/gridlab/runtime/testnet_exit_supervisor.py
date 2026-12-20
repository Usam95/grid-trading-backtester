"""Exclusive Testnet placement of one verified retained SELL. No new BUY allocation."""

from datetime import timedelta
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from gridlab.canonical._identity import content_identity

from gridlab.runtime.testnet_campaign_application import (
    _verified_fee_policy,
    _observe_opening,
    _maker_would_cross,
    _market_ready,
    _MAX_ACCOUNT_AGE,
    _DISPATCH_RESERVE,
)
from gridlab.runtime.testnet_campaign_control import (
    _account_authority,
    _account_owner,
    CampaignBlocked,
)
from gridlab.runtime.testnet_campaign_dispatch import authorize_campaign_preview_set
from gridlab.runtime.testnet_exit_dispatch import restored_campaign_preview, dispatch_restored_exit
from gridlab.runtime.testnet_exit_review import prepare_latest_exit
from gridlab.runtime.testnet_exit_receipts import store_exit_receipts
from gridlab.runtime.testnet_exit_lineage import previous_exit, journal_path, origin_marker
from gridlab.runtime.testnet_exit_restore import _check, restore_exit
from gridlab.runtime.testnet_private_policy import review
from gridlab.runtime.testnet_profiles import TestnetAccountManifest
from gridlab.runtime.testnet_stopped_exit import stopped_exit


def supervise_exit(
    *, source: Path, owner_root: Path, campaign_id: str, io, stop_requested, confirm
):
    """Call confirm with the complete preview. A declined preview remains read-only on the venue."""
    lot = stopped_exit(source)
    owner = _account_owner(io.account_evidence)
    marker = owner_root / (owner + ".json")
    marker_bytes = marker.read_bytes()
    previous = json.loads(marker_bytes)
    prior = previous_exit(marker, previous, lot)
    if prior:
        previous = origin_marker(previous)
    if not (
        lot.account_owner == owner
        and previous["campaign_id"] == lot.campaign_id
        and previous["stage"] in ("t07auto3", "t07auto4")
        and Path(previous["evidence_directory"]).resolve() == source.resolve()
        and previous["active"] is False
        and previous["qualified"] is True
        and previous["readiness_passed"] is True
        and stop_requested() is False
        and not review(source, previous["stage"], lot.campaign_id, owner)
    ):
        raise CampaignBlocked("retained SELL requires a qualified stopped predecessor")
    manifest = TestnetAccountManifest.from_payload(
        json.loads((source / "opening.json").read_bytes())["manifest"]
    )
    (profile,) = manifest.grids
    if (
        profile.symbol != "ETHUSDT"
        or set(io.grids) != {profile.grid_id}
        or io.grids[profile.grid_id].profile != profile
    ):
        raise CampaignBlocked("restoration grid differs from predecessor")
    if not (io.clock_ready and io.private_ready):
        raise CampaignBlocked("restoration requires healthy private stream and clock")
    opening, cursors = _observe_opening(io, manifest, io.generation.generation_id)
    if _account_owner(opening) != owner or set(cursors) != {profile.symbol}:
        raise CampaignBlocked("incomplete restoration overlap")
    fees = _verified_fee_policy(opening, private=True)
    receipts: list[dict[str, object]] = []
    bodies: list[str] = []
    with _account_authority(owner, campaign_id, root=owner_root) as authority:
        if authority.read_bytes() != marker_bytes:
            raise CampaignBlocked("predecessor changed before review")
        # The scratch journal has its own lock. Never re-enter the real owner lock.
        with TemporaryDirectory(prefix="gridlab-preview-") as work:
            scratch = Path(work)
            (scratch / marker.name).write_bytes(marker_bytes)
            while prior:
                with (
                    closing(
                        sqlite3.connect(
                            journal_path(marker, prior.parent, lot).resolve().as_uri() + "?mode=ro",
                            uri=True,
                        )
                    ) as db,
                    closing(
                        sqlite3.connect(journal_path(scratch / marker.name, prior.parent, lot))
                    ) as copy,
                ):
                    db.backup(copy)
                prior = prior.parent
            restored, evidence, account = prepare_latest_exit(
                io=io,
                owner_root=scratch,
                campaign_id=campaign_id,
                stop_requested=stop_requested,
                receipt_collector=receipts,
                response_bodies=bodies,
            )
    if _verified_fee_policy(account, private=True) != fees or fees.maker_fee.decimal != 0:
        raise CampaignBlocked("restored maker fee exposure differs from zero-fee rehearsal")
    plan = restored_campaign_preview(source, restored, campaign_id)

    def guard(command, binding, route, at):
        io.poll()
        market = io.grids[profile.grid_id].proposal_inputs(io.clock())
        if io.drain_private():
            raise CampaignBlocked("private events require another signed reconciliation")
        return (
            io.clock_ready
            and io.private_ready
            and not io.generation.reset_detected
            and stop_requested() is False
            and timedelta(0)
            <= io.clock().value - account.received_at.value
            < _MAX_ACCOUNT_AGE - _DISPATCH_RESERVE
            and _market_ready(market)
            and not _maker_would_cross("SELL", lot.target, market.best_bid_offer)
            and command == restored.command
            and io.clock().value < restored.preview.expires_at.value
        )

    if not guard(restored.command, None, None, io.clock()):
        raise CampaignBlocked("verified maker or receipt window unavailable")
    consent = confirm(plan)
    if consent is None:
        return None
    operator, digest = consent
    auth = authorize_campaign_preview_set(
        plan,
        confirmed=True,
        confirmed_preview_set_digest=digest,
        operator_id=operator,
        confirmed_at=io.clock(),
        expires_at=restored.preview.expires_at,
    )
    (route,) = io.make_routes(plan, auth, preview_rules={profile.grid_id: evidence.rules})

    def persist_receipts(db, current):
        # Executed under the real owner lock and the reservation transaction.
        if (
            current != restored
            or marker.read_bytes() != marker_bytes
            or stopped_exit(source) != lot
            or io.generation.generation_id != evidence.generation
            or _account_owner(io.account_evidence) != owner
            or restored_campaign_preview(source, current, campaign_id) != plan
        ):
            raise CampaignBlocked("approved restoration has changed")
        store_exit_receipts(db, receipts, bodies)
        values = (
            current.command.command_id,
            evidence.checkpoint,
            auth.authorization_id,
            plan.preview_set_digest,
            json.dumps(receipts, sort_keys=True),
        )
        db.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_review_receipts(
            command TEXT PRIMARY KEY, checkpoint TEXT NOT NULL, authorization TEXT NOT NULL,
            preview_digest TEXT NOT NULL, receipts TEXT NOT NULL, digest TEXT NOT NULL)""")
        db.execute(
            "INSERT INTO testnet_exit_review_receipts VALUES(?,?,?,?,?,?)",
            (*values, content_identity("testnet-exit-review-receipts/v1", values)),
        )
        ledger = json.loads((source / "financial-terminal.json").read_bytes())
        if not guard(current.command, None, route, io.clock()):
            raise CampaignBlocked("restoration became unsafe during confirmation")
        now = io.clock()
        _check(lot, ledger, evidence, now)
        if not auth.covers(plan, confirmed_at=now):
            raise CampaignBlocked("confirmed restoration expired")

    if marker.read_bytes() != marker_bytes or not guard(restored.command, None, route, io.clock()):
        raise CampaignBlocked("predecessor or restoration guard changed")
    # Reproduce the exact preview time, then enforce current freshness before commit.
    restored = restore_exit(
        source, owner_root, evidence, restored.preview.previewed_at, on_review=persist_receipts
    )
    return dispatch_restored_exit(
        source=source,
        owner_root=owner_root,
        restored=restored,
        authorization=auth,
        io=io,
        rules=route.venue_rules,
        adapter=route.adapter,
        stop_requested=stop_requested,
        placement_guard=guard,
    )
