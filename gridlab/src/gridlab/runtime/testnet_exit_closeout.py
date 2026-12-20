"""Read-only replay of a completed restored exit. Never issues campaign authority."""

from contextlib import closing
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_exit_lineage import previous_exit, origin_marker
from gridlab.runtime.testnet_exit_recovery import load_exit_claim
from gridlab.runtime.testnet_exit_settlement import (
    _check_account,
    _check_order,
    _require,
    _settle_trades,
    _starting_projection,
)
from gridlab.runtime.testnet_stopped_exit import stopped_exit


def _terminal_bodies(db, marker, client):
    last = None
    bodies = None
    for digest, key, raw in db.execute("SELECT * FROM testnet_exit_receipts ORDER BY rowid"):
        data = json.loads(raw)
        at = datetime.fromisoformat(data["observed"])
        _require(
            digest == content_identity("testnet-restored-receipts/v1", data)
            and key == data["command"] == marker["command_id"]
            and data["venue"] == marker["venue_order_id"]
            and data["campaign"] == marker["campaign_id"]
            and data["generation"] == marker["generation_id"]
            and data["client"] == data["reported_client"] == client
            and data["unexpected_fee"] is False
            and data["status"] in ("NEW", "PARTIALLY_FILLED", "FILLED")
            and (last is None or last < at)
            and bodies is None,
            "restored receipt lineage differs",
        )
        last = at
        responses = []
        for name, receipt in zip(
            ("order", "myTrades", "openOrders", "account"), data["receipts"], strict=True
        ):
            ((payload,),) = db.execute(
                "SELECT payload FROM testnet_exit_response_bodies WHERE digest=?",
                (receipt["sha256"],),
            )
            received = datetime.fromisoformat(receipt["received_at"])
            _require(
                receipt["signed"] is True
                and receipt["method"] == "GET"
                and receipt["status_code"] == 200
                and receipt["path"] == "/api/v3/" + name
                and 0 <= (at - received).total_seconds() < 5
                and hashlib.sha256(payload).hexdigest() == receipt["sha256"],
                "unverified exit body",
            )
            responses.append(json.loads(payload))
        _require(responses[0]["status"] == data["status"], "order status mismatch")
        if data["status"] == "FILLED":
            _require(
                data["projection"] == marker["projection"] and data["observed"] == marker["cutoff"],
                "terminal cutoff differs",
            )
            bodies = responses
    if bodies is None:
        raise ValueError("terminal exit evidence missing")
    return bodies


def replay_filled_exit(marker: Path, closed: dict, owner: str):
    """Validate terminal evidence under the caller's account lock."""
    _require(
        closed["stage"] == "RESTORED_EXIT"
        and closed["active"] is False
        and closed["qualified"] is False
        and closed["readiness_passed"] is False
        and closed["status"] == "FILLED"
        and Decimal(closed["remaining"]) == 0
        and json.loads(marker.read_bytes()) == closed,
        "exit not closed",
    )
    source = Path(closed["source_directory"])
    lot = stopped_exit(source)
    origin = origin_marker(closed)
    _require(
        lot.account_owner == owner
        and origin["campaign_id"] == lot.campaign_id
        and Path(origin["evidence_directory"]).resolve() == source.resolve()
        and origin["qualified"] is True
        and origin["readiness_passed"] is True
        and closed["obligation"] == lot.pair.obligation_id,
        "foreign original campaign",
    )
    prior = previous_exit(marker, closed["predecessor"], lot)
    path, venue, restored = load_exit_claim(marker, closed, lot, prior)
    ledger = json.loads((source / "financial-terminal.json").read_bytes())
    at = DomainTime(datetime.fromisoformat(closed["cutoff"]))
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        ((command, campaign, generation, grid, symbol, status, native),) = db.execute(
            "SELECT command_id,campaign_id,account_generation_id,grid_id,symbol,state,venue_order_id FROM testnet_campaign_dispatch_facts"
        )
        _require(
            command == closed["command_id"] == restored.command.command_id
            and campaign == closed["campaign_id"]
            and generation == closed["generation_id"] == restored.preview.generation_id
            and grid == lot.grid_id
            and symbol == lot.symbol
            and status == "ACKNOWLEDGED"
            and venue == native == closed["venue_order_id"],
            "unverified exit dispatch",
        )
        (intent,) = restored.preview.order_intents
        order, trades, opened, account = _terminal_bodies(db, closed, intent.client_order_id)
        _require(
            _check_order(restored, lot, order, opened) == ("FILLED", venue)
            and not opened
            and trades
            and all(Decimal(t["commission"]) == 0 and t["isMaker"] is True for t in trades),
            "exit is not a settled maker fill",
        )
        state = _starting_projection(db, source, lot, ledger, restored)
        state, batches, executions = _settle_trades(lot, restored, state, ledger, order, trades, at)
        _check_account(account, ledger, lot, state, Decimal(0))
        values = (
            restored.obligation,
            command,
            symbol,
            venue,
            "FILLED",
            at.value.isoformat(),
            json.dumps(batches, sort_keys=True),
            state.fingerprint,
        )
        (row,) = db.execute("SELECT * FROM testnet_exit_settlements")
        owned = list(
            db.execute(
                "SELECT symbol,trade,obligation FROM testnet_exit_trade_owners ORDER BY trade"
            )
        )
        _require(
            row == (*values, content_identity("testnet-exit-settlement/v1", values))
            and owned == [(s, t, restored.obligation) for s, t in executions]
            and state.fingerprint == closed["projection"]
            and state.last_invariants.passed
            and not state.lot(lot.pair.lot_id).inventory_quantity,
            "unverified exit projection",
        )
        return (
            state,
            {b["asset"]: b["free"] for b in account["balances"]},
            max(t for _, t in executions),
        )


def verified_handoff(marker: Path, closed: dict, owner: str, *, expected_stage: str):
    """Keep the original campaign's qualification separate from the exit settlement."""
    from gridlab.runtime.testnet_private_policy import review
    from gridlab.runtime.testnet_campaign_session import ADAPTATION_POLICY

    original = origin_marker(closed)
    source = Path(original["evidence_directory"])
    _require(
        original["stage"] == expected_stage
        and expected_stage in ("t07auto3", "t07auto4")
        and original["duration_seconds"] == 1800
        and source.is_absolute()
        and not review(source, expected_stage, original["campaign_id"], owner),
        "original campaign review failed",
    )
    state, balances, cursor = replay_filled_exit(marker, closed, owner)
    opening = json.loads((source / "opening.json").read_bytes())
    status = json.loads((source / "status.json").read_bytes())
    ledger = json.loads((source / "financial-terminal.json").read_bytes())
    with closing(
        sqlite3.connect((source / "campaign.sqlite3").as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        (consent,) = db.execute(
            "SELECT policy,manifest_id,original_preview,deadline FROM testnet_campaign_adaptation_consent"
        )
    _require(
        consent
        == (
            ADAPTATION_POLICY,
            ledger["manifest_id"],
            status["preview_set_digest"],
            status["deadline"],
        )
        and opening["account_owner"] == owner
        and opening["campaign_id"] == original["campaign_id"]
        and original["campaign_id"] != closed["campaign_id"]
        and len(state.completed_cycles)
        == len(state.pair_obligations)
        == len(state.lots)
        == (3 if expected_stage == "t07auto3" else 1)
        and not state.residuals
        and state.balance("ETH") == 0
        and state.balance("USDT") >= Decimal(45)
        and all(
            r.state.value == "RECONCILED_TERMINAL" and r.quantity == 0 for r in state.reservations
        ),
        "exit does not establish flat custody",
    )
    return dict(
        campaign_id=closed["campaign_id"],
        source_campaign=original["campaign_id"],
        account_scope_id=ledger["account_scope_id"],
        manifest=opening["manifest"],
        observed_account_balances=balances,
        exit_cursor=cursor,
        projection=state.fingerprint,
    )


def verify_opening(handoff, campaign_id, cursors, rows):
    _require(
        campaign_id != handoff["source_campaign"]
        and cursors == {"ETHUSDT": handoff["exit_cursor"]}
        and {row["asset"] for row in rows} == handoff["observed_account_balances"].keys(),
        "exit handoff history or asset set changed",
    )
