"""One reviewed zero-fill STOP can repeat its own rehearsal, never advance it."""

from contextlib import closing
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from gridlab.runtime import testnet_private_policy as policy
from gridlab.runtime.testnet_recenter import audit, check_attribution
from gridlab.runtime.testnet_stopped_exit import _custody, _orders, _projection, stopped_exit


# Exact bytes reviewed after the pre-activation maker refusal on 16 December.
_FILES = (
    ("opening.json", "33d0cdb26ea5de59dedb452d9d1f351c425c9728833d54bcadaad776564ad4be"),
    ("status.json", "62c8c563b4a8f59382a95e7148151f73ac8378ee74e1b5b4bb49c3ed50899a7a"),
    ("campaign.sqlite3", "2877e62398d10f716ed8626fccbefca7a9f6d824715fe0fafb61067ab79a1c9d"),
    ("readiness.json", "7582e781f8f050681ea80d7c550fd145ad0962088a7586bf3add4625d49763f9"),
    ("readiness.terminal.json", "7582e781f8f050681ea80d7c550fd145ad0962088a7586bf3add4625d49763f9"),
    ("financial-terminal.json", "b8bf70f60157f07e6c793393a4ce3f71dc1dcc29bd57b34c5f9b41543a4022dc"),
    ("events.jsonl", "244e0ebcf1ace5258152d867fad7b866377a060c18f2f493c7a98f9fa0d8ba37"),
)


def reviewed_retry(prior, owner, original: Path, failed: Path):
    failed = failed.resolve()
    if not (
        prior["active"] is False
        and prior["qualified"] is False
        and prior["readiness_passed"] is False
        and prior["duration_seconds"] == 1800
        and prior["stage"] == "t07auto4"
        and Path(prior["evidence_directory"]).resolve() == failed
        and all(
            sha256((failed / name).read_bytes()).hexdigest() == digest for name, digest in _FILES
        )
    ):
        raise ValueError("unreviewed or modified retry evidence")
    lot = stopped_exit(original)
    opening = json.loads((failed / "opening.json").read_bytes())
    status = json.loads((failed / "status.json").read_bytes())
    ledger = json.loads((failed / "financial-terminal.json").read_bytes())
    handoff = status["restored_exit"]
    errors = policy.review(failed, "t07auto4", prior["campaign_id"], owner)
    (grid,) = ledger["grids"]
    (order,) = grid["orders"]
    if not (
        lot.account_owner == owner == opening["account_owner"]
        and not policy.review(original, "t07auto3", lot.campaign_id, owner)
        and handoff["source_campaign"] == lot.campaign_id
        and handoff["exit_cursor"] == opening["opening_trade_cursors"]["ETHUSDT"]
        and ledger["account_scope_id"] == lot.account_scope_id
        and errors
        == status["qualification_failures"]
        == ["readiness_or_gap", "incomplete_monitor", "closeout"]
        and status["state"] == "STOPPED"
        and status["reason"] == "ValueError"
        and status["order_authority"] is False
        and status["private_handoff_pending"] is False
        and status["reconciled"] is True
        and status["readiness_passed"] is False
        and ledger["executions"] == grid["fills"] == grid["inventory_lots"] == []
        and order["state"] == "CANCELLED"
        and order["side"] == "BUY"
        and Decimal(order["cumulative_base_quantity"]) == 0
        and not ledger["fees"]["by_asset"]
        and ledger["fees"]["complete"] is True
    ):
        raise ValueError("retry lacks reconciled cancellation")
    audit(grid, ledger["executions"])
    check_attribution(failed, ledger)
    with closing(
        sqlite3.connect((failed / "campaign.sqlite3").as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        state = _projection(db, ledger, grid)
        _orders(db, ledger, grid, status, state)
        _custody(db, ledger, grid, state)
        if not (
            state.balance("ETH") == 0
            and state.balance("USDT") == 45
            and not state.lots
            and not state.pair_obligations
            and not state.residuals
            and not state.fills
            and db.execute("SELECT phase,executions FROM testnet_epoch_handoffs").fetchall()
            == [("CANCELLING", 0)]
            and not db.execute("SELECT 1 FROM testnet_campaign_epoch_rotations").fetchone()
            and db.execute(
                "SELECT placement_command_id,state FROM testnet_campaign_cancellations"
            ).fetchall()
            == [(order["command_id"], "RECONCILED")]
        ):
            raise ValueError("unsettled failed transition")
    return dict(
        handoff,
        campaign_id=prior["campaign_id"],
        account_scope_id=ledger["account_scope_id"],
        manifest=ledger["manifest"],
        observed_account_balances=ledger["observed_account_balances"],
    )
