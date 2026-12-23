"""Supervised local Binance Spot Testnet campaign.

The CLI acquires one local authority for the authenticated account, persists
an exact preview, and accepts a separate digest-bound START. The coordinator
continues to own reservations, order dispatch and settlement.
"""

from __future__ import annotations

import argparse
from gridlab.runtime import testnet_private_policy as private_policy
from gridlab.runtime import testnet_recenter
import json
import math
import os
import re
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping
from concurrent.futures import Future, wait
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Event, Thread
from typing import Any
from uuid import uuid4

from gridlab.accounting.allocation import ManagedOrderState
from gridlab.canonical._identity import identity_payload
from gridlab.canonical.events import DomainTime
from gridlab.canonical.initial_epoch import BootstrapEvidence, VENUE_RULE_MAX_AGE_SECONDS
from gridlab.canonical.order_decisions import decide_fill_reaction
from gridlab.canonical.safety import AllowedCommandClass
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet import BinanceTestnetCredential, decode_testnet_account_state
from gridlab.runtime.testnet_account_store import (
    SQLiteTestnetAccountStore,
    testnet_account_scope_id,
)
from gridlab.runtime.testnet_application import (
    EnvironmentTestnetCredentialProvider,
    _redacted_kline_source,
    _start_testnet_read_task,
)
from gridlab.runtime.testnet_bootstrap_policy import default_testnet_bootstrap_policy
from gridlab.runtime.testnet_campaign_control import (
    CampaignBlocked,
    _account_authority,
    _account_owner,
    _read_json,
    new_campaign_journal,
    recover_for_closeout,
)
from gridlab.runtime.testnet_campaign_dispatch import DispatchState, authorize_campaign_preview_set
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner
from gridlab.runtime.testnet_campaign_settlement import TestnetCampaignCheckpoint
from gridlab.runtime.testnet_private_api import TestnetApiError, TestnetRestEvidence
from gridlab.runtime.testnet_epoch_budget import AccountEpochBudget
from gridlab.runtime.testnet_observation import (
    ObservationBlocked,
    _append_event,
    _disk_telemetry,
    _hold_host_awake,
    _persist_account,
    _process_telemetry,
    _write_json,
)
from gridlab.runtime.testnet_observation_monitor import (
    ObservationEvidence,
    TestnetObservationMonitor,
)
from gridlab.runtime.testnet_observation_store import SQLiteTestnetObservationStore
from gridlab.runtime.testnet_profiles import TestnetAccountManifest, load_testnet_account_manifest
from gridlab.runtime.testnet_reconciliation import collect_rest_campaign_overlap
from gridlab.runtime.testnet_report_checkpoint import read_testnet_report_checkpoint
from gridlab.runtime.testnet_report_liveness import capture_testnet_local_backup
from gridlab.runtime.testnet_rules import (
    testnet_exchange_info_source,
    venue_rules_from_exchange_info,
)
from gridlab.runtime.testnet_shared_admission import (
    SQLiteTestnetAdmissionStore,
    TestnetCampaignLimits,
)
from gridlab.runtime.testnet_symbol_decisions import (
    TestnetGridPlanRefused,
    TestnetSymbolVenueRules,
    build_testnet_grid_proposal,
)
from gridlab.runtime.testnet_transport import TestnetReadDeadlineExceeded, TestnetTransportError
from gridlab.runtime.testnet_user_stream import TestnetUserStreamInterrupted


_STAGES = {
    "stage-a": (frozenset({"BTCUSDT", "ETHUSDT"}), 900),
    "t02": (frozenset({"BTCUSDT"}), 1800),
    "t03": (frozenset({"ETHUSDT"}), 1800),
    "t04": (frozenset({"BTCUSDT", "ETHUSDT"}), 3600),
    "t05": (frozenset({"BTCUSDT", "ETHUSDT"}), 7200),
    "t06": (frozenset({"BTCUSDT", "ETHUSDT"}), private_policy.DURATIONS["t06"]),
    "t07final": (frozenset({"BTCUSDT", "ETHUSDT"}), private_policy.DURATIONS["t07final"]),
    **{
        key: (frozenset({"ETHUSDT"}), private_policy.DURATIONS[key])
        for key in private_policy.RECENTER + private_policy.ADAPTIVE
    },
    **{
        key: (frozenset({"BTCUSDT"}), private_policy.DURATIONS[key])
        for key in private_policy.BTC_RECENTER
    },
    "stage-b": (frozenset({"ADAUSDT", "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"}), 21_600),
    "stage-b-followon": (
        frozenset({"ADAUSDT", "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"}),
        21_600,
    ),
}
_WARMUP_SECONDS = 90
_START_SECONDS = 20
_START_READINESS_SECONDS = 60
_MAX_ACCOUNT_AGE = timedelta(seconds=5)
# Do not begin a placement with less than one second of remaining evidence.
_DISPATCH_RESERVE = timedelta(seconds=1)
_POLL_SECONDS = 0.1
_ACCOUNT_POLL_SECONDS = 1
# Leave 500 ms for scheduler and owner work before a 1.25 s sample expires.
_READINESS_PERIOD_SECONDS = 0.75
_EVIDENCE_INTERVAL_SECONDS = 0.3
_OVERLAP_RECHECK_SECONDS = 5
_REPORT_PERIOD_SECONDS = 300
_RESTORE_PERIOD_SECONDS = 900
_CLOSEOUT_ATTEMPTS = 5
_RULE_RECHECK_SECONDS = 600
_DECIMAL_ZERO_BASE = ExactDecimal.parse("0", kind="base_quantity")


class GridPlacementHeld(CampaignBlocked):
    """A claim couldn't use the current executable market of its own grid."""


def _new_json(path: Path, payload: Mapping[str, object]) -> None:
    from gridlab.runtime.testnet_observation import _sync_control_parent

    # Create one non-overwritable control record. A reader treats a partial
    # write as absent until the bounded wait completes.
    with path.open("x", encoding="utf-8") as file:
        json.dump(payload, file, sort_keys=True, separators=(",", ":"))
        file.flush()
        os.fsync(file.fileno())
    _sync_control_parent(path)


_PRIVATE_PREVIOUS = {"t02": "stage-a", "t03": "t02", "t04": "t03", "t05": "t04", "t06": "t05"}
_PRIVATE_PREVIOUS.update(t07="t06", t07b="t07", t07c="t07b")
_PRIVATE_PREVIOUS.update(t07btc="t07", t07btc2="t07btc", t07btc3="t07btc2")
_PRIVATE_PREVIOUS["t07auto"] = "t07btc3"
_PRIVATE_PREVIOUS.update(private_policy.ADAPTIVE_PREVIOUS)
_PRIVATE_PREVIOUS["t07final"] = "t07auto5"


def _validated_stage(stage: str, manifest: TestnetAccountManifest, seconds: int) -> None:
    symbols, ceiling = _STAGES[stage]
    actual_symbols = {grid.symbol for grid in manifest.grids}
    replacement_symbols = frozenset({"BNBUSDT", "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"})
    if actual_symbols != symbols and not (
        stage == "stage-b-followon" and actual_symbols == replacement_symbols
    ):
        raise CampaignBlocked(f"{stage} requires its exact authorized symbol set")
    if stage in private_policy.ADAPTIVE:
        (grid,) = manifest.grids
        if stage in private_policy.ADAPTIVE_PREVIOUS and (
            grid.allocated_quote.decimal != 45
            or grid.principal_quote.decimal != 10
            or grid.local_max_open_buy_notional.decimal != 20
            or grid.level_count_including_bounds != 3
            or grid.spacing.value != "GEOMETRIC"
            or grid.candle_interval != "1m"
        ):
            raise CampaignBlocked("follow-on rehearsal differs from original geometry")
        if (
            grid.allocated_quote.decimal > 45
            or grid.principal_quote.decimal > 10
            or grid.local_max_open_buy_notional.decimal > 20
            or grid.fee_reserve_quote.decimal != 5
        ):
            raise CampaignBlocked("automatic rehearsal exceeds protected allocation")
    if (
        type(seconds) is not int
        or not 1 <= seconds <= ceiling
        or (stage != "stage-a" and seconds != ceiling)
    ):
        raise CampaignBlocked("active duration is outside the authorized stage")
    if stage in _PRIVATE_PREVIOUS and (
        manifest.max_open_buy_notional.decimal > 60
        or sum(grid.allocated_quote.decimal for grid in manifest.grids) > 125
        or any(grid.principal_quote.decimal > 15 for grid in manifest.grids)
    ):
        raise CampaignBlocked("private campaign exceeds the authorized quote limits")
    if stage == "stage-b-followon" and (
        any(g.allocated_quote.decimal != 250 for g in manifest.grids)
        or manifest.unallocated_quote.decimal < 1250
        or manifest.max_open_buy_notional.decimal > 500
        or any(g.local_max_open_buy_notional.decimal > 100 for g in manifest.grids)
    ):
        raise CampaignBlocked("five-grid successor exceeds its authorized allocation or exposure")
    if stage == "t07final" and any(
        g.allocated_quote.decimal != 45
        or g.principal_quote.decimal != 10
        or g.local_max_open_buy_notional.decimal != 20
        or g.fee_reserve_quote.decimal != 5
        or g.level_count_including_bounds != 3
        or g.spacing.value != "GEOMETRIC"
        or g.candle_interval != "1m"
        or g.allocation_id != "final-" + g.symbol.lower()
        for g in manifest.grids
    ):
        raise CampaignBlocked("invalid final Testnet grid limits")


def _retained_boundary(ledger, balances, cursors):
    """Keep both stopped lots outside the successor grids at the reviewed cutoff."""
    if not ledger or cursors != {"BTCUSDT": 1045618, "ETHUSDT": 226901}:
        raise CampaignBlocked("retained inventory trade boundary changed")
    expected = ledger["observed_account_balances"]
    testnet_recenter.check_opening(expected, balances)
    if Decimal(expected["ETH"]) != Decimal("1.1329"):
        raise CampaignBlocked("retained base holdings changed")
    (grid,) = ledger["grids"]
    lots = grid["inventory_lots"]
    if (
        len(lots) != 2
        or len({lot["lot_id"] for lot in lots}) != 2
        or any(
            lot["asset"] != "ETH"
            or Decimal(lot["inventory"]) != Decimal("0.0071")
            or lot["stop_latched"] is not True
            or lot["paired_order_state"] != "CANCELLED"
            for lot in lots
        )
    ):
        raise CampaignBlocked("stopped obligations changed")
    return {
        "source_campaign": ledger["campaign_id"],
        "source_checkpoint_id": ledger["source_checkpoint_id"],
        "allocation_id": grid["allocation_id"],
        "inventory_lots": lots,
        "outside_new_grids": True,
        "order_authority": False,
        "trade_cursors": cursors,
    }


def _peer_boundary(ledger, balances, cursors, marker):
    """Keep the seven inherited lots separate when only the BTC peer completed cycles."""
    if (
        ledger["campaign_id"] != marker["campaign_id"]
        or cursors != {"BTCUSDT": 1146212, "ETHUSDT": 229741}
        or ledger["source_checkpoint_id"]
        != "sha256:5db2483e2304f5462fd9b719dffdcf7ba901a844902289e39679f193b4db7c57"
    ):
        raise CampaignBlocked("peer retry trade boundary changed")
    testnet_recenter.check_opening(ledger["observed_account_balances"], balances)
    inherited = marker["retained_custody"]
    prior = inherited["inventory_lots"]
    closed = [lot for grid in ledger["grids"] for lot in grid["inventory_lots"]]
    if (
        inherited["order_authority"] is not False
        or inherited["outside_new_grids"] is not True
        or len(prior) != 7
        or len(closed) != 2
        or len({lot["lot_id"] for lot in prior + closed}) != 9
        or any(
            lot["stop_latched"] is not True or lot["paired_order_state"] != "CANCELLED"
            for lot in prior
        )
        or any(
            lot["asset"] != "BTC"
            or Decimal(lot["inventory"]) != 0
            or lot["paired_order_state"] != "FILLED"
            or not lot["cycle_id"]
            for lot in closed
        )
    ):
        raise CampaignBlocked("peer cycles changed retained custody")
    return {
        **inherited,
        "trade_cursors": cursors,
        "peer_campaign": ledger["campaign_id"],
        "peer_checkpoint": ledger["source_checkpoint_id"],
    }


def _recovered_boundary(ledger, balances, cursors, marker):
    """Keep both BTC lots, including the split execution, separate from fresh grids."""
    if (
        ledger["campaign_id"] != marker["campaign_id"]
        or cursors != {"BTCUSDT": 1144539, "ETHUSDT": 229741}
        or ledger["unresolved_execution_ids"]
        or ledger["unsettled_native_deltas"]
        or ledger["unexplained_native_differences"]
        or not ledger["source_coverage_complete"]
    ):
        raise CampaignBlocked("recovered account boundary is incomplete")
    testnet_recenter.check_opening(ledger["observed_account_balances"], balances)
    inherited = marker["retained_custody"]
    prior = inherited["inventory_lots"]
    new = [lot for grid in ledger["grids"] for lot in grid["inventory_lots"]]
    open_lots = [lot for lot in new if Decimal(lot["inventory"]) != 0]
    if (
        inherited["order_authority"] is not False
        or inherited["outside_new_grids"] is not True
        or len(prior) != 5
        or len(new) != 4
        or len({lot["lot_id"] for lot in prior + new}) != 9
        or len(open_lots) != 2
        or any(
            lot["asset"] != "BTC" or Decimal(lot["inventory"]) != Decimal("0.00022")
            for lot in open_lots
        )
        or any(
            lot["stop_latched"] is not True or lot["paired_order_state"] != "CANCELLED"
            for lot in prior + open_lots
        )
        or any(
            lot["asset"] != "ETH" or lot["paired_order_state"] != "FILLED" or not lot["cycle_id"]
            for lot in new
            if lot not in open_lots
        )
    ):
        raise CampaignBlocked("recovered inventory custody changed")
    return {
        "source_campaign": ledger["campaign_id"],
        "source_checkpoint_id": ledger["source_checkpoint_id"],
        "inherited": inherited,
        "inventory_lots": prior + open_lots,
        "outside_new_grids": True,
        "order_authority": False,
        "trade_cursors": cursors,
    }


def _expiry_boundary(ledger, balances, cursors, marker):
    """Preserve the newly stopped ETH lot and exclude the three closed BTC cycles."""
    if (
        ledger["campaign_id"] != marker["campaign_id"]
        or cursors != {"BTCUSDT": 1141995, "ETHUSDT": 229270}
        or ledger["source_checkpoint_id"]
        != "sha256:d913ea9c6ec16a43d3a435f783f001d256eb350d11afcfb0a25c91edb345bcdf"
    ):
        raise CampaignBlocked("expiry retry trade boundary changed")
    testnet_recenter.check_opening(ledger["observed_account_balances"], balances)
    inherited = marker["retained_custody"]
    prior = inherited["inventory_lots"]
    new = [lot for grid in ledger["grids"] for lot in grid["inventory_lots"]]
    open_lots = [lot for lot in new if Decimal(lot["inventory"]) != 0]
    if (
        inherited["order_authority"] is not False
        or inherited["outside_new_grids"] is not True
        or len(prior) != 4
        or len(new) != 4
        or len({lot["lot_id"] for lot in prior + new}) != 8
        or len(open_lots) != 1
        or open_lots[0]["asset"] != "ETH"
        or Decimal(open_lots[0]["inventory"]) != Decimal("0.0072")
        or any(
            lot["stop_latched"] is not True or lot["paired_order_state"] != "CANCELLED"
            for lot in prior + open_lots
        )
        or any(
            lot["asset"] != "BTC" or lot["paired_order_state"] != "FILLED" or not lot["cycle_id"]
            for lot in new
            if lot not in open_lots
        )
    ):
        raise CampaignBlocked("expiry retry changed retained custody")
    return {
        "source_campaign": ledger["campaign_id"],
        "source_checkpoint_id": ledger["source_checkpoint_id"],
        "inherited": inherited,
        "inventory_lots": prior + open_lots,
        "outside_new_grids": True,
        "order_authority": False,
        "trade_cursors": cursors,
    }


def _cycle_boundary(ledger, balances, cursors, marker):
    """Closed cycles advance the cursors without changing the prior four stopped lots."""
    if (
        not ledger
        or ledger["campaign_id"] != marker["campaign_id"]
        or cursors != {"BTCUSDT": 1138343, "ETHUSDT": 229035}
        or ledger["source_checkpoint_id"]
        != "sha256:4824b244de68d7fa446e5141a041726db78644d977d128b41a8fdf8aab5ea0aa"
    ):
        raise CampaignBlocked("dual cycle retry trade boundary changed")
    testnet_recenter.check_opening(ledger["observed_account_balances"], balances)
    inherited = marker["retained_custody"]
    closed = [lot for grid in ledger["grids"] for lot in grid["inventory_lots"]]
    prior = inherited["inventory_lots"]
    if (
        inherited["order_authority"] is not False
        or inherited["outside_new_grids"] is not True
        or len(prior) != 4
        or len(closed) != 2
        or len({lot["lot_id"] for lot in prior + closed}) != 6
        or any(
            lot["stop_latched"] is not True or lot["paired_order_state"] != "CANCELLED"
            for lot in prior
        )
        or any(
            Decimal(lot["inventory"]) != 0
            or lot["paired_order_state"] != "FILLED"
            or not lot["cycle_id"]
            for lot in closed
        )
    ):
        raise CampaignBlocked("closed cycles changed prior custody")
    return {
        **inherited,
        "trade_cursors": cursors,
        "closed_cycle_campaign": ledger["campaign_id"],
        "closed_cycle_checkpoint": ledger["source_checkpoint_id"],
    }


def _retry_boundary(ledger, balances, cursors, marker):
    """Keep the original custody record and both stopped grids out of fresh allocation."""
    if ledger and ledger["campaign_id"] == "b19535f4e2e44fb89452063d77b262b7":
        return _peer_boundary(ledger, balances, cursors, marker)
    if ledger and ledger["campaign_id"] == "bad004a7da7249ea93e8b105c4490983":
        return _recovered_boundary(ledger, balances, cursors, marker)
    if ledger and ledger["campaign_id"] == "e2e674339f194f3899c2ffedb49ccf42":
        return _expiry_boundary(ledger, balances, cursors, marker)
    if (
        ledger
        and ledger.get("campaign_id") == marker.get("campaign_id")
        and any(g["completed_cycles"] for g in ledger["grids"])
    ):
        return _cycle_boundary(ledger, balances, cursors, marker)
    if (
        not ledger
        or ledger["campaign_id"] != marker["campaign_id"]
        or cursors != {"BTCUSDT": 1135773, "ETHUSDT": 228677}
    ):
        raise CampaignBlocked("dual retry trade boundary changed")
    testnet_recenter.check_opening(ledger["observed_account_balances"], balances)
    inherited = marker["retained_custody"]
    lots = [lot for grid in ledger["grids"] for lot in grid["inventory_lots"]]
    if not lots:
        if (
            ledger["executions"]
            or inherited["order_authority"] is not False
            or inherited["outside_new_grids"] is not True
            or inherited["trade_cursors"] != cursors
            or len(inherited["inventory_lots"]) != 4
            or len({lot["lot_id"] for lot in inherited["inventory_lots"]}) != 4
            or any(
                lot["stop_latched"] is not True or lot["paired_order_state"] != "CANCELLED"
                for lot in inherited["inventory_lots"]
            )
        ):
            raise CampaignBlocked("flat retry changed retained custody")
        return inherited
    all_lots = inherited["inventory_lots"] + lots
    if (
        inherited["order_authority"] is not False
        or inherited["outside_new_grids"] is not True
        or len(lots) != 2
        or len(all_lots) != 4
        or len({lot["lot_id"] for lot in all_lots}) != 4
        or any(
            lot["stop_latched"] is not True or lot["paired_order_state"] != "CANCELLED"
            for lot in all_lots
        )
    ):
        raise CampaignBlocked("prior stopped lots are not segregated")
    return {
        "source_campaign": ledger["campaign_id"],
        "source_checkpoint_id": ledger["source_checkpoint_id"],
        "inherited": inherited,
        "inventory_lots": all_lots,
        "outside_new_grids": True,
        "order_authority": False,
        "trade_cursors": cursors,
    }


def _require_previous_stage(stage: str, authority: Path, *, retry=None, owner=None) -> dict | None:
    prior = _read_json(authority) if authority.is_file() else {}
    if stage == "t07final":
        if not owner:
            raise CampaignBlocked("final campaign requires direct verified custody")
        if retry is not None:
            from gridlab.runtime.testnet_final_retry import verify_flat_retry, verify_retry

            original, failed = (Path(path).resolve() for path in retry)
            if (
                prior.get("stage") != stage
                or prior.get("active") is not False
                or prior.get("qualified") is not False
                or prior.get("readiness_passed") is not False
                or prior.get("duration_seconds") != 10800
                or prior.get("evidence_directory") != str(failed)
                or original != failed.parent / "private-t07auto5-r1-eth-20261216"
                or prior.get("retained_custody") != _read_json(failed / "retained-custody.json")
            ):
                raise CampaignBlocked("final retry lacks closed account custody")
            if failed.name == "private-t07final-dual-20261216-r5":
                from gridlab.runtime.testnet_final_retry import verify_peer_retry

                return verify_peer_retry(failed, prior["campaign_id"], owner)
            if failed.name == "private-t07final-dual-20261216-r4b":
                from gridlab.runtime.testnet_final_retry import verify_recovered_retry

                return verify_recovered_retry(failed, prior["campaign_id"], owner)
            if failed.name == "private-t07final-dual-20261216-r3":
                from gridlab.runtime.testnet_final_retry import verify_expiry_retry

                return verify_expiry_retry(failed, prior["campaign_id"], owner)
            if failed.name == "private-t07final-dual-20261216-r2":
                from gridlab.runtime.testnet_final_retry import verify_cycle_retry

                return verify_cycle_retry(failed, prior["campaign_id"], owner)
            if failed.name != "private-t07final-dual-20261216":
                return verify_flat_retry(failed, prior["campaign_id"], owner)
            return verify_retry(failed, prior["campaign_id"], owner)
    if stage in private_policy.RESTORED_PREVIOUS:
        import sqlite3
        from gridlab.runtime.testnet_exit_closeout import verified_handoff

        if not owner or (retry is not None and stage != "t07auto4"):
            raise CampaignBlocked("restored exit requires its verified account")
        try:
            if retry is not None:
                from gridlab.runtime.testnet_flat_retry import reviewed_retry

                original, failed = retry
                return reviewed_retry(prior, owner, original, failed)
            return verified_handoff(
                authority, prior, owner, expected_stage=private_policy.RESTORED_PREVIOUS[stage]
            )
        except (
            OSError,
            sqlite3.Error,
            KeyError,
            TypeError,
            ValueError,
            ArithmeticError,
            AttributeError,
        ) as exc:
            raise CampaignBlocked("restored exit does not prove flat custody") from exc
    duration = prior.get("duration_seconds")
    if retry is not None:
        if stage in private_policy.SUCCESSORS or stage in ("t07btc", *private_policy.ADAPTIVE):
            raise CampaignBlocked("successor requires the most recent qualified predecessor")
        previous = _PRIVATE_PREVIOUS[stage]
        superseded = stage == "t06" and duration == 21_600
        if (
            not owner
            or prior.get("stage") != stage
            or prior.get("active") is not False
            or prior.get("qualified") is not False
            or prior.get("readiness_passed") is not False
            or (not superseded and duration != _STAGES[stage][1])
            or not prior.get("campaign_id")
        ):
            raise CampaignBlocked("retry requires a closed unsuccessful attempt of the same stage")
        for path, expected, passed in zip(retry, (previous, stage), (True, False), strict=True):
            opening = _read_json(path / "opening.json")
            status = _read_json(path / "status.json")
            if (
                opening.get("account_owner") != owner
                or opening.get("stage") != expected
                or not opening.get("campaign_id")
                or opening["campaign_id"] != status.get("campaign_id")
                or status.get("state") != "STOPPED"
                or status.get("reconciled") is not True
                or status.get("order_authority") is not False
                or status.get("readiness_passed") is not passed
                or (passed and status.get("reason") != "deadline")
                or (not passed and superseded and status.get("reason") != "account_stop")
                or (not passed and status["campaign_id"] != prior["campaign_id"])
            ):
                raise CampaignBlocked("retry requires matching account and terminal evidence")
        report = _read_json(retry[0] / "readiness.json")
        if previous in private_policy.DURATIONS:
            previous_id = _read_json(retry[0] / "status.json")["campaign_id"]
            if private_policy.review(retry[0], previous, previous_id, owner):
                raise CampaignBlocked("retry prerequisite lacks complete private evidence")
            return None
        joint = report["readiness"]["intersection"]
        if (
            report.get("elapsed_seconds") != _STAGES[previous][1]
            or report.get("duration_seconds") != _STAGES[previous][1]
            or report.get("write_failures") != 0
            or joint.get("unknown") != 0
            or joint.get("passes_threshold") is not True
        ):
            raise CampaignBlocked("retry prerequisite lacks full readiness evidence")
        return None
    if (
        prior.get("active") is not False
        or prior.get("stage") != _PRIVATE_PREVIOUS[stage]
        or prior.get("qualified") is not True
        or prior.get("readiness_passed") is not True
        or duration != _STAGES[_PRIVATE_PREVIOUS[stage]][1]
    ):
        raise CampaignBlocked("previous private campaign did not qualify on this account")
    if prior.get("stage") in private_policy.DURATIONS:
        evidence = Path(prior.get("evidence_directory") or ".")
        if (
            not prior.get("campaign_id")
            or not evidence.is_absolute()
            or private_policy.review(
                evidence,
                prior["stage"],
                prior["campaign_id"],
                owner,
            )
        ):
            raise CampaignBlocked("previous private campaign lacks terminal evidence")
        if stage == "t07final":
            from gridlab.runtime.testnet_retained_handoff import verify_retained

            return verify_retained(evidence, prior["campaign_id"], owner)
        if stage in private_policy.ADAPTIVE_PREVIOUS:
            import sqlite3

            try:
                return private_policy.flat_predecessor(
                    evidence, prior["campaign_id"], owner, stage=_PRIVATE_PREVIOUS[stage]
                )
            except (
                OSError,
                sqlite3.Error,
                KeyError,
                TypeError,
                ValueError,
                ArithmeticError,
                AttributeError,
            ) as exc:
                raise CampaignBlocked("latest ETH rehearsal lacks flat reconciliation") from exc
    return None


def _five_grid_predecessor(authority: Path, owner: str):
    """Verify the stopped predecessor without granting its lots to new grids."""
    import hashlib

    if not authority.is_file():
        raise CampaignBlocked("five-grid successor requires a recorded closeout")
    marker = _read_json(authority)
    if marker.get("stage") == "stage-b-followon":
        if not (
            marker.get("active") is False
            and marker.get("qualified") is False
            and marker.get("campaign_id")
            and Path(marker.get("evidence_directory") or ".").is_absolute()
        ):
            raise CampaignBlocked("five-grid retry requires a stopped predecessor")
        source = Path(marker["evidence_directory"])
        status = _read_json(source / "status.json")
        ledger = _read_json(source / "financial-terminal.json")
        custody = _read_json(source / "retained-custody.json")
        if ledger.get("executions"):
            site = status.get("failure_site") or {}
            completed_below_readiness = (
                status.get("reason") == "deadline"
                and status.get("readiness_passed") is False
                and marker.get("readiness_passed") is False
                and marker.get("duration_seconds") == _STAGES["stage-b-followon"][1]
                and isinstance(status.get("terminal_report_manifest"), str)
                and bool(status["terminal_report_manifest"])
            )
            stopped_on_read_deadline = (
                status.get("reason") == "TestnetReadDeadlineExceeded"
                and site.get("module") == "gridlab.runtime.testnet_transport"
                and site.get("function") == "request_safe_get"
                and status.get("readiness_passed") is False
                and marker.get("readiness_passed") is False
                and marker.get("duration_seconds") == _STAGES["stage-b-followon"][1]
                and isinstance(status.get("terminal_report_manifest"), str)
                and bool(status["terminal_report_manifest"])
            )
            stopped_on_checkpoint_mismatch = (
                status.get("reason") == "ValueError"
                and site.get("module") == "gridlab.runtime.testnet_campaign_strategy"
                and site.get("function") == "build_campaign_decision_safety"
                and status.get("readiness_passed") is False
                and marker.get("readiness_passed") is False
                and marker.get("duration_seconds") == _STAGES["stage-b-followon"][1]
                and isinstance(status.get("terminal_report_manifest"), str)
                and bool(status["terminal_report_manifest"])
            )
            stopped_on_collapsed_bounds = (
                status.get("reason") == "ValueError"
                and site.get("module") == "gridlab.canonical.initial_epoch"
                and site.get("function") == "_derive_bounds"
                and status.get("readiness_passed") is False
                and marker.get("readiness_passed") is False
                and marker.get("duration_seconds") == _STAGES["stage-b-followon"][1]
                and isinstance(status.get("terminal_report_manifest"), str)
                and bool(status["terminal_report_manifest"])
                and not any(
                    ledger[key]
                    for key in (
                        "conflict_execution_ids",
                        "quarantined_command_ids",
                        "unresolved_execution_ids",
                    )
                )
            )
            if not (
                status.get("campaign_id") == ledger.get("campaign_id") == marker["campaign_id"]
                and status.get("state") == "STOPPED"
                and (
                    (
                        status.get("reason") == "ValueError"
                        and site.get("module") == "gridlab.runtime.testnet_auto_epoch"
                        and site.get("function") == "advance"
                    )
                    or (
                        status.get("reason") == "CampaignBlocked"
                        and status.get("detail")
                        == "follow-on order was rejected or lacks a proven venue acknowledgment"
                    )
                    or completed_below_readiness
                    or stopped_on_read_deadline
                    or stopped_on_checkpoint_mismatch
                    or stopped_on_collapsed_bounds
                )
                and status.get("reconciled") is True
                and status.get("order_authority") is False
                and status.get("retained_custody") == marker.get("retained_custody") == custody
                and custody.get("order_authority") is False
                and custody["inherited"].get("outside_new_grids") is True
                and _read_json(source / "opening.json").get("account_owner") == owner
                and ledger.get("source_coverage_complete") is True
                and not ledger.get("unexplained_native_differences")
                and not ledger.get("unsettled_native_deltas")
                and ledger["account_stop_state"]["status"] == "STOPPED"
                and all(
                    o["state"] in ("CANCELLED", "FILLED")
                    or (
                        o["state"] == "ACTIVE"
                        and o.get("dispatch_state") == "REJECTED"
                        and o.get("venue_order_id") is None
                    )
                    or (
                        (
                            completed_below_readiness
                            or stopped_on_read_deadline
                            or stopped_on_checkpoint_mismatch
                        )
                        and g["symbol"] == "BTCUSDT"
                        and o["state"] == "ACTIVE"
                        and (
                            o.get("side") == "SELL"
                            or (completed_below_readiness and o.get("side") == "BUY")
                        )
                        and o.get("execution_state") == "INTERNAL_OBLIGATION"
                        and all(
                            key in o and o[key] is None
                            for key in (
                                "command_id",
                                "client_order_id",
                                "venue_order_id",
                                "dispatch_state",
                            )
                        )
                    )
                    for g in ledger["grids"]
                    for o in g["orders"]
                )
            ):
                raise CampaignBlocked("five-grid filled retry lacks terminal custody")
            from gridlab.runtime.testnet_followon_custody import retain_stopped_campaign

            internal_buys = [
                order
                for grid in ledger["grids"]
                for order in grid["orders"]
                if grid["symbol"] == "BTCUSDT"
                and order["state"] == "ACTIVE"
                and order.get("side") == "BUY"
                and order.get("execution_state") == "INTERNAL_OBLIGATION"
            ]
            return retain_stopped_campaign(
                source,
                ledger,
                custody,
                allow_internal_btc_sell=(
                    (completed_below_readiness and not internal_buys)
                    or stopped_on_read_deadline
                    or stopped_on_checkpoint_mismatch
                ),
                **({"allow_internal_btc_buy": True} if internal_buys else {}),
            )
        if not (
            status.get("campaign_id") == ledger.get("campaign_id") == marker["campaign_id"]
            and status.get("state") == "STOPPED"
            and (
                status.get("reason") == "GridPlacementHeld"
                or (
                    status.get("reason") == "ValueError"
                    and (status.get("failure_site") or {}).get("module")
                    == "gridlab.runtime.testnet_epoch_facts"
                    and (status.get("failure_site") or {}).get("function") == "evaluate"
                )
                or (
                    status.get("reason") == "CampaignBlocked"
                    and status.get("detail") == "shared authenticated evidence is stale at dispatch"
                )
                or (
                    status.get("reason") == "deadline"
                    and status.get("readiness_passed") is False
                    and marker.get("readiness_passed") is False
                    and marker.get("duration_seconds") == _STAGES["stage-b-followon"][1]
                    and isinstance(status.get("terminal_report_manifest"), str)
                    and bool(status["terminal_report_manifest"])
                )
            )
            and status.get("reconciled") is True
            and status.get("order_authority") is False
            and status.get("retained_custody") == marker.get("retained_custody") == custody
            and custody.get("order_authority") is False
            and custody["inherited"].get("outside_new_grids") is True
            and _read_json(source / "opening.json").get("account_owner") == owner
            and ledger.get("source_coverage_complete") is True
            and not ledger.get("executions")
            and not ledger.get("unexplained_native_differences")
            and not ledger.get("unsettled_native_deltas")
            and ledger["account_stop_state"]["status"] == "STOPPED"
            and all(
                order["state"] == "CANCELLED"
                for grid in ledger["grids"]
                for order in grid["orders"]
            )
            and {k: Decimal(v) for k, v in ledger["observed_account_balances"].items()}
            == {k: Decimal(v) for k, v in custody["balances"].items()}
        ):
            raise CampaignBlocked("five-grid retry requires unchanged reconciled custody")
        return custody
    if not (
        marker.get("stage") == "t07final"
        and marker.get("active") is False
        and marker.get("qualified") is True
        and marker.get("readiness_passed") is True
        and marker.get("duration_seconds") == _STAGES["t07final"][1]
        and marker.get("campaign_id")
        and Path(marker.get("evidence_directory") or ".").is_absolute()
    ):
        raise CampaignBlocked("five-grid predecessor is not a qualified stopped campaign")
    source = Path(marker["evidence_directory"])
    if private_policy.review(source, "t07final", marker["campaign_id"], owner):
        raise CampaignBlocked("five-grid predecessor lacks qualified evidence")
    opening = _read_json(source / "opening.json")
    status = _read_json(source / "status.json")
    ledger_path = source / "financial-terminal.json"
    ledger = _read_json(ledger_path)
    retained = _read_json(source / "retained-custody.json")
    if not (
        opening.get("account_owner") == owner
        and opening.get("stage") == "t07final"
        and opening.get("campaign_id")
        == status.get("campaign_id")
        == ledger.get("campaign_id")
        == marker["campaign_id"]
        and opening.get("generation_id")
        == status.get("generation_id")
        == ledger.get("generation_id")
        and status.get("state") == "STOPPED"
        and status.get("reconciled") is True
        and status.get("order_authority") is False
        and status.get("retained_custody") == marker.get("retained_custody") == retained
        and retained.get("outside_new_grids") is True
        and retained.get("order_authority") is False
        and ledger.get("source_coverage_complete") is True
        and not ledger.get("unexplained_native_differences")
        and not ledger.get("unsettled_native_deltas")
        and ledger["account_stop_state"]["status"] == "STOPPED"
    ):
        raise CampaignBlocked("five-grid predecessor custody is inconsistent")
    cursors = dict(opening["opening_trade_cursors"])
    for execution in ledger["executions"]:
        symbol = execution["symbol"]
        trade = int(execution["trade_id"])
        cursors[symbol] = max(cursors.get(symbol) or 0, trade)
    return dict(
        campaign_id=marker["campaign_id"],
        checkpoint=ledger["source_checkpoint_id"],
        terminal_sha256=hashlib.sha256(ledger_path.read_bytes()).hexdigest(),
        balances=ledger["observed_account_balances"],
        cursors=cursors,
        inherited=retained,
        terminal_grids=[
            {
                key: grid[key]
                for key in (
                    "grid_id",
                    "symbol",
                    "allocation_id",
                    "projection_fingerprint",
                    "inventory_lots",
                )
            }
            for grid in ledger["grids"]
        ],
        order_authority=False,
    )


def _state_from_receipt(evidence, runner: TestnetCampaignRunner):
    return decode_testnet_account_state(
        evidence.body,
        account_scope_id=runner.account_scope_id,
        generation_id=runner.generation_id,
        received_at=evidence.received_at,
        source_payload=evidence.raw_payload,
        source_channel="binance-testnet-rest-account-snapshot",
    )


def _resolve_manifest(template: TestnetAccountManifest, receipt) -> TestnetAccountManifest:
    snapshot = decode_testnet_account_state(
        receipt.body,
        account_scope_id=testnet_account_scope_id(template),
        generation_id="unassigned",
        received_at=receipt.received_at,
        source_payload=receipt.raw_payload,
        source_channel="binance-testnet-rest-account-snapshot",
    )
    if any(item.locked.decimal for item in snapshot.balances):
        raise CampaignBlocked("the account has locked holdings before a fresh campaign")
    quote = next(
        (item.free.decimal for item in snapshot.balances if item.asset == "USDT"), Decimal(0)
    )
    allocated = sum((grid.allocated_quote.decimal for grid in template.grids), Decimal(0))
    outside = quote - allocated
    if outside < template.unallocated_quote.decimal:
        raise CampaignBlocked(
            "authenticated free quote asset cannot fund new grids and preserve protected holdings"
        )
    return replace(
        template,
        total_quote=ExactDecimal.parse(format(quote, "f"), kind=template.total_quote.kind),
        unallocated_quote=ExactDecimal.parse(
            format(outside, "f"), kind=template.unallocated_quote.kind
        ),
    )


def _protect_stage_a_holdings(
    manifest: TestnetAccountManifest, authority: Path
) -> TestnetAccountManifest:
    if not authority.is_file():
        raise CampaignBlocked("Stage B requires recorded successful Stage A on this account")
    prior = _read_json(authority)
    if (
        prior.get("active") is not False
        or prior.get("stage") != "stage-a"
        or prior.get("qualified") is not True
    ):
        raise CampaignBlocked(
            "Stage A did not establish a clean executable closeout on this account"
        )
    if prior.get("readiness_passed") is not True:
        raise CampaignBlocked("Stage A lacks measured readiness qualification on this account")
    protected = max(manifest.unallocated_quote.decimal, Decimal(prior["minimum_unallocated_quote"]))
    remaining = ExactDecimal.parse(format(protected, "f"), kind=manifest.unallocated_quote.kind)
    total = sum((grid.allocated_quote.decimal for grid in manifest.grids), protected)
    return replace(
        manifest,
        unallocated_quote=remaining,
        total_quote=ExactDecimal.parse(format(total, "f"), kind=manifest.total_quote.kind),
    )


class _ReadInterrupted(Exception):
    """The loop revoked authority while waiting for a read-only request."""


class _ActiveReads:
    """Single reads or one bounded two-symbol GET pair. Only the owner processes evidence."""

    def __init__(self, rest, service, monotonic):
        self.rest = rest
        self.service = service
        self.monotonic = monotonic
        self.samples = []
        self.attempts = []
        self.outstanding = None
        self.prefetched = {}
        self.pair_tasks = ()

    def prepare_pair(self, cursors):
        """One private reconciliation only. Preserve order lookup before trade history and account last."""
        if len(cursors) != 2 or self.attempts:
            raise CampaignBlocked("dual overlap requires a fresh two-symbol read batch")
        results = {}
        for operation in ("open_orders", "my_trades"):
            self.service()
            pending = []
            started = self.monotonic()
            try:
                for symbol, cursor in sorted(cursors.items()):
                    kwargs = {"symbol": symbol}
                    if operation == "my_trades":
                        kwargs.update(order_id=None, from_id=cursor, limit=1000)
                    attempt = dict(
                        operation=operation,
                        symbol=symbol,
                        scheduled_utc_ns=time.time_ns(),
                        outcome="failed",
                    )
                    self.attempts.append(attempt)
                    task, events, timings = self._start_read(getattr(self.rest, operation), kwargs)
                    pending.append((task, events, timings, attempt, kwargs))
                    self.pair_tasks = tuple(item[0] for item in pending)
                tasks = [item[0] for item in pending]
                while wait(tasks, timeout=_POLL_SECONDS).not_done:
                    self.service()
                for task, _, _, attempt, kwargs in pending:
                    receipt, _, _ = task.result()
                    attempt.update(
                        outcome="received", received_at=receipt.received_at.identity_payload()
                    )
                    self.samples.append(attempt)
                    results[(operation, tuple(sorted(kwargs.items())))] = receipt
                self.service()
            except _ReadInterrupted as exc:
                for _, _, _, attempt, _ in pending:
                    attempt["outcome"] = str(exc)
                raise
            finally:
                # Never let a superseded batch overlap another request or a cancellation.
                if wait(self.pair_tasks, timeout=8).not_done:
                    raise CampaignBlocked("interrupted dual reads did not drain")
                for _, events, timings, attempt, _ in pending:
                    attempt.update(
                        timings,
                        transport=list(events),
                        owner_elapsed_ms=round((self.monotonic() - started) * 1000, 3),
                    )
        self.prefetched = results

    def prepare_five(self, cursors):
        """Prefetch bounded pairs for a five-symbol overlap, retaining owner checks."""
        if len(cursors) != 5 or self.attempts:
            raise CampaignBlocked("five-symbol overlap requires a fresh read batch")
        symbols = sorted(cursors)
        results = {}
        for offset in (0, 2):
            batch = {symbol: cursors[symbol] for symbol in symbols[offset : offset + 2]}
            reads = _ActiveReads(self.rest, self.service, self.monotonic)
            try:
                reads.prepare_pair(batch)
            finally:
                self.attempts.extend(reads.attempts)
                self.samples.extend(reads.samples)
            results.update(reads.prefetched)
        self.prefetched = results

    def drained(self, timeout: float) -> bool:
        tasks = self.pair_tasks + ((self.outstanding,) if self.outstanding is not None else ())
        return not wait(tasks, timeout=timeout).not_done

    def _read(self, method, **kwargs):
        self.service()
        key = (method.__name__, tuple(sorted(kwargs.items())))
        if key in self.prefetched:
            return self.prefetched.pop(key)
        start = self.monotonic()
        attempt = {
            "operation": method.__name__,
            "symbol": kwargs.get("symbol"),
            "scheduled_utc_ns": time.time_ns(),
            "outcome": "failed",
        }
        self.attempts.append(attempt)
        try:
            return self._wait_for_read(method, kwargs, attempt)
        except _ReadInterrupted as exc:
            attempt["outcome"] = str(exc)
            raise
        finally:
            attempt["owner_elapsed_ms"] = round((self.monotonic() - start) * 1000, 3)

    def _start_read(self, method, kwargs):
        from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi

        events = []
        if isinstance(self.rest, BinanceSpotTestnetRestApi):

            def observe(event):
                events.append(
                    {
                        key: event.get(key)
                        for key in (
                            "attempt",
                            "started_monotonic",
                            "finished_monotonic",
                            "duration_seconds",
                            "status_code",
                            "used_weight",
                            "outcome",
                            "backoff_seconds",
                        )
                    }
                )

            method = getattr(self.rest.observing_reads(observe), method.__name__)

        timings: dict[str, int] = {}

        def invoke():
            # Only copy timing data back to the owner. Never record signed arguments.
            invoked = time.time_ns()
            try:
                return method(**kwargs), invoked, time.time_ns()
            finally:
                timings.update(invoked_utc_ns=invoked, returned_utc_ns=time.time_ns())

        return _start_testnet_read_task(invoke), events, timings

    def _wait_for_read(self, method, kwargs, attempt):
        task, events, timings = self._start_read(method, kwargs)
        self.outstanding = task
        try:
            while not wait((task,), timeout=_POLL_SECONDS).done:
                self.service()
        except _ReadInterrupted as exc:
            if str(exc) == "superseded":
                # Do not start another signed read while this request is outstanding.
                while not wait((task,), timeout=_POLL_SECONDS).done:
                    self.service(check_superseded=False)
                if task.exception() is None:
                    receipt, invoked, returned = task.result()
                    attempt.update(
                        invoked_utc_ns=invoked,
                        returned_utc_ns=returned,
                        received_at=receipt.received_at.identity_payload(),
                    )
                else:
                    attempt["failure"] = type(task.exception()).__name__
                    task.result()
            raise
        finally:
            # Never attach the worker's mutable list to durable owner evidence.
            # An interrupted in-flight attempt has no confirmed final weight.
            done = task.done()
            attempt["transport"] = list(events) if done else None
            if done and task.exception() is not None:
                attempt.update(timings)
        receipt, invoked, returned = task.result()
        attempt.update(
            invoked_utc_ns=invoked,
            returned_utc_ns=returned,
            received_at=receipt.received_at.identity_payload(),
        )
        self.service()
        attempt["outcome"] = "received"
        self.samples.append(attempt)
        return receipt

    def open_orders(self, **kwargs):
        return self._read(self.rest.open_orders, **kwargs)

    def my_trades(self, **kwargs):
        return self._read(self.rest.my_trades, **kwargs)

    def account(self):
        if self.prefetched:
            raise CampaignBlocked("paired symbol evidence was not fully consumed")
        return self._read(self.rest.account)


def _overlap(
    io,
    runner: TestnetCampaignRunner,
    opening_cursors,
    on_symbol_complete=None,
    reads=None,
    on_settled=None,
):
    overlap = collect_rest_campaign_overlap(
        reads or io.rest,
        symbol_cursors=opening_cursors,
        on_symbol_complete=on_symbol_complete,
        account_scope_id=runner.account_scope_id,
        generation_id=runner.generation_id,
    )
    # The complete overlapping REST page is checked upstream. Opening trades
    # are kept outside the new ledger, even when their assets are retained.
    symbols = tuple(
        replace(
            item,
            executions=tuple(
                trade
                for trade in item.executions
                if opening_cursors[item.symbol] is None
                or trade.trade_id > opening_cursors[item.symbol]
            ),
        )
        for item in overlap.symbols
    )
    return runner.reconcile_overlap(
        replace(overlap, symbols=symbols), cutoff=io.clock(), on_settled=on_settled
    )


def _observe_opening(io, manifest: TestnetAccountManifest, generation_id: str):
    if io.rest.open_orders().body != []:
        raise CampaignBlocked("the authenticated account has pre-existing open orders")
    overlap = collect_rest_campaign_overlap(
        io.rest,
        symbol_cursors={profile.symbol: None for profile in manifest.grids},
        account_scope_id=testnet_account_scope_id(manifest),
        generation_id=generation_id,
    )
    if not overlap.complete or any(item.open_orders for item in overlap.symbols):
        raise CampaignBlocked(
            "opening account history does not establish a complete unowned boundary"
        )
    if io.rest.open_orders().body != []:
        raise CampaignBlocked("the account changed while collecting the opening boundary")
    cursors = {
        item.symbol: max((trade.trade_id for trade in item.executions), default=None)
        for item in overlap.symbols
    }
    return overlap.account_evidence, cursors


def _verify_predecessor_cursors(io, manifest, generation_id, owner, custody, cursors):
    observed = dict(cursors)
    historical_symbols = set(custody["cursors"]) - set(observed)
    if historical_symbols:
        history = collect_rest_campaign_overlap(
            io.rest,
            symbol_cursors={symbol: None for symbol in sorted(historical_symbols)},
            account_scope_id=testnet_account_scope_id(manifest),
            generation_id=generation_id,
        )
        if (
            not history.complete
            or {item.symbol for item in history.symbols} != historical_symbols
            or len(history.symbols) != len(historical_symbols)
            or any(item.open_orders for item in history.symbols)
        ):
            raise CampaignBlocked("historical symbol custody is incomplete")
        if _account_owner(history.account_evidence) != owner:
            raise CampaignBlocked("authenticated account changed during custody history")
        testnet_recenter.check_opening(
            custody["balances"], history.account_evidence.body["balances"]
        )
        if io.rest.open_orders().body != []:
            raise CampaignBlocked("the account changed while collecting custody history")
        for item in history.symbols:
            observed[item.symbol] = max((trade.trade_id for trade in item.executions), default=None)
    if any(observed.get(symbol) != trade for symbol, trade in custody["cursors"].items()):
        raise CampaignBlocked("five-grid predecessor trade history changed")


def _order_results(placements, runner: TestnetCampaignRunner) -> list[dict[str, object]]:
    records = []
    for placement in placements:
        command = placement.admission.command if placement.admission else None
        owner = runner.settlement.order_owner(command.command_id) if command else None
        records.append(
            {
                "grid_id": owner.grid_id if owner else None,
                "symbol": owner.symbol if owner else None,
                "command_id": command.command_id if command else None,
                "client_order_id": owner.client_order_id if owner else None,
                "venue_order_id": owner.venue_order_id if owner else None,
                "side": command.side if command else None,
                "role": command.exact_order_intent.role
                if command and command.exact_order_intent
                else None,
                "price": format(command.price.decimal, "f") if command and command.price else None,
                "base_quantity": format(command.quantity.decimal, "f") if command else None,
                "status": placement.dispatch.state.value if placement.dispatch else "REFUSED",
                "reason": (
                    placement.admission.reason if placement.admission else placement.refusal_reason
                )
                or (placement.dispatch.reason if placement.dispatch else None),
            }
        )
    return records


def _market_ready(market) -> bool:
    return (
        market.candles is not None
        and market.best_bid_offer is not None
        and market.refusal_reason is None
    )


def _maker_would_cross(side: str, price: Decimal, quote) -> bool:
    return (side == "BUY" and price >= Decimal(quote.ask_price)) or (
        side == "SELL" and price <= Decimal(quote.bid_price)
    )


def _verified_fee_policy(account, *, private=False):
    baseline = (
        default_testnet_bootstrap_policy(("0.004", "0.006", "0.006", "0.001"))
        if private
        else default_testnet_bootstrap_policy()
    )
    rates = account.body.get("commissionRates")
    if not isinstance(rates, Mapping):
        raise CampaignBlocked("signed account response did not include exact commission rates")
    try:
        maker, taker, buyer, seller = (
            ExactDecimal.parse(rates[name], kind=baseline.maker_fee.kind).decimal
            for name in ("maker", "taker", "buyer", "seller")
        )
    except (InvalidOperation, KeyError, TypeError, ValueError) as exc:
        raise CampaignBlocked(
            "signed account commission rates require four exact decimal strings"
        ) from exc
    maximum_side_rate = max(buyer, seller)
    if min(maker, taker, buyer, seller) < 0 or max(maker, taker) + maximum_side_rate >= 1:
        raise CampaignBlocked("signed account commission rates are invalid")
    if private and max(maker, taker, buyer, seller) == 0:
        baseline = default_testnet_bootstrap_policy(("0.001", "0.0015", "0.0015", "0.00025"))
    return replace(
        baseline,
        maker_fee=ExactDecimal.parse(
            format(maker + maximum_side_rate, "f"), kind=baseline.maker_fee.kind
        ),
        taker_fee=ExactDecimal.parse(
            format(taker + maximum_side_rate, "f"), kind=baseline.taker_fee.kind
        ),
    )


@contextmanager
def _watch_campaign(
    application, monitor: TestnetObservationMonitor, deadline: float, expires_at: DomainTime
):
    import sys
    from threading import get_ident

    finished = Event()
    owner = get_ident()
    slow: deque[dict[str, object]] = deque(maxlen=32)

    def watch() -> None:
        failures = 0
        consecutive = 0
        while not finished.is_set():
            try:
                if _stop_for_capture_failure(application):
                    return
                if application.monotonic() >= deadline:
                    application.runner.admission.request_stop(grid_id=None, requested_at=expires_at)
                    return
                origin = application._sample_origin
                age = application.monotonic() - origin
                if math.isfinite(age) and age >= 0.8:
                    # Code locations only. Do not retain frame references, locals,
                    # request arguments, exception text or credential material.
                    frame = sys._current_frames().get(owner)
                    sites: list[tuple[str, str, int]] = []
                    while frame is not None and len(sites) < 4:
                        module = frame.f_globals.get("__name__", "")
                        if isinstance(module, str) and module.startswith("gridlab."):
                            sites.append((module, frame.f_code.co_name, frame.f_lineno))
                        frame = frame.f_back
                    del frame
                    slow.append(
                        {
                            "last_sample_monotonic": origin,
                            "age_ms": round(age * 1000),
                            "sites": sites,
                        }
                    )
                monitor.heartbeat()
                current = monitor.snapshot()["write_failures"]
                if type(current) is not int:
                    raise CampaignBlocked("invalid monitor failure count")
                consecutive = consecutive + 1 if current > failures else 0
                failures = current
                if consecutive >= 3:
                    application.runner.admission.request_stop(
                        grid_id=None, requested_at=application.io.clock()
                    )
                    return
            except Exception:
                application.runner.admission.request_stop(
                    grid_id=None, requested_at=application.io.clock()
                )
                return
            finished.wait(0.25)

    watchdog = Thread(target=watch, name="testnet-campaign-watchdog", daemon=True)
    watchdog.start()
    try:
        yield
    finally:
        finished.set()
        watchdog.join(timeout=3)
        application.status["slow_sample_sites"] = list(slow)


def _stop_for_capture_failure(application) -> bool:
    capture = getattr(application, "campaign_capture", None)
    if not getattr(application, "_capture_fault", False) and (
        capture is None or not capture.failed.is_set()
    ):
        return False
    application._capture_fault = True
    application.runner.admission.request_stop(grid_id=None, requested_at=application.io.clock())
    return True


def _record_capture(application, operation, *args, **kwargs) -> None:
    """Capture is observational. A recorder error must latch STOP without
    interrupting authenticated settlement or reconciliation.
    """
    try:
        operation(*args, **kwargs)
    except Exception:
        application._capture_fault = True
    finally:
        _stop_for_capture_failure(application)


class _CampaignEvents:
    """One bounded FIFO for observation records. Financial events remain synchronous."""

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor

        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="testnet-log")
        self.pending: deque[Future[None]] = deque()

    def _drain(self):
        if self.pending and wait(tuple(self.pending), timeout=3).not_done:
            raise OSError("campaign telemetry flush deadline")
        while self.pending:
            self.pending.popleft().result()

    def __call__(self, path, name, **fields):
        from copy import deepcopy
        from gridlab.runtime.testnet_observation import _utc_now

        while self.pending and self.pending[0].done():
            self.pending.popleft().result()
        if name not in ("readiness_sample", "account_read_batch", "epoch_timing_observation"):
            self._drain()
            return _append_event(path, name, **fields)
        if len(self.pending) >= 32:
            raise OSError("campaign telemetry backlog")
        fields.setdefault("recorded_at", _utc_now().identity_payload())
        self.pending.append(self.worker.submit(_append_event, path, name, **deepcopy(fields)))

    def close(self):
        try:
            self._drain()
        finally:
            self.worker.shutdown(wait=False)


def _display_status(directory):
    """Control state wins, including while a previous display write is draining."""
    path = directory / "status.json"
    control = _read_json(path)
    display = directory / "active-display.json"
    if control.get("state") != "ACTIVE" or not display.is_file():
        return control
    snapshot = _read_json(display)
    control = _read_json(path)
    if (
        control.get("state") == "ACTIVE"
        and snapshot.get("state") == "ACTIVE"
        and all(control[key] == snapshot[key] for key in ("campaign_id", "generation_id"))
    ):
        return snapshot | {"order_authority": control["order_authority"]}
    return control


class _ActiveStatus:
    """Keep one periodic display write in flight. All control updates stay synchronous."""

    def __init__(self, path):
        from concurrent.futures import ThreadPoolExecutor

        self.path = path.with_name("active-display.json")
        self.submitted = 0.0
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="testnet-display")
        self.pending = None

    def __enter__(self):
        return self

    def offer(self, status):
        from copy import deepcopy

        if self.pending is not None:
            if not self.pending.done():
                if time.monotonic() - self.submitted > 5:
                    raise OSError("active display stalled")
                return
            self.pending.result()
        self.submitted = time.monotonic()
        self.pending = self.worker.submit(
            _write_json, self.path, deepcopy(status) | {"order_authority": False}
        )

    def __exit__(self, *exc):
        # A late display result cannot write the control file or delay cancellation.
        # Drain the single queued snapshot within the same bounded wait as an
        # in-flight write. Cancelling it here would fabricate a writer failure.
        self.worker.shutdown(wait=False)
        if self.pending is not None:
            self.pending.result(timeout=0.25)


class CampaignApplication:
    """Single campaign writer with independent venue input and local controls."""

    def __init__(
        self,
        path: Path,
        campaign_id: str,
        source_revision: str,
        io,
        runner: TestnetCampaignRunner,
        opening_cursors: Mapping[str, int | None],
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.path = path
        self.database = path / "campaign.sqlite3"
        self._event = _append_event
        self._control_reader = None
        self.campaign_id = campaign_id
        self.source_revision = source_revision
        self.io = io
        self.runner = runner
        self.opening_cursors = opening_cursors
        self.monotonic = monotonic
        self.sleep = sleep
        self.observations = SQLiteTestnetObservationStore(
            self.database,
            account_scope_id=runner.account_scope_id,
            generation_id=runner.generation_id,
        )
        self.orders: list[dict[str, object]] = []
        self.pending_reactions: dict[str, str] = {}
        self.fill_reactions: dict[str, dict[str, object]] = {}
        self.account_timings: dict[str, object] = {}
        self.read_counts = Counter(
            batches=0,
            scheduled=0,
            received=0,
            superseded=0,
            transport_attempts=0,
            unfinished=0,
            invoked=0,
            returned=0,
            weight_samples=0,
        )
        self.follow_on_counts = Counter(evaluations=0, admitted=0, refused=0)
        self.periodic_work: dict[str, dict[str, float]] = {}
        self._maintenance_window: tuple[Any, float, DomainTime] | None = None
        self._maintenance_task: Future[Any] | None = None
        self.active_reads: _ActiveReads | None = None
        self.reaction_not_before: dict[str, float] = {}
        self.last_account: TestnetRestEvidence | None = None
        self.last_checkpoint: TestnetCampaignCheckpoint | None = None
        self.account_recheck_requested = False
        self.pending_private_overlap: str | None = None
        self.control_observed_at = io.clock()
        self.loss_by_grid: dict[str, Any] = {}
        self.market_sequences: dict[str, tuple[str, int]] = {}
        self._timing_observations: dict[str, tuple[tuple[object, ...], DomainTime]] = {}
        self.market_decisions: dict[str, dict[str, object]] = {}
        self.pinned_rules: dict[str, TestnetSymbolVenueRules] = {}
        self.current_rules: dict[str, TestnetSymbolVenueRules] = {}
        self.rule_retry_at: dict[str, float] = {}
        self.monitor: TestnetObservationMonitor | None = None
        self.private_identity: tuple[str, str, str]
        self.start_observation: tuple[float, tuple[Any, Any, Any]] | None = None
        self.authorized_fee_policy = None
        self.private_geometry = False
        self.adaptive = False
        self.epoch_budget: AccountEpochBudget | None = None
        self.latest_routes = None
        self._sample_origin = -float("inf")
        self.append_latencies_ms: deque[float] = deque(maxlen=256)
        self.latest_backup: dict[str, object] | None = None
        self.status: dict[str, object] = {
            "schema_version": "testnet-executable-campaign-status/v1",
            "pid": os.getpid(),
            "campaign_id": campaign_id,
            "generation_id": runner.generation_id,
            "manifest_id": runner.manifest.manifest_id,
            "source_revision": source_revision,
            "profiles": [grid.to_payload() for grid in runner.manifest.grids],
            "order_authority": False,
        }

    def publish(self, state: str, **fields: object) -> None:
        self.status.update(state=state, fill_reactions=self.fill_reactions, **fields)
        _write_json(self.path / "status.json", self.status)

    def durable_orders(self) -> list[dict[str, object]]:
        keyed = {item["command_id"]: item for item in self.orders if item["command_id"]}
        for owner in self.runner.admission.order_owners():
            fact = self.runner.dispatch_journal.fact(owner.command_id)
            if fact is None:
                continue
            row = keyed.get(owner.command_id)
            if row is None:
                command = self.runner.admission.recorded_order_intent(owner.command_id)
                intent = command.exact_order_intent
                row = {
                    "side": command.side,
                    "role": intent.role if intent else None,
                    "price": format(command.price.decimal, "f") if command.price else None,
                    "base_quantity": format(command.quantity.decimal, "f"),
                }
                self.orders.append(row)
            row.update(
                grid_id=owner.grid_id,
                symbol=owner.symbol,
                command_id=owner.command_id,
                client_order_id=owner.client_order_id,
                venue_order_id=owner.venue_order_id,
                status=fact.state.value,
                reason=fact.reason,
            )
        return self.orders

    def reconcile(self, *, on_symbol_complete=None, reads=None):
        def sample_progress(receipt):
            # Only observe between committed transactions. Never drain new events
            # inside a fixed overlap or publish readiness for an unfinished check.
            if self.monotonic() - self._sample_origin >= _READINESS_PERIOD_SECONDS:
                self.sample_readiness("account_overlap_in_progress")
                self._settlement_hold_sampled = True

        result = _overlap(
            self.io,
            self.runner,
            self.opening_cursors,
            on_symbol_complete,
            reads,
            on_settled=sample_progress if on_symbol_complete is not None else None,
        )
        self.observe(result.overlap.account_evidence)
        self.last_checkpoint = result.checkpoint
        self.account_recheck_requested = False
        if self.pending_private_overlap and result.checkpoint.ready_for_admission:
            self.io.acknowledge_private_overlap(self.pending_private_overlap)
            self.pending_private_overlap = None
        for receipt in result.receipts:
            if receipt.status == "APPLIED" and receipt.command_id:
                self.schedule_reaction(receipt)
        return result

    def schedule_reaction(self, receipt, *, dequeued_at=None, execution=None):
        observed = self.io.clock()
        queue_ms = None
        if dequeued_at is not None and execution is not None:
            queue_ms = (dequeued_at.value - execution.received_time.value).total_seconds() * 1000
        self.pending_reactions[receipt.execution_identity] = receipt.command_id
        self.record_reaction(
            receipt.execution_identity,
            "PENDING",
            source_command_id=receipt.command_id,
            settlement_source="private_stream" if dequeued_at is not None else "rest_overlap",
            dequeued_at=dequeued_at.identity_payload() if dequeued_at is not None else None,
            receipt_to_dequeue_ms=queue_ms,
            settlement_observed_at=observed.identity_payload(),
            sqlite_commit_at=None,
            wire_sent_at=None,
            scheduled_at=self.io.clock().identity_payload(),
        )

    def observe(self, account) -> None:
        count = self.observations.stats().observation_count
        started = time.perf_counter()
        _persist_account(self.observations, self.campaign_id, count + 1, account)
        self.append_latencies_ms.append((time.perf_counter() - started) * 1000)
        self.last_account = account
        capture = getattr(self, "campaign_capture", None)
        if capture is not None:
            from gridlab.runtime.testnet_campaign_ingress import TestnetPrivateObservation

            _record_capture(self, capture.record_private, TestnetPrivateObservation(
                received_at=account.received_at,
                account_state=_state_from_receipt(account, self.runner),
            ))
            _stop_for_capture_failure(self)

    def telemetry(self) -> dict[str, object]:
        latencies = sorted(self.append_latencies_ms)
        stats = self.observations.stats()
        return {
            **_disk_telemetry(self.path, database_name=self.database.name),
            **_process_telemetry(),
            "account_receipts": stats.observation_count,
            "account_poll": self.account_timings,
            "active_reads": dict(self.read_counts),
            "follow_on_decisions": dict(self.follow_on_counts),
            "periodic_work": {key: dict(row) for key, row in self.periodic_work.items()},
            "market_feeds": {
                key: getattr(grid, "market_feed_diagnostic", None)
                for key, grid in self.io.grids.items()
            },
            "distinct_balance_bodies": stats.distinct_balance_body_count,
            "recent_append_samples": len(latencies),
            "recent_append_p95_ms": round(latencies[math.ceil(0.95 * len(latencies)) - 1], 3)
            if latencies
            else None,
            "latest_backup": self.latest_backup,
        }

    def _maintenance_read(self, operation, *args, service_frames=True, snapshot=False, **kwargs):
        """One I/O task at a time. Cancellation and settlement stay on the owner."""
        if self._maintenance_window is None:
            return operation(*args, **kwargs)
        routes, deadline, expires = self._maintenance_window

        def work():
            if not snapshot:
                return operation(*args, **kwargs)
            from gridlab.runtime.testnet_campaign_snapshot import maintenance_source

            with maintenance_source(args[0]) as source:
                return operation(source, *args[1:], **kwargs)

        task = _start_testnet_read_task(work)
        self._maintenance_task = task
        serviced = set()
        limit = time.monotonic() + 30
        consumed = False
        try:
            while not wait((task,), timeout=_POLL_SECONDS).done:
                now = self.io.clock()
                if self.monotonic() >= deadline or now.value >= expires.value:
                    self.runner.stop(grid_id=None, routes=routes, at=now)
                    raise _ReadInterrupted("deadline")
                for grid_id in self.io.grids:
                    stop = self.runner.admission.stop_for_grid(grid_id)
                    if stop is None or stop.grid_id in serviced:
                        continue
                    self.runner.stop(grid_id=stop.grid_id, routes=routes, at=now)
                    if stop.grid_id is None:
                        raise _ReadInterrupted("account_stop")
                    serviced.add(stop.grid_id)
                # Do not change the ledger between the report cutoff and
                # the reader acquiring its SQLite snapshot.
                if service_frames:
                    self.poll()
                if self.monotonic() - self._sample_origin >= _EVIDENCE_INTERVAL_SECONDS:
                    self.sample_readiness(None if service_frames else "report_snapshot_in_progress")
                if time.monotonic() >= limit:
                    raise CampaignBlocked("maintenance exceeded its work budget")
            consumed = True
            return task.result()
        finally:
            if consumed:
                self._maintenance_task = None

    def backup(self) -> None:
        started = time.perf_counter()
        backup = self._maintenance_read(
            capture_testnet_local_backup,
            self.database,
            self.path / "backups",
            captured_at=self.io.clock(),
            compression="gzip",
            snapshot=True,
        )
        self.latest_backup = {
            "compressed_bytes": backup.byte_length,
            "sqlite_bytes": backup.raw_byte_length,
            "capture_ms": round((time.perf_counter() - started) * 1000, 3),
            "backup_id": backup.backup_id,
        }

    def refresh_account(self, *, reads=None):
        account = (reads or self.io.rest).account()
        self.observe(account)
        prior = self.last_checkpoint
        self.last_checkpoint = self.runner.settlement.checkpoint(
            observation=_state_from_receipt(account, self.runner),
            cutoff=self.io.clock(),
            source_coverage_complete=prior is not None and prior.source_coverage_complete,
        )
        return self.last_checkpoint

    def poll(self) -> None:
        started = self.monotonic()
        self._last_private_poll_ms = None
        try:
            self.poll_market()
        finally:
            market_done = self.monotonic()
            self._last_market_poll_ms = round((market_done - started) * 1000, 3)
        try:
            self.poll_private()
        finally:
            self._last_private_poll_ms = round((self.monotonic() - market_done) * 1000, 3)

    def poll_market(self) -> None:
        self.io.poll()
        for market_event in self.io.drain_market_events():
            rebootstrap_proof = (
                [_redacted_kline_source(row) for row in market_event.source_record]
                if market_event.kind == "kline_rebootstrap"
                and isinstance(market_event.source_record, tuple)
                else None
            )
            self._event(
                self.path / "events.jsonl",
                market_event.kind,
                symbol=market_event.symbol,
                recorded_at=market_event.recorded_at.identity_payload(),
                generation=market_event.generation_identity,
                cause=market_event.cause,
                reason=market_event.reason,
                details=dict(market_event.details or {}),
                prior=_redacted_kline_source(market_event.prior_event)
                if market_event.prior_event
                else None,
                replacement=_redacted_kline_source(market_event.replacement_event)
                if market_event.replacement_event
                else None,
                rebootstrap_proof=rebootstrap_proof,
            )

    def poll_private(self) -> None:
        from gridlab.runtime.testnet_campaign_venue import TestnetPrivateGap, TestnetPrivateOverlap

        self.control_observed_at = self.io.clock()

        dequeued_at = None
        capture = getattr(self, "campaign_capture", None)

        def private_frames():
            nonlocal dequeued_at
            for record in self.io.drain_private():
                if isinstance(record, TestnetPrivateGap):
                    if capture is not None:
                        _record_capture(self, capture.record_private_boundary,
                            kind="gap", gap_id=record.gap_id, observed_at=record.observed_at,
                        )
                    self.runner.settlement.require_account_reconciliation(
                        "authenticated_private_stream_gap",
                        recorded_at=record.observed_at,
                    )
                    self.last_checkpoint = None
                    self.account_recheck_requested = True
                    self.pending_private_overlap = None
                elif isinstance(record, TestnetPrivateOverlap):
                    if capture is not None:
                        _record_capture(self, capture.record_private_boundary,
                            kind="overlap", gap_id=record.gap_id, observed_at=self.io.clock(),
                        )
                    self.pending_private_overlap = record.gap_id
                    self.account_recheck_requested = True
                else:
                    # The decoder yields each observation before requesting the next frame.
                    dequeued_at = self.io.clock()
                    yield record

        try:
            for observation, receipt in self.runner.ingest_private_frames(private_frames()):
                if capture is not None:
                    _record_capture(self, capture.record_private, observation)
                if (
                    observation.order_update
                    or observation.account_state
                    or observation.reconciliation_required
                ):
                    self.account_recheck_requested = True
                if receipt and receipt.status == "APPLIED" and receipt.command_id:
                    self.schedule_reaction(
                        receipt, dequeued_at=dequeued_at, execution=observation.execution
                    )
        except TestnetUserStreamInterrupted:
            self.last_checkpoint = None
            self.account_recheck_requested = True

    def shared_hold(self, now: DomainTime) -> str | None:
        if _stop_for_capture_failure(self):
            return "capture_failed"
        if self.account_recheck_requested:
            return "account_overlap_in_progress"
        if not self.io.clock_ready:
            return "clock_unavailable"
        if not self.io.private_ready:
            return "private_stream_unavailable"
        if (
            self.last_account is None
            or not timedelta(0)
            <= now.value - self.last_account.received_at.value
            <= _MAX_ACCOUNT_AGE
        ):
            return "account_receipt_missing_or_stale"
        if now.value - self.last_account.received_at.value >= _MAX_ACCOUNT_AGE - _DISPATCH_RESERVE:
            return "account_dispatch_margin"
        if self.last_checkpoint is None or not self.last_checkpoint.ready_for_admission:
            return "account_checkpoint_not_ready"
        reader = getattr(self, "_control_reader", None)
        if (
            self.runner.settlement.has_unresolved_evidence(reader)
            if reader is not None
            else self.runner.settlement.requires_reconciliation()
        ):
            return "reconciliation_required"
        return None

    def shared_ready(self, now: DomainTime) -> bool:
        return self.shared_hold(now) is None

    def _start_evidence(self, now: DomainTime):
        markets = {grid_id: grid.proposal_inputs(now) for grid_id, grid in self.io.grids.items()}
        holds = []
        if not self.shared_ready(now):
            if not self.io.clock_ready:
                holds.append("clock_unready")
            if not self.io.private_ready:
                holds.append("private_stream_unready")
            if self.last_account is None or not (
                timedelta(0) <= now.value - self.last_account.received_at.value <= _MAX_ACCOUNT_AGE
            ):
                holds.append("signed_account_observation_missing_or_stale")
            if self.last_checkpoint is None or not self.last_checkpoint.ready_for_admission:
                holds.append("account_checkpoint_unready")
            if self.runner.settlement.requires_reconciliation():
                holds.append("account_reconciliation_required")
            if not holds:
                holds.append("shared_evidence_changed_during_check")
        for market in markets.values():
            if not _market_ready(market):
                holds.append(
                    f"{market.rules.symbol}:{market.refusal_reason or 'market_inputs_missing'}"
                )
        return markets, tuple(holds)

    def safety_inputs(self, grid_id: str, at: DomainTime) -> dict[str, Any]:
        from gridlab.runtime.testnet_campaign_strategy import CampaignLossBaselines

        profile = next(
            profile for profile in self.runner.manifest.grids if profile.grid_id == grid_id
        )
        if grid_id not in self.loss_by_grid:
            allocation = self.runner.admission.allocation_projection(
                self.campaign_id,
                self.runner.generation_id,
                profile.grid_id,
            )
            self.loss_by_grid[grid_id] = CampaignLossBaselines.open(allocation, at)
        return {
            "clock": self.io.clock_evidence,
            "loss_baselines": self.loss_by_grid[grid_id],
            "control_path_observed_at": self.control_observed_at,
            "private_stream_observed_at": self.io.private_observed_at,
        }

    def active_market(self, grid_id: str, at: DomainTime):
        from gridlab.runtime.testnet_campaign_venue import TestnetCampaignProposalInputs

        market = self.io.grids[grid_id].proposal_inputs(at)
        current = self.current_rules[grid_id]
        age = at.value - current.evidence.observed_at.value
        reason = market.refusal_reason
        if reason is None and market.best_bid_offer is not None:
            from gridlab.runtime.testnet_campaign_venue import MAX_QUOTE_AGE

            if (
                at.value - market.best_bid_offer.event_time.value
                >= MAX_QUOTE_AGE - _DISPATCH_RESERVE
            ):
                reason = "quote_dispatch_margin"
        if not timedelta(0) <= age <= timedelta(seconds=VENUE_RULE_MAX_AGE_SECONDS):
            reason = "venue_rules_stale"
        return TestnetCampaignProposalInputs(market.candles, current, market.best_bid_offer, reason)

    def refresh_one_grid(self, routes, at: DomainTime) -> None:
        """Renew one grid's rule evidence without changing the reviewed rule terms."""
        for grid_id, current in self.current_rules.items():
            if (
                self.monotonic() < self.rule_retry_at.get(grid_id, 0)
                or at.value - current.evidence.observed_at.value
                < timedelta(seconds=_RULE_RECHECK_SECONDS)
                or self.runner.admission.stop_for_grid(grid_id) is not None
            ):
                continue
            pinned = self.pinned_rules[grid_id]
            try:
                receipt = self._maintenance_read(self.io.rest.exchange_info, symbol=pinned.symbol)
            except TestnetTransportError as exc:
                self.rule_retry_at[grid_id] = self.monotonic() + 10
                self._event(
                    self.path / "events.jsonl",
                    "venue_rule_refresh_refused",
                    symbol=pinned.symbol,
                    reason=type(exc).__name__,
                )
                return
            capture = getattr(self, "campaign_capture", None)
            if capture is not None:
                _record_capture(self, capture.record_safety, receipt, symbol=pinned.symbol)
            refreshed = venue_rules_from_exchange_info(
                receipt.body,
                symbol=pinned.symbol,
                observed_at=receipt.received_at,
                source=testnet_exchange_info_source(pinned.symbol),
            )
            equivalent = (
                replace(
                    refreshed,
                    observed_at=pinned.evidence.observed_at,
                    source=pinned.evidence.source,
                )
                == pinned.evidence
            )
            self._event(
                self.path / "events.jsonl",
                "venue_rules_revalidated" if equivalent else "venue_rules_changed",
                symbol=pinned.symbol,
                observed_at=refreshed.observed_at.identity_payload(),
                pinned_rules_id=pinned.evidence.evidence_id,
                refreshed_rules_id=refreshed.evidence_id,
                evidence=identity_payload(refreshed),
            )
            if not equivalent:
                self.stop_held_grid(grid_id, routes)
                return
            self.current_rules[grid_id] = TestnetSymbolVenueRules(pinned.symbol, refreshed)
            return

    def preview(self, seconds: int):
        pending = self.status.get("predecessor")
        if pending is not None and not isinstance(pending, dict):
            raise CampaignBlocked("invalid predecessor evidence")
        wait_for_move = pending is not None and pending["direction"] is None
        until = self.monotonic() + (900 if wait_for_move else _WARMUP_SECONDS)
        next_overlap = next_account = next_plan = self.monotonic()
        detail = "awaiting authenticated stream and clock"
        while self.monotonic() < until:
            if any(self.runner.admission.stop_for_grid(gid) for gid in self.io.grids):
                raise CampaignBlocked("STOP was recorded before START")
            self.poll()
            current = self.monotonic()
            if self.io.clock_ready and (self.io.private_ready or self.pending_private_overlap):
                if current >= next_overlap and (
                    self.last_checkpoint is None or self.account_recheck_requested
                ):
                    self.reconcile()
                    next_overlap = self.monotonic() + _OVERLAP_RECHECK_SECONDS
                    next_account = self.monotonic() + _ACCOUNT_POLL_SECONDS
                elif current >= next_account and self.last_checkpoint is not None:
                    self.refresh_account()
                    next_account = self.monotonic() + _ACCOUNT_POLL_SECONDS
                self.poll()
            at = self.io.clock()
            markets = {gid: grid.proposal_inputs(at) for gid, grid in self.io.grids.items()}
            ready = self.shared_ready(at)
            market_holds = [
                f"{m.rules.symbol} {m.refusal_reason}"
                for m in markets.values()
                if not _market_ready(m)
            ]
            if not ready or market_holds:
                detail = ", ".join(
                    [*([] if ready else ["shared evidence unavailable"]), *market_holds]
                )
            elif self.monotonic() >= next_plan:
                try:
                    return self._build_preview(markets, at, seconds)
                except GridPlacementHeld as exc:
                    detail = str(exc)
                    next_plan = self.monotonic() + _ACCOUNT_POLL_SECONDS
            self.sleep(_POLL_SECONDS)
        raise CampaignBlocked(f"authenticated campaign preflight did not become ready ({detail})")

    def _require_checkpoint(self) -> TestnetCampaignCheckpoint:
        if self.last_checkpoint is None:
            raise CampaignBlocked("authenticated checkpoint unavailable")
        return self.last_checkpoint

    def _build_preview(self, markets, at: DomainTime, seconds: int):
        from gridlab.runtime.testnet_campaign_strategy import initial_campaign_safety

        proposals = []
        allocations = {}
        checkpoint = self._require_checkpoint()
        policy = _verified_fee_policy(self.last_account, private=self.private_geometry)
        self.authorized_fee_policy = policy
        for profile in self.runner.manifest.grids:
            binding = self.runner.admission.account_store.load_grid_run(
                self.campaign_id,
                self.runner.generation_id,
                profile.grid_id,
            )
            market = markets[profile.grid_id]
            self.pinned_rules[profile.grid_id] = self.current_rules[profile.grid_id] = market.rules
            allocation = self.runner.admission.allocation_projection(
                self.campaign_id,
                self.runner.generation_id,
                profile.grid_id,
            )
            allocations[profile.grid_id] = allocation
            evaluation = initial_campaign_safety(
                profile,
                market,
                allocation,
                checkpoint,
                policy=policy,
                at=at,
                **self.safety_inputs(profile.grid_id, at),
            )
            self.loss_by_grid[profile.grid_id] = evaluation.loss_baselines
            pending = self.status.get("predecessor")
            if pending is not None and not isinstance(pending, dict):
                raise CampaignBlocked("invalid predecessor evidence")
            if pending is not None and pending["direction"] is None:
                first, last = market.candles.candles[-2:]
                signal = testnet_recenter.confirm_move(
                    pending,
                    first.closed_at.value,
                    last.closed_at.value,
                    (str(first.close.decimal), str(last.close.decimal)),
                    evaluation.adaptation.state.value,
                    at.value,
                )
                if (
                    signal is None
                    or not first.complete
                    or not last.complete
                    or not evaluation.safety.placement_allowed
                    or not checkpoint.ready_for_admission
                ):
                    raise GridPlacementHeld("awaiting confirmed and eligible re-centering")
            try:
                proposal = build_testnet_grid_proposal(
                    profile=profile,
                    policy=policy,
                    candles=market.candles,
                    venue_rules=market.rules,
                    bootstrap_evidence=BootstrapEvidence(
                        schema_version="bootstrap-evidence/v1",
                        complete=True,
                        net_base_confirmed=_DECIMAL_ZERO_BASE,
                        evidence_id=checkpoint.checkpoint_id,
                    ),
                    allocation=allocation,
                    safety=evaluation.safety,
                    run_id=binding.run_id,
                    allocation_id=binding.canonical_allocation_id,
                    decision_time=at,
                )
            except TestnetGridPlanRefused as exc:
                raise CampaignBlocked(f"{profile.symbol} {exc}") from exc
            if not proposal.decision.intents or proposal.decision.refusal_reason:
                reason = proposal.decision.refusal_reason or "no_initial_buy"
                refusal = f"{profile.symbol} canonical preview refused {reason} ({evaluation.safety.reason_codes})"
                if reason == "safety_policy_blocks_initial_placement":
                    raise GridPlacementHeld(refusal)
                raise CampaignBlocked(refusal)
            if pending is not None and pending["direction"] is None:
                self.status["predecessor"] = signal
            proposals.append(proposal)
        plan = self.runner.preview_initial_orders(
            proposals,
            at=at,
            expires_at=DomainTime(
                at.value
                + timedelta(
                    seconds=seconds + _START_SECONDS + _START_READINESS_SECONDS,
                )
            ),
        )

        if getattr(self, "campaign_capture", None) is not None:
            self._capture_preview(plan, markets, allocations, checkpoint)
        return plan

    def _capture_preview(self, plan, markets, allocations, checkpoint):
        from gridlab.runtime.testnet_opening_capture import write_testnet_opening_capture

        def persist():
            write_testnet_opening_capture(
                self.campaign_capture.directory / "opening", plan=plan,
                manifest=self.runner.manifest, markets=markets, allocations=allocations,
                checkpoint=checkpoint, clock_evidence=self.io.clock_evidence,
                rule_sources=self.io.exchange_info_evidence,
                public_bars={grid.profile.symbol: grid.bars for grid in self.io.grids.values()},
                clock_samples=self.io.last_clock_samples,
            )

        _record_capture(self, persist)
        if getattr(self, "_capture_fault", False):
            raise CampaignBlocked("capture failure prevents opening preview")

    def confirm(self, plan, seconds: int):
        preview = {
            "campaign_id": self.campaign_id,
            "manifest_id": self.runner.manifest.manifest_id,
            "preview_set_digest": plan.preview_set.preview_set_digest,
            "order_authority": False,
            "grids": [
                {
                    "grid_id": grid.grid_id,
                    "symbol": grid.symbol,
                    "preview": grid.preview.to_payload(),
                }
                for grid in plan.preview_set.grids
            ],
        }
        _write_json(self.path / "preview.json", preview)
        self.publish("AWAITING_START", preview_set_digest=plan.preview_set.preview_set_digest)
        until = self.monotonic() + _START_SECONDS
        request = None
        hold_counts: Counter[str] = Counter()
        last_holds: tuple[str, ...] = ()
        control = self.path / "start.json"
        while self.monotonic() < until:
            self.poll()
            if any(self.runner.admission.stop_for_grid(gid) for gid in self.io.grids):
                raise CampaignBlocked("STOP was recorded before START")
            if request is None and control.is_file():
                try:
                    candidate = _read_json(control)
                except json.JSONDecodeError:
                    pass  # The exclusive START file may still be getting written.
                else:
                    if candidate.get("preview_set_digest") != plan.preview_set.preview_set_digest:
                        raise CampaignBlocked(
                            "START preview digest differs from the saved exact preview"
                        )
                    operator = candidate.get("operator_id")
                    if not isinstance(operator, str) or not operator.strip():
                        raise CampaignBlocked("START requires a valid operator identifier")
                    request = candidate
                    until = self.monotonic() + _START_READINESS_SECONDS
            if request is not None:
                sampled = self.monotonic()
                at = self.io.clock()
                markets, last_holds = self._start_evidence(at)
                if not last_holds:
                    observation = self.readiness_facts(at, markets)
                    authorization = self._authorize_start(plan, request, markets, at, seconds)
                    self.start_observation = (sampled, observation)
                    return authorization
                hold_counts.update(last_holds)
            now = self.io.clock()
            if self.account_recheck_requested or self.last_account is None:
                self.reconcile()
            elif now.value - self.last_account.received_at.value >= timedelta(
                seconds=_ACCOUNT_POLL_SECONDS
            ):
                self.refresh_account()
            self.sleep(_POLL_SECONDS)
        if request is not None:
            self._event(
                self.path / "events.jsonl",
                "start_readiness_timeout",
                recorded_at=self.io.clock().identity_payload(),
                last_holds=last_holds,
                hold_samples=dict(hold_counts),
            )
            raise CampaignBlocked(
                "START requires current authenticated account and market evidence "
                f"({', '.join(last_holds)})"
            )
        raise CampaignBlocked("START confirmation did not arrive within its bounded window")

    def _authorize_start(self, plan, request, markets, at: DomainTime, seconds: int):
        from gridlab.runtime.testnet_campaign_session import ADAPTATION_POLICY

        five_followon = getattr(self, "private_identity", (None,))[0] == "stage-b-followon"
        if five_followon and request.get("adaptation_policy") != ADAPTATION_POLICY:
            raise CampaignBlocked("five-grid successor requires explicit adaptation START")
        if (
            self.private_geometry
            and self.private_identity[0] in (*private_policy.ADAPTIVE, "t07final")
            and request.get("adaptation_policy") != ADAPTATION_POLICY
        ):
            raise CampaignBlocked("automatic rehearsal requires explicit START policy")
        if "adaptation_policy" in request:
            if request["adaptation_policy"] != ADAPTATION_POLICY or not (
                five_followon
                or (
                    self.private_geometry
                    and self.private_identity[0] in (*private_policy.WINDOWS, "t06", "t07final")
                )
            ):
                raise CampaignBlocked("unauthorized adaptation scope")
            self.adaptive = True
            self.status["adaptation_policy"] = ADAPTATION_POLICY
        from gridlab.runtime.testnet_campaign_strategy import build_campaign_decision_safety

        if "predecessor" in self.status:
            (grid,) = plan.preview_set.grids
            preview = grid.preview.to_payload()
            (order,) = preview["order_intents"]
            testnet_recenter.validate_successor(
                self.status["predecessor"],
                at.value,
                preview["epoch_id"],
                order["client_order_id"],
                Decimal(order["price"]["value"]),
            )

        if (
            _verified_fee_policy(self.last_account, private=self.private_geometry)
            != self.authorized_fee_policy
        ):
            raise CampaignBlocked("signed commission rules changed after preview")
        for profile, proposal in zip(self.runner.manifest.grids, plan.proposals, strict=True):
            market = markets[proposal.grid_id]
            if any(
                intent.price.decimal >= Decimal(market.best_bid_offer.ask_price)
                for intent in proposal.decision.intents
            ):
                raise CampaignBlocked("the reviewed maker plan crosses the current ask")
            projection = self.runner.admission.allocation_projection(
                self.campaign_id,
                self.runner.generation_id,
                profile.grid_id,
            )
            try:
                current = build_campaign_decision_safety(
                    profile,
                    projection,
                    market,
                    self._require_checkpoint(),
                    epoch=proposal.epoch,
                    at=at,
                    runtime_lifecycle="READY_TO_START",
                    **self.safety_inputs(profile.grid_id, at),
                )
            except ValueError as exc:
                raise CampaignBlocked(
                    f"{profile.symbol} START safety evidence rejected ({exc})"
                ) from exc
            safety = current.safety
            if (
                not safety.placement_allowed
                or AllowedCommandClass.EXPOSURE_INCREASING not in safety.allowed_command_classes
            ):
                raise CampaignBlocked(
                    f"{profile.symbol} reviewed plan failed current START safety ({safety.reason_codes})"
                )
            self.loss_by_grid[profile.grid_id] = current.loss_baselines
        expiry = DomainTime(at.value + timedelta(seconds=seconds))
        if any(expiry.value > grid.preview.expires_at.value for grid in plan.preview_set.grids):
            raise CampaignBlocked(
                "the reviewed preview cannot cover the full authorized active duration"
            )
        return authorize_campaign_preview_set(
            plan.preview_set,
            confirmed=True,
            confirmed_preview_set_digest=request["preview_set_digest"],
            operator_id=request["operator_id"],
            confirmed_at=at,
            expires_at=expiry,
        )

    def _terminal_book_mark(self, symbol):
        from gridlab.accounting.allocation import ValuationObservation
        from gridlab.runtime.testnet_application import _testnet_diagnostic_quote_from_rest
        from gridlab.runtime.testnet_campaign_venue import MAX_QUOTE_AGE
        from gridlab.runtime.testnet_report_checkpoint import TestnetReportMark

        quote = _testnet_diagnostic_quote_from_rest(
            self.io.rest, symbol=symbol, clock=self.io.clock
        )
        if (
            not quote.request_started_at.value
            <= quote.response_received_at.value
            <= self.io.clock().value
            or self.io.clock().value - quote.request_started_at.value > MAX_QUOTE_AGE
            or not 0 < quote.bid_price.decimal < quote.ask_price.decimal
        ):
            raise ValueError("terminal book is stale or crossed")
        bid = format(quote.bid_price.decimal, "f")
        mark = ValuationObservation.create(symbol.removesuffix("USDT"), "USDT", bid, bid)
        return TestnetReportMark(
            mark,
            quote.request_started_at,
            quote.response_received_at,
            quote.response_payload_sha256,
        )

    def reports(self, elapsed: int, *, terminal: bool = False) -> None:
        if self.last_checkpoint is None or self.last_account is None:
            return
        from gridlab.accounting.allocation import ValuationObservation
        from gridlab.runtime.testnet_report_checkpoint import TestnetReportMark

        at = self.io.clock()
        marks = []
        for grid in self.io.grids.values():
            market = grid.proposal_inputs(at)
            if _market_ready(market):
                quote = market.best_bid_offer
                mark = ValuationObservation.create(
                    grid.profile.symbol.removesuffix("USDT"),
                    "USDT",
                    quote.bid_price,
                    quote.bid_price,
                )
                marks.append(
                    TestnetReportMark(
                        mark, quote.event_time, quote.received_time, quote.source_event_key
                    )
                )
            elif (
                terminal and self.private_geometry and not self.status.get("order_authority", True)
            ):
                try:
                    marks.append(self._terminal_book_mark(grid.profile.symbol))
                except Exception as exc:
                    failures = self.status.setdefault("terminal_quote_failures", {})
                    if not isinstance(failures, dict):
                        raise CampaignBlocked("malformed terminal quote failure log") from exc
                    failures[grid.profile.symbol] = type(exc).__name__
        if terminal:
            from gridlab.runtime.testnet_campaign_venue import MAX_QUOTE_AGE

            at = self.io.clock()
            marks = [
                m for m in marks if timedelta(0) <= at.value - m.observed_at.value <= MAX_QUOTE_AGE
            ]
        checkpoint = self._maintenance_read(
            read_testnet_report_checkpoint,
            self.database,
            service_frames=False,
            snapshot=True,
            observation=_state_from_receipt(self.last_account, self.runner),
            cutoff=at,
            source_revision=self.source_revision,
            source_coverage_complete=self.last_checkpoint.source_coverage_complete,
            market_marks=tuple(marks),
            fill_reactions={key: dict(row) for key, row in self.fill_reactions.items()},
        )
        suffix = "terminal" if terminal else f"{elapsed:05d}"
        payload = checkpoint.to_payload()
        self.status["financial_checkpoint"] = {
            "cutoff": payload["cutoff"],
            "grids": [
                {
                    "grid_id": grid["grid_id"],
                    "orders": grid["orders"],
                    "orders_truncated": grid["history_limits"]["orders_truncated"],
                    "completed_cycles": grid["history_limits"]["completed_cycles_total"],
                }
                for grid in payload["grids"]
            ],
        }
        _write_json(self.path / f"financial-{suffix}.json", payload)
        if terminal:
            states = {
                order["command_id"]: order["execution_state"]
                for grid in payload["grids"]
                for order in grid["orders"]
            }
            for order in self.orders:
                order["execution_state"] = states.get(order["command_id"])
            from gridlab.runtime.testnet_report_spool import TestnetReportSpool

            try:
                batch = TestnetReportSpool(self.path / "reports").publish(
                    payload, published_at=self.io.clock()
                )
                self.status["terminal_report_manifest"] = batch.manifest["manifest_id"]
            except (OSError, ValueError, RuntimeError) as exc:
                # The local financial file remains available. Continue backup and STOP.
                self.status["terminal_report_failure"] = type(exc).__name__

    def record_reaction(self, execution_id, state, reason=None, **details):
        # Count discrete decisions, including retries, independently of time
        # coverage. A venue rejection can follow successful local admission.
        if "decision_at" in details:
            self.follow_on_counts["evaluations"] += 1
            self.follow_on_counts["admitted" if details.get("command_id") else "refused"] += 1
        row = self.fill_reactions.setdefault(execution_id, {})
        previous = (row.get("state"), row.get("reason"))
        row.update(at=self.io.clock().identity_payload(), state=state, reason=reason, **details)
        if state == "BLOCKED":
            row["retry_condition"] = {
                "maker_would_cross": "fresh_non_crossing_book",
                "quote_unavailable_or_stale": "fresh_book",
                "shared_open_buy_cap_exceeded": "shared_buy_capacity",
            }.get(reason, "recheck_prerequisites")
            row["last_deferral"] = reason
            count = row.get("deferrals", 0)
            if type(count) is not int or count < 0:
                raise CampaignBlocked("invalid reaction deferral count")
            row["deferrals"] = count + 1
            if previous == (state, reason):
                return
        else:
            row.pop("retry_condition", None)
            self.reaction_not_before.pop(execution_id, None)
        try:
            self._event(
                self.path / "events.jsonl", "fill_reaction", execution_id=execution_id, **row
            )
        except OSError as exc:
            # Losing diagnostics removes placement authority but must never
            # interrupt the subsequent STOP cancellation and settlement path.
            self.status["reaction_log_failure"] = type(exc).__name__
            if self.status.get("order_authority"):
                raise CampaignBlocked("fill reaction evidence could not be persisted") from exc
        # Keep all outstanding reactions. Completed history remains in the journal.
        if len(self.fill_reactions) > 128:
            for key in tuple(self.fill_reactions):
                if key not in self.pending_reactions:
                    del self.fill_reactions[key]
                    self.status["reaction_history_truncated"] = True
                    break

    def react(self, plan, authorization, routes, now: DomainTime) -> None:
        from gridlab.runtime.testnet_campaign_strategy import build_campaign_fill_input

        by_grid = {proposal.grid_id: proposal for proposal in plan.proposals}
        for execution_id, command_id in tuple(self.pending_reactions.items()):
            current = self.monotonic()
            if current < self.reaction_not_before.get(execution_id, 0):
                continue
            self.reaction_not_before[execution_id] = current + 1
            # A preceding signed placement may have occupied most of a sample window.
            now = self.io.clock()
            owner = self.runner.settlement.order_owner(command_id)
            if owner is None:
                raise CampaignBlocked("settled execution lacks durable order ownership")
            if self.runner.admission.stop_for_grid(owner.grid_id):
                self.record_reaction(execution_id, "STOPPED", "grid_stop")
                self.pending_reactions.pop(execution_id)
                continue
            execution = self.runner.settlement.proven_execution(execution_id)
            if execution is None:
                raise CampaignBlocked("settled execution could not be replayed")
            proposal = by_grid[owner.grid_id]
            allocation = self.runner.admission.allocation_projection(
                self.campaign_id,
                self.runner.generation_id,
                owner.grid_id,
            )
            fill = next((fill for fill in allocation.fills if fill.fill_id == execution_id), None)
            if fill is None:
                raise CampaignBlocked("proven execution has no canonical financial posting")
            if fill.order_state is not ManagedOrderState.FILLED:
                from gridlab.canonical.order_decisions import is_terminal_partial_buy

                if not (self.adaptive and is_terminal_partial_buy(allocation, fill)):
                    self.record_reaction(execution_id, "PARTIAL", "await_terminal_fill")
                    self.pending_reactions.pop(execution_id)
                    continue
            if self.adaptive and fill.side == "SELL":
                retired = [
                    cycle
                    for cycle in allocation.completed_cycles
                    if cycle.lot_id == fill.lot_id
                    and cycle.origin_epoch_id == owner.epoch_id
                    and any(
                        order.state is ManagedOrderState.SUPPRESSED
                        and order.order_id == cycle.replacement_order_id
                        and order.grid_plan_epoch_id == owner.epoch_id
                        and order.side == "BUY"
                        for order in allocation.managed_orders
                    )
                ]
                if len(retired) == 1:
                    self.record_reaction(
                        execution_id,
                        "SUPPRESSED",
                        "retired_epoch_replacement",
                        source_command_id=command_id,
                        cycle_id=retired[0].cycle_id,
                        epoch_id=owner.epoch_id,
                    )
                    self.pending_reactions.pop(execution_id)
                    continue
                if retired or owner.epoch_id != proposal.epoch.epoch_id:
                    raise CampaignBlocked("prior SELL has no unique replacement disposition")
            now = self.io.clock()
            details: dict[str, object] = dict(
                grid_id=owner.grid_id,
                source_command_id=command_id,
                decision_at=now.identity_payload(),
                side="SELL" if fill.side == "BUY" else "BUY",
                exchange_time=execution.exchange_transaction_time.identity_payload(),
                received_at=execution.received_time.identity_payload(),
                net_base=str(fill.net_base_quantity),
                fee=str(fill.fee_quantity),
                fee_asset=fill.fee_asset,
            )
            hold = self.shared_hold(now)
            if hold:
                self.record_reaction(execution_id, "BLOCKED", hold, **details)
                continue
            market = self.active_market(owner.grid_id, now)
            if not _market_ready(market):
                self.record_reaction(
                    execution_id, "BLOCKED", market.refusal_reason or "market_incomplete", **details
                )
                continue
            decision, evaluation = build_campaign_fill_input(
                proposal,
                allocation,
                execution,
                market=market,
                checkpoint=self._require_checkpoint(),
                at=now,
                **self.safety_inputs(owner.grid_id, now),
            )
            self.loss_by_grid[owner.grid_id] = evaluation.loss_baselines
            if evaluation.safety.global_stop_latched:
                raise CampaignBlocked("canonical fill safety latched STOP")
            reaction = decide_fill_reaction(decision)
            if reaction.refusal_reason or not reaction.intents:
                self.record_reaction(
                    execution_id,
                    "BLOCKED",
                    reaction.refusal_reason or "no_intent",
                    safety_reasons=list(evaluation.safety.reason_codes),
                    **details,
                )
                self.market_decisions[owner.grid_id] = {
                    "at": now.identity_payload(),
                    "fill_reaction_refusal": reaction.refusal_reason,
                }
                continue
            if len(reaction.intents) == 1:
                intent = reaction.intents[0]
                details.update(
                    price=str(intent.price.decimal), quantity=str(intent.base_quantity.decimal)
                )
                if _maker_would_cross(intent.side, intent.price.decimal, market.best_bid_offer):
                    self.record_reaction(execution_id, "BLOCKED", "maker_would_cross", **details)
                    continue
            try:
                result = self.runner.dispatch_fill_reaction(
                    plan,
                    authorization,
                    routes,
                    grid_id=owner.grid_id,
                    decision_input=decision,
                    source_execution=execution,
                    at=now,
                    refreshed_venue_rules=evaluation.refreshed_venue_rules,
                )
            except GridPlacementHeld as exc:
                self.record_reaction(execution_id, "STOPPED", str(exc), **details)
                self.stop_held_grid(owner.grid_id, routes)
                self.pending_reactions.pop(execution_id)
                continue
            if result.admission is None or not result.admission.admitted:
                reason = (
                    result.admission.reason
                    if result.admission is not None
                    else result.refusal_reason
                )
                self.record_reaction(execution_id, "BLOCKED", reason, **details)
                self.market_decisions[owner.grid_id] = {
                    "at": now.identity_payload(),
                    "fill_reaction_refusal": reason,
                }
                continue
            self.orders.extend(_order_results((result,), self.runner))
            if result.admission.command is None:
                raise CampaignBlocked("admitted reaction lacks command evidence")
            fact = self.runner.dispatch_journal.fact(result.admission.command.command_id)
            if fact is not None and fact.completed_at is not None:
                details.update(
                    claimed_at=fact.claimed_at.identity_payload(),
                    result_at=fact.completed_at.identity_payload(),
                    claim_to_result_ms=(
                        fact.completed_at.value - fact.claimed_at.value
                    ).total_seconds()
                    * 1000,
                )
            self.record_reaction(
                execution_id,
                result.dispatch.state.value if result.dispatch else "ADMITTED",
                result.dispatch.reason if result.dispatch else None,
                command_id=result.admission.command.command_id,
                **details,
            )
            self.pending_reactions.pop(execution_id)
            if (
                result.dispatch is not None
                and result.dispatch.state is not DispatchState.ACKNOWLEDGED
            ):
                if result.dispatch.reason == "pre_send_guard_refused:GridPlacementHeld":
                    self.stop_held_grid(owner.grid_id, routes)
                    continue
                raise CampaignBlocked(
                    "follow-on order was rejected or lacks a proven venue acknowledgment"
                )
            # Admission changes the allocation projection. A second fill must
            # use a checkpoint that binds that new projection.
            self.account_recheck_requested = True
            if self.monotonic() - self._sample_origin >= _EVIDENCE_INTERVAL_SECONDS:
                self.sample_readiness(
                    "account_overlap_in_progress" if self.account_recheck_requested else None
                )
            return

    def stop_held_grid(self, grid_id, routes) -> None:
        self.runner.stop(grid_id=grid_id, routes=routes, at=self.io.clock())
        self.resolve_stopped(grid_id)

    def evaluate_markets(self, plan, at: DomainTime) -> None:
        from gridlab.runtime.testnet_campaign_strategy import build_campaign_decision_safety

        for profile, proposal in zip(self.runner.manifest.grids, plan.proposals, strict=True):
            if self.runner.admission.stop_for_grid(proposal.grid_id):
                continue
            market = self.active_market(proposal.grid_id, at)
            if not _market_ready(market):
                continue
            sequence = (market.candles.generation_identity, market.candles.candles[-1].sequence)
            if self.market_sequences.get(proposal.grid_id) == sequence:
                continue
            projection = self.runner.admission.allocation_projection(
                self.campaign_id,
                self.runner.generation_id,
                proposal.grid_id,
            )
            current = build_campaign_decision_safety(
                profile,
                projection,
                market,
                self._require_checkpoint(),
                epoch=proposal.epoch,
                at=at,
                **self.safety_inputs(proposal.grid_id, at),
            )
            self.loss_by_grid[proposal.grid_id] = current.loss_baselines
            self.market_sequences[proposal.grid_id] = sequence
            self.market_decisions[proposal.grid_id] = {
                "at": at.identity_payload(),
                "sequence": sequence[1],
                "generation": sequence[0],
                "epoch_id": proposal.epoch.epoch_id,
                "adaptation": current.adaptation.state.value,
                "safety": current.safety.posture.value,
                "reasons": list(current.safety.reason_codes),
                "loss_baselines": identity_payload(current.loss_baselines),
            }
            if getattr(self, "private_identity", (None,))[0] in private_policy.WINDOWS:
                bars = market.candles.candles[-2:]
                from gridlab.runtime.testnet_epoch_facts import range_retirement_allowed

                self.market_decisions[proposal.grid_id]["recenter"] = {
                    "reference": str(proposal.epoch.plan.reference_price.decimal),
                    "closes": [str(bar.close.decimal) for bar in bars],
                    "closed_at": bars[-1].closed_at.identity_payload(),
                    "eligible": (
                        len(bars) == 2
                        and bars[-1].sequence == bars[0].sequence + 1
                        and all(bar.complete for bar in bars)
                        and self._require_checkpoint().ready_for_admission
                        and current.adaptation.permits_exposure_increasing_buy
                        and not current.safety.global_stop_latched
                        and (
                            current.safety.placement_allowed
                            or range_retirement_allowed(current.safety)
                        )
                    ),
                }
            if current.safety.global_stop_latched:
                raise CampaignBlocked("canonical safety latched STOP")

    def _observe_epoch_timing(self, adaptive, plan, at: DomainTime) -> None:
        """Record changes at signed cutoffs. This observation grants no eligibility."""
        budget = adaptive.budget
        today = at.value.date()
        used = budget.count if budget.last and budget.last.date() == today else 0
        available = budget.available(at)
        predecessor = self.status.get("predecessor")
        inherited = len(predecessor.get("epochs", ())) if isinstance(predecessor, dict) else 0
        for proposal in plan.proposals:
            grid = proposal.grid_id
            epoch = proposal.epoch
            policy = epoch.configuration.adaptation_policy
            started = adaptive.started[grid]
            prior = adaptive.completed[grid]
            residence = started.value + policy.minimum_epoch_residence
            cooldown = prior[-1].value + policy.transition_cooldown if prior else None
            key = (
                epoch.epoch_id,
                at.value >= residence,
                cooldown is None or at.value >= cooldown,
                len(prior),
                inherited,
                today,
                used,
                available,
            )
            previous = self._timing_observations.get(grid)
            if previous and at.value <= previous[1].value:
                continue
            self._timing_observations[grid] = key, at
            if previous and key == previous[0]:
                continue
            self._event(
                self.path / "events.jsonl",
                "epoch_timing_observation",
                grid_id=grid,
                epoch_id=epoch.epoch_id,
                at=at.identity_payload(),
                previous_cutoff=previous[1].identity_payload() if previous else None,
                reference=format(epoch.plan.reference_price.decimal, "f"),
                policy_version=policy.schema_version,
                started=started.identity_payload(),
                residence_until=DomainTime(residence).identity_payload(),
                cooldown_until=DomainTime(cooldown).identity_payload() if cooldown else None,
                last_completed=prior[-1].identity_payload() if prior else None,
                local_transitions=len(prior),
                inherited_transitions=inherited,
                policy_maximum=policy.maximum_transitions_per_day,
                utc_day=today.isoformat(),
                account_reservations_today=used,
                account_last_reserved=budget.last.isoformat() if budget.last else None,
                account_budget_available=available,
            )

    def run_active(self, plan, authorization, routes) -> str:
        started = self.monotonic()
        duration = max(
            1,
            int(
                (authorization.expires_at.value - authorization.confirmed_at.value).total_seconds()
            ),
        )
        deadline = started + max(
            0, (authorization.expires_at.value - self.io.clock().value).total_seconds()
        )
        origin = self.start_observation[0] if self.start_observation is not None else started
        self.monitor = TestnetObservationMonitor(
            self.path / "readiness.json",
            tuple(grid.symbol for grid in self.runner.manifest.grids),
            campaign_id=self.campaign_id,
            generation_id=self.runner.generation_id,
            manifest_id=self.runner.manifest.manifest_id,
            source_revision=self.source_revision,
            started_at_monotonic=origin,
            started_at_utc=authorization.confirmed_at.value,
            monotonic=self.monotonic,
            wall_clock=lambda: self.io.clock().value,
            duration_seconds=duration,
            checkpoint_seconds=min(_REPORT_PERIOD_SECONDS, duration),
            executable_campaign=True,
            background_status=True,
        )
        if self.start_observation is not None:
            shared, grids, components = self.start_observation[1]
            self.monitor.sample(
                shared,
                grids,
                components=components,
                completed_at_monotonic=origin,
                observed_at_utc=authorization.confirmed_at.value,
            )
        with (
            self.runner.admission.control_reads() as reader,
            _watch_campaign(self, self.monitor, deadline, authorization.expires_at),
        ):
            self._control_reader = reader
            log = _CampaignEvents()
            self._event = log
            self._maintenance_window = (routes, deadline, authorization.expires_at)
            try:
                with _ActiveStatus(self.path / "status.json") as self._display:
                    return self._run_until_deadline(plan, authorization, routes, started, deadline)
            except _ReadInterrupted as interrupted:
                return str(interrupted)
            finally:
                self._maintenance_window = None
                self._control_reader = None
                self._event = _append_event
                log.close()

    def placement_guard(self, grid_id, command, at: DomainTime) -> None:
        # Initial orders may be dispatched serially across five symbols.
        # Consume queued public frames before each wire check and evaluate
        # freshness at the new cutoff, including time spent draining the feed.
        self.poll_market()
        if _stop_for_capture_failure(self):
            raise CampaignBlocked("capture failure prevents dispatch")
        at = self.io.clock()
        if self.status.get("state") == "STARTING" and (
            self.last_account is None
            or at.value - self.last_account.received_at.value >= timedelta(seconds=2)
        ):
            self.refresh_account()
            self.poll_market()
            at = self.io.clock()
        if self.status.get("state") == "STARTING" and self.monitor is not None:
            # START persistence and route construction consume part of the
            # first evidence window. Sample again just before the wire path.
            self.sample_readiness("initial_account_reconciliation")
            at = self.io.clock()
        if not self.shared_ready(at):
            raise CampaignBlocked("shared authenticated evidence is stale at dispatch")
        if (
            _verified_fee_policy(self.last_account, private=self.private_geometry)
            != self.authorized_fee_policy
        ):
            raise CampaignBlocked("signed commission rules changed after preview")
        market = self.active_market(grid_id, at)
        if not _market_ready(market):
            raise GridPlacementHeld("market evidence is unavailable at dispatch")
        quote = market.best_bid_offer
        price = command.price.decimal
        if _maker_would_cross(command.side, price, quote):
            raise GridPlacementHeld("proposed maker order crosses the current verified book")

    def readiness_facts(self, at, markets, hold=None):
        from gridlab.runtime.testnet_campaign_venue import (
            MAX_KLINE_CLOSE_AGE,
            MAX_KLINE_RECEIPT_AGE,
            MAX_QUOTE_AGE,
            _MAX_PRIVATE_LIVENESS_AGE,
        )

        def remaining(received, limit):
            age = at.value - received.value
            return (limit - age).total_seconds() if timedelta(0) <= age <= limit else 0.0

        def fact(ok, reason, lifetime=None):
            if not ok:
                return ObservationEvidence("refused", (reason,))
            return ObservationEvidence("ready", valid_for_seconds=lifetime)

        hold = hold or self.shared_hold(at)
        account = (
            remaining(self.last_account.received_at, _MAX_ACCOUNT_AGE) if self.last_account else 0
        )
        private_at = self.io.private_observed_at
        private = remaining(private_at, _MAX_PRIVATE_LIVENESS_AGE) if private_at else 0
        # A Pong may arrive on the private worker after this sample's cutoff.
        # It cannot establish readiness at the earlier time, even if the
        # connection is healthy by the time we inspect it.
        private_ready = self.io.private_ready and private > 0
        if not private_ready:
            hold = hold or "private_stream_unavailable_at_sample"
        if account <= 0:
            hold = hold or "account_receipt_missing_or_stale"
        shared = fact(not hold, hold, min(private, account))
        components = {
            "clock": fact(self.io.clock_ready, "clock_unavailable"),
            "private": fact(private_ready, "private_stream_unavailable", private),
            "account": fact(account > 0, "account_receipt_stale", account),
            "checkpoint": fact(
                self.last_checkpoint is not None and self.last_checkpoint.ready_for_admission,
                "account_checkpoint_not_ready",
            ),
        }
        grids = {}
        stopped = self.runner.admission.stopped_grids(tuple(self.io.grids))
        for grid_id, grid in self.io.grids.items():
            symbol = grid.profile.symbol
            market = markets[grid_id]
            window = market.candles
            quote = market.best_bid_offer
            if quote is None and hasattr(grid, "_validated_bbo"):
                quote = grid._validated_bbo(at)
            book_life = remaining(quote.event_time, MAX_QUOTE_AGE) if quote else 0
            candle_life = (
                min(
                    remaining(window.received_at, MAX_KLINE_RECEIPT_AGE),
                    remaining(window.candles[-1].closed_at, MAX_KLINE_CLOSE_AGE),
                )
                if window
                else 0
            )
            rule_life = remaining(
                market.rules.evidence.observed_at, timedelta(seconds=VENUE_RULE_MAX_AGE_SECONDS)
            )
            continuity = getattr(grid, "problem", None)
            components[f"{symbol}.bbo"] = fact(
                quote is not None, "quote_unavailable_or_stale", book_life
            )
            components[f"{symbol}.candles"] = fact(
                not continuity and candle_life > 0, continuity or "candle_window_stale", candle_life
            )
            components[f"{symbol}.rules"] = fact(rule_life > 0, "venue_rules_stale", rule_life)
            if grid_id in stopped:
                state = ObservationEvidence("refused", ("grid_stop",))
            elif not _market_ready(market):
                state = ObservationEvidence(
                    "refused", (market.refusal_reason or "market_incomplete",)
                )
            else:
                state = ObservationEvidence(
                    "ready", valid_for_seconds=min(book_life, candle_life, rule_life)
                )
            grids[symbol] = state
        return shared, grids, components

    def sample_readiness(self, hold=None):
        collected = self.monotonic()
        self._sample_origin = collected
        at = self.io.clock()
        markets = {key: self.active_market(key, at) for key in self.io.grids}
        shared, grids, components = self.readiness_facts(at, markets, hold)
        if self.monitor is None:
            raise CampaignBlocked("missing readiness monitor")
        if self.monitor.finished:
            return False
        self.monitor.sample(
            shared,
            grids,
            components=components,
            observed_at_utc=at.value,
            evidence_at_monotonic=collected,
        )
        hold = next(iter(shared.reasons), None)
        self._event(
            self.path / "events.jsonl",
            "readiness_sample",
            sampled_at=at.identity_payload(),
            shared_hold=hold,
            grid_holds={key: list(value.reasons) for key, value in grids.items()},
            private_lifetime_seconds=components["private"].valid_for_seconds,
            account_lifetime_seconds=components["account"].valid_for_seconds,
            account_poll=self.account_timings,
            feeds={
                key: getattr(grid, "market_feed_diagnostic", None)
                for key, grid in self.io.grids.items()
            },
        )
        return hold is None

    def _periodic(self, name, operation, due, period):
        begin = self.monotonic()
        try:
            operation()
        finally:
            end = self.monotonic()
            duration = round((end - begin) * 1000, 3)
            row = self.periodic_work.setdefault(name, {"count": 0, "max_ms": 0, "missed": 0})
            row.update(
                count=row["count"] + 1, last_ms=duration, max_ms=max(row["max_ms"], duration)
            )
        # A late snapshot cannot reconstruct prior intervals. Record them
        # and retain the original cadence without a burst of catch-up work.
        skipped = max(0, int((end - due) // period))
        row["missed"] += skipped
        return due + (skipped + 1) * period

    def _run_until_deadline(self, plan, authorization, routes, started, deadline) -> str:
        self.publish(
            "STARTING",
            deadline=authorization.expires_at.identity_payload(),
            started_at=authorization.confirmed_at.identity_payload(),
            order_authority=True,
        )
        placements = self.runner.dispatch_initial_orders(
            plan,
            authorization,
            routes,
            at=self.io.clock(),
            on_acknowledged=lambda: self.sample_readiness("initial_account_reconciliation"),
        )
        self.orders.extend(_order_results(placements, self.runner))
        adaptive = None
        if self.adaptive:
            from gridlab.runtime.testnet_auto_epoch import AdaptiveCampaign

            self.runner.session.enroll_adaptation(
                plan.preview_set, authorization, at=self.io.clock()
            )
            adaptive = AdaptiveCampaign(self, plan, authorization)
        accepted = {item["grid_id"] for item in self.orders if item["status"] == "ACKNOWLEDGED"}
        self.publish(
            "ACTIVE",
            orders=self.durable_orders(),
            account_ready=self.shared_ready(self.io.clock()),
            private_ready=self.io.private_ready,
        )
        if accepted != set(self.io.grids):
            raise CampaignBlocked(
                "initial accepted order evidence does not cover every authorized grid"
            )
        next_report = started + _REPORT_PERIOD_SECONDS
        next_backup = started + _RESTORE_PERIOD_SECONDS
        next_reconcile = started
        next_account = started
        last_publication = started
        self._sample_origin = started

        last_drain = started
        read_hold_sampled = False
        recovering_read = False
        service_stalls: list[dict[str, object]] = []

        def service_read(*, check_superseded=True):
            nonlocal last_drain, read_hold_sampled
            now = self.monotonic()
            if now >= deadline or self.io.clock().value >= authorization.expires_at.value:
                raise _ReadInterrupted("deadline")
            if now - last_drain >= _POLL_SECONDS:
                last_drain = now
                phase_started = self.monotonic()
                for grid_id in self.io.grids:
                    stop = self.runner.admission.stop_for_grid(grid_id)
                    if stop is not None:
                        if stop.grid_id is None:
                            raise _ReadInterrupted("account_stop")
                        if grid_id not in checked_stops:
                            raise _ReadInterrupted("grid_stop")
                duration = self.monotonic() - phase_started
                if duration >= 1 and len(service_stalls) < 16:
                    service_stalls.append(
                        {"phase": "stop_checks", "duration_ms": round(duration * 1000, 3)}
                    )
                phase_started = self.monotonic()
                try:
                    self.poll()
                finally:
                    duration = self.monotonic() - phase_started
                    if duration >= 1 and len(service_stalls) < 16:
                        service_stalls.append(
                            {
                                "phase": "poll",
                                "duration_ms": round(duration * 1000, 3),
                                "market_ms": getattr(self, "_last_market_poll_ms", None),
                                "private_ms": getattr(self, "_last_private_poll_ms", None),
                            }
                        )
                if check_superseded and self.account_recheck_requested:
                    # A new private event invalidates an in-progress overlap.
                    # Do not let an older snapshot clear its reconciliation hold.
                    raise _ReadInterrupted("superseded")
            if self.monotonic() - self._sample_origin >= _EVIDENCE_INTERVAL_SECONDS:
                # Timer reads run on a worker. The owner still consumes private
                # events and checks freshness. Mandatory reconciliation is a hold.
                hold = None
                if trigger != "timer" or self.account_recheck_requested:
                    hold = (
                        "account_overlap_in_progress"
                        if source == "overlap"
                        else "account_refresh_in_progress"
                    )
                phase_started = self.monotonic()
                try:
                    self.sample_readiness(hold)
                finally:
                    duration = self.monotonic() - phase_started
                    if duration >= 1 and len(service_stalls) < 16:
                        service_stalls.append(
                            {"phase": "readiness_sample", "duration_ms": round(duration * 1000, 3)}
                        )
                read_hold_sampled = True

        invalid_since = None
        checked_stops: set[str] = set()
        while (
            self.monotonic() < deadline and self.io.clock().value < authorization.expires_at.value
        ):
            self.poll()
            current = self.monotonic()
            if current - self._sample_origin >= _EVIDENCE_INTERVAL_SECONDS:
                self.sample_readiness(
                    "account_overlap_in_progress" if self.account_recheck_requested else None
                )
            at = self.io.clock()
            for grid_id in self.io.grids:
                stop = self.runner.admission.stop_for_grid(grid_id)
                if stop is not None:
                    if stop.grid_id is None:
                        return (
                            "deadline"
                            if stop.requested_at.value >= authorization.expires_at.value
                            else "account_stop"
                        )
                    if grid_id not in checked_stops:
                        self.runner.stop(grid_id=grid_id, routes=routes, at=at)
                        self.resolve_stopped(grid_id)
                        checked_stops.add(grid_id)
            self.refresh_one_grid(routes, at)
            overlap_result = None
            source = None
            if (
                current >= next_reconcile
                or self.account_recheck_requested
                or self.last_checkpoint is None
            ):
                source = "overlap"
            elif current >= next_account:
                source = "account"
            if source:
                due = next_reconcile if source == "overlap" else next_account
                trigger = (
                    "private_or_recovery"
                    if self.account_recheck_requested or self.last_checkpoint is None
                    else "timer"
                )
                reads = _ActiveReads(self.io.rest, service_read, self.monotonic)
                self.active_reads = reads
                service_stalls.clear()
                self.account_recheck_requested = False
                last_drain = self.monotonic()
                completed = False
                try:
                    if source == "overlap":
                        if (
                            self.private_geometry
                            and trigger == "private_or_recovery"
                            and len(self.opening_cursors) == 2
                        ):
                            reads.prepare_pair(self.opening_cursors)
                        elif len(self.opening_cursors) == 5:
                            reads.prepare_five(self.opening_cursors)
                        self._settlement_hold_sampled = False
                        overlap_result = self.reconcile(
                            on_symbol_complete=service_read, reads=reads
                        )
                        read_hold_sampled = read_hold_sampled or self._settlement_hold_sampled
                        next_reconcile = current + _OVERLAP_RECHECK_SECONDS
                    else:
                        self.refresh_account(reads=reads)
                    completed = True
                    recovering_read = False
                except TestnetReadDeadlineExceeded:
                    # Discard late GET evidence. Allow one full reconciliation,
                    # never a retry of an order or an unbounded retry loop.
                    if recovering_read or not reads.drained(0):
                        raise
                    recovering_read = True
                    self.last_checkpoint = None
                    self.account_recheck_requested = True
                    self.sample_readiness("account_read_deadline")
                    read_hold_sampled = True
                    continue
                except _ReadInterrupted as interrupted:
                    if str(interrupted) == "grid_stop":
                        if not reads.drained(8.0):
                            raise CampaignBlocked(
                                "interrupted account read did not drain"
                            ) from interrupted
                        self.account_recheck_requested = True
                        continue
                    if str(interrupted) != "superseded":
                        return str(interrupted)
                    self.account_recheck_requested = True
                    continue
                finally:
                    self.read_counts["batches"] += 1
                    for request in reads.attempts:
                        self.read_counts["scheduled"] += 1
                        self.read_counts[request["outcome"]] += 1
                        self.read_counts["invoked"] += int("invoked_utc_ns" in request)
                        self.read_counts["returned"] += int("returned_utc_ns" in request)
                        transport = request.get("transport")
                        self.read_counts["unfinished"] += int(transport is None)
                        self.read_counts["transport_attempts"] += len(transport or ())
                        self.read_counts["weight_samples"] += sum(
                            row.get("used_weight") is not None for row in transport or ()
                        )
                    self.account_timings = {
                        "completed": completed,
                        "received_at": self.last_account.received_at.identity_payload()
                        if completed and self.last_account is not None
                        else None,
                        "processed_at": self.io.clock().identity_payload() if completed else None,
                        "trigger": trigger,
                        "late_ms": round(max(0, current - due) * 1000, 3),
                        "requests": reads.attempts,
                        "source": source,
                        "loop_at": at.identity_payload(),
                        "loop_work_ms": round((self.monotonic() - current) * 1000, 3),
                        "service_stalls": list(service_stalls),
                    }
                    try:
                        self._event(
                            self.path / "events.jsonl", "account_read_batch", **self.account_timings
                        )
                    except OSError as exc:
                        self.status["account_log_failure"] = type(exc).__name__
                        raise CampaignBlocked("account read diagnostics unavailable") from exc
                next_account = current + _ACCOUNT_POLL_SECONDS
                # Synchronous authenticated overlap can outlive a quote. Consume
                # queued frames before evaluating, preserving original receipt times.
                self.poll_market()
                if (
                    self.io.clock().value >= authorization.expires_at.value
                    or self.monotonic() >= deadline
                ):
                    return "deadline"
            checkpoint = self._require_checkpoint()
            if checkpoint.conflict_execution_ids or checkpoint.quarantined_command_ids:
                raise CampaignBlocked(
                    "authenticated execution evidence requires operator reconciliation"
                )
            if checkpoint.unexplained_native_differences or checkpoint.pending_execution_ids:
                invalid_since = current if invalid_since is None else invalid_since
                if current - invalid_since >= _MAX_ACCOUNT_AGE.total_seconds():
                    raise CampaignBlocked("authenticated balances or executions remain unexplained")
            else:
                invalid_since = None
            if read_hold_sampled:
                # Score a fresh observation only after processing the full signed
                # batch. Keep the prior refusal through completion of this sample.
                self.sample_readiness()
                read_hold_sampled = False
            if self.shared_ready(self.io.clock()):
                # Mark all grids at the same signed cutoff before any adaptive action.
                mark_at = (
                    overlap_result.checkpoint.cutoff
                    if adaptive is not None and overlap_result is not None
                    else self.io.clock()
                )
                self.evaluate_markets(plan, mark_at)
                if adaptive is not None and overlap_result is not None:
                    self._observe_epoch_timing(adaptive, plan, mark_at)
                    plan, authorization, routes = adaptive.advance(
                        overlap_result, plan, authorization, routes
                    )
                    self.latest_routes = routes
                    self._maintenance_window = (routes, deadline, authorization.expires_at)
                    if adaptive.pending:
                        next_reconcile = self.monotonic() + 0.25
            self.react(plan, authorization, routes, self.io.clock())
            # Service private evidence, STOP and the deadline between slow
            # operations. Never publish ACTIVE using a pre-operation sample.
            if current >= next_backup and next_backup < next_report:
                next_backup = self._periodic(
                    "backup", self.backup, next_backup, _RESTORE_PERIOD_SECONDS
                )
                continue
            if current >= next_report:
                next_report = self._periodic(
                    "report",
                    lambda: self.reports(int(current - started)),
                    next_report,
                    _REPORT_PERIOD_SECONDS,
                )
                continue
            current = self.monotonic()
            if current - last_publication >= _READINESS_PERIOD_SECONDS:
                shared = self.sample_readiness()
                self.status.update(
                    state="ACTIVE",
                    fill_reactions=self.fill_reactions,
                    orders=self.durable_orders(),
                    account_ready=shared,
                    private_ready=self.io.private_ready,
                    strategy=self.market_decisions,
                    telemetry=self.telemetry(),
                )
                # Terminal control publication supersedes the last optional display.
                # Keep sampling readiness even when less than one refresh remains.
                if deadline - self.monotonic() > _READINESS_PERIOD_SECONDS:
                    self._display.offer(self.status)
                last_publication = current
            self.sleep(_POLL_SECONDS)
        return "deadline"

    def resolve_stopped(self, grid_id: str | None = None) -> bool:
        api_by_symbol = {grid.symbol: self.io.rest for grid in self.runner.manifest.grids}
        complete = True
        for fact in self.runner.dispatch_journal.unresolved_for_campaign(
            self.campaign_id,
            self.runner.generation_id,
        ):
            if grid_id is None or fact.grid_id == grid_id:
                try:
                    self.runner.recover_command(fact.command_id, api_by_symbol, at=self.io.clock())
                except Exception:
                    complete = False
        for owner in self.runner.admission.order_owners():
            if (grid_id is not None and owner.grid_id != grid_id) or owner.venue_order_id is None:
                continue
            try:
                result = self.runner.cancellations.reconcile_stop(
                    owner.command_id,
                    api_by_symbol,
                    at=self.io.clock(),
                    clock=self.io.clock,
                )
                if result.status not in {"RECONCILED", "ALREADY_RECONCILED"}:
                    complete = False
            except Exception:
                complete = False
        return complete

    def _observe_deadline_stop(self, reason):
        # Exchange UTC can reach expiry just before the monotonic window.
        # Sample the durable STOP as a refusal and let cancellation proceed.
        if self.monitor is None or reason != "deadline" or self.monitor.finished:
            return False
        try:
            self.sample_readiness("account_stop")
            return True
        except Exception as exc:
            self.status["stop_observation_failure"] = type(exc).__name__
            return False

    def _finish_readiness(self, reason):
        if self.monitor is not None:
            try:
                self.monitor.finish(reason)
                snapshot = self.monitor.snapshot()
                readiness = snapshot["readiness"]
                intersection = (
                    readiness.get("intersection") if isinstance(readiness, dict) else None
                )
                self.status["readiness_passed"] = (
                    reason == "deadline"
                    and "stop_observation_failure" not in self.status
                    and snapshot["write_failures"] == 0
                    and isinstance(intersection, dict)
                    and intersection.get("passes_threshold") is True
                )
            except Exception as exc:
                # Telemetry loss revokes qualification, never cancellation.
                self.status["monitor_finish_failure"] = type(exc).__name__

    def closeout(self, routes, reason: str) -> bool:
        self.runner.admission.request_stop(grid_id=None, requested_at=self.io.clock())
        self.status.update(reason=reason, order_authority=False, readiness_passed=False)
        try:
            self.publish("STOPPING", orders=self.durable_orders())
        except Exception:
            # Display reconstruction reads and decodes the order journal.
            # Neither that work nor publication may obstruct cancellation.
            self.status["stop_publication_failed"] = True
        observing_stop = self._observe_deadline_stop(reason)
        if not observing_stop:
            self._finish_readiness(reason)
        if self.active_reads and not self.active_reads.drained(8.0):
            # STOP is already durable. A transport that violated its read budget
            # cannot grant authority or publish late data. Still attempt cancellation.
            self.status["interrupted_read_timeout"] = True
        reconciled = False
        for _ in range(_CLOSEOUT_ATTEMPTS):
            try:
                try:
                    self.poll_private()
                except (TestnetUserStreamInterrupted, ValueError):
                    # The signed REST closeout remains available even if a
                    # disconnected or malformed private stream cannot drain.
                    pass
                # Resolve uncertain sends before cancelling any newly bound order.
                self.resolve_stopped()
                self.runner.stop(grid_id=None, routes=routes, at=self.io.clock())
                terminal_orders = self.resolve_stopped()
                pump = getattr(self.io, "private", None)
                if terminal_orders and pump is not None and hasattr(pump, "seal_handoff"):
                    pump.seal_handoff()
                # Only a snapshot started after the last producer handoff
                # can certify closeout. Keep reconciling on earlier turns.
                pending = bool(getattr(pump, "pending_handoff", False))
                self.status["private_handoff_pending"] = pending
                result = self.reconcile()
                outstanding = self.runner.dispatch_journal.unresolved_for_campaign(
                    self.campaign_id,
                    self.runner.generation_id,
                )
                if (
                    terminal_orders
                    and not outstanding
                    and result.checkpoint.ready_for_admission
                    and self.io.rest.open_orders().body == []
                ):
                    # Preserve the normal retry delay and budget when frames remain.
                    if not pending:
                        reconciled = True
                        break
            except Exception as exc:
                try:
                    self.publish("STOPPING", last_closeout_failure=type(exc).__name__)
                except Exception:
                    self.status["stop_publication_failed"] = True
            self.sleep(1)
        if observing_stop:
            self._finish_readiness(reason)
        for execution_id, command_id in self.pending_reactions.items():
            self.record_reaction(execution_id, "STOPPED", reason, source_command_id=command_id)
        if self.status.get("interrupted_read_timeout"):
            reconciled = False
        if self._maintenance_task is not None:
            done = wait((self._maintenance_task,), timeout=8).done
            if not done or self._maintenance_task.exception() is not None:
                self.status["interrupted_maintenance_failure"] = True
                reconciled = False
        # STOP and the final signed overlap can outlive the last book.
        # Consume queued public frames with their original timestamps. A
        # missing feed must not prevent the terminal ledger from being written.
        try:
            self.poll_market()
        except Exception as exc:
            self.status["terminal_market_refresh_failure"] = type(exc).__name__
        self.reports(0, terminal=True)
        if self._maintenance_task is None or self._maintenance_task.done():
            self.backup()
        state = "STOPPED" if reconciled else "RECONCILIATION_REQUIRED"
        self.status.update(state=state, reconciled=reconciled)
        try:
            self.status.update(orders=self.durable_orders(), telemetry=self.telemetry())
        except Exception:
            self.status["stop_publication_failed"] = True
            self.status.pop("orders", None)
            self.status.pop("telemetry", None)
        if self.status.get("stop_publication_failed"):
            self.status["readiness_passed"] = False
        if self.private_geometry:
            stage, campaign_id, owner = self.private_identity
            errors = private_policy.review(self.path, stage, campaign_id, owner, self.status)
            self.status.update(
                readiness_passed=not errors,
                private_policy=private_policy.VERSION,
                qualification_failures=errors,
            )
        self.publish(state)
        return reconciled


def run_campaign(
    *,
    stage: str,
    manifest: TestnetAccountManifest,
    campaign_id: str,
    directory: Path,
    seconds: int,
    source_revision: str,
    io,
    power_guard=None,
    lock_root: Path | None = None,
    application_factory=CampaignApplication,
    retry=None,
    campaign_capture=None,
) -> bool:
    """Execute the same application used by the CLI with real or recorded venue I/O."""
    _validated_stage(stage, manifest, seconds)
    if directory.exists():
        raise CampaignBlocked("a new campaign requires a new state directory")
    owner = _account_owner(io.account_evidence)
    generation_id = io.generation.generation_id
    with (
        _account_authority(owner, campaign_id, root=lock_root) as authority,
        power_guard
        or (
            _hold_host_awake(keep_display_awake=stage == "stage-b-followon")
            if os.name == "nt"
            else nullcontext()
        ),
        ExitStack() as storage,
    ):
        if stage == "stage-b":
            manifest = _protect_stage_a_holdings(manifest, authority)
        five_custody = (
            _five_grid_predecessor(authority, owner) if stage == "stage-b-followon" else None
        )
        if five_custody:
            # The canonical strategy ceiling is 250. Earmark the remaining
            # 250 per grid outside active allocations, inaccessible to orders.
            five_custody["reserved_quote_by_grid"] = {g.grid_id: "250" for g in manifest.grids}
        verified_previous = None
        if stage in _PRIVATE_PREVIOUS:
            verified_previous = _require_previous_stage(stage, authority, retry=retry, owner=owner)
        predecessor = None
        if stage in private_policy.WINDOWS:
            previous = _read_json(authority)
            prior_path = Path(
                previous[
                    "source_directory"
                    if stage in private_policy.RESTORED_PREVIOUS and retry is None
                    else "evidence_directory"
                ]
            )
        if stage in private_policy.SUCCESSORS:
            allocation = manifest.grids[0].allocated_quote.decimal
            reserve = (
                stage == "t07btc3" and manifest.grids[0].allocation_id == "protected-btc-successor"
            )
            if reserve and allocation > 45:
                raise CampaignBlocked("protected successor exceeds quote limit")
            predecessor = testnet_recenter.handoff(
                prior_path,
                manifest.grids[0].symbol,
                observe=True,
                reserve_against=allocation if reserve else None,
            )
            if (
                predecessor["campaign_id"] != previous["campaign_id"]
                or len(predecessor["epochs"]) != private_policy.SUCCESSORS[stage]
            ):
                raise CampaignBlocked("successor history differs from account authority")
        protected_before = manifest.unallocated_quote.decimal
        opening, cursors = _observe_opening(io, manifest, generation_id)
        if _account_owner(opening) != owner:
            raise CampaignBlocked("authenticated account changed while preparing the campaign")
        if five_custody:
            testnet_recenter.check_opening(five_custody["balances"], opening.body["balances"])
            _verify_predecessor_cursors(io, manifest, generation_id, owner, five_custody, cursors)
        if stage in private_policy.WINDOWS:
            if stage in private_policy.ADAPTIVE_PREVIOUS:
                if (
                    not verified_previous
                    or verified_previous["campaign_id"] != previous["campaign_id"]
                    or verified_previous["campaign_id"] == campaign_id
                    or verified_previous["account_scope_id"] != testnet_account_scope_id(manifest)
                    or verified_previous["manifest"]["grids"] != [manifest.grids[0].to_payload()]
                ):
                    raise CampaignBlocked(
                        "follow-on rehearsal differs from verified ETH account or grid"
                    )
                previous_ledger = verified_previous
                if stage in private_policy.RESTORED_PREVIOUS:
                    from gridlab.runtime.testnet_exit_closeout import verify_opening

                    verify_opening(
                        verified_previous, campaign_id, cursors, opening.body["balances"]
                    )
            else:
                previous_ledger = _read_json(prior_path / "financial-terminal.json")
            testnet_recenter.check_opening(
                previous_ledger["observed_account_balances"], opening.body["balances"]
            )
            if stage == "t07auto":
                testnet_recenter.check_attribution(prior_path, previous_ledger)
                (previous_grid,) = previous_ledger["grids"]
                if (
                    previous_grid["symbol"] != "BTCUSDT"
                    or Decimal(previous_grid["balances"].get("BTC", "0")) != 0
                    or Decimal(previous_grid["balances"]["USDT"])
                    < manifest.grids[0].allocated_quote.decimal
                ):
                    raise CampaignBlocked("prior closed grid cannot fund protected ETH rehearsal")
        manifest = _resolve_manifest(manifest, opening)
        if stage == "t07final":
            if retry is None:
                retained = _retained_boundary(verified_previous, opening.body["balances"], cursors)
            else:
                retained = _retry_boundary(
                    verified_previous, opening.body["balances"], cursors, _read_json(authority)
                )
            protected_before = manifest.unallocated_quote.decimal
        directory.mkdir(parents=True, exist_ok=False)
        database = directory / "campaign.sqlite3"
        mode = storage.enter_context(new_campaign_journal(database))
        SQLiteTestnetAccountStore(database).pin_campaign(campaign_id, generation_id, manifest)
        SQLiteTestnetAdmissionStore(database).initialize_campaign(
            campaign_id,
            generation_id,
            initialized_at=io.clock(),
            campaign_limits=(
                TestnetCampaignLimits(
                    "testnet-five-grid-limits/v2"
                    if any(grid.symbol == "BNBUSDT" for grid in manifest.grids)
                    else "testnet-five-grid-limits/v1"
                )
                if stage == "stage-b-followon"
                else TestnetCampaignLimits()
            ),
        )
        application = None

        def guard(grid_id, command, at):
            if application is None:
                raise CampaignBlocked("the campaign host has not acquired placement authority")
            application.placement_guard(grid_id, command, at)

        runner = TestnetCampaignRunner(
            database,
            campaign_id=campaign_id,
            generation_id=generation_id,
            clock=io.clock,
            placement_guard=guard,
        )
        runner.settlement.pin_opening_custody(_state_from_receipt(opening, runner))
        application = application_factory(
            directory, campaign_id, source_revision, io, runner, cursors
        )
        if campaign_capture is not None:
            application.campaign_capture = campaign_capture
            io.bind_capture(campaign_capture)
        application.private_geometry = stage in _PRIVATE_PREVIOUS
        application.private_identity = stage, campaign_id, owner
        if stage == "t07final":
            application.status["retained_custody"] = retained
            _write_json(directory / "retained-custody.json", retained)
        if five_custody:
            application.status["retained_custody"] = five_custody
            _write_json(directory / "retained-custody.json", five_custody)
        if predecessor:
            application.status["predecessor"] = predecessor
        if stage in private_policy.RESTORED_PREVIOUS:
            if verified_previous is None:
                raise CampaignBlocked("restored exit handoff missing from campaign status")
            application.status["restored_exit"] = {
                key: verified_previous[key]
                for key in ("campaign_id", "source_campaign", "projection", "exit_cursor")
            }
        application.observe(opening)
        _write_json(
            directory / "opening.json",
            {
                "journal_mode": mode,
                "campaign_id": campaign_id,
                "generation_id": generation_id,
                "stage": stage,
                "opening_trade_cursors": cursors,
                "manifest": manifest.to_payload(),
                "protected_quote_usdt": format(protected_before, "f"),
                "account_owner": owner,
            },
        )
        application.publish("PREFLIGHT")
        try:
            if _stop_for_capture_failure(application):
                raise CampaignBlocked("capture failure prevents START")
            plan = application.preview(seconds)
            authorization = application.confirm(plan, seconds)
            if _stop_for_capture_failure(application):
                raise CampaignBlocked("capture failure prevents route creation")
            if predecessor or application.adaptive:
                now = io.clock()
                budget = AccountEpochBudget(authority, now)
                if not budget.available(now):
                    if stage != "stage-b-followon":
                        raise CampaignBlocked("Testnet account transition budget unavailable")
                    # The follow-on may observe without rotating. The same durable
                    # budget still gates every successor reservation and activation.
                    application.status["adaptation_budget_initially_available"] = False
                application.epoch_budget = budget
            routes = io.make_routes(plan.preview_set, authorization)
        except (Exception, KeyboardInterrupt) as exc:
            application.publish(
                "PREVIEW_REFUSED",
                reason=type(exc).__name__,
                detail=str(exc) if isinstance(exc, CampaignBlocked) else None,
            )
            raise
        _write_json(
            directory / "authorization.json",
            {
                "authorization_id": authorization.authorization_id,
                "original_deadline": authorization.expires_at.identity_payload(),
                "generation": io.generation.to_payload(),
                "grids": {
                    gid: auth.to_payload() for gid, auth in authorization.grid_authorizations
                },
            },
        )
        if predecessor:
            (grid,) = plan.preview_set.grids
            budget.reserve(
                campaign_id, predecessor["epochs"][-1], grid.preview.epoch_id, io.clock()
            )
            budget.check_activation_day(io.clock())
        _write_json(authority, {"campaign_id": campaign_id, "active": True, "stage": stage})
        reason = "runtime_interrupted"
        try:
            reason = application.run_active(plan, authorization, routes)
        except (Exception, KeyboardInterrupt) as exc:
            reason = type(exc).__name__
            # Retain code locations, never stack locals, signed URLs or payloads.
            frame = exc.__traceback__
            while frame is not None:
                module = frame.tb_frame.f_globals.get("__name__", "")
                if isinstance(module, str) and module.startswith("gridlab."):
                    application.status["failure_site"] = {
                        "module": module,
                        "function": frame.tb_frame.f_code.co_name,
                        "line": frame.tb_lineno,
                    }
                    # Preserve the caller of shared guards, without exception text or locals.
                    sites = application.status.setdefault("failure_sites", [])
                    sites.append(application.status["failure_site"])
                    del sites[:-6]
                frame = frame.tb_next
            if isinstance(exc, CampaignBlocked):
                application.status["detail"] = str(exc)
        finally:
            clean = application.closeout(application.latest_routes or routes, reason)
            if clean:
                retained_quote = sum(
                    (
                        amount.decimal
                        for _, balances in application.last_checkpoint.grid_balances
                        for asset, amount in balances
                        if asset == "USDT"
                    ),
                    protected_before,
                )
                _write_json(
                    authority,
                    {
                        "campaign_id": campaign_id,
                        "active": False,
                        "stage": stage,
                        "duration_seconds": seconds,
                        "evidence_directory": str(directory.resolve()),
                        "qualified": reason == "deadline"
                        and application.status.get("readiness_passed") is True,
                        "readiness_passed": application.status.get("readiness_passed") is True,
                        "minimum_unallocated_quote": format(retained_quote, "f"),
                        **({"retained_custody": retained} if stage == "t07final" else {}),
                        **({"retained_custody": five_custody} if five_custody else {}),
                    },
                )
        return clean and reason == "deadline"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "start", "status", "stop", "reconcile"):
        command = commands.add_parser(name)
        command.add_argument("--directory", type=Path, required=True)
    run = commands.choices["run"]
    run.add_argument("--stage", choices=tuple(_STAGES), required=True)
    run.add_argument("--manifest", type=Path, required=True)
    run.add_argument("--source-revision", required=True)
    run.add_argument("--seconds", type=int)
    run.add_argument("--operator-managed-power", action="store_true")
    run.add_argument(
        "--retry-evidence", nargs=2, type=Path, metavar=("PREVIOUS_PASS", "FAILED_ATTEMPT")
    )
    for action in ("run", "reconcile"):
        commands.choices[action].add_argument("--reference-utc", action="store_true")
    run.add_argument("--credential-file", type=Path)
    run.add_argument("--capture-directory", type=Path)
    commands.choices["reconcile"].add_argument("--credential-file", type=Path)
    start = commands.choices["start"]
    start.add_argument("--preview-digest", required=True)
    start.add_argument("--operator", required=True)
    start.add_argument("--automatic-adaptation", action="store_true")
    commands.choices["stop"].add_argument("--grid")
    args = parser.parse_args(argv)
    directory = args.directory.resolve()
    if args.command == "status":
        print(json.dumps(_display_status(directory), indent=2, sort_keys=True))
        return 0
    if args.command == "start":
        preview = _read_json(directory / "preview.json")
        if args.preview_digest != preview.get("preview_set_digest") or not args.operator.strip():
            parser.error("START requires the exact preview digest and an operator identifier")
        from gridlab.runtime.testnet_campaign_session import ADAPTATION_POLICY

        _new_json(
            directory / "start.json",
            {
                **({"adaptation_policy": ADAPTATION_POLICY} if args.automatic_adaptation else {}),
                "preview_set_digest": args.preview_digest,
                "operator_id": args.operator.strip(),
            },
        )
        return 0
    if args.command == "stop":
        from gridlab.runtime.testnet_application import _utc_now

        database = directory / "campaign.sqlite3"
        if not database.is_file():
            parser.error("campaign database does not exist")
        SQLiteTestnetAdmissionStore(database).request_stop(
            grid_id=args.grid, requested_at=_utc_now()
        )
        return 0
    if args.credential_file is not None and args.credential_file.name != ".env.testnet.local":
        parser.error("--credential-file must name the approved ignored .env.testnet.local")
    if args.command == "reconcile":
        manifest = TestnetAccountManifest.from_payload(
            _read_json(directory / "opening.json")["manifest"]
        )
    else:
        if re.fullmatch(r"[a-f0-9]{40}", args.source_revision) is None:
            parser.error("--source-revision requires a full Git SHA")
        manifest = load_testnet_account_manifest(args.manifest, executable_campaign=True)
        seconds = args.seconds if args.seconds is not None else _STAGES[args.stage][1]
        _validated_stage(args.stage, manifest, seconds)
    raw = EnvironmentTestnetCredentialProvider(args.credential_file).load()
    credential = BinanceTestnetCredential(raw.api_key, raw.api_secret, raw.credential_version)
    from gridlab.runtime.testnet_campaign_venue import compose_testnet_campaign_io

    try:
        options = {}
        power = None
        if args.command == "run" and args.operator_managed_power:
            if os.name != "nt" or args.stage not in (*_PRIVATE_PREVIOUS, "stage-b-followon"):
                raise CampaignBlocked("operator-managed power requires a private Windows campaign")
            power = _hold_host_awake(operator_managed_power=True)
        if args.reference_utc:
            from gridlab.runtime.testnet_private_host import reference_clock

            options["local_clock"] = reference_clock()
        with ExitStack() as capture_resources:
            campaign_capture = None
            capture_directory = getattr(args, "capture_directory", None)
            if capture_directory is not None:
                from gridlab.runtime.binance_public import BinancePublicMarketDataEnvironment
                from gridlab.runtime.binance_safety_source import (
                    BinanceSafetySourceCollector, UrllibBinanceSafetyRestTransport,
                )
                from gridlab.runtime.campaign_capture import CampaignCapture, seal_testnet_journal
                from gridlab.runtime.paper_clock import calibrate_paper_clock
                from gridlab.runtime.paper_launch import _safety_source_policy

                if capture_directory.resolve().is_relative_to(directory):
                    raise ValueError("use a capture directory outside the new campaign directory")
                collector = BinanceSafetySourceCollector(
                    transport=UrllibBinanceSafetyRestTransport(), policy=_safety_source_policy(),
                )
                capture_clock = calibrate_paper_clock(collector.sample_server_time)
                campaign_capture = capture_resources.enter_context(CampaignCapture(
                    capture_directory, BinancePublicMarketDataEnvironment.TESTNET,
                    tuple(grid.symbol for grid in manifest.grids), clock=capture_clock.now,
                ))
            io = compose_testnet_campaign_io(profiles=manifest.grids, credential=credential, **options)
            campaign_id = uuid4().hex if args.command == "run" else None
            try:
                if args.command == "reconcile":
                    clean = recover_for_closeout(directory, io, application_factory=CampaignApplication)
                else:
                    clean = run_campaign(
                        stage=args.stage,
                        manifest=manifest,
                        campaign_id=campaign_id,
                        directory=directory,
                        seconds=seconds,
                        source_revision=args.source_revision,
                        io=io,
                        power_guard=power,
                        retry=args.retry_evidence,
                        campaign_capture=campaign_capture,
                    )
            finally:
                io.close()
                database = directory / "campaign.sqlite3"
                if capture_directory is not None and database.is_file():
                    seal_testnet_journal(
                        database, capture_directory, campaign_id, io.generation.generation_id
                    )
        if campaign_capture is not None and campaign_capture.failed.is_set():
            raise CampaignBlocked("capture failure at campaign shutdown")
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, ObservationBlocked) and str(exc) == "Windows AC power is not confirmed":
            print(
                "Windows could not confirm AC power. Connect the charger before starting a Testnet campaign."
            )
        elif isinstance(exc, TestnetApiError) and exc.error_code == -1021:
            print(
                "Spot Testnet rejected the signed timestamp (-1021). Check system clock synchronization. "
                "Review campaign status and reconcile any existing orders before retrying."
            )
        else:
            print(
                f"Testnet campaign could not complete ({type(exc).__name__}). Review local campaign status."
            )
        return 1
    return 0 if clean else 1


if __name__ == "__main__":
    raise SystemExit(main())
