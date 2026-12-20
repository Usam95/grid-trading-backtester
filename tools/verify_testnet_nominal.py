"""Run the real local Testnet CampaignApplication on a signed fixture transport.

No venue/network adapter is constructed.  The runtime clocks are real UTC and
monotonic clocks; fixture REST and private-frame receipts are stamped when the
fixture delivers them.  The default Stage A (two grids) run is intentionally
short.  Stage B remains governed by the application's exact five-grid,
21,600-second acceptance rule and is not shortened here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from collections import Counter
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from statistics import median
from types import SimpleNamespace
from typing import Mapping, NotRequired, TypedDict
from uuid import uuid4

STAGE_ROOT = Path(__file__).resolve().parents[1]
STAGED_SRC = STAGE_ROOT / "gridlab" / "src"
STAGED_TESTS = STAGE_ROOT / "gridlab" / "tests"
for _import_root in (STAGED_TESTS, STAGED_SRC):
    if str(_import_root) in sys.path:
        sys.path.remove(str(_import_root))
    sys.path.insert(0, str(_import_root))

from gridlab.canonical.events import DomainTime  # noqa: E402
from gridlab.canonical.safety import ClockEvidence, EvidenceCondition  # noqa: E402
from gridlab.canonical.values import ExactDecimal  # noqa: E402
from gridlab.runtime.market_data import BestBidOffer  # noqa: E402
from gridlab.runtime.testnet import TestnetGenerationLedger  # noqa: E402
from gridlab.runtime.testnet_account_store import testnet_account_scope_id  # noqa: E402
from gridlab.runtime.testnet_campaign_application import (  # noqa: E402
    CampaignApplication,
    run_campaign,
)
from gridlab.runtime.testnet_campaign_control import _account_owner  # noqa: E402
from gridlab.runtime.testnet_profiles import load_testnet_account_manifest  # noqa: E402
from gridlab.runtime.testnet_report_liveness import verify_testnet_backup_for_restore  # noqa: E402
from gridlab.runtime.testnet_user_stream import TestnetUserDataFrame  # noqa: E402
from test_testnet_campaign_application import (  # noqa: E402
    FixtureVenue,
    account_marker,
    main as campaign_main,
)
from test_ticket167_testnet_symbol_decisions import _rules, _window  # noqa: E402

SOURCE_FILES = (
    "testnet_campaign_application.py",
    "testnet_campaign_runner.py",
    "testnet_campaign_settlement.py",
    "testnet_campaign_ingress.py",
    "testnet_observation_monitor.py",
    "testnet_report_liveness.py",
)
UTC = timezone.utc


class _Event(TypedDict, total=False):
    type: str
    requests: list[dict[str, int | str]]
    late_ms: float


class _Schedule(TypedDict):
    batches: int
    requests: int
    by_operation: dict[str, dict[str, object]]
    owner_loop_lateness_ms_p95: float | None
    owner_loop_lateness_ms_max: float | None
    note: str


class _AccountReads(TypedDict):
    authenticated_signed_request_count: int
    all_fixture_rest_requests: int
    account_read_batch_count: int
    application_final_account_poll: object
    read_scheduling: _Schedule
    observed_request_latency_ms: dict[str, float | None]
    api_weight: str
    wire_send_and_network_latency: str


class _Monitor(TypedDict):
    periodic_checkpoints: dict[str, object]
    write_failures: int | None
    sample_count: int | None
    duration_seconds: int | None
    components: object
    per_grid: object
    missed_intervals: object
    first_hour_checkpoint: object


class _NominalReport(TypedDict):
    schema_version: str
    mode: str
    started_at_utc: str
    finished_at_utc: str
    actual_wall_elapsed_seconds: float
    requested_active_seconds: int
    stage: str
    source_git_reference: str
    power_guard: str
    source_git_reference_interpretation: str
    grid_count: int
    symbols: list[str]
    actual_clocks: dict[str, str]
    outcome: dict[str, object]
    readiness: dict[str, dict[str, object]] | None
    monitor: _Monitor
    private_stream: dict[str, object]
    account_reads: _AccountReads
    event_counts: dict[str, int]
    restore: Mapping[str, object] | None
    source_sha256_at_start: dict[str, str]
    limitations: list[str]
    source_sha256_at_report_completion: NotRequired[dict[str, str]]
    input_tree_sha256: NotRequired[str]
    inputs_stable: NotRequired[bool]
    nominal_runtime_checks_passed: NotRequired[bool]


def _git_revision() -> str:
    git_root = next(
        (
            candidate
            for candidate in (STAGE_ROOT, *STAGE_ROOT.parents)
            if (candidate / ".git").exists()
        ),
        None,
    )
    if git_root is None:
        raise RuntimeError("could not find a Git checkout above the tool")
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=git_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class CurrentClockFixtureVenue(FixtureVenue):
    """Existing authenticated REST fixture with receipt-time clock behavior."""

    def __init__(self, manifest, directory):
        self.request_timings: list[dict[str, str | float]] = []
        self.private_frames_delivered = 0
        super().__init__(manifest, directory)
        # Pin the fixture generation to the actual opening REST receipt, not
        # the historical test module's frozen NOW constant.
        self.generation = TestnetGenerationLedger(self.credential).establish(
            account_marker(self.account_evidence.body, ()),
            at=self.account_evidence.received_at,
        )
        self._private_seen = self.clock()
        self._private_next = time.monotonic()
        self._clock_observation = self._make_clock_observation(self.clock())
        self._market_sequences: dict[str, int] = {}
        for profile in manifest.grids:
            rules = _rules(profile.symbol, self.clock())
            if profile.symbol == "BTCUSDT":
                rules = replace(
                    rules,
                    evidence=replace(
                        rules.evidence,
                        minimum_price=ExactDecimal.parse("0.10", kind="price"),
                    ),
                )
            self.grids[profile.grid_id] = SimpleNamespace(
                profile=profile,
                rules=rules,
                proposal_inputs=self._market_inputs(profile, rules),
            )

    def clock(self) -> DomainTime:
        return DomainTime(datetime.now(tz=UTC))

    @property
    def private_observed_at(self):
        return self._private_seen

    @property
    def clock_evidence(self):
        return self._clock_observation

    def _make_clock_observation(self, received: DomainTime) -> ClockEvidence:
        sent = DomainTime(received.value - timedelta(milliseconds=5))
        return ClockEvidence(
            "clock-evidence/v1",
            EvidenceCondition.HEALTHY,
            sent,
            received,
            received,
            ExactDecimal.parse("0.005", kind="duration_seconds"),
            False,
            "sha256:" + "1" * 64,
        )

    def poll(self):
        # A fresh fixture clock response is observed before Application samples
        # its decision time; retain that receipt instead of backdating a value.
        self._clock_observation = self._make_clock_observation(self.clock())

    def _market_inputs(self, profile, rules):
        def inputs(at):
            sequence = int(at.value.timestamp() // 60)
            window = _window(
                profile.symbol,
                f"fixture-market-{profile.symbol}",
                at,
                sequence * 10,
            )
            reference = (
                Decimal("1550") if profile.symbol == "ETHUSDT" else Decimal("51282.05")
            )
            window = replace(
                window,
                candles=tuple(
                    replace(
                        candle,
                        open=ExactDecimal.parse(format(reference, "f"), kind="price"),
                        high=ExactDecimal.parse(
                            format(reference * Decimal("1.001"), "f"), kind="price"
                        ),
                        low=ExactDecimal.parse(
                            format(reference * Decimal("0.999"), "f"), kind="price"
                        ),
                        close=ExactDecimal.parse(format(reference, "f"), kind="price"),
                    )
                    for candle in window.candles
                ),
            )
            price = reference
            quote = BestBidOffer(
                "market-bbo/v1",
                "fixture-depth",
                sequence,
                profile.symbol,
                at,
                at,
                format(price - Decimal("0.01"), "f"),
                "1",
                format(price + Decimal("0.01"), "f"),
                "1",
            )
            return SimpleNamespace(
                candles=window,
                rules=rules,
                best_bid_offer=quote,
                refusal_reason=None,
            )

        return inputs

    def request(self, method, path, *, query="", **kwargs):
        sent_at = self.clock().value.isoformat()
        started = time.perf_counter()
        response = super().request(method, path, query=query, **kwargs)
        self.request_timings.append(
            {
                "method": method,
                "path": path,
                "started_at_utc": sent_at,
                "received_at_utc": self.clock().value.isoformat(),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            }
        )
        return response

    def sleep(self, seconds):
        time.sleep(seconds)
        self.seconds += seconds
        preview = self.directory / "preview.json"
        if preview.is_file() and not (self.directory / "start.json").is_file():
            digest = json.loads(preview.read_text(encoding="utf-8"))[
                "preview_set_digest"
            ]
            if (
                campaign_main(
                    [
                        "start",
                        "--directory",
                        str(self.directory),
                        "--preview-digest",
                        digest,
                        "--operator",
                        "offline-fixture-operator",
                    ]
                )
                != 0
            ):
                raise RuntimeError("fixture could not confirm digest-bound START")

    def drain_private(self):
        # User-stream transport liveness is represented by distinct, delivered
        # fixture protocol frames stamped at delivery.  Unknown non-business
        # frames update source liveness but cannot create a fill or a decision.
        now = time.monotonic()
        if now < self._private_next:
            return ()
        self._private_next = now + 1.0
        received = self.clock()
        event = {"e": "fixtureHeartbeat", "E": int(received.value.timestamp() * 1000)}
        message = {"event": event}
        self._private_seen = received
        self.private_frames_delivered += 1
        return (
            TestnetUserDataFrame(
                json.dumps(message, separators=(",", ":")),
                message,
                event,
                1,
                received,
            ),
        )


def _percentile(samples: list[float], percentile: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    index = min(
        len(ordered) - 1, max(0, int((len(ordered) - 1) * percentile + 0.999999))
    )
    return round(ordered[index], 3)


def _read_events(path: Path) -> list[_Event]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _read_scheduling_summary(batches: list[_Event]) -> _Schedule:
    requests = [
        request
        for batch in batches
        for request in batch.get("requests", [])
        if isinstance(request, dict)
    ]
    by_operation: dict[str, dict[str, object]] = {}
    for operation in sorted(
        {str(request.get("operation", "unknown")) for request in requests}
    ):
        selected = [
            request
            for request in requests
            if str(request.get("operation", "unknown")) == operation
        ]
        outcomes = Counter(
            str(request.get("outcome", "unknown")) for request in selected
        )
        schedule_to_invoke = [
            (int(request["invoked_utc_ns"]) - int(request["scheduled_utc_ns"]))
            / 1_000_000
            for request in selected
            if request.get("invoked_utc_ns") and request.get("scheduled_utc_ns")
        ]
        invoke_to_return = [
            (int(request["returned_utc_ns"]) - int(request["invoked_utc_ns"]))
            / 1_000_000
            for request in selected
            if request.get("returned_utc_ns") and request.get("invoked_utc_ns")
        ]
        by_operation[operation] = {
            "scheduled": sum("scheduled_utc_ns" in request for request in selected),
            "invoked": sum("invoked_utc_ns" in request for request in selected),
            "completed_with_receipt": outcomes.get("received", 0),
            "superseded_or_interrupted": sum(
                count
                for outcome, count in outcomes.items()
                if outcome in {"superseded", "deadline", "account_stop", "grid_stop"}
            ),
            "outcomes": dict(sorted(outcomes.items())),
            "schedule_to_invoke_ms_p95": _percentile(schedule_to_invoke, 0.95),
            "invoke_to_return_ms_p95": _percentile(invoke_to_return, 0.95),
        }
    owner_lateness = [float(batch.get("late_ms", 0.0)) for batch in batches]
    return {
        "batches": len(batches),
        "requests": len(requests),
        "by_operation": by_operation,
        "owner_loop_lateness_ms_p95": _percentile(owner_lateness, 0.95),
        "owner_loop_lateness_ms_max": round(max(owner_lateness), 3)
        if owner_lateness
        else None,
        "note": "timestamps are application scheduling/invocation/receipt records; fixture transport has no venue wire-send time",
    }


def _input_digest() -> str:
    paths = [
        Path(__file__).resolve(),
        STAGE_ROOT / "gridlab/examples/testnet-multi-grid/supervised/stage-a.json",
    ]
    for root in (STAGED_SRC, STAGED_TESTS):
        paths.extend(root.rglob("*.py"))
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(STAGE_ROOT).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _checkpoint_inventory(directory: Path, terminal: dict, seconds: int) -> dict:
    """Verify periodic readiness files independently from the in-memory counter."""
    # Short Stage A windows publish at their own deadline.
    period = min(seconds, 300)
    expected = seconds // period
    valid = (
        terminal.get("duration_seconds") == seconds
        and terminal.get("checkpoint_seconds") == period
        and terminal.get("checkpoint_count")
        == terminal.get("checkpoints_expected")
        == expected
        and bool(terminal.get("started_at_utc"))
        and not terminal.get("monitor_error")
    )
    hashes = {}
    for index in range(1, expected + 1):
        elapsed = index * period
        path = directory / f"readiness.checkpoint-{elapsed:05d}.json"
        try:
            raw = path.read_bytes()
            item = json.loads(raw)
        except (OSError, ValueError):
            valid = False
            continue
        hashes[path.name] = hashlib.sha256(raw).hexdigest()
        if not (
            isinstance(item, dict)
            and item.get("state") == "checkpoint"
            and item.get("checkpoint_count") == index
            and item.get("elapsed_seconds") == elapsed
            and item.get("duration_seconds") == seconds
            and item.get("started_at_utc") == terminal.get("started_at_utc")
        ):
            valid = False
    return {"expected": expected, "sha256": hashes, "complete": valid}


def execute(*, seconds: int, output: Path, work_root: Path) -> _NominalReport:
    revision = _git_revision()
    inputs = _input_digest()
    if output.exists():
        raise FileExistsError("refusing to overwrite nominal evidence output")
    if work_root.exists():
        raise FileExistsError("refusing to reuse nominal fixture work directory")
    work_root.mkdir(parents=True)
    manifest = load_testnet_account_manifest(
        STAGE_ROOT
        / "gridlab"
        / "examples"
        / "testnet-multi-grid"
        / "supervised"
        / "stage-a.json",
        executable_campaign=True,
    )
    campaign_id = f"nominal-{uuid4().hex}"
    io = CurrentClockFixtureVenue(manifest, work_root / "campaign")
    source_start = {
        name: _sha256(STAGED_SRC / "gridlab" / "runtime" / name)
        for name in SOURCE_FILES
    }
    wall_started = time.monotonic()
    started_at = io.clock().value.isoformat()
    clean = False
    failure_type = None
    failure_message = None
    try:

        def application_factory(*args):
            return CampaignApplication(
                *args,
                monotonic=time.monotonic,
                sleep=io.sleep,
            )

        clean = run_campaign(
            stage="stage-a",
            manifest=manifest,
            campaign_id=campaign_id,
            directory=work_root / "campaign",
            seconds=seconds,
            source_revision=revision,
            io=io,
            lock_root=work_root / "authority",
            application_factory=application_factory,
            power_guard=nullcontext(),
        )
    except (
        Exception
    ) as exc:  # evidence report retains a type, never raw fixture secrets
        failure_type = type(exc).__name__
        failure_message = "Offline fixture run failed. See failure_type."
    elapsed = time.monotonic() - wall_started
    campaign_dir = work_root / "campaign"
    status_path = campaign_dir / "status.json"
    status = (
        json.loads(status_path.read_text(encoding="utf-8"))
        if status_path.is_file()
        else {}
    )
    readiness_path = campaign_dir / "readiness.json"
    readiness = (
        json.loads(readiness_path.read_text(encoding="utf-8"))
        if readiness_path.is_file()
        else {}
    )
    events = _read_events(campaign_dir / "events.jsonl")
    event_counts = Counter(str(event.get("type", "unknown")) for event in events)
    read_batches = [
        event for event in events if event.get("type") == "account_read_batch"
    ]
    completion = status.get("telemetry", {}).get("account_poll", {})
    timings = [float(item["elapsed_ms"]) for item in io.request_timings]
    before_manifest = (
        json.loads((campaign_dir / "opening.json").read_text(encoding="utf-8"))
        if (campaign_dir / "opening.json").is_file()
        else {}
    )
    restored = None
    backups = (
        sorted((campaign_dir / "backups").glob("*.json"))
        if (campaign_dir / "backups").is_dir()
        else []
    )
    if backups and before_manifest:
        restored_path = work_root / "restored-campaign.sqlite3"
        backup = verify_testnet_backup_for_restore(
            backups[-1],
            expected_account_scope_id=testnet_account_scope_id(manifest),
            expected_campaign_id=campaign_id,
            expected_generation_id=io.generation.generation_id,
            expected_manifest_id=json.loads(
                (campaign_dir / "preview.json").read_text()
            )["manifest_id"],
            restore_to=restored_path,
        )
        restored = {
            "checksum_verified": True,
            "restored_sqlite_bytes": restored_path.stat().st_size,
            "backup_compressed_bytes": backup.byte_length,
            "campaign_id_matches": backup.campaign_id == campaign_id,
            "generation_matches": backup.generation_id == io.generation.generation_id,
        }
    checkpoints = _checkpoint_inventory(campaign_dir, readiness, seconds)
    active_authority_path = (
        work_root / "authority" / f"{_account_owner(io.account_evidence)}.json"
    )
    authority = (
        json.loads(active_authority_path.read_text(encoding="utf-8"))
        if active_authority_path.is_file()
        else {}
    )
    result: _NominalReport = {
        "schema_version": "testnet-offline-nominal/v1",
        "mode": "offline real CampaignApplication with signed REST fixture and fixture private stream",
        "started_at_utc": started_at,
        "finished_at_utc": io.clock().value.isoformat(),
        "actual_wall_elapsed_seconds": round(elapsed, 3),
        "requested_active_seconds": seconds,
        "stage": "stage-a",
        "source_git_reference": _git_revision(),
        "power_guard": "simulated for local fixture only",
        "source_git_reference_interpretation": "Repository HEAD is a Git reference only. Staged runtime files are fingerprinted on disk at run start and report completion; the hashes do not prove Python imported-byte identity.",
        "grid_count": len(manifest.grids),
        "symbols": sorted(profile.symbol for profile in manifest.grids),
        "actual_clocks": {
            "system_utc_receipt_clock": "datetime.now(timezone.utc), sampled at each fixture REST/private delivery",
            "scheduler_clock": "time.monotonic(), no virtual-time advancement",
            "fixture_sleep": "time.sleep(seconds)",
            "private_receipts": "fresh fixture protocol frame at up to one-second cadence; no status-only timestamp renewal",
            "market_receipts": "candle and BBO receipts generated for each current UTC market request; one fixed current exchange-rules receipt per symbol pinned for this fixture run",
        },
        "outcome": {
            "clean_deadline_closeout": clean,
            "failure_type": failure_type,
            "failure_message": failure_message,
            "runtime_state": status.get("state"),
            "readiness_passed": status.get("readiness_passed"),
            "order_authority_after_closeout": status.get("order_authority"),
            "authority_active_after_closeout": authority.get("active"),
            "authority_readiness_passed": authority.get("readiness_passed"),
            "orders": len(status.get("orders", [])),
        },
        "readiness": readiness.get("readiness"),
        "monitor": {
            "periodic_checkpoints": checkpoints,
            "write_failures": readiness.get("write_failures"),
            "sample_count": readiness.get("samples"),
            "duration_seconds": readiness.get("duration_seconds"),
            "components": readiness.get("health"),
            "per_grid": readiness.get("readiness"),
            "missed_intervals": readiness.get("missed_intervals"),
            "first_hour_checkpoint": readiness.get("first_hour_checkpoint"),
        },
        "private_stream": {
            "fixture_frames_delivered": io.private_frames_delivered,
            "last_frame_receipt_at_utc": io.private_observed_at.value.isoformat(),
            "frame_kind": "unknown non-business fixture protocol heartbeat",
            "financial_observations_created": 0,
        },
        "account_reads": {
            "authenticated_signed_request_count": sum(
                1 for item in io.request_timings if item["path"] == "/api/v3/account"
            ),
            "all_fixture_rest_requests": len(io.request_timings),
            "account_read_batch_count": len(read_batches),
            "application_final_account_poll": completion,
            "read_scheduling": _read_scheduling_summary(read_batches),
            "observed_request_latency_ms": {
                "p50": round(median(timings), 3) if timings else None,
                "p95": _percentile(timings, 0.95),
                "max": round(max(timings), 3) if timings else None,
            },
            "api_weight": "not measured; fixture does not emulate Binance weight headers",
            "wire_send_and_network_latency": "not measured; no venue network exists",
        },
        "event_counts": dict(sorted(event_counts.items())),
        "restore": restored,
        "source_sha256_at_start": source_start,
        "limitations": [
            "The executable campaign's 99% readiness is a fixture-path runtime observation, not venue readiness or authorization to trade.",
            "Only the exact two-grid Stage A symbol set was run. Stage B enforces its complete five-grid 21,600-second duration; no guard or authority limit was changed to shorten it.",
            "The fixture produces no economic executions, so settlement code is invoked for reconciliation/closeout but fill settlement latency and paired-cycle behavior are not measured here.",
            "The 60-second default active interval is too short to represent the six-hour Stage B acceptance window or multi-hour stability.",
            "Account API weight, real transport wire time, public-feed continuity, and production/Testnet venue behavior are outside this fixture.",
        ],
    }
    result["source_sha256_at_report_completion"] = {
        name: _sha256(STAGED_SRC / "gridlab" / "runtime" / name)
        for name in SOURCE_FILES
    }
    result["input_tree_sha256"] = inputs
    result["inputs_stable"] = (
        _input_digest() == inputs and result["source_git_reference"] == revision
    )
    result["nominal_runtime_checks_passed"] = bool(
        clean
        and result["inputs_stable"]
        and checkpoints["complete"]
        and result["source_sha256_at_report_completion"] == source_start
        and status.get("terminal_report_manifest")
        and status.get("state") == "STOPPED"
        and status.get("readiness_passed") is True
        and status.get("order_authority") is False
        and authority.get("active") is False
        and restored is not None
        and restored.get("checksum_verified") is True
        and restored.get("campaign_id_matches") is True
        and restored.get("generation_matches") is True
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return result


def render_markdown(data: _NominalReport, path: Path) -> None:
    outcome = data["outcome"]
    readiness = data.get("readiness") or {}
    account = data["account_reads"]
    intersection = readiness.get("intersection", {})
    operations = account["read_scheduling"].get("by_operation", {})

    def completed(operation: str):
        return operations.get(operation, {}).get(
            "completed_with_receipt", "unavailable"
        )

    restore = data.get("restore")
    rows = [
        "# Offline nominal Testnet readiness run",
        "",
        "## Observed outcome",
        "",
        f"- Mode: {data['mode']}",
        f"- Scope: {data['stage']} with {data['grid_count']} grids ({', '.join(data['symbols'])})",
        f"- Active interval: {data['requested_active_seconds']} s; wall elapsed including preview and closeout: {data['actual_wall_elapsed_seconds']} s",
        f"- Clean deadline closeout: {outcome['clean_deadline_closeout']}; runtime state: `{outcome['runtime_state']}`; readiness passed: {outcome['readiness_passed']}",
        f"- Readiness intersection: {readiness.get('intersection', {}).get('ready_percent_of_campaign')}% ready, {readiness.get('intersection', {}).get('unknown_observed_seconds')} s unknown, 99% threshold passed for this short window: {readiness.get('intersection', {}).get('passes_threshold')}",
        f"- Readiness samples: {data['monitor'].get('sample_count')}; write failures: {data['monitor'].get('write_failures')}",
        f"- Periodic checkpoint inventory complete: {data['monitor'].get('periodic_checkpoints', {}).get('complete', 'unavailable')}",
        f"- First-hour checkpoint: {data['monitor'].get('first_hour_checkpoint')}",
        f"- Current-time private fixture frames: {data['private_stream']['fixture_frames_delivered']}; financial observations: {data['private_stream']['financial_observations_created']}",
        f"- Signed fixture `/api/v3/account` receipts: {account['authenticated_signed_request_count']}; campaign account-read batches: {account['account_read_batch_count']}",
        f"- Owner-loop read lateness p95/max: {account['read_scheduling']['owner_loop_lateness_ms_p95']}/{account['read_scheduling']['owner_loop_lateness_ms_max']} ms; operation counts are in JSON.",
        f"- Fixture REST-call latency p50/p95/max: {account['observed_request_latency_ms']['p50']}/{account['observed_request_latency_ms']['p95']}/{account['observed_request_latency_ms']['max']} ms",
        f"- Restored backup verified: {bool(restore and restore['checksum_verified'])}; authority active after closeout: {outcome['authority_active_after_closeout']}",
        "",
        "## Clock and boundary evidence",
        "",
        "The run used the production `run_campaign` path and `CampaignApplication` with the unchanged stage, START, account-authority, dispatch, monitoring, STOP, and closeout guards. The existing HMAC-signed fixture REST transport verified each API key/signature and request timestamp. The fake venue supplied current-time receipts; it did not reuse the historical frozen test clock. The scheduler used `time.monotonic()` and fixture sleeps called `time.sleep()`. BBO, candle, account, and private-frame receipts use current UTC delivery times. Venue rules were a fixed current-time fixture receipt per symbol, safely pinned through this fixture run.",
        "",
        "The private-stream liveness fixture delivers a harmless non-business frame at one-second cadence. It cannot create an order, fill, or decision. The monitor scores the executable fixture inputs; this score describes offline runtime behavior and is not venue readiness.",
        f"The intersection includes {intersection.get('refused', 'unavailable')} seconds refused and "
        f"{intersection.get('unknown_observed_seconds', 'unavailable')} seconds unknown. "
        "This short window cannot qualify first-hour or six-hour coverage.",
        "",
        "## Ticket evidence",
        "",
        f"- **R19/R20/R21** Completed reads with receipts included {completed('account')} account, "
        f"{completed('open_orders')} open-order and {completed('my_trades')} trade-history requests. "
        "This fixture does not establish venue weight, wire latency or saturated five-grid performance.",
        "- **R23/R25** The companion JSON records component, grid and terminal coverage including unknown and refused durations.",
        "- **R26:** event journal and request measurements are present where the fixture observes them. Queue residence, actual wire-send, and venue response intervals are explicitly unavailable.",
        "- **R35:** preview and digest-confirmed START, authenticated signing, SQLite campaign state, monitoring, STOP/closeout, backup verification, and disposable restore all execute through the real application boundaries. No strategy fills were injected.",
        "",
        "## Scope limits",
        "",
        "Stage A permits the exact two-grid symbol set and a bounded run. Full Stage B requires five named grids and exactly 21,600 seconds; this runner leaves that gate unchanged and did not attempt a shortened Stage B. The 60-second default measures a short actual-time path and cannot qualify the six-hour operational window. Fixture protocol and market events are deterministic test evidence, not Binance venue events.",
        "",
        "The host power guard is simulated. This run does not establish AC power or suspend protection.",
        "The companion JSON contains the component distributions, request observations and hashes.",
        "",
    ]
    path.write_text("\n".join(rows), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seconds", type=int, default=60, help="actual Stage A active seconds (1-900)"
    )
    parser.add_argument("--output", type=Path, default=STAGE_ROOT / "nominal.json")
    parser.add_argument("--markdown", type=Path, default=STAGE_ROOT / "nominal.md")
    parser.add_argument(
        "--work-root",
        type=Path,
        default=STAGE_ROOT / f"nominal-work-{uuid4().hex[:12]}",
    )
    args = parser.parse_args()
    if not 1 <= args.seconds <= 900:
        parser.error("seconds must be in Stage A's authorized 1–900 second interval")
    if (
        args.output.resolve() == args.markdown.resolve()
        or args.output.exists()
        or args.markdown.exists()
    ):
        parser.error(
            "refusing to overwrite nominal.json or nominal.md; choose new output paths"
        )
    result = execute(seconds=args.seconds, output=args.output, work_root=args.work_root)
    render_markdown(result, args.markdown)
    print(
        json.dumps(
            {
                "clean_deadline_closeout": result["outcome"]["clean_deadline_closeout"],
                "readiness_passed": result["outcome"]["readiness_passed"],
                "actual_wall_elapsed_seconds": result["actual_wall_elapsed_seconds"],
                "grid_count": result["grid_count"],
                "nominal_runtime_checks_passed": result[
                    "nominal_runtime_checks_passed"
                ],
                "output": args.output.name,
                "markdown": args.markdown.name,
            },
            indent=2,
        )
    )
    return 0 if result["nominal_runtime_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
