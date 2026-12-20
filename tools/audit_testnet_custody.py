"""Read-only cross-run custody reconstruction. Never grants trading authority."""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from gridlab.persistence.allocation_journal import _decode_projection
from gridlab.runtime.isolated import _decode_intent


def require(ok, message):
    if not ok:
        raise ValueError(message)


def amount(value):
    return Fraction(Decimal(str(value)))


def reverse(balances, executions, seen):
    opening = balances.copy()
    for execution in executions:
        symbol = execution["symbol"]
        identity = (symbol, execution["trade_id"])
        require(
            symbol.endswith("USDT")
            and identity not in seen
            and identity[1] is not None,
            "duplicate or invalid trade",
        )
        seen.add(identity)
        base = amount(execution["base_quantity"])
        quote = amount(execution["quote_quantity"])
        fee = amount(execution["fee_quantity"])
        side = execution["side"]
        require(
            side in {"BUY", "SELL"} and base > 0 and quote > 0 and fee >= 0,
            "invalid trade economics",
        )
        direction = 1 if side == "BUY" else -1
        opening[symbol[:-4]] -= direction * base
        opening["USDT"] += direction * quote
        opening[execution["fee_asset"]] += fee
    require(all(v >= 0 for v in opening.values()), "negative opening balance")
    return opening


def recorded_intent(db, grid, order):
    rows = db.execute(
        """SELECT command_id, command_json FROM testnet_admission_order_owners
           JOIN testnet_admission_outbox USING(command_id)
           WHERE managed_order_id=? AND venue_order_id=? AND client_order_id=?
           AND grid_id=? AND run_id=? AND allocation_id=? AND symbol=?""",
        (
            order["managed_order_id"],
            order["venue_order_id"],
            order["client_order_id"],
            grid["grid_id"],
            grid["run_id"],
            grid["allocation_id"],
            grid["symbol"],
        ),
    )
    ((identity, raw),) = rows
    command = _decode_intent(json.loads(raw))
    intent = command.exact_order_intent
    require(
        intent
        and command.environment == "testnet"
        and command.command_id == identity == order.get("command_id", identity)
        and command.managed_order_id == order["managed_order_id"]
        and command.active_epoch_id == intent.epoch_id == order["epoch_id"]
        and intent.run_id == grid["run_id"]
        and intent.allocation_id == grid["allocation_id"]
        and command.side == intent.side == order["side"]
        and intent.rung_id == order["rung_id"]
        and command.price == intent.price
        and command.quantity == intent.base_quantity
        and amount(order["requested_base_quantity"])
        == Fraction(command.quantity.decimal),
        "command ownership mismatch",
    )
    return intent


def exit_target(pair, buy_intent, sell_intent):
    target = buy_intent.paired_price
    require(
        target
        and target.decimal > 0
        and buy_intent.paired_rung_id == pair.paired_rung_id
        and buy_intent.rung_id == pair.origin_rung_id
        and (
            sell_intent is None
            or (
                sell_intent.price == target
                and sell_intent.role == "paired_sell"
                and sell_intent.origin_order_id == pair.origin_order_id
                and sell_intent.lot_id == pair.lot_id
                and sell_intent.paired_obligation_id == pair.obligation_id
                and sell_intent.rung_id == pair.paired_rung_id
            )
        ),
        "paired exit target or ownership mismatch",
    )
    return format(target.decimal, "f")


def lots_for(db, grid):
    raw, fingerprint = db.execute(
        "SELECT projection_json, fingerprint FROM testnet_admission_allocations WHERE grid_id=? AND run_id=? AND allocation_id=?",
        (grid["grid_id"], grid["run_id"], grid["allocation_id"]),
    ).fetchone()
    projection = _decode_projection(json.loads(raw))
    require(
        projection.last_invariants.passed
        and projection.fingerprint == fingerprint == grid["projection_fingerprint"],
        "allocation projection mismatch",
    )
    orders = {o["managed_order_id"]: o for o in grid["orders"]}
    require(len(orders) == len(grid["orders"]), "duplicate order ownership")
    total = Fraction()
    for lot in projection.lots:
        quantity = Fraction(lot.inventory_quantity) + Fraction(lot.retained_quantity)
        if not quantity:
            continue
        total += quantity
        (pair,) = (p for p in projection.pair_obligations if p.lot_id == lot.lot_id)
        buy = orders[pair.origin_order_id]
        sell = orders[pair.paired_order_id]
        require(
            buy["side"] == "BUY"
            and sell["side"] == "SELL"
            and buy["venue_order_id"]
            and lot.native_asset == pair.base_asset == grid["symbol"][:-4]
            and lot.origin_epoch_id
            == pair.origin_epoch_id
            == buy["epoch_id"]
            == sell["epoch_id"]
            and quantity
            == Fraction(pair.cumulative_net_base_quantity)
            - Fraction(pair.cumulative_sold_base_quantity)
            and quantity
            == Fraction(pair.paired_base_quantity)
            + Fraction(pair.residual_base_quantity)
            - Fraction(pair.cumulative_sold_base_quantity),
            "pair identity or quantity mismatch",
        )
        require(
            (sell["state"] == "CANCELLED" and sell["venue_order_id"])
            or (
                sell["state"] == "ACTIVE"
                and not sell["venue_order_id"]
                and not sell["client_order_id"]
                and not sell.get("command_id")
                and not db.execute(
                    "SELECT 1 FROM testnet_admission_order_owners WHERE managed_order_id=?",
                    (pair.paired_order_id,),
                ).fetchone()
            ),
            "unresolved exit",
        )
        require(
            not any(r.quantity for r in projection.reservations),
            "unreleased reservation",
        )
        yield dict(
            asset=lot.native_asset,
            lot=lot.lot_id,
            epoch=lot.origin_epoch_id,
            run=grid["run_id"],
            allocation=grid["allocation_id"],
            grid=grid["grid_id"],
            buy=buy["venue_order_id"],
            sell=sell["venue_order_id"],
            paired_target=exit_target(
                pair,
                recorded_intent(db, grid, buy),
                recorded_intent(db, grid, sell) if sell["venue_order_id"] else None,
            ),
            obligation=pair.obligation_id,
            cost=str(pair.acquisition_quote_quantity),
            sold=str(pair.cumulative_sold_base_quantity),
            residual=str(pair.residual_base_quantity),
            quantity=str(lot.inventory_quantity + lot.retained_quantity),
            fills=[f["fill_id"] for f in grid["fills"] if f["lot_id"] == lot.lot_id],
            fees=[
                (f["fee_asset"], f["fee_quantity"])
                for f in grid["fills"]
                if f["lot_id"] == lot.lot_id
            ],
            state="protected_stopped",
            exit_authority=False,
        )
    require(
        total == amount(grid["balances"].get(grid["symbol"][:-4], 0)),
        "unattributed base holdings",
    )


def check_checkpoint(row, terminal, opening, prior):
    require(
        all(
            row[k] == terminal[k]
            for k in ("campaign_id", "manifest_id", "generation_id", "account_scope_id")
        )
        and datetime.fromisoformat(row["cutoff"])
        <= datetime.fromisoformat(terminal["cutoff"]),
        "checkpoint identity or time differs",
    )
    require(
        row["report_readiness"]["consistent"] is True
        and not row["unexplained_native_differences"]
        and not row["unsettled_native_deltas"],
        "checkpoint not reconciled",
    )
    final = {e["execution_identity"]: e for e in terminal["executions"]}
    current = {e["execution_identity"]: e for e in row["executions"]}
    require(
        len(current) == len(row["executions"])
        and prior <= current.keys()
        and all(final.get(k) == v for k, v in current.items()),
        "checkpoint execution mismatch",
    )
    balances = {a: amount(v) for a, v in row["observed_account_balances"].items()}
    require(
        reverse(balances, row["executions"], set()) == opening,
        "checkpoint balance mismatch",
    )
    return set(current)


def verify_refused_preview(directory):
    path = directory / "status.json"
    require(path.is_file(), "missing terminal and status")
    status = json.loads(path.read_bytes())
    require(
        status["state"] == "PREVIEW_REFUSED"
        and status["order_authority"] is False
        and not status.get("orders")
        and not any(directory.glob("financial-*.json"))
        and not any(directory.glob("campaign.sqlite3-*")),
        "missing terminal evidence",
    )
    uri = (directory / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for table in (
            "testnet_admission_order_owners",
            "testnet_campaign_executions",
            "testnet_admission_outbox",
        ):
            require(
                db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None,
                "refused preview has trading evidence",
            )


def audit(root):
    refused = []
    checkpoints = {}
    directories = {
        p.parent
        for pattern in ("*/campaign.sqlite3", "*/status.json", "*/financial-*.json")
        for p in root.glob(pattern)
    }
    for directory in sorted(directories):
        if not (directory / "financial-terminal.json").exists():
            verify_refused_preview(directory)
            refused.append(directory.name)
    ledgers = []
    for path in root.glob("*/financial-terminal.json"):
        raw = path.read_bytes()
        ledger = json.loads(raw)
        ledgers.append(
            (ledger["cutoff"], path.parent, ledger, hashlib.sha256(raw).hexdigest())
        )
    require(
        ledgers and len({row[2]["account_scope_id"] for row in ledgers}) == 1,
        "missing or mixed accounts",
    )
    require(
        len({ledger["campaign_id"] for _, _, ledger, _ in ledgers}) == len(ledgers),
        "duplicate campaign",
    )
    trades: set[tuple[str, int | str]] = set()
    previous = None
    initial = None
    lots = []
    sources = {}
    for _, directory, ledger, digest in sorted(ledgers):
        status = json.loads((directory / "status.json").read_bytes())
        require(
            all(
                status[key] == ledger[key]
                for key in ("campaign_id", "generation_id", "manifest_id")
            ),
            "status and terminal identity differ",
        )
        require(
            status["order_authority"] is False
            and (
                status.get("reconciled") is True
                or (
                    status["state"] == "PREVIEW_REFUSED"
                    and not ledger["executions"]
                    and not any(g["orders"] for g in ledger["grids"])
                )
            ),
            "campaign authority or settlement pending",
        )
        fills = [f for g in ledger["grids"] for f in g["fills"]]
        matched = {f["fill_id"]: f for f in fills}
        require(
            len(fills) == len(matched) == len(ledger["executions"]),
            "duplicate or missing fill",
        )
        for execution in ledger["executions"]:
            f = matched.pop(execution["execution_identity"])
            require(
                execution["status"] == "APPLIED"
                and execution["symbol"] == f["base_asset"] + f["quote_asset"]
                and all(
                    execution[k] == f[k]
                    for k in ("side", "posting_batch_id", "fee_asset")
                )
                and all(
                    amount(execution[k]) == amount(f[k])
                    for k in ("base_quantity", "quote_quantity", "fee_quantity")
                ),
                "trade attribution differs",
            )
        require(
            not ledger["unexplained_native_differences"]
            and not ledger["unsettled_native_deltas"]
            and ledger["account_stop_state"]["status"] == "STOPPED",
            "unclean terminal account",
        )
        sources[directory.name] = digest
        balances = {
            a: amount(v) for a, v in ledger["observed_account_balances"].items()
        }
        before = reverse(balances, ledger["executions"], trades)
        prior: set[str] = set()
        last = None
        for path in sorted(directory.glob("financial-[0-9]*.json")):
            raw = path.read_bytes()
            row = json.loads(raw)
            stamp = datetime.fromisoformat(row["cutoff"])
            require(last is None or stamp >= last, "checkpoint chronology regressed")
            prior = check_checkpoint(row, ledger, before, prior)
            last = stamp
            checkpoints[path.relative_to(root).as_posix()] = hashlib.sha256(
                raw
            ).hexdigest()
        if initial is None:
            initial = before
        require(
            previous is None or previous == before,
            f"account discontinuity before {directory.name}",
        )
        previous = balances
        database = (directory / "campaign.sqlite3").resolve()
        require(
            not any(
                p.stat().st_size
                for p in directory.glob("campaign.sqlite3-*")
                if p.name.endswith(("-wal", "-journal"))
            ),
            "requires closed checkpointed SQLite evidence",
        )
        uri = database.as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            for grid in ledger["grids"]:
                for lot in lots_for(db, grid):
                    lots.append(dict(lot, campaign=directory.name))
    require(len({row["lot"] for row in lots}) == len(lots), "repeated lot")
    if previous is None or initial is None:
        raise ValueError("no closed evidence")
    for asset in {row["asset"] for row in lots}:
        require(
            initial[asset]
            + sum(amount(row["quantity"]) for row in lots if row["asset"] == asset)
            == previous[asset],
            "custody total differs",
        )
    return dict(
        order_authority=False,
        sources=sources,
        checkpoints=checkpoints,
        refused_previews=refused,
        assets=len(previous),
        trades=len(trades),
        protected=lots,
    )


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1])), indent=2, sort_keys=True))
