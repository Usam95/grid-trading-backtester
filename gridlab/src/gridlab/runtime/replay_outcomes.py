"""Sanitized economic outcomes bound to a quiescent runtime watermark."""

from contextlib import closing
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import sqlite3

from gridlab.canonical._identity import content_identity
from gridlab.runtime.capture_watermarks import verify_watermarks
from gridlab.runtime.paper_snapshot_codec import decode_snapshot
from gridlab.runtime.paper_store import _payload_identity
from gridlab.persistence.allocation_journal import _decode_projection

_SCHEMA = "replay-outcomes/v1"
_ORIGINS = {"production_public": "paper", "testnet": "testnet"}
_MAX_BYTES = 64 * 1024 * 1024
_MAX_ROWS = 200_000


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode()


def _ref(origin, value):
    return content_identity("replay-outcome-reference/v1", {"origin": origin, "value": str(value)})


def _decimal(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid exact outcome quantity") from exc
    if not result.is_finite():
        raise ValueError("nonfinite outcome quantity")
    return format(result, "f")


def _label(value):
    return str(getattr(value, "value", value))


def _read_only(database):
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * 1024 * 1024)
    db.execute("BEGIN")
    return db


def _paper(db, watermark):
    run_id = watermark["campaign_id"]
    row = db.execute(
        "SELECT run_id,snapshot_identity,payload FROM engineering_paper_snapshots WHERE run_id=?",
        (run_id,),
    ).fetchone()
    snapshot_table = watermark.get("tables", {}).get("engineering_paper_snapshots", {})
    if row is None or snapshot_table.get("rows") != 1:
        raise ValueError("Paper snapshot differs from watermark")
    if _payload_identity(row[2]) != row[1]:
        raise ValueError("Paper snapshot envelope identity mismatch")
    snapshot = decode_snapshot(row[2])
    state = snapshot.state
    orders = {order.order_id: order for order in state.orders}
    fills = {}
    for fill in state.fills:
        if fill.fill_id in fills or fill.order_id not in orders:
            raise ValueError("Paper fill is duplicated or lacks its order")
        order = orders[fill.order_id]
        # A fill is terminal in its own right; the managed order can remain
        # partially filled (or be cancelled after a partial fill).
        if _label(fill.state) != "FILLED":
            raise ValueError("Paper fill outcome is not terminal")
        fills[fill.fill_id] = fill
    order_rows = []
    for order in state.orders:
        order_rows.append({
            "order_ref": _ref("production_public", order.order_id),
            "symbol": order.symbol, "side": _label(order.side), "state": _label(order.state),
            "quantity": _decimal(order.quantity),
            "limit_price": _decimal(order.limit_price) if order.limit_price is not None else None,
            "accepted_quantity": _decimal(order.accepted_quantity) if order.accepted_quantity is not None else None,
            "accepted_price": _decimal(order.accepted_price) if order.accepted_price is not None else None,
            "strategy_intent_ref": _ref("production_public", order.strategy_intent_id)
            if order.strategy_intent_id else None,
            "grid_plan_epoch_ref": _ref("production_public", order.epoch_id) if order.epoch_id else None,
            "rung_ref": _ref("production_public", order.rung_id) if order.rung_id else None,
            "paired_rung_ref": _ref("production_public", order.paired_rung_id) if order.paired_rung_id else None,
            "fill_refs": sorted(_ref("production_public", fill.fill_id)
                                for fill in state.fills if fill.order_id == order.order_id),
        })
    fill_rows = [{
        "fill_ref": _ref("production_public", fill.fill_id),
        "order_ref": _ref("production_public", fill.order_id),
        "quantity": _decimal(fill.quantity), "price": _decimal(fill.price),
        "fee": _decimal(fill.fee),
    } for fill in state.fills]
    allocation = db.execute(
        "SELECT p.state_json,p.fingerprint,p.processing_position "
        "FROM allocation_projection p JOIN allocation_metadata m USING(singleton) "
        "WHERE m.run_id=?", (run_id,),
    ).fetchone()
    if allocation is None:
        raise ValueError("Paper canonical allocation projection is missing")
    projection = _decode_projection(json.loads(allocation[0]))
    if projection.fingerprint != allocation[1] or projection.processing_position != allocation[2]:
        raise ValueError("Paper allocation projection fingerprint mismatch")
    if projection.processing_position != db.execute("SELECT count(*) FROM posting_batches").fetchone()[0]:
        raise ValueError("Paper allocation posting count does not reconcile")
    assets = sorted({item.native_asset for item in projection.balances})
    holdings = {asset: _decimal(projection.balance(asset)) for asset in assets}
    reservations = [{
        "order_ref": _ref("production_public", item.order_id),
        "asset": item.native_asset, "quantity": _decimal(item.quantity),
        "state": item.state.value,
    } for item in projection.reservations]
    return {
        "orders": order_rows, "fills": fill_rows, "holdings": holdings,
        "simulator_available": {snapshot.base_asset: _decimal(state.base_holdings),
                                snapshot.quote_asset: _decimal(state.quote_holdings)},
        "reservations": reservations,
        "counts": {"orders": len(order_rows), "fills": len(fill_rows),
                   "journal_rows": db.execute("SELECT count(*) FROM runtime_journal").fetchone()[0],
                   "posting_rows": projection.processing_position},
        "source_fingerprint": allocation[1],
    }


def _testnet(db, database, watermark):
    rows = db.execute(
        "SELECT execution_identity,economic_facts_identity,execution_json,status,allocation_id,"
        "posting_batch_id FROM testnet_campaign_executions ORDER BY execution_identity"
    ).fetchall()
    if len(rows) != watermark["tables"]["testnet_campaign_executions"]["rows"]:
        raise ValueError("Testnet execution count differs from watermark")
    if any(row[3] != "APPLIED" or not row[5] for row in rows):
        raise ValueError("Testnet execution is unresolved or lacks posting evidence")
    if db.execute("SELECT 1 FROM testnet_campaign_execution_conflicts LIMIT 1").fetchone():
        raise ValueError("Testnet execution conflicts exist")
    if db.execute("SELECT 1 FROM testnet_campaign_settlement_quarantines LIMIT 1").fetchone():
        raise ValueError("Testnet settlements are quarantined")
    if db.execute("SELECT 1 FROM testnet_campaign_reconciliation_holds WHERE cleared_at IS NULL LIMIT 1").fetchone():
        raise ValueError("Testnet reconciliation hold remains open")
    projection_rows = db.execute(
        "SELECT allocation_id,run_id,projection_json,fingerprint "
        "FROM testnet_admission_allocations"
    ).fetchall()
    projections = {}
    projected_orders = {}
    for allocation_id, run_id, raw_projection, fingerprint in projection_rows:
        projection = _decode_projection(json.loads(raw_projection))
        if (projection.allocation_id != allocation_id or projection.run_id != run_id
                or projection.fingerprint != fingerprint):
            raise ValueError("Testnet allocation projection identity or fingerprint mismatch")
        projections[allocation_id] = projection
        for order in projection.managed_orders:
            if order.order_id in projected_orders:
                raise ValueError("Testnet managed order appears in multiple projections")
            projected_orders[order.order_id] = order
    owner_rows = db.execute(
        "SELECT managed_order_id,venue_order_id,symbol,allocation_id "
        "FROM testnet_admission_order_owners"
    ).fetchall()
    owners_by_managed = {row[0]: row for row in owner_rows}
    owners_by_venue = {(row[2], str(row[1])): row for row in owner_rows if row[1]}
    posting_ids = {row[0] for row in db.execute("SELECT batch_id FROM testnet_admission_posting_batches")}
    outcomes = []
    execution_ids = set()
    for identity, facts_identity, raw, status, allocation_id, posting_id in rows:
        if posting_id not in posting_ids or allocation_id not in projections:
            raise ValueError("Testnet outcome lacks its canonical posting")
        value = json.loads(raw)
        owner = owners_by_managed.get(value.get("managed_order_id")) or owners_by_venue.get(
            (value.get("symbol"), str(value.get("venue_order_id")))
        )
        managed_order_id = owner[0] if owner else value.get("managed_order_id")
        if not managed_order_id or managed_order_id not in projected_orders:
            raise ValueError(
                "Testnet execution has no canonical managed order lifecycle "
                f"(managed={managed_order_id!r}, venue={value.get('venue_order_id')!r})"
            )
        if owner is None or owner[3] != allocation_id:
            raise ValueError("Testnet execution has no matching canonical order owner")
        projected = projected_orders[managed_order_id]
        if projected not in projections[allocation_id].managed_orders:
            raise ValueError("Testnet execution order belongs to a different allocation")
        execution_ids.add(identity)
        outcomes.append({
            "execution_ref": _ref("testnet", identity),
            "economic_facts_ref": facts_identity,
            "order_ref": _ref("testnet", managed_order_id),
            "symbol": value["symbol"], "side": value["side"],
            "venue_order_ref": _ref("testnet", value["venue_order_id"]),
            "trade_id": value["trade_id"],
            "base_quantity": _decimal(value["last_base_quantity"]["value"]),
            "quote_quantity": _decimal(value["last_quote_quantity"]["value"]),
            "price": _decimal(value["last_price"]["value"]),
            "fee": _decimal(value["commission_quantity"]["value"]),
            "fee_asset": value["commission_asset"],
            "exchange_time": value["exchange_transaction_time"],
            "received_time": value["received_time"],
            "allocation_ref": _ref("testnet", allocation_id),
            "posting_ref": _ref("testnet", posting_id),
        })
    ledger_path = database.parent / "financial-terminal.json"
    issues = []
    holdings = {}
    if not ledger_path.is_file() or ledger_path.is_symlink():
        issues.append("terminal_financial_ledger_missing")
    else:
        ledger_raw = ledger_path.read_bytes()
        if len(ledger_raw) > _MAX_BYTES:
            raise ValueError("Testnet terminal financial ledger exceeds limit")
        ledger = json.loads(ledger_raw)
        if (ledger.get("campaign_id") != watermark["campaign_id"]
                or ledger.get("generation_id") != watermark["generation_id"]):
            raise ValueError("Testnet terminal ledger scope mismatch")
        ledger_execs = ledger.get("executions")
        if not isinstance(ledger_execs, list) or len(ledger_execs) != len(rows):
            raise ValueError("Testnet terminal execution count mismatch")
        terminal_keys = {(item["symbol"], item["trade_id"], item["venue_order_id"])
                         for item in ledger_execs}
        source_keys = {(json.loads(row[2])["symbol"], json.loads(row[2])["trade_id"],
                        json.loads(row[2])["venue_order_id"]) for row in rows}
        if terminal_keys != source_keys:
            raise ValueError("Testnet terminal execution join mismatch")
        raw_balances = ledger.get("observed_account_balances")
        if not isinstance(raw_balances, dict):
            raise ValueError("Testnet terminal holdings are missing")
        holdings = {asset: _decimal(amount) for asset, amount in raw_balances.items()}
        if (ledger.get("source_coverage_complete") is not True
                or ledger.get("unsettled_native_deltas")
                or ledger.get("unexplained_native_differences")):
            issues.append("terminal_reconciliation_incomplete")
    order_map = {}
    for managed_order_id, projected in projected_orders.items():
        order_map[_ref("testnet", managed_order_id)] = {
            "order_ref": _ref("testnet", managed_order_id),
            "symbol": owners_by_managed.get(managed_order_id, (None, None, ""))[2],
            "side": projected.side,
            "state": projected.state.value,
            "fill_refs": [],
        }
    for item in outcomes:
        lifecycle = order_map[item["order_ref"]]
        if lifecycle["symbol"] and lifecycle["symbol"] != item["symbol"]:
            raise ValueError("Testnet execution symbol conflicts with managed order")
        lifecycle["symbol"] = item["symbol"]
        lifecycle["fill_refs"].append(item["execution_ref"])
    order_rows = list(order_map.values())
    return {
        "orders": order_rows, "fills": outcomes, "holdings": holdings,
        "counts": {"orders": len(order_rows),
                   "fills": len(outcomes), "execution_rows": len(rows),
                   "posting_rows": len(posting_ids)},
        "source_fingerprint": watermark["identity"], "issues": issues,
    }


def _bundle(origin, watermark, facts):
    body = {"schema": _SCHEMA, "origin": origin, "watermark": watermark, "facts": facts}
    return body | {"sha256": hashlib.sha256(_encoded(body)).hexdigest()}


def export_outcomes(database: Path, destination: Path, *, origin: str, watermark: dict):
    """Export sanitized lifecycle and balance facts from one read-only SQLite snapshot."""
    if origin not in _ORIGINS or watermark.get("mode") != _ORIGINS[origin]:
        raise ValueError("outcome origin and watermark mode mismatch")
    if destination.exists() or destination.is_symlink():
        raise ValueError("outcome destination must be new")
    if watermark.get("complete") is not True or watermark.get("terminal_boundary_observed") is not True:
        raise ValueError("outcome export requires a complete terminal watermark")
    control_path = database.parent / "grants.sqlite3" if origin == "production_public" else None
    verify_watermarks(database, watermark, control_path=control_path)
    with closing(_read_only(database)) as db:
        facts = (_paper(db, watermark) if origin == "production_public"
                 else _testnet(db, database, watermark))
    verify_watermarks(database, watermark, control_path=control_path)
    bundle = _bundle(origin, watermark, facts)
    encoded = _encoded(bundle) + b"\n"
    if len(encoded) > _MAX_BYTES:
        raise ValueError("outcome bundle exceeds byte budget")
    with destination.open("xb") as file:
        file.write(encoded)
    return verify_outcomes(destination, origin=origin, watermark=watermark)


def verify_outcomes(path: Path, *, origin: str, watermark: dict) -> dict:
    """Verify bundle identity, source watermark, lifecycle joins and exact balances."""
    if origin not in _ORIGINS or path.is_symlink() or path.stat().st_size > _MAX_BYTES:
        raise ValueError("invalid outcome bundle path or origin")
    document = json.loads(path.read_bytes(), parse_constant=lambda _: (_ for _ in ()).throw(
        ValueError("nonfinite value in outcome bundle")))
    digest = document.pop("sha256", None)
    if (document.get("schema") != _SCHEMA or document.get("origin") != origin
            or document.get("watermark") != watermark
            or digest != hashlib.sha256(_encoded(document)).hexdigest()):
        raise ValueError("outcome bundle identity mismatch")
    facts = document["facts"]
    if facts.get("issues") is None:
        facts["issues"] = []
    if len(facts["orders"]) != facts["counts"]["orders"] or len(facts["fills"]) != facts["counts"]["fills"]:
        raise ValueError("outcome counts do not reconcile")
    orders = {row["order_ref"]: row for row in facts["orders"]}
    if len(orders) != len(facts["orders"]):
        raise ValueError("duplicate outcome order")
    fill_refs = set()
    for fill in facts["fills"]:
        ref = fill.get("fill_ref") or fill.get("execution_ref")
        if not ref or ref in fill_refs:
            raise ValueError("duplicate or missing outcome identity")
        fill_refs.add(ref)
        if fill.get("order_ref") not in orders:
            raise ValueError("outcome fill lacks its order lifecycle")
        if ref not in orders[fill["order_ref"]].get("fill_refs", []):
            raise ValueError("outcome order-fill references do not reconcile")
    if any(not isinstance(asset, str) or not asset for asset in facts["holdings"]):
        raise ValueError("invalid native-asset holding")
    for amount in facts["holdings"].values():
        if _decimal(amount) != amount:
            raise ValueError("holding is not a canonical exact decimal")
    return {"origin": origin, "watermark": watermark, "holdings": facts["holdings"],
            "counts": facts["counts"], "issues": facts["issues"],
            "complete": not facts["issues"], "bundle_sha256": digest}
