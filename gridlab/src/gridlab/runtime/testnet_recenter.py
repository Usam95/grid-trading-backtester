"""Bounded private Testnet handoff. No placement authority and no transfer of lots."""

from datetime import datetime
from decimal import Decimal
from fractions import Fraction
import json


def direction(price, closes, regime):
    """Two closed minutes beyond a normal rung, with canonical regime veto."""
    if regime not in ("TREND_UP", "RANGE_NORMAL", "RANGE_HIGH_VOLATILITY"):
        return None
    first, last = map(Decimal, closes)
    reference = Decimal(price)
    if min(first, last) >= reference * Decimal("1.001"):
        return "up"
    if regime != "TREND_UP" and max(first, last) <= reference * Decimal("0.999"):
        return "down"
    return None


def _unique(rows, key):
    keys = [row[key] for row in rows]
    if not all(keys) or len(set(keys)) != len(keys):
        raise ValueError(f"missing or duplicate {key}")
    return dict(zip(keys, rows, strict=True))


def check_pairs(orders, fills, lots, base):
    """Reconstruct each SELL obligation from its own lot and native BUY fees."""
    seen = set()
    by_order: dict[str, list[dict]] = {}
    for fill in fills.values():
        by_order.setdefault(fill["managed_order_id"], []).append(fill)
    for key, order in orders.items():
        if order["side"] != "SELL":
            continue
        pair = order["paired_obligation"]
        lot = pair["lot_id"]
        buy = pair["origin_order_id"]
        origin = fills[pair["origin_fill_id"]]
        acquired = by_order.get(buy, [])
        disposed = by_order.get(key, [])
        if (
            not pair["id"]
            or pair["id"] in seen
            or lots[lot]["paired_order_id"] != key
            or origin["managed_order_id"] != buy
            or orders[buy]["side"] != "BUY"
            or not acquired
            or any(item["lot_id"] != lot for item in acquired + disposed)
        ):
            raise ValueError("paired SELL ownership differs")
        seen.add(pair["id"])
        gross = sum(Fraction(item["base_quantity"]) for item in acquired)
        net = gross - sum(
            Fraction(item["fee_quantity"]) for item in acquired if item["fee_asset"] == base
        )
        sold = sum(Fraction(item["base_quantity"]) for item in disposed)
        paired = Fraction(order["requested_base_quantity"])
        if not (
            gross
            == Fraction(pair["acquired_base"])
            == Fraction(orders[buy]["cumulative_base_quantity"])
            and net
            == Fraction(pair["net_base"])
            == Fraction(orders[buy]["cumulative_net_base_quantity"])
            and paired == Fraction(pair["paired_base"])
            and 0 <= sold <= paired <= net
            and net - paired == Fraction(pair["residual_base"])
            and sold == Fraction(pair["sold_base"]) == Fraction(order["cumulative_base_quantity"])
        ):
            raise ValueError("paired SELL amounts differ")


def audit(grid, executions):
    return _audit(grid, executions, None)


def protected_lot(grid, executions, allocation):
    """Keep one unfilled, cancelled exit's native lot in predecessor custody."""
    remaining = [lot for lot in grid["inventory_lots"] if Fraction(lot["inventory"])]
    if len(remaining) != 1 or not 0 < Fraction(allocation) <= Fraction(grid["balances"]["USDT"]):
        raise ValueError("one stopped lot and sufficient prior quote required")
    (lot,) = remaining
    order = _unique(grid["orders"], "managed_order_id")[lot["paired_order_id"]]
    pair = order["paired_obligation"]
    if (
        lot["stop_latched"] is not True
        or lot["paired_order_state"] != "CANCELLED"
        or order["side"] != "SELL"
        or order["execution_state"] != "CANCELLED"
        or pair["lot_id"] != lot["lot_id"]
        or Fraction(pair["sold_base"])
        or Fraction(pair["residual_base"])
        or Fraction(pair["net_base"]) != Fraction(lot["inventory"])
        or Fraction(lot["inventory"]) <= 0
    ):
        raise ValueError("partial, live or unresolved predecessor exit")
    epoch = _audit(grid, executions, lot)
    return dict(
        lot_id=lot["lot_id"],
        epoch_id=epoch,
        exit_order_id=order["venue_order_id"],
        origin_fill_id=pair["origin_fill_id"],
        asset=grid["symbol"].removesuffix("USDT"),
        quantity=lot["inventory"],
        prior_quote=grid["balances"]["USDT"],
    )


def _audit(grid, executions, protected):
    """Independently replay exact grid postings before any successor preview."""
    (epoch,) = grid["epoch_ids"]
    base = grid["symbol"].removesuffix("USDT")
    balances = {base: Fraction(0), "USDT": Fraction(grid["profile"]["allocated_quote"]["value"])}
    orders = _unique(grid["orders"], "managed_order_id")
    for key in ("client_order_id", "venue_order_id", "command_id"):
        _unique(grid["orders"], key)
    rows = [e for e in executions if e["symbol"] == grid["symbol"]]
    _unique(rows, "trade_id")
    _unique(rows, "posting_batch_id")
    events = _unique(rows, "execution_identity")
    fills = _unique(grid["fills"], "fill_id")
    if not orders or events.keys() != fills.keys():
        raise ValueError("execution coverage differs")
    cumulative = dict.fromkeys(orders, Fraction(0))
    for key, fill in fills.items():
        event = events[key]
        owner = fill["managed_order_id"]
        if (
            event["status"] != "APPLIED"
            or fill["epoch_id"] != epoch
            or owner not in orders
            or fill["side"] != orders[owner]["side"]
            or fill["side"] not in ("BUY", "SELL")
            or any(fill[k] != event[k] for k in ("posting_batch_id", "fee_asset", "side"))
            or any(
                Fraction(fill[k]) != Fraction(event[k])
                for k in ("base_quantity", "quote_quantity", "fee_quantity")
            )
        ):
            raise ValueError("execution posting mismatch")
        sign = 1 if fill["side"] == "BUY" else -1
        qty, quote, fee = (
            Fraction(fill[k]) for k in ("base_quantity", "quote_quantity", "fee_quantity")
        )
        if min(qty, quote) <= 0 or fee < 0 or fill["fee_asset"] not in balances:
            raise ValueError("invalid execution amounts")
        cumulative[owner] += qty
        balances[base] += sign * qty
        balances["USDT"] -= sign * quote
        balances[fill["fee_asset"]] -= fee
    for key, order in orders.items():
        state = order["execution_state"]
        requested = Fraction(order["requested_base_quantity"])
        if (
            order["epoch_id"] != epoch
            or state not in ("FILLED", "CANCELLED")
            or not 0 <= cumulative[key] <= requested
            or requested <= 0
            or (state == "FILLED") != (cumulative[key] == requested)
            or cumulative[key] != Fraction(order["cumulative_base_quantity"])
            or not order["reservations"]
            or any(
                r["state"] != "RECONCILED_TERMINAL" or Fraction(r["quantity"]) != 0
                for r in order["reservations"]
            )
        ):
            raise ValueError("terminal order or reservation differs")
        if order["side"] == "SELL":
            pair = order["paired_obligation"]
            expected = (
                "CANCELLED" if protected and key == protected["paired_order_id"] else "FILLED"
            )
            if (
                state != expected
                or Fraction(pair["residual_base"])
                or Fraction(pair["sold_base"]) != cumulative[key]
            ):
                raise ValueError("paired inventory unresolved")
    observed = {k: Fraction(v) for k, v in grid["balances"].items()}
    if observed.keys() - balances.keys() or any(
        observed.get(k, 0) != v for k, v in balances.items()
    ):
        raise ValueError("native balance mismatch")
    reserved = Fraction(protected["inventory"]) if protected else 0
    if balances[base] != reserved or any(
        Fraction(lot["retained"]) or (lot is not protected and Fraction(lot["inventory"]))
        for lot in grid["inventory_lots"]
    ):
        raise ValueError("inventory must remain with predecessor")
    check_pairs(orders, fills, _unique(grid["inventory_lots"], "lot_id"), base)
    return epoch


def validate_successor(handoff, now, epoch, client, price):
    age = (now - datetime.fromisoformat(handoff["at"])).total_seconds()
    delta = price - Decimal(handoff["prior_price"])
    if (
        not 0 <= age < 300
        or not epoch
        or epoch in handoff["epochs"]
        or not client
        or client in handoff["client_ids"]
        or not delta
        or handoff["direction"] != ("up" if delta > 0 else "down")
    ):
        raise ValueError("expired, reused or misdirected successor")


def check_opening(expected, rows):
    """Include all protected assets, even those outside the next grid."""
    assets = _unique(rows, "asset")
    if not expected or not assets or any(Decimal(item["locked"]) for item in rows):
        raise ValueError("unavailable custody evidence or locked assets")
    for asset in expected.keys() | assets.keys():
        before = Decimal(expected.get(asset, "0"))
        after = Decimal(assets[asset]["free"]) if asset in assets else Decimal(0)
        if not before.is_finite() or before < 0 or before != after:
            raise ValueError("account changed since prior reconciliation")


def confirm_move(pending, first, last, closes, regime, now):
    """Only new, consecutive, recently closed minutes may trigger a pending preview."""
    if (
        pending["direction"] is not None
        or first <= datetime.fromisoformat(pending["at"])
        or (last - first).total_seconds() != 60
        or not 0 <= (now - last).total_seconds() <= 75
    ):
        return None
    move = direction(pending["reference"], closes, regime)
    if not move:
        return None
    return pending | dict(
        direction=move,
        at=last.isoformat(),
        first=first.isoformat(),
        closes=list(closes),
        regime=regime,
        prior_at=pending["at"],
    )


def check_attribution(directory, ledger):
    """Bind the closed single-grid report to durable ownership and native facts."""
    from contextlib import closing
    import sqlite3

    (grid,) = ledger["grids"]
    path = directory / "campaign.sqlite3"
    if not path.is_file() or any(
        p.exists() and p.stat().st_size
        for p in (directory / "campaign.sqlite3-wal", directory / "campaign.sqlite3-journal")
    ):
        raise ValueError("closed predecessor database required")
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        owners = _unique(
            list(db.execute("SELECT * FROM testnet_admission_order_owners")), "managed_order_id"
        )
        orders = _unique(grid["orders"], "managed_order_id")
        if not owners or orders.keys() != owners.keys():
            raise ValueError("order ownership coverage differs")
        for key, owner in owners.items():
            if (
                any(owner[k] != ledger[k] for k in ("campaign_id", "generation_id"))
                or any(
                    owner[k] != grid[k] for k in ("symbol", "grid_id", "allocation_id", "run_id")
                )
                or any(
                    owner[k] != orders[key][k]
                    for k in ("command_id", "client_order_id", "venue_order_id", "epoch_id")
                )
            ):
                raise ValueError("order ownership differs")
        events = _unique(ledger["executions"], "execution_identity")
        fills = _unique(grid["fills"], "fill_id")
        lots = _unique(grid["inventory_lots"], "lot_id")
        native = _unique(
            list(db.execute("SELECT * FROM testnet_campaign_executions")), "execution_identity"
        )
        if events.keys() != native.keys() or fills.keys() != native.keys():
            raise ValueError("native execution coverage differs")
        if set(lots) != {f["lot_id"] for f in fills.values()}:
            raise ValueError("orphaned lot")
        for key, row in native.items():
            fill = fills[key]
            owner = owners[fill["managed_order_id"]]
            raw = json.loads(row["execution_json"])
            if (
                row["status"] != "APPLIED"
                or row["command_id"] != owner["command_id"]
                or row["allocation_id"] != grid["allocation_id"]
                or row["posting_batch_id"] != fill["posting_batch_id"]
                or raw["venue_order_id"] != owner["venue_order_id"]
                or raw["client_order_id"] not in (None, owner["client_order_id"])
                or raw["managed_order_id"] not in (None, owner["managed_order_id"])
                or raw["symbol"] != grid["symbol"]
                or raw["trade_id"] != events[key]["trade_id"]
                or raw["side"] != fill["side"]
                or raw["commission_asset"] != fill["fee_asset"]
                or fill["base_asset"] != grid["symbol"].removesuffix("USDT")
                or fill["quote_asset"] != "USDT"
            ):
                raise ValueError("native execution ownership differs")
            (batch,) = db.execute(
                "SELECT batch_json FROM testnet_admission_posting_batches "
                "WHERE batch_id=? AND allocation_id=?",
                (row["posting_batch_id"], grid["allocation_id"]),
            )
            posted = json.loads(batch[0])["fill_evidence"]
            if (
                posted["order_id"] != owner["managed_order_id"]
                or posted["grid_plan_epoch_id"] != owner["epoch_id"]
                or any(
                    posted[k] != fill[k]
                    for k in ("base_asset", "quote_asset", "fee_asset", "side", "lot_id", "fill_id")
                )
            ):
                raise ValueError("posted fill ownership differs")
            for name, source in (
                ("base_quantity", "last_base_quantity"),
                ("quote_quantity", "last_quote_quantity"),
                ("fee_quantity", "commission_quantity"),
            ):
                if (
                    not Decimal(posted[name]["value"])
                    == Decimal(fill[name])
                    == Decimal(raw[source]["value"])
                ):
                    raise ValueError("posted quantity differs")
            lot = lots[fill["lot_id"]]
            if (
                fill["side"] == "SELL"
                and posted["paired_obligation_id"]
                != orders[fill["managed_order_id"]]["paired_obligation"]["id"]
            ):
                raise ValueError("posted SELL obligation differs")
            origin = fills[lot["latest_buy_fill_id"]]
            if (
                lot["origin_epoch_id"] != owner["epoch_id"]
                or lot["asset"] != fill["base_asset"]
                or origin["lot_id"] != lot["lot_id"]
                or origin["side"] != "BUY"
                or (fill["side"] == "SELL" and lot["paired_order_id"] != fill["managed_order_id"])
            ):
                raise ValueError("lot origin differs")
        check_pairs(orders, fills, lots, grid["symbol"].removesuffix("USDT"))


def handoff(directory, symbol="ETHUSDT", *, observe=False, reserve_against=None):
    """Rebuild from the same terminal ledger after a supervisor restart."""

    def read(name):
        return json.loads((directory / (name + ".json")).read_text(encoding="utf-8"))

    status = read("status")
    ledger = read("financial-terminal")
    (grid,) = ledger["grids"]
    if (
        symbol not in ("ETHUSDT", "BTCUSDT")
        or grid["symbol"] != symbol
        or any(e["symbol"] != symbol for e in ledger["executions"])
    ):
        raise ValueError("unexpected transition scope")
    protection = None
    if reserve_against is not None:
        protection = protected_lot(grid, ledger["executions"], reserve_against)
        epoch = protection["epoch_id"]
        base = protection["asset"]
        for asset in (base, "USDT"):
            if Fraction(ledger["observed_account_balances"][asset]) != Fraction(
                ledger["expected_unallocated_balances"][asset]
            ) + Fraction(grid["balances"][asset]):
                raise ValueError("prior outside holdings differ")
    else:
        epoch = audit(grid, ledger["executions"])
    check_attribution(directory, ledger)
    decision = status["strategy"][grid["grid_id"]]
    signal = decision["recenter"]
    if (
        decision["epoch_id"] != epoch
        or signal["eligible"] is not True
        or not status["readiness_passed"]
        or status["reason"] != "deadline"
        or status["state"] != "STOPPED"
        or status["order_authority"] is not False
        or status["reconciled"] is not True
    ):
        raise ValueError("transition not eligible")
    move = direction(signal["reference"], signal["closes"], decision["adaptation"])
    if not move and not observe:
        raise ValueError("no confirmed move")
    (preview,) = read("preview")["grids"]
    (initial,) = preview["preview"]["order_intents"]
    clients = _unique(grid["orders"], "client_order_id")
    confirmed = _unique(status["orders"], "client_order_id")
    if (
        preview["preview"]["epoch_id"] != epoch
        or initial["client_order_id"] not in clients
        or clients.keys() != confirmed.keys()
        or any(
            row[k] != confirmed[key][k]
            for key, row in clients.items()
            for k in ("command_id", "venue_order_id", "execution_state", "side")
        )
    ):
        raise ValueError("preview or order mismatch")
    history = status.get("predecessor", {})
    old_clients = history.get("client_ids", [])
    epochs = history.get("epochs", [])
    if len(epochs) >= 2 or epoch in epochs or set(old_clients).intersection(clients):
        raise ValueError("transition limit or repeated identity")
    return dict(
        campaign_id=status["campaign_id"],
        at=signal["closed_at"],
        direction=None if protection else move,
        protected_lot=protection,
        reference=signal["reference"],
        epochs=[*epochs, epoch],
        client_ids=[*old_clients, *clients],
        prior_price=initial["price"]["value"],
        checkpoint=ledger["source_checkpoint_id"],
    )
