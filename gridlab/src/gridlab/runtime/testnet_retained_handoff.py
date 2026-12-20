"""Verify the stopped t07auto5 lots for segregation. Never grant order authority."""

from contextlib import closing
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3

from gridlab.canonical._identity import content_identity
from gridlab.runtime import testnet_private_policy, testnet_recenter
from gridlab.runtime.testnet_stopped_exit import stopped_exits


# This exception is limited to the independently reconciled two-lot terminal cutoff.
_CHECKPOINT = "sha256:1276e7c295143c8d71275481a0eb7622d4def1e46563c81de135e89a817d43b3"


def verify_retained(evidence: Path, campaign_id: str, owner: str) -> dict:
    """Return prior custody for full live opening checks, without releasing either lot."""
    try:
        if (
            not owner
            or not campaign_id
            or testnet_private_policy.review(evidence, "t07auto5", campaign_id, owner)
        ):
            raise ValueError("unqualified retained predecessor")
        raw = (evidence / "financial-terminal.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != (
            "60203152e831bc89a36ea8cbae2f10745e0faee3332d0477193fd94b6ecc8c67"
        ):
            raise ValueError("retained terminal file differs")
        ledger = json.loads(raw)
        identity = ledger.pop("source_checkpoint_id")
        if identity != _CHECKPOINT or identity != content_identity(
            "testnet-offline-source-checkpoint/v1", ledger
        ):
            raise ValueError("unreviewed retained checkpoint")
        ledger["source_checkpoint_id"] = identity
        lots = stopped_exits(evidence)
        (grid,) = ledger["grids"]
        if not (
            len(lots) == len({x.pair.origin_epoch_id for x in lots}) == 2
            and all(
                x.account_owner == owner
                and x.campaign_id == campaign_id == ledger["campaign_id"]
                and x.projection_fingerprint == grid["projection_fingerprint"]
                and x.symbol == "ETHUSDT"
                and x.quantity == Decimal("0.0071")
                and not x.pair.cumulative_sold_base_quantity
                and not x.pair.residual_base_quantity
                for x in lots
            )
            and Decimal(grid["balances"]["ETH"]) == Decimal("0.0142")
            and Decimal(grid["balances"]["USDT"]) == Decimal("25.234665")
        ):
            raise ValueError("retained inventory differs from reviewed custody")
        uri = (evidence / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            cancelled = db.execute(
                "SELECT placement_command_id,state FROM testnet_campaign_cancellations"
            ).fetchall()
            if sorted(cancelled) != sorted((x.sell_command_id, "RECONCILED") for x in lots):
                raise ValueError("retained SELL cancellation evidence differs")
            _check_snapshot(db, ledger)
        return ledger
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("invalid retained terminal evidence") from exc


def _check_snapshot(db, ledger):
    row = db.execute("""SELECT account_scope_id,generation_id,receipt_id,received_at,
                     metadata_json,metadata_sha256,balance_body_json,balance_body_sha256
                 FROM testnet_balance_observations JOIN testnet_balance_observation_bodies
                 USING(account_scope_id,generation_id,balance_body_sha256)
                 ORDER BY sequence DESC LIMIT 1""").fetchone()
    scope, generation, receipt, received, raw, metadata_digest, body, body_digest = row
    metadata = json.loads(raw)
    source = ledger["source_times"]
    if not (
        scope == ledger["account_scope_id"]
        and generation == ledger["generation_id"]
        and receipt.startswith(ledger["campaign_id"] + "/account/")
        and received == source["received"]
        and metadata["kind"] == "account_snapshot"
        and metadata["source_channel"] == "binance-testnet-rest-account"
        and "sha256:" + metadata["source_payload_sha256"] == source["source_payload_sha256"]
        and hashlib.sha256(raw.encode()).hexdigest() == metadata_digest
        and hashlib.sha256(body.encode()).hexdigest() == body_digest
    ):
        raise ValueError("retained account snapshot mismatch")
    testnet_recenter.check_opening(
        ledger["observed_account_balances"], json.loads(body)["balances"]
    )
