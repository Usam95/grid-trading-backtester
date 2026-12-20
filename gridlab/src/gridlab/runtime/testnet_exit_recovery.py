"""Recover a supervised exit. Optional STOP can only cancel its exact venue order."""

from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3

from gridlab.canonical._identity import content_identity
from gridlab.persistence.allocation_journal import _decode_batch
from gridlab.runtime.isolated import _decode_intent
from gridlab.runtime.testnet import TestnetPlanPreview, TestnetGeneration
from gridlab.runtime.contracts import TestnetCancelRequestV1
from gridlab.runtime.isolated import _testnet_cancel_intent
from gridlab.runtime.testnet_exit_dispatch import restored_campaign_preview
from gridlab.runtime.testnet_campaign_dispatch import authorize_campaign_preview_set
from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_campaign_control import _account_authority, _account_owner
from gridlab.runtime.testnet_campaign_dispatch import DispatchState, SQLiteTestnetDispatchJournal
from gridlab.runtime.testnet_exit_restore import RestoredExit
from gridlab.runtime.testnet_exit_receipts import store_exit_receipts
from gridlab.runtime.testnet_exit_lineage import source_identity, journal_path, previous_exit
from gridlab.runtime.testnet_exit_settlement import ExitSettlement, settle_exit
from gridlab.runtime.testnet_observation import _write_json
from gridlab.runtime.testnet_stopped_exit import stopped_exit


def _intent(scope, restored, generation, oid, at):
    command = restored.command
    return _testnet_cancel_intent(
        TestnetCancelRequestV1(
            schema_version="testnet-cancel-request/v1",
            account_scope_id=scope,
            generation_id=generation.generation_id,
            managed_order_id=restored.order_id,
            client_order_id=restored.preview.order_intents[0].client_order_id,
            venue_order_id=oid,
            placement_command_id=command.command_id,
            active_epoch_id=command.active_epoch_id,
            side=command.side,
            quantity=command.quantity,
            price=command.price,
            requested_at=at,
        )
    )


def _stop_state(db, scope, restored, generation, oid, at, requested):
    key = restored.command.command_id
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_stops(
            placement TEXT PRIMARY KEY NOT NULL, cancellation TEXT UNIQUE NOT NULL, venue TEXT NOT NULL, requested TEXT NOT NULL)""")
        row = con.execute(
            "SELECT cancellation,venue,requested FROM testnet_exit_stops WHERE placement=?", (key,)
        ).fetchone()
        if row:
            stamp = DomainTime(datetime.fromisoformat(row[2]))
            cancel = _intent(scope, restored, generation, oid, stamp)
            if row[:2] != (cancel.command_id, oid) or stamp.value > at.value:
                raise ValueError("unverified restored cancellation")
            return cancel
        if requested:
            cancel = _intent(scope, restored, generation, oid, at)
            con.execute(
                "INSERT INTO testnet_exit_stops VALUES(?,?,?,?)",
                (key, cancel.command_id, oid, at.value.isoformat()),
            )
            return cancel
    return None


def _cancel(io, source, active, restored, generation, cancel, db, at):
    preview = restored_campaign_preview(source, restored, active["campaign_id"])
    auth = authorize_campaign_preview_set(
        preview,
        confirmed=True,
        confirmed_preview_set_digest=active["preview_digest"],
        operator_id=active["operator_id"],
        confirmed_at=DomainTime(datetime.fromisoformat(active["confirmed_at"])),
        expires_at=DomainTime(datetime.fromisoformat(active["expires_at"])),
    )
    if auth.authorization_id != active["authorization_id"]:
        raise ValueError("restored cancellation authority changed")
    (route,) = io.make_routes(preview, auth, generation=generation, cancel_only=True)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_cancel_attempts(
            cancellation TEXT NOT NULL, attempt INTEGER NOT NULL, at TEXT NOT NULL,
            result TEXT NOT NULL, PRIMARY KEY(cancellation,attempt))""")
        prior = con.execute(
            "SELECT attempt,at FROM testnet_exit_cancel_attempts WHERE cancellation=? ORDER BY attempt DESC LIMIT 1",
            (cancel.command_id,),
        ).fetchone()
        if prior and at.value - datetime.fromisoformat(prior[1]) < timedelta(seconds=5):
            return
        attempt = prior[0] + 1 if prior else 1
        con.execute(
            "INSERT INTO testnet_exit_cancel_attempts VALUES(?,?,?,'IN_FLIGHT')",
            (cancel.command_id, attempt, at.value.isoformat()),
        )
    # Only a subsequent signed reconciliation may release the reservation.
    outcome = route.adapter.dispatch(cancel, attempt_number=attempt, dispatched_at=io.clock())
    with closing(sqlite3.connect(db)) as con, con:
        con.execute(
            "UPDATE testnet_exit_cancel_attempts SET result=? WHERE cancellation=? AND attempt=?",
            (getattr(outcome, "reason", "UNKNOWN"), cancel.command_id, attempt),
        )


def load_exit_claim(marker, active, lot, prior):
    campaign_id = active["campaign_id"]
    identity = source_identity(lot, prior)
    db = journal_path(marker, prior, lot)
    key = active["command_id"]
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        ((venue, raw, preview, batch, fingerprint),) = con.execute(
            """SELECT t.venue,o.command_json,r.preview,e.batch,e.projection
            FROM testnet_exit_transmissions t
            JOIN testnet_admission_outbox o ON o.command_id=t.command
            JOIN testnet_restored_exits e ON e.source=t.source
            JOIN testnet_restoration_reviews r ON r.obligation=e.obligation AND r.command=o.command_json
            WHERE t.source=? AND t.command=? AND t.authorization=? AND o.status='DISPATCHED'
            AND e.generation=? AND e.campaign=? AND e.obligation=?""",
            (
                identity,
                key,
                active["authorization_id"],
                active["generation_id"],
                campaign_id,
                active["obligation"],
            ),
        )
    cmd = _decode_intent(json.loads(raw))
    plan = TestnetPlanPreview.from_payload(json.loads(preview))
    restored = RestoredExit(
        lot.pair.obligation_id,
        lot.pair.lot_id,
        cmd.managed_order_id,
        lot.quantity,
        lot.target,
        _decode_batch(json.loads(batch)).processing_position,
        fingerprint,
        cmd,
        plan,
        prior,
    )
    return db, venue, restored


def reconcile_restored_exit(
    *, owner_root: Path, campaign_id: str, io, stop: bool = False
) -> ExitSettlement:
    owner = _account_owner(io.account_evidence)
    with _account_authority(owner, campaign_id, root=owner_root) as marker:
        active = json.loads(marker.read_bytes())
        raw = dict(active["generation"])
        raw["established_at"] = DomainTime(
            datetime.fromisoformat(raw["established_at"].replace("Z", "+00:00"))
        )
        generation = TestnetGeneration(**raw)
        if not (
            active.get("active") is True
            and active.get("stage") == "RESTORED_EXIT"
            and active["campaign_id"] == campaign_id
            and io.clock_ready
            and not io.generation.reset_detected
            and generation.generation_id == active["generation_id"]
            and not generation.reset_detected
            and generation.closure_reason is None
            and generation.credential_fingerprint == io.generation.credential_fingerprint
            and generation.key_vault_version == io.generation.key_vault_version
        ):
            raise ValueError("exit reconciliation requires active ownership")
        source = Path(active["source_directory"])
        lot = stopped_exit(source)
        prior = previous_exit(marker, active["predecessor"], lot)
        db, venue, restored = load_exit_claim(marker, active, lot, prior)
        key = active["command_id"]
        plan = restored.preview
        cmd = restored.command
        journal = SQLiteTestnetDispatchJournal(db)
        fact = journal.fact(key)
        if not (
            fact
            and fact.state
            in {DispatchState.IN_FLIGHT, DispatchState.AMBIGUOUS, DispatchState.ACKNOWLEDGED}
            and fact.campaign_id == campaign_id
            and fact.account_generation_id == plan.generation_id == active["generation_id"]
            and fact.grid_id == lot.grid_id
            and fact.symbol == lot.symbol
            and key == cmd.command_id
            and lot.account_owner == owner
            and (prior.campaign if prior else lot.campaign_id)
            == active["predecessor"]["campaign_id"]
        ):
            raise ValueError("unverified exit dispatch")
        start = io.clock()
        receipts = []
        bodies = []

        def read(response, path):
            if not (
                response.method == "GET"
                and response.status_code == 200
                and response.path == "/api/v3/" + path
                and json.loads(response.raw_payload) == response.body
                and start.value <= response.received_at.value <= io.clock().value
            ):
                raise ValueError("invalid recovery receipt")
            bodies.append(response.raw_payload)
            receipts.append(
                dict(
                    method=response.method,
                    path=response.path,
                    signed=True,
                    status_code=response.status_code,
                    received_at=response.received_at.value.isoformat(),
                    sha256=hashlib.sha256(response.raw_payload.encode("utf-8")).hexdigest(),
                )
            )
            return response.body

        rest = io.rest
        client = plan.order_intents[0].client_order_id
        bound = venue or fact.venue_order_id
        order = read(
            rest.query_order(symbol=lot.symbol, order_id=int(bound))
            if bound
            else rest.query_order(symbol=lot.symbol, orig_client_order_id=client),
            "order",
        )
        oid = str(order["orderId"])
        if any(v is not None and v != oid for v in (venue, fact.venue_order_id)):
            raise ValueError("restored venue identity changed")
        cancellation = _stop_state(
            db, lot.account_scope_id, restored, generation, oid, start, False
        )
        reported_client = order["clientOrderId"]
        if reported_client != client:
            if not (
                bound == oid
                and cancellation is not None
                and order["status"] == "CANCELED"
                and isinstance(reported_client, str)
                and reported_client.strip()
            ):
                raise ValueError("unverified restored cancellation client identity")
            # Only the native-ID query of an already bound STOP may report
            # a replacement client ID. Preserve both IDs and raw receipt hash.
            order = dict(order, clientOrderId=client)
        trades = read(rest.my_trades(symbol=lot.symbol, order_id=int(oid)), "myTrades")
        opened = read(rest.open_orders(), "openOrders")
        account = read(rest.account(), "account")
        at = io.clock()
        if not (
            io.clock_ready
            and fact.claimed_at.value <= start.value
            and timedelta(0) <= at.value - start.value < timedelta(seconds=5)
            and json.loads(marker.read_bytes()) == active
        ):
            raise ValueError("stale recovery evidence")
        result = settle_exit(
            source,
            owner_root,
            restored,
            order=order,
            trades=trades,
            account=account,
            open_orders=opened,
            at=at,
        )
        unexpected_fee = any(Decimal(t["commission"]) != 0 for t in trades)
        record = dict(
            campaign=campaign_id,
            generation=generation.generation_id,
            command=key,
            venue=oid,
            client=client,
            reported_client=reported_client,
            projection=result.projection.fingerprint,
            status=result.status,
            observed=at.value.isoformat(),
            receipts=receipts,
            unexpected_fee=unexpected_fee,
        )
        with closing(sqlite3.connect(db)) as con, con:
            store_exit_receipts(con, receipts, bodies)
            con.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_receipts(
                digest TEXT PRIMARY KEY NOT NULL, command TEXT NOT NULL, evidence TEXT NOT NULL)""")
            con.execute(
                "INSERT OR IGNORE INTO testnet_exit_receipts VALUES(?,?,?)",
                (
                    content_identity("testnet-restored-receipts/v1", record),
                    key,
                    json.dumps(record, sort_keys=True),
                ),
            )
        if venue is None:
            with closing(sqlite3.connect(db)) as con, con:
                if (
                    con.execute(
                        "UPDATE testnet_exit_transmissions SET venue=? WHERE command=? AND venue IS NULL",
                        (oid, key),
                    ).rowcount
                    != 1
                ):
                    raise ValueError("exit ownership changed")
        if fact.state != DispatchState.ACKNOWLEDGED:
            journal.record_resolution(
                command_id=key,
                state=DispatchState.ACKNOWLEDGED,
                completed_at=at,
                venue_order_id=oid,
                reason="authenticated_restored_exit",
            )
        if not result.terminal and (stop is True or cancellation is not None):
            cancellation = _stop_state(
                db, lot.account_scope_id, restored, generation, oid, at, True
            )
            _cancel(io, source, active, restored, generation, cancellation, db, at)
        if unexpected_fee:
            raise ValueError("unexpected restored exit fee requires financial review")
        if result.terminal:
            _write_json(
                marker,
                dict(
                    active,
                    active=False,
                    qualified=False,
                    readiness_passed=False,
                    status=result.status,
                    remaining=str(result.remaining),
                    venue_order_id=oid,
                    projection=result.projection.fingerprint,
                    cutoff=at.value.isoformat(),
                ),
            )
        return result
