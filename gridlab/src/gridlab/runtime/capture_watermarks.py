"""Read-only bounded journal watermarks for paired capture evidence.

Hashes describe one SQLite read snapshot. They do not prove reconciliation or
authorize execution. Payloads and account credentials are never exported.
"""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

_VERSION = "capture-journal-watermark/v1"
# A single hourly Paper campaign may retain the full 64 GiB capture envelope.
# Watermarking streams rows and hashes them incrementally, so its aggregate
# ceiling must not remain at the old 64 MiB diagnostic size.
_MAX_ROWS = 1_000_000
_MAX_BYTES = 64 * 1024 ** 3
_PAPER = {
    "runtime_metadata": "singleton", "runtime_ingress": "ingress_sequence",
    "runtime_journal": "processing_sequence", "runtime_projection": "singleton",
    "runtime_outbox": "command_id", "runtime_operator_commands": "sequence",
    "runtime_operating_boundary": "sequence", "allocation_metadata": "singleton",
    "posting_batches": "processing_position", "allocation_projection": "singleton",
    "engineering_paper_snapshots": "run_id", "paper_bootstrap_candles": "run_id,source_sequence",
    "paper_fill_reactions": "run_id,fill_id",
}
_TESTNET = {
    "testnet_admission_metadata": "singleton", "testnet_admission_allocations": "allocation_id",
    "testnet_admission_posting_batches": "allocation_id,processing_position",
    "testnet_admission_decisions": "decision_sequence,idempotency_key",
    "testnet_campaign_stops": "scope", "testnet_campaign_executions": "execution_identity",
    "testnet_campaign_execution_conflicts": "conflict_id",
    "testnet_campaign_settlement_quarantines": "command_id,execution_identity",
    "testnet_campaign_reconciliation_holds": "hold_id",
}


def _encoded(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode()


def _digest(value) -> str:
    return "sha256:" + hashlib.sha256(_encoded(value)).hexdigest()


def _json(raw):
    try:
        value = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid journal JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("invalid journal object")
    return value


def record_watermarks(path: Path, *, mode: str, campaign_id: str, generation_id: str,
                      control_path: Path | None = None) -> dict:
    """Record one snapshot, including explicit gaps and terminal evidence status.

    Paper uses one runtime database per grid. ``campaign_id`` is its run ID and
    ``generation_id`` is its market-data generation. Testnet pins the account
    generation in admission metadata.
    """
    if mode not in ("paper", "testnet") or not campaign_id or not generation_id:
        raise ValueError("invalid watermark identity")
    tables = _PAPER if mode == "paper" else _TESTNET
    control = _paper_stop_control(control_path, campaign_id) if mode == "paper" and control_path is not None else None
    uri = path.resolve().as_uri() + "?mode=ro"
    issues = set()
    summaries = {}
    rows_total = bytes_total = 0
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * 1024 * 1024)
        db.execute("BEGIN")
        available = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if mode == "paper":
            if "runtime_metadata" not in available:
                raise ValueError("missing Paper runtime identity")
            metadata = db.execute("SELECT run_id,engineering_run_identity_json FROM runtime_metadata WHERE singleton=1").fetchone()
            if (metadata is None or metadata[0] != campaign_id or metadata[1] is None
                    or _json(metadata[1]).get("market_data_generation_identity") != generation_id):
                raise ValueError("Paper campaign identity mismatch")
        else:
            if "testnet_admission_metadata" not in available:
                raise ValueError("missing Testnet identity")
            metadata = db.execute("SELECT schema_version,campaign_id,generation_id,decision_sequence "
                                  "FROM testnet_admission_metadata WHERE singleton=1").fetchone()
            if metadata is None or metadata[:3] != ("testnet-shared-admission/v2", campaign_id, generation_id):
                raise ValueError("Testnet campaign identity mismatch")
        positions = {}
        projection_positions = {}
        runtime_position = None
        last_control = 0
        last_decision = 0
        terminal = False
        for table, order in tables.items():
            if table not in available:
                issues.add("missing_table:" + table)
                continue
            cursor = db.execute(f'SELECT * FROM "{table}" ORDER BY {order}')
            columns = [field[0] for field in cursor.description]
            digest = hashlib.sha256()
            digest.update(_encoded(columns))
            count = 0
            for row in cursor:
                encoded = _encoded(row)
                rows_total += 1
                bytes_total += len(encoded)
                if rows_total > _MAX_ROWS or bytes_total > _MAX_BYTES:
                    raise ValueError("journal watermark exceeds verification budget")
                digest.update(len(encoded).to_bytes(8, "big"))
                digest.update(encoded)
                count += 1
                data = dict(zip(columns, row, strict=True))
                if table == "runtime_journal":
                    if data["processing_sequence"] != last_control + 1:
                        issues.add("paper_runtime_journal_gap")
                    last_control = data["processing_sequence"]
                elif table == "runtime_ingress" and data["processed"] != 1:
                    issues.add("unprocessed_paper_ingress")
                elif table == "runtime_projection":
                    projection = _json(data["projection_json"])
                    if projection.get("run_id") != campaign_id:
                        issues.add("paper_projection_identity_mismatch")
                    runtime_position = projection.get("processing_sequence")
                elif table == "runtime_outbox" and data["lifecycle"] not in {
                    "CONFIRMED_ACCEPTED", "RESOLVED_ACCEPTED", "CONFIRMED_REJECTED", "PROVEN_NO_EFFECT"
                }:
                    issues.add("pending_paper_command")
                elif table == "paper_fill_reactions" and data["status"] == "PENDING":
                    issues.add("pending_paper_fill_reaction")
                elif table == "runtime_operator_commands":
                    if data["kind"] == "OPERATOR_STOP" and data["lifecycle"] == "APPLIED":
                        terminal = True
                elif table == "allocation_projection":
                    projection_positions[campaign_id] = data["processing_position"]
                elif table == "posting_batches":
                    batch = _json(data["batch_json"])
                    if batch.get("run_id") != campaign_id or batch.get("source_event_id") != data["source_event_id"]:
                        issues.add("paper_posting_identity_mismatch")
                    if data["processing_position"] != positions.get(campaign_id, 0) + 1:
                        issues.add("paper_posting_gap")
                    positions[campaign_id] = data["processing_position"]
                elif table == "testnet_admission_allocations":
                    projection_positions[data["allocation_id"]] = _json(data["projection_json"]).get("processing_position")
                elif table == "testnet_admission_posting_batches":
                    allocation = data["allocation_id"]
                    if data["processing_position"] != positions.get(allocation, 0) + 1:
                        issues.add("testnet_posting_gap")
                    positions[allocation] = data["processing_position"]
                    batch = _json(data["batch_json"])
                    if (batch.get("allocation_id") != allocation or batch.get("source_event_id") != data["source_event_id"]
                            or batch.get("processing_position") != data["processing_position"]):
                        issues.add("testnet_posting_identity_mismatch")
                elif table == "testnet_admission_decisions":
                    if data["campaign_id"] != campaign_id or data["decision_sequence"] != last_decision + 1:
                        issues.add("testnet_decision_gap")
                    last_decision = data["decision_sequence"]
                elif table == "testnet_campaign_stops" and data["scope"] == "account":
                    terminal = True
                elif table == "testnet_campaign_executions" and data["status"] != "APPLIED":
                    issues.add("unresolved_testnet_execution")
                elif table == "testnet_campaign_reconciliation_holds" and data["cleared_at"] is None:
                    issues.add("open_testnet_reconciliation_hold")
                elif table in ("testnet_campaign_execution_conflicts", "testnet_campaign_settlement_quarantines"):
                    issues.add("testnet_settlement_exception")
            summaries[table] = {"rows": count, "sha256": digest.hexdigest()}
        if not projection_positions:
            issues.add("missing_grid_projections")
        if any(type(pos) is not int or positions.get(key, 0) != pos for key, pos in projection_positions.items()):
            issues.add("projection_watermark_mismatch")
        if set(positions) - set(projection_positions):
            issues.add("unknown_posting_allocation")
        if mode == "paper":
            allocation = db.execute("SELECT run_id,processing_position FROM allocation_projection "
                                    "JOIN allocation_metadata USING(singleton)").fetchone()
            if allocation is None or allocation[0] != campaign_id or allocation[1] != positions.get(campaign_id, 0):
                issues.add("paper_allocation_watermark_mismatch")
            if runtime_position != last_control:
                issues.add("paper_runtime_watermark_mismatch")
            if db.execute("SELECT 1 FROM runtime_journal j LEFT JOIN runtime_ingress i "
                          "ON j.ingress_sequence=i.ingress_sequence WHERE i.ingress_sequence IS NULL "
                          "OR i.processed != 1 OR i.processing_sequence != j.processing_sequence LIMIT 1").fetchone():
                issues.add("paper_ingress_watermark_mismatch")
        elif last_decision != metadata[3]:
            issues.add("testnet_decision_watermark_mismatch")
        if not terminal:
            issues.add("terminal_boundary_not_observed")
        db.rollback()
    if control is not None:
        if control != _paper_stop_control(control_path, campaign_id):
            raise ValueError("Paper campaign control changed during watermark capture")
        summaries["paper_campaign_control"] = control
        if control["stopped"]:
            terminal = True
            issues.discard("terminal_boundary_not_observed")
    result = {"schema": _VERSION, "mode": mode, "campaign_id": campaign_id,
              "generation_id": generation_id, "tables": summaries, "positions": positions,
              "terminal_boundary_observed": terminal, "complete": not issues, "issues": sorted(issues)}
    return result | {"identity": _digest(result)}


def _paper_stop_control(path: Path, run_id: str) -> dict:
    """Verify the independently durable, monotonic stopped grant for this run."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * 1024 * 1024)
        db.execute("BEGIN")
        grant = db.execute("SELECT symbol,grid_id,amount,run_id,stopped FROM grants WHERE run_id=?", (run_id,)).fetchall()
        if len(grant) != 1:
            raise ValueError("Paper control run binding mismatch")
        campaign = db.execute("SELECT digest,source,build,capital,unallocated,phase FROM campaign LIMIT 2").fetchall()
        if len(campaign) != 1:
            raise ValueError("invalid Paper campaign control")
        stops = []
        size = 0
        for row in db.execute("SELECT symbol,reason,at_ns FROM stops WHERE symbol IS NULL OR symbol=? ORDER BY at_ns",
                              (grant[0][0],)):
            size += len(_encoded(row))
            if len(stops) >= _MAX_ROWS or size > _MAX_BYTES:
                raise ValueError("Paper stop control exceeds verification budget")
            stops.append(row)
        stopped = grant[0][4] == 1 and bool(stops)
        return {"sha256": hashlib.sha256(_encoded([campaign, grant, stops])).hexdigest(), "stopped": stopped}


def verify_watermarks(path: Path, watermark: dict, *, control_path: Path | None = None) -> bool:
    """Verify exact snapshot identity. Later writes invalidate a terminal watermark."""
    if not isinstance(watermark, dict) or watermark.get("schema") != _VERSION:
        raise ValueError("unsupported journal watermark")
    body = {key: value for key, value in watermark.items() if key != "identity"}
    if watermark.get("identity") != _digest(body):
        raise ValueError("journal watermark identity mismatch")
    actual = record_watermarks(path, mode=watermark["mode"], campaign_id=watermark["campaign_id"],
                               generation_id=watermark["generation_id"], control_path=control_path)
    if actual != watermark:
        raise ValueError("journal snapshot differs from watermark")
    return True
