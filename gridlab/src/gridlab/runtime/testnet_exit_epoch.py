"""Resolve the historical BUY preview for a paired SELL after grid rotation."""

from contextlib import closing
import json
import sqlite3

from gridlab.runtime.testnet import (
    TestnetPlanAuthorization,
    TestnetPlanConsequenceAuthorization,
    TestnetPlanPreview,
)
from gridlab.runtime.testnet_campaign_session import ADAPTATION_POLICY
from gridlab.runtime.isolated import _decode_intent


def successor_exit_preview(source, lot, initial):
    status = json.loads((source / "status.json").read_bytes())
    original = json.loads((source / "authorization.json").read_bytes())
    preview = json.loads((source / "preview.json").read_bytes())
    terminal = json.loads((source / "financial-terminal.json").read_bytes())
    uri = (source / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        (consent,) = db.execute(
            "SELECT policy,original_authorization,original_preview,manifest_id FROM testnet_campaign_adaptation_consent"
        )
        if consent != (
            ADAPTATION_POLICY,
            original["authorization_id"],
            preview["preview_set_digest"],
            status["manifest_id"],
        ):
            raise ValueError("unverified adaptation consent")
        auth = original["authorization_id"]
        epoch = initial.epoch_id
        history = [event for event in status["adaptation_history"] if event["phase"] == "ACTIVE"]
        rotations = db.execute("""SELECT r.previous_authorization,r.successor_authorization,
            r.successor_preview,r.grid_id,r.source_epoch,r.successor_epoch,h.phase
            FROM testnet_campaign_epoch_rotations r JOIN testnet_epoch_handoffs h
            ON h.source=r.source_epoch AND h.successor=r.successor_epoch ORDER BY r.rowid""")
        reached = False
        for row, event in zip(rotations, history, strict=True):
            successor = event["successor"]
            if (
                row
                != (
                    auth,
                    event["authorization_id"],
                    event["preview_digest"],
                    lot.grid_id,
                    epoch,
                    successor,
                    "ACTIVE",
                )
                or event["source"] != epoch
            ):
                raise ValueError("broken successor authorization chain")
            auth = event["authorization_id"]
            epoch = successor
            reached |= epoch == lot.pair.origin_epoch_id
        (session,) = db.execute(
            "SELECT campaign_id,generation_id,authorization_id FROM testnet_campaign_placement_session"
        )
        if not reached or session != (lot.campaign_id, lot.generation_id, auth):
            raise ValueError("missing active origin epoch")
        ((a, c, p, t, cmd),) = db.execute(
            """SELECT admission_json,consequence_json,preview_json,authorization_json,command_json
            FROM testnet_admission_follow_on_proofs JOIN testnet_admission_outbox USING(command_id)
            WHERE command_id=?""",
            (lot.sell_command_id,),
        )
    admission = json.loads(a)
    consequence = TestnetPlanConsequenceAuthorization.from_payload(json.loads(c))
    plan = TestnetPlanPreview.from_payload(json.loads(p))
    authorization = TestnetPlanAuthorization.from_payload(json.loads(t))
    intent = _decode_intent(json.loads(cmd))
    (execution,) = [
        r
        for r in terminal["executions"]
        if r["execution_identity"] == consequence.source_execution_identity
    ]
    if not (
        admission["intent"] == json.loads(cmd)
        and intent.command_id == lot.sell_command_id == consequence.intent_command_id
        and intent.active_epoch_id
        == lot.pair.origin_epoch_id
        == plan.epoch_id
        == authorization.epoch_id
        and intent.side == "SELL"
        and intent.price.decimal == lot.target
        and consequence.role == "paired_sell"
        and consequence.source_execution_side == execution["side"] == "BUY"
        and consequence.symbol == execution["symbol"] == lot.symbol
        and consequence.source_trade_id == int(execution["trade_id"])
        and consequence.source_execution_identity
        == admission["source_execution_identity"]
        in lot.fill_ids
        and consequence.source_managed_order_id
        == admission["source_managed_order_id"]
        == lot.pair.origin_order_id
        and any(
            o.side == "BUY" and o.managed_order_id == lot.pair.origin_order_id
            for o in plan.order_intents
        )
        and admission["consequence_proof_id"] == consequence.proof_id
        and admission["account_scope_id"]
        == lot.account_scope_id
        == consequence.source_account_scope_id
        and admission["generation_id"]
        == lot.generation_id
        == consequence.generation_id
        == plan.generation_id
        and admission["authorization_id"]
        == authorization.authorization_id
        == consequence.original_authorization_id
        and admission["preview_digest"]
        == plan.preview_digest
        == authorization.preview_digest
        == consequence.original_preview_digest
        and plan.run_id == initial.run_id == consequence.run_id == lot.run_id
        and plan.allocation_id
        == initial.allocation_id
        == consequence.allocation_id
        == lot.allocation_id
        and plan.configuration_id == initial.configuration_id == consequence.configuration_id
        and plan.risk_limits_identity
        == initial.risk_limits_identity
        == consequence.risk_limits_identity
    ):
        raise ValueError("successor proof differs from stopped SELL")
    return plan, authorization
