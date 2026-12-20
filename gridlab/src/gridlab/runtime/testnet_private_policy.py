"""Private Testnet post-close review. No order, credential or account-marker access."""

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path


DURATIONS = {"t02": 1800, "t03": 1800, "t04": 3600, "t05": 7200, "t06": 10800}
VERSION = "private-testnet-gap/v1"
RECENTER = ("t07", "t07b", "t07c")
BTC_RECENTER = ("t07btc", "t07btc2", "t07btc3")
RESTORED_PREVIOUS = {"t07auto4": "t07auto3", "t07auto5": "t07auto4"}
ADAPTIVE = ("t07auto", "t07auto2", "t07auto3", *RESTORED_PREVIOUS)
ADAPTIVE_PREVIOUS = {
    "t07auto2": "t07auto",
    "t07auto3": "t07auto2",
    **dict.fromkeys(RESTORED_PREVIOUS, "RESTORED_EXIT"),
}
WINDOWS = RECENTER + BTC_RECENTER + ADAPTIVE
SUCCESSORS = {
    name: index for series in (RECENTER, BTC_RECENTER) for index, name in enumerate(series) if index
}
DURATIONS.update(dict.fromkeys(WINDOWS, 1800))
DURATIONS["t07final"] = 10800


def _replay_closed_cycles(db, ledger, grid):
    """Rebuild the two settled pairs and compare their exact native economics."""
    from gridlab.accounting.allocation import AllocationProjection, apply_posting_batch
    from gridlab.persistence.allocation_journal import _decode_batch, _decode_projection

    projection = AllocationProjection.initial(grid["run_id"], grid["allocation_id"])
    rows = db.execute("""SELECT batch_json,batch_id,projection_fingerprint
                       FROM testnet_admission_posting_batches ORDER BY processing_position""")
    for (raw, identity, fingerprint), ref in zip(rows, ledger["posting_references"], strict=True):
        batch = _decode_batch(json.loads(raw))
        projection = apply_posting_batch(projection, batch)
        if not (
            batch.batch_id == identity == ref["batch_id"]
            and projection.fingerprint == fingerprint == ref["projection_fingerprint"]
            and batch.processing_position == ref["processing_position"]
            and batch.source_event_id == ref["source_event_id"]
            and batch.allocation_id == ref["allocation_id"] == grid["allocation_id"]
            and projection.last_invariants.passed
        ):
            raise ValueError("predecessor posting history differs")
    (saved,) = db.execute("SELECT projection_json,fingerprint FROM testnet_admission_allocations")
    if not (
        projection == _decode_projection(json.loads(saved[0]))
        and projection.fingerprint == saved[1] == grid["projection_fingerprint"]
        and projection.processing_position
        == grid["processing_position"]
        == ledger["source_positions"][grid["allocation_id"]]
        and len(projection.completed_cycles)
        == len(projection.pair_obligations)
        == len(projection.lots)
        == 2
        and not projection.residuals
        and projection.balance("ETH") == 0
        and projection.balance("USDT") == Decimal(grid["balances"]["USDT"])
        and all(
            r.state.value == "RECONCILED_TERMINAL" and r.quantity == 0
            for r in projection.reservations
        )
    ):
        raise ValueError("predecessor projection is not flat")
    cycles = {c.cycle_id: c for c in projection.completed_cycles}
    lots = {lot["lot_id"]: lot for lot in grid["inventory_lots"]}
    for row in grid["completed_cycles"]:
        cycle = cycles.pop(row["cycle_id"])
        lot = lots.pop(cycle.lot_id)
        if not (
            cycle.lot_id == row["lot_id"]
            and cycle.origin_epoch_id == row["origin_epoch_id"]
            and cycle.pair_obligation_id == row["paired_obligation_id"]
            and cycle.acquisition_quote_quantity == Decimal(row["acquisition_quote_quantity"])
            and cycle.proceeds_quote_quantity == Decimal(row["proceeds_quote_quantity"])
            and cycle.realized_quote_result == Decimal(row["realized_quote_result"])
            and cycle.attributable_fees
            == tuple(
                (item["asset"], Decimal(item["quantity"])) for item in row["attributable_fees"]
            )
            and lot["cycle_id"] == cycle.cycle_id
            and lot["paired_order_state"] == "FILLED"
            and Decimal(lot["inventory"]) == Decimal(lot["retained"]) == 0
        ):
            raise ValueError("predecessor cycle differs")
    if cycles or lots:
        raise ValueError("missing predecessor cycle")
    orders = {o.order_id: o for o in projection.managed_orders}
    for row in grid["orders"]:
        order = orders.pop(row["managed_order_id"])
        if not (
            order.side == row["side"]
            and order.state.value == row["state"]
            and order.grid_plan_epoch_id == row["epoch_id"]
            and order.requested_base_quantity == Decimal(row["requested_base_quantity"])
            and order.cumulative_base_quantity == Decimal(row["cumulative_base_quantity"])
            and order.cumulative_net_base_quantity == Decimal(row["cumulative_net_base_quantity"])
            and order.paired_obligation_id == (row["paired_obligation"] or {}).get("id")
        ):
            raise ValueError("predecessor order differs")
    fees = {f.fee_asset: projection.fee_paid(f.fee_asset) for f in projection.fills}
    if orders or fees != {a: Decimal(v) for a, v in grid["fees_by_asset"].items()}:
        raise ValueError("predecessor order coverage or fees differ")


def flat_predecessor(directory: Path, campaign_id: str, owner: str, *, stage: str) -> dict:
    """Require the authorized completed cycle count, flat custody and no handoff."""
    import hashlib
    import sqlite3
    from fractions import Fraction
    from contextlib import closing

    from gridlab.canonical._identity import content_identity
    from gridlab.runtime import testnet_recenter
    from gridlab.runtime.testnet_campaign_session import ADAPTATION_POLICY

    def read(name):
        return json.loads((directory / (name + ".json")).read_text(encoding="utf-8"))

    opening, status, ledger = map(read, ("opening", "status", "financial-terminal"))
    (grid,) = ledger["grids"]
    count = {"t07auto": 0, "t07auto2": 2}[stage]
    displayed_by_command = {o["command_id"]: o for o in status["orders"]}
    if len(displayed_by_command) != len(status["orders"]) or len(grid["orders"]) != 2 * count + 1:
        raise ValueError("ambiguous prior order history")
    for item in grid["orders"]:
        shown = displayed_by_command.pop(item["command_id"])
        if not (
            item["state"] == item["execution_state"] == shown["execution_state"]
            and item["state"] in ("CANCELLED", "FILLED")
            and item["dispatch_state"] == shown["status"] == "ACKNOWLEDGED"
            and item["side"] == shown["side"]
            and item["symbol"] == "ETHUSDT"
            and Decimal(item["fixed_quote_principal"]) == 10
            and all(
                item[key] and item[key] == shown[key]
                for key in ("command_id", "client_order_id", "venue_order_id")
            )
        ):
            raise ValueError("prior order status differs")
    (order,) = (item for item in grid["orders"] if item["state"] == "CANCELLED")
    closing_quote = Decimal(grid["balances"]["USDT"])
    (profile,) = opening["manifest"]["grids"]
    outside = ledger["expected_unallocated_balances"]
    balances = ledger["observed_account_balances"]
    limits = grid["history_limits"]
    quote = grid["balance_breakdown"]["USDT"]
    digest = content_identity(
        "testnet-offline-source-checkpoint/v1",
        {key: value for key, value in ledger.items() if key != "source_checkpoint_id"},
    )
    if not (
        owner
        and opening["account_owner"] == owner
        and opening["stage"] == stage
        and opening["campaign_id"] == ledger["campaign_id"] == status["campaign_id"] == campaign_id
        and opening["manifest"] == ledger["manifest"]
        and opening["manifest"]["manifest_id"] == ledger["manifest_id"] == status["manifest_id"]
        and status["adaptation_policy"] == ADAPTATION_POLICY
        and status["private_policy"] == VERSION
        and status["qualification_failures"] == []
        and status["readiness_passed"] is True
        and status.get("adaptation_history", []) == []
        and status["financial_checkpoint"]["cutoff"] == ledger["cutoff"]
        and digest == ledger["source_checkpoint_id"]
        and not displayed_by_command
        and len(grid["inventory_lots"]) == len(grid["completed_cycles"]) == count
        and len(ledger["executions"])
        == len(grid["fills"])
        == ledger["source_positions"]["execution_count"]
        == 2 * count
        and ledger["fees"]["complete"] is True
        and ledger["fees"]["by_asset"] == grid["fees_by_asset"]
        and (count or not grid["fees_by_asset"])
        and grid["symbol"] == order["symbol"] == "ETHUSDT"
        and profile == grid["profile"]
        and grid["stop_state"]["status"] == "STOPPED"
        and order["side"] == "BUY"
        and grid["epoch_ids"] == [order["epoch_id"]]
        and order["paired_obligation"] is None
        and Decimal(order["cumulative_net_base_quantity"]) == 0
        and Decimal(order["fixed_quote_principal"]) == 10
        and closing_quote >= Decimal(profile["allocated_quote"]["value"]) == 45
        and Decimal(quote["available"]) == Decimal(quote["owned"]) == closing_quote
        and all(Decimal(quote[key]) == 0 for key in ("inventory", "reserved", "retained"))
        and all(
            limits[key + "_truncated"] is False and limits[key + "_total"] == len(grid[key])
            for key in ("orders", "fills", "inventory_lots", "completed_cycles")
        )
        and Fraction(opening["manifest"]["total_quote"]["value"]) == Fraction(outside["USDT"]) + 45
        and Decimal(outside["USDT"]) == Decimal(opening["manifest"]["unallocated_quote"]["value"])
        and all(
            Fraction(balances.get(asset, "0"))
            == Fraction(outside.get(asset, "0"))
            + (Fraction(closing_quote) if asset == "USDT" else 0)
            for asset in balances.keys() | outside.keys()
        )
        and ledger["canonical_account_balances"] == ledger["observed_account_balances"]
    ):
        raise ValueError("unqualified adaptive predecessor")
    testnet_recenter.audit(grid, ledger["executions"])
    testnet_recenter.check_attribution(directory, ledger)
    source = ledger["source_times"]
    uri = (directory / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if count:
            _replay_closed_cycles(db, ledger, grid)
        for table in (
            "testnet_epoch_handoffs",
            "testnet_epoch_assessments",
            "testnet_retiring_buys",
        ):
            if (
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                and db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            ):
                raise ValueError("predecessor attempted a transition")
        if (
            db.execute("SELECT 1 FROM testnet_campaign_epoch_rotations LIMIT 1").fetchone()
            or db.execute(
                "SELECT placement_command_id,state FROM testnet_campaign_cancellations"
            ).fetchall()
            != [(order["command_id"], "RECONCILED")]
            or db.execute(
                "SELECT policy,manifest_id,original_preview,deadline FROM testnet_campaign_adaptation_consent"
            ).fetchall()
            != [
                (
                    ADAPTATION_POLICY,
                    ledger["manifest_id"],
                    status["preview_set_digest"],
                    status["deadline"],
                )
            ]
        ):
            raise ValueError("prior consent or retirement mismatch")
        row = db.execute("""SELECT account_scope_id,generation_id,receipt_id,received_at,
                   metadata_json,metadata_sha256,balance_body_json,balance_body_sha256
               FROM testnet_balance_observations JOIN testnet_balance_observation_bodies
               USING(account_scope_id,generation_id,balance_body_sha256)
               ORDER BY sequence DESC LIMIT 1""").fetchone()
    scope, generation, receipt, received, raw, metadata_digest, body, body_digest = row
    metadata = json.loads(raw)
    if not (
        scope == ledger["account_scope_id"]
        and generation == ledger["generation_id"]
        and receipt.startswith(campaign_id + "/account/")
        and received == source["received"]
        and datetime.fromisoformat(status["deadline"])
        <= datetime.fromisoformat(received)
        <= datetime.fromisoformat(ledger["cutoff"])
        and source["source_channel"] == "binance-testnet-rest-account-snapshot"
        and metadata["kind"] == "account_snapshot"
        and metadata["source_channel"] == "binance-testnet-rest-account"
        and "sha256:" + metadata["source_payload_sha256"] == source["source_payload_sha256"]
        and hashlib.sha256(raw.encode()).hexdigest() == metadata_digest
        and hashlib.sha256(body.encode()).hexdigest() == body_digest
    ):
        raise ValueError("signed terminal account receipt mismatch")
    testnet_recenter.check_opening(
        ledger["observed_account_balances"], json.loads(body)["balances"]
    )
    return ledger


def number(value):
    if type(value) not in (int, float, Decimal):
        raise ValueError("missing numeric evidence")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise ValueError("invalid numeric evidence")
    return result


def gap_allowed(report):
    """Count overlapping scope observations once, never credit gaps as ready."""
    joint = report["readiness"]["intersection"]
    duration = number(report["duration_seconds"])
    unknown = number(joint["unknown"])
    ready = number(joint["ready"])
    refused = number(joint["refused"])
    if (
        ready < duration * Decimal(".99")
        or unknown > 3
        or number(joint["unknown_observed_seconds"]) != unknown
        or abs(ready + refused + unknown - duration) > Decimal(".000002")
    ):
        return False
    missed = report["missed_intervals"]
    rows = missed["recent"]
    if (
        type(rows) is not list
        or type(missed["omitted"]) is not int
        or type(missed["count"]) is not int
        or missed["omitted"] != 0
        or missed["count"] != len(rows)
    ):
        return False
    if not rows:
        return unknown == 0 and joint["passes_threshold"] is True
    intervals = []
    for row in rows:
        start, end = number(row["start_elapsed_seconds"]), number(row["end_elapsed_seconds"])
        if (
            row["reasons"] != ["sample_expired"]
            or not start < end <= duration
            or row["scope"] == "intersection"
            or row["scope"] not in report["readiness"]
        ):
            return False
        intervals.append((start, end))
    merged: list[tuple[Decimal, Decimal]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    lengths = [end - start for start, end in merged]
    total = sum(lengths)
    return (
        0 < unknown
        and max(lengths) <= 2
        and total <= 3
        and abs(total - unknown) <= Decimal(".000001") * len(lengths)
    )


def _native_balances_match(ledger):
    """Compare every native asset without rounding or relying on summary flags."""
    observed = ledger.get("observed_account_balances")
    canonical = ledger.get("canonical_account_balances")
    if not isinstance(observed, dict) or not observed or not isinstance(canonical, dict):
        return False
    if observed.keys() != canonical.keys():
        return False
    for asset, amount in canonical.items():
        if not asset or not isinstance(amount, str) or not isinstance(observed[asset], str):
            return False
        value = Decimal(amount)
        if not value.is_finite() or value < 0 or value != Decimal(observed[asset]):
            return False
    return True


_MONITOR_IDENTITY = ("campaign_id", "generation_id", "manifest_id", "source_revision")


def _coverage(point, scopes, elapsed, previous):
    """Check all cumulative measurements, including intermediate checkpoints."""
    if (
        point["schema_version"] != "testnet-executable-campaign-monitor/v1"
        or point["readiness"].keys() != scopes
        or number(point["not_observed_seconds"]) != 0
    ):
        raise ValueError("incomplete monitor coverage")
    result = {}
    for scope in scopes:
        counts = point["readiness"][scope]
        totals = tuple(number(counts[k]) for k in ("ready", "refused", "unknown"))
        if (
            abs(sum(totals) - elapsed) > Decimal(".000002")
            or totals[2] != number(counts["unknown_observed_seconds"])
            or any(a < b for a, b in zip(totals, previous.get(scope, ()), strict=False))
        ):
            raise ValueError("inconsistent cumulative readiness")
        result[scope] = totals
    ready, refused, _ = result["intersection"]
    if any(ready > times[0] or refused < times[1] for times in result.values()):
        raise ValueError("intersection contradicts component readiness")
    return result


def _intervals(point, elapsed):
    missed = point["missed_intervals"]
    rows = missed["recent"]
    if (
        not isinstance(rows, list)
        or type(missed["count"]) is not int
        or type(missed["omitted"]) is not int
        or missed["count"] != len(rows)
        or missed["omitted"] != 0
    ):
        raise ValueError("incomplete gap history")
    intervals = []
    for row in rows:
        start = number(row["start_elapsed_seconds"])
        end = number(row["end_elapsed_seconds"])
        if row["reasons"] != ["sample_expired"] or not start < end <= elapsed:
            raise ValueError("invalid missed interval")
        intervals.append((row["scope"], start, end))
    return sorted(intervals)


def _check_unknown(totals, intervals):
    ordered = sorted(intervals, key=lambda row: row[1])
    for scope, (_, _, unknown) in totals.items():
        end = Decimal(0)
        duration = Decimal(0)
        count = 0
        for key, start, stop in ordered:
            if scope == "intersection" or key == scope:
                duration += max(Decimal(0), stop - max(start, end))
                end = max(stop, end)
                count += 1
        if abs(unknown - duration) > Decimal(".000001") * count:
            raise ValueError("unknown time differs from recorded gaps")


def assess(opening, status, report, ledger):
    stage = opening["stage"]
    duration = DURATIONS[stage]
    failures = []

    def check(ok, label):
        if not ok:
            failures.append(label)

    check(gap_allowed(report), "readiness_or_gap")
    check(
        report["state"] == "terminal"
        and report["terminal_reason"] == "deadline"
        and duration == report["duration_seconds"] == report["elapsed_seconds"]
        and report["not_observed_seconds"] == 0
        and report["checkpoint_count"] == report["checkpoints_expected"] == duration // 300,
        "incomplete_monitor",
    )
    check(
        type(report["write_failures"]) is int
        and report["write_failures"] == 0
        and report["monitor_error"] is None
        and not any(
            k in status
            for k in (
                "stop_observation_failure",
                "monitor_finish_failure",
                "interrupted_read_timeout",
                "interrupted_maintenance_failure",
                "reaction_log_failure",
                "account_log_failure",
                "terminal_report_failure",
                "stop_publication_failed",
            )
        ),
        "evidence_failure",
    )
    check(
        all(
            opening[k] and opening[k] == status[k] == ledger[k]
            for k in ("generation_id", "campaign_id")
        )
        and opening["manifest"]["manifest_id"] == status["manifest_id"]
        and all(
            isinstance(status[k], str) and status[k] and status[k] == ledger[k] == report[k]
            for k in _MONITOR_IDENTITY
        ),
        "identity",
    )
    check(
        status["state"] == "STOPPED"
        and status["reason"] == "deadline"
        and status["reconciled"] is True
        and status["order_authority"] is False
        and status["private_handoff_pending"] is False
        and status["orders"]
        and all(o["execution_state"] in ("CANCELLED", "FILLED") for o in status["orders"]),
        "closeout",
    )
    check(
        ledger["source_coverage_complete"] is True
        and ledger["report_readiness"]["consistent"] is True
        and ledger["report_readiness"]["status"] == "CONSISTENT"
        and ledger["report_readiness"]["reason_codes"] == []
        and ledger["account_stop_state"]["status"] == "STOPPED"
        and all(
            ledger[k] == []
            for k in (
                "conflict_execution_ids",
                "quarantined_command_ids",
                "unresolved_execution_ids",
                "reconciliation_hold_reasons",
                "reason_codes",
            )
        )
        and ledger["unexplained_native_differences"] == {}
        and ledger["unsettled_native_deltas"] == {}
        and _native_balances_match(ledger),
        "financial_inconsistency",
    )
    return failures


def review(directory: Path, stage, campaign_id, owner, status=None):
    """Validate terminal evidence before granting the next private stage."""

    def read(name):
        return json.loads(
            (directory / (name + ".json")).read_text(encoding="utf-8"), parse_float=Decimal
        )

    try:
        opening = read("opening")
        if (
            opening["manifest"]["environment"] != "testnet"
            or opening["stage"] != stage
            or opening["campaign_id"] != campaign_id
            or opening["account_owner"] != owner
        ):
            return ["identity"]
        report = read("readiness.terminal")
        if read("readiness") != report:
            return ["monitor_mismatch"]
        from gridlab.canonical._identity import content_identity

        status = read("status") if status is None else status
        # Preserve the producer's JSON types when recomputing its canonical digest.
        ledger = json.loads((directory / "financial-terminal.json").read_bytes())
        digest = ledger.pop("source_checkpoint_id")
        errors = assess(opening, status, report, ledger)
        if digest != content_identity("testnet-offline-source-checkpoint/v1", ledger):
            errors.append("financial_checkpoint_identity")
        if errors:
            return errors
        start = datetime.fromisoformat(report["started_at_utc"])
        duration = DURATIONS[stage]
        if (
            start.utcoffset() != timedelta(0)
            or datetime.fromisoformat(status["started_at"]) != start
            or datetime.fromisoformat(status["deadline"]) != start + timedelta(seconds=duration)
            or datetime.fromisoformat(report["window_end_at_utc"])
            != start + timedelta(seconds=duration)
            or report["checkpoint_seconds"] != 300
            or datetime.fromisoformat(report["deadline_at_utc"])
            != start + timedelta(seconds=duration)
        ):
            return ["monitor_timing"]
        symbols = [grid["symbol"] for grid in opening["manifest"]["grids"]]
        scopes = {"intersection", "shared", *symbols}
        if (
            not symbols
            or not all(isinstance(s, str) and s for s in symbols)
            or len(scopes) != len(symbols) + 2
        ):
            return ["monitor_scope"]
        terminal = _coverage(report, scopes, duration, {})
        intervals = _intervals(report, duration)
        _check_unknown(terminal, intervals)
        previous: dict[str, tuple[Decimal, ...]] = {}
        for elapsed in range(300, duration + 1, 300):
            point = read(f"readiness.checkpoint-{elapsed:05d}")
            if (
                point["state"] != "checkpoint"
                or any(point[key] != report[key] for key in _MONITOR_IDENTITY)
                or point["elapsed_seconds"] != elapsed
                or point["checkpoint_count"] != elapsed // 300
                or point["monitor_error"] is not None
                or type(point["write_failures"]) is not int
                or point["write_failures"] != 0
                or datetime.fromisoformat(point["window_end_at_utc"])
                != start + timedelta(seconds=elapsed)
                or any(
                    point[k] != report[k]
                    for k in (
                        "started_at_utc",
                        "deadline_at_utc",
                        "duration_seconds",
                        "checkpoint_seconds",
                        "checkpoints_expected",
                    )
                )
            ):
                return ["checkpoint_mismatch"]
            previous = _coverage(point, scopes, elapsed, previous)
            expected = sorted(
                (scope, begin, min(end, elapsed))
                for scope, begin, end in intervals
                if begin < elapsed
            )
            if _intervals(point, elapsed) != expected:
                return ["checkpoint_mismatch"]
            _check_unknown(previous, expected)
        # passes_threshold is terminal-only. Compare the underlying measurements.
        if previous != terminal:
            return ["checkpoint_mismatch"]
        return []
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        return ["missing_or_invalid_evidence"]
