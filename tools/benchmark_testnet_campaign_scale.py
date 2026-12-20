"""Controlled local smoke benchmark for the integrated Testnet campaign.

No live transport is constructed. Test fixture helpers provide explicit,
deterministic market/safety inputs; all writes use disposable SQLite/spool
directories and recorded Binance Testnet transports.
"""

# Fixture helpers live in gridlab/tests so the benchmark shares verified inputs.
# ruff: noqa: E402

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import platform
import queue
import sqlite3
import sys
import subprocess
import tempfile
import threading
import time
from unittest.mock import patch
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "gridlab" / "src"
TESTS = ROOT / "gridlab" / "tests"
sys.path[:0] = [str(SOURCE), str(TESTS)]

from gridlab.accounting.allocation import Account
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical._identity import content_identity
from gridlab.canonical.configuration import Spacing
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import (
    TestnetAccountState,
    TestnetAssetBalance,
    TestnetExecution,
    TestnetOrderUpdate,
)
from gridlab.runtime.testnet import (
    BinanceTestnetAdapter,
    BinanceTestnetCredential,
    TestnetAccountMarker,
    TestnetGenerationLedger,
    managed_client_order_id,
)
from gridlab.runtime.testnet_campaign_dispatch import (
    DispatchState,
    TestnetGridDispatchRoute,
    authorize_campaign_preview_set,
)
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner
from gridlab.runtime.testnet_private_api import (
    BinanceSpotTestnetRestApi,
    TestnetRestEvidence,
)
from gridlab.runtime.testnet_reconciliation import (
    TestnetCampaignOverlapEvidence,
    TestnetSymbolOverlapEvidence,
)
from gridlab.runtime.testnet_report_checkpoint import read_testnet_report_checkpoint
from gridlab.runtime.testnet_report_spool import TestnetReportReader, TestnetReportSpool
from gridlab.runtime.testnet_shared_admission import testnet_command_for_proposal
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
from gridlab.runtime.testnet_symbol_decisions import (
    TestnetSymbolVenueRules,
    build_testnet_grid_proposal,
)
from gridlab.runtime.testnet_transport import (
    RecordedExchange,
    RecordedTestnetTransport,
    TestnetHttpResponse,
    TestnetTransportError,
)
from gridlab.runtime.testnet_user_stream import TestnetUserDataFrame
from gridlab.runtime.testnet_profiles import load_testnet_account_manifest

from test_ticket167_testnet_symbol_decisions import _policy, _safety
from test_ticket164_testnet_transport import execution_report
from test_ticket168_testnet_shared_admission import _quote


SIMULATION_TIME = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
SYMBOLS = ("ETHUSDT", "BTCUSDT", "ADAUSDT", "SOLUSDT", "XRPUSDT")
REFERENCE_PRICES = {
    "ETHUSDT": Decimal("2000"),
    "BTCUSDT": Decimal("50000"),
    "ADAUSDT": Decimal("0.5"),
    "SOLUSDT": Decimal("200"),
    "XRPUSDT": Decimal("2"),
}
PRICE_TICKS = {symbol: "0.0001" for symbol in SYMBOLS}
THRESHOLDS = {
    "queue_age_p95_ms": 1000,
    "queue_age_max_ms": 5000,
    "dequeue_to_settlement_p95_ms": 250,
    "process_peak_rss_bytes": 512 * 1024 * 1024,
    "database_wal_bytes": 256 * 1024 * 1024,
    "recovery_ms": 30_000,
    "export_restore_ms": 30_000,
}


def _ex(value: str | Decimal, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(
        format(value, "f") if isinstance(value, Decimal) else value, kind=kind
    )


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = min(
        len(ordered) - 1, max(0, int((len(ordered) - 1) * percentile + 0.999999))
    )
    return ordered[position]


# ctypes caches pointer types by class identity. Reuse one layout across all samples.
class _Counters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _current_rss_bytes() -> int:
    if sys.platform == "win32":
        counters = _Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_Counters),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        process = kernel.GetCurrentProcess()
        if not psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
            return 0
        return int(counters.WorkingSetSize)
    try:
        import resource

        maximum = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(maximum if sys.platform == "darwin" else maximum * 1024)
    except (ImportError, AttributeError):
        return 0


def _total_memory_bytes() -> int:
    if sys.platform == "win32":

        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullTotalPhys)
        return 0
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, OSError, ValueError):
        return 0


def _git_revision() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        check=True,
        text=True,
    )
    return completed.stdout.strip()


class _PeakRssSampler:
    def __init__(self) -> None:
        self.peak = _current_rss_bytes()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self) -> None:
        while not self._stop.wait(0.01):
            self.peak = max(self.peak, _current_rss_bytes())

    def __enter__(self) -> _PeakRssSampler:
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self._stop.set()
        self._thread.join()
        self.peak = max(self.peak, _current_rss_bytes())


def _manifest(grid_count: int):
    source = load_testnet_account_manifest(
        ROOT / "gridlab" / "examples" / "testnet-multi-grid" / "account.example.json"
    )
    template = source.grids[0]
    profiles = tuple(
        replace(
            template,
            grid_id=f"grid-{index + 1}",
            symbol=SYMBOLS[index],
            allocation_id=f"allocation-{index + 1}",
            allocated_quote=_quote("100.00"),
            # Keep odd rung counts so arithmetic spacing has a center rung.
            level_count_including_bounds=3 + 2 * (index % 3),
            spacing=Spacing.GEOMETRIC if index % 2 == 0 else Spacing.ARITHMETIC,
            principal_quote=_quote(f"{10 + index}.00"),
            fee_reserve_quote=_quote("1.00"),
            local_max_open_buy_notional=_quote("50.00"),
        )
        for index in range(grid_count)
    )
    return replace(
        source,
        logical_account_id=f"ticket173-offline-smoke-{grid_count}-grids",
        total_quote=_quote(f"{100 * grid_count + 10}.00"),
        unallocated_quote=_quote("10.00"),
        max_open_buy_notional=_quote("500.00"),
        grids=profiles,
    )


def _window(symbol: str, generation: str, received_at: DomainTime):
    from gridlab.runtime.testnet_symbol_decisions import TestnetClosedCandleWindow
    from gridlab.canonical.candle_simulation import CandleBar

    reference = REFERENCE_PRICES[symbol]
    candles = tuple(
        CandleBar(
            sequence=100 + index,
            closed_at=DomainTime(received_at.value - timedelta(minutes=5 - index)),
            open=_ex(reference, "price"),
            high=_ex(reference * Decimal("1.001"), "price"),
            low=_ex(reference * Decimal("0.999"), "price"),
            close=_ex(reference, "price"),
            volume=_ex("10", "base_quantity"),
        )
        for index in range(6)
    )
    return TestnetClosedCandleWindow(
        symbol=symbol,
        generation_identity=generation,
        interval="1m",
        candles=candles,
        received_at=received_at,
    )


def _rules(symbol: str, at: DomainTime) -> TestnetSymbolVenueRules:
    eth = symbol == "ETHUSDT"
    return TestnetSymbolVenueRules(
        symbol=symbol,
        evidence=VenueRuleEvidence(
            schema_version="venue-rules/v1",
            source=EventSource("binance-testnet", f"exchangeInfo:{symbol}"),
            observed_at=at,
            environment="testnet",
            tick_size=_ex(PRICE_TICKS[symbol], "price_increment"),
            step_size=_ex("0.00001" if eth else "0.000001", "quantity_increment"),
            minimum_price=_ex("0.01", "price"),
            maximum_price=None,
            minimum_quantity=_ex("0.0001" if eth else "0.000001", "base_quantity"),
            maximum_quantity=None,
            minimum_notional=_ex("5", "quote_quantity"),
            maximum_notional=None,
            max_open_orders=100,
        ),
    )


def _generation(credential: BinanceTestnetCredential, at: DomainTime):
    timestamp = int(at.value.timestamp() * 1000)
    return TestnetGenerationLedger(credential).establish(
        TestnetAccountMarker(
            schema_version="testnet-account-marker/v1",
            account_type="SPOT",
            update_time_ms=timestamp,
            known_order_ids=(),
            balances_digest=content_identity("ticket173-smoke-balances/v1", "empty"),
        ),
        at=at,
    )


def _order_update(
    owner, command, venue_order_id: str, fill: TestnetExecution | None, at: DomainTime
):
    base = (
        fill.last_base_quantity
        if fill is not None
        else _ex("0", "native_asset_quantity")
    )
    quote = (
        fill.last_quote_quantity
        if fill is not None
        else _ex("0", "native_asset_quantity")
    )
    return TestnetOrderUpdate(
        schema_version="testnet-order-update/v1",
        environment="testnet",
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        symbol=owner.symbol,
        client_order_id=owner.client_order_id,
        venue_order_id=venue_order_id,
        execution_type="TRADE" if fill is not None else None,
        order_status="PARTIALLY_FILLED" if fill is not None else "NEW",
        original_base_quantity=_ex(command.quantity.decimal, "native_asset_quantity"),
        cumulative_base_quantity=base,
        cumulative_quote_quantity=quote,
        exchange_update_time=at,
        received_time=at,
        source_channel="recorded-testnet-rest-open-orders",
        source_event_identity=content_identity(
            "ticket173-open-order/v1", command.command_id
        ),
        source_payload_sha256=content_identity(
            "ticket173-open-order-payload/v1", command.command_id
        ),
    )


def _resource_sizes(
    directory: Path, database: Path, spool: Path, backup: Path
) -> dict[str, int]:
    def tree_bytes(path: Path) -> int:
        if not path.exists():
            return 0
        return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())

    return {
        "database_bytes": database.stat().st_size if database.exists() else 0,
        "wal_bytes": Path(str(database) + "-wal").stat().st_size
        if Path(str(database) + "-wal").exists()
        else 0,
        "spool_bytes": tree_bytes(spool),
        "backup_bytes": backup.stat().st_size if backup.exists() else 0,
        "total_artifact_bytes": tree_bytes(directory),
    }


class _MeasuredConnection:
    """Time real SQLite calls in the fixture without changing transactions."""

    def __init__(self, connection, commits, locks, queries):
        self.connection = connection
        self.queries = queries
        self.commits = commits
        self.locks = locks

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def execute(self, statement, *args):
        if statement.lstrip().startswith("SELECT"):
            start = time.perf_counter()
            cursor = self.connection.execute(statement, *args)
            self.queries.append(time.perf_counter() - start)
            return cursor
        if statement != "BEGIN IMMEDIATE":
            return self.connection.execute(statement, *args)
        start = time.perf_counter()
        cursor = self.connection.execute(statement, *args)
        self.locks.append(time.perf_counter() - start)
        return cursor

    def commit(self):
        start = time.perf_counter()
        self.connection.commit()
        self.commits.append(time.perf_counter() - start)


def run_campaign_smoke(
    directory: Path,
    *,
    grid_count: int,
    events_per_grid: int = 8,
    symbol_delay_seconds: float = 0.005,
    distinct: bool = False,
    interval_ms: int = 0,
) -> dict[str, Any]:
    """Run one deterministic end-to-end campaign in a disposable directory."""
    from gridlab.runtime.testnet_campaign_control import new_campaign_journal

    if grid_count not in {1, 2, 5}:
        raise ValueError("benchmark grid_count must be 1, 2, or 5")
    if events_per_grid < (1 if distinct else 2) or not 0 <= symbol_delay_seconds <= 1:
        raise ValueError(
            "benchmark burst size or symbol delay is outside the smoke bound"
        )
    if type(interval_ms) is not int or not 0 <= interval_ms <= 1000:
        raise ValueError("producer interval must be between zero and one second")
    directory.mkdir(parents=True, exist_ok=True)
    with new_campaign_journal(directory / "campaign.sqlite3") as mode:
        result = _run_fixture(
            directory,
            grid_count=grid_count,
            events_per_grid=events_per_grid,
            symbol_delay_seconds=symbol_delay_seconds,
            distinct=distinct,
            interval_ms=interval_ms,
        )
        result["workload"].update(
            journal_mode=mode, sqlite_version=sqlite3.sqlite_version
        )
        return result


def _run_fixture(
    directory: Path,
    *,
    grid_count: int,
    events_per_grid: int,
    symbol_delay_seconds: float,
    distinct: bool,
    interval_ms: int,
) -> dict[str, Any]:
    database = directory / "campaign.sqlite3"
    spool_dir = directory / "reports"
    backup_path = directory / "campaign-backup.sqlite3"
    manifest = _manifest(grid_count)
    campaign_id = f"ticket173-campaign-{grid_count}"
    credential = BinanceTestnetCredential(
        api_key="recorded-key",
        api_secret="recorded-secret",
        key_vault_version="recorded-v1",
    )
    generation = _generation(credential, SIMULATION_TIME)
    account_store = SQLiteTestnetAdmissionStore(database).account_store
    account_store.pin_campaign(campaign_id, generation.generation_id, manifest)
    admission = SQLiteTestnetAdmissionStore(database)
    admission.initialize_campaign(
        campaign_id, generation.generation_id, initialized_at=SIMULATION_TIME
    )
    runner = TestnetCampaignRunner(
        database,
        campaign_id=campaign_id,
        generation_id=generation.generation_id,
        clock=lambda: SIMULATION_TIME,
    )

    proposals = []
    policy = _policy()
    for profile in manifest.grids:
        binding = account_store.load_grid_run(
            campaign_id, generation.generation_id, profile.grid_id
        )
        proposals.append(
            build_testnet_grid_proposal(
                profile=profile,
                policy=policy,
                candles=_window(
                    profile.symbol, f"market-{profile.symbol}-v1", SIMULATION_TIME
                ),
                venue_rules=_rules(profile.symbol, SIMULATION_TIME),
                bootstrap_evidence=BootstrapEvidence(
                    schema_version="bootstrap-evidence/v1",
                    complete=True,
                    net_base_confirmed=_ex("0", "base_quantity"),
                    evidence_id=f"ticket173-bootstrap-{profile.grid_id}",
                ),
                allocation=admission.allocation_projection(
                    campaign_id, generation.generation_id, profile.grid_id
                ),
                safety=_safety(AdaptationState.RANGE_NORMAL, SIMULATION_TIME),
                run_id=binding.run_id,
                allocation_id=binding.canonical_allocation_id,
                decision_time=SIMULATION_TIME,
            )
        )
    expires = DomainTime(SIMULATION_TIME.value + timedelta(minutes=2))
    plan = runner.preview_initial_orders(
        proposals, at=SIMULATION_TIME, expires_at=expires
    )
    authorization = authorize_campaign_preview_set(
        plan.preview_set,
        confirmed=True,
        confirmed_preview_set_digest=plan.preview_set.preview_set_digest,
        operator_id="ticket173-recorded-operator",
        confirmed_at=SIMULATION_TIME,
        expires_at=expires,
    )

    command_entries = []
    for proposal in plan.proposals:
        for intent in proposal.decision.intents:
            command_entries.append(
                (proposal, testnet_command_for_proposal(proposal, intent))
            )
    venue_ids = {
        command.command_id: str(9000 + index)
        for index, (_proposal, command) in enumerate(command_entries)
    }
    client_ids = {
        command.command_id: managed_client_order_id(command)
        for _proposal, command in command_entries
    }
    transport_exchanges = []
    for index, (proposal, command) in enumerate(command_entries):
        if index == 0:
            # The controlled venue accepted the POST; only the client response is lost.
            transport_exchanges.append(
                RecordedExchange(
                    "POST",
                    "/api/v3/order",
                    error=TestnetTransportError("recorded_lost_ack"),
                )
            )
        else:
            body = {
                "symbol": proposal.symbol,
                "clientOrderId": client_ids[command.command_id],
                "orderId": int(venue_ids[command.command_id]),
                "status": "NEW",
            }
            transport_exchanges.append(
                RecordedExchange(
                    "POST",
                    "/api/v3/order",
                    response=TestnetHttpResponse(
                        200, {}, body, json.dumps(body, separators=(",", ":"))
                    ),
                )
            )
    transport = RecordedTestnetTransport(transport_exchanges)
    routes = tuple(
        TestnetGridDispatchRoute(
            grid_id=proposal.grid_id,
            symbol=proposal.symbol,
            run_id=proposal.run_id,
            allocation_id=proposal.allocation_id,
            effective_profile_id=proposal.effective_profile_id,
            venue_rules=proposal.epoch.venue_rules,
            generation=generation,
            configuration_id=proposal.strategy_configuration.configuration_id,
            risk_limits_identity=proposal.strategy_configuration.risk_profile_id,
            adapter=BinanceTestnetAdapter(
                transport=transport,
                credential=credential,
                symbol=proposal.symbol,
                rules=proposal.epoch.venue_rules,
                generation=generation,
                authorization=authorization.grid_authorization(proposal.grid_id),
            ),
        )
        for proposal in plan.proposals
    )

    started_wall = time.perf_counter()
    started_cpu = time.process_time()
    with _PeakRssSampler() as sampler:
        placements = runner.dispatch_initial_orders(
            plan, authorization, routes, at=SIMULATION_TIME
        )
        if (
            not placements
            or placements[0].dispatch is None
            or placements[0].dispatch.state is not DispatchState.AMBIGUOUS
        ):
            raise AssertionError(
                "first recorded placement did not create an ambiguous lost-ACK fact"
            )
        first_proposal, first_command = command_entries[0]
        query_body = {
            "symbol": first_proposal.symbol,
            "orderId": int(venue_ids[first_command.command_id]),
            "clientOrderId": client_ids[first_command.command_id],
            "status": "NEW",
            "origQty": format(first_command.quantity.decimal, "f"),
            "executedQty": "0",
            "cummulativeQuoteQty": "0",
            "updateTime": int(SIMULATION_TIME.value.timestamp() * 1000),
        }
        recover_transport = RecordedTestnetTransport(
            [
                RecordedExchange(
                    "GET",
                    "/api/v3/order",
                    response=TestnetHttpResponse(
                        200,
                        {},
                        query_body,
                        json.dumps(query_body, separators=(",", ":")),
                    ),
                ),
                RecordedExchange(
                    "GET",
                    "/api/v3/myTrades",
                    response=TestnetHttpResponse(
                        200,
                        {},
                        [],
                        "[]",
                    ),
                ),
            ]
        )
        read_api = BinanceSpotTestnetRestApi(
            recover_transport, credential, clock=lambda: SIMULATION_TIME
        )
        recovery_started = time.perf_counter()
        recovered = runner.recover_command(
            first_command.command_id,
            {first_proposal.symbol: read_api},
            at=SIMULATION_TIME,
        )
        recovery_ms = (time.perf_counter() - recovery_started) * 1000
        if recovered.state is not DispatchState.ACKNOWLEDGED:
            raise AssertionError(
                f"controlled original-client-ID recovery failed: {recovered.reason}"
            )
        peer_placements = runner.dispatch_initial_orders(
            plan,
            authorization,
            routes,
            at=SIMULATION_TIME,
        )
        if len(peer_placements) != len(command_entries) - 1 or any(
            placement.dispatch is None
            or placement.dispatch.state is not DispatchState.ACKNOWLEDGED
            for placement in peer_placements
        ):
            raise AssertionError(
                "public campaign retry did not acknowledge each untouched peer command"
            )

        trades: dict[str, dict[int, TestnetExecution]] = {
            item.grid_id: {} for item in plan.proposals
        }
        expected: dict[str, tuple[Decimal, Decimal]] = {}
        frames_by_grid: dict[str, TestnetUserDataFrame] = {}
        for index, proposal in enumerate(plan.proposals):
            command = next(
                command
                for item, command in command_entries
                if item.grid_id == proposal.grid_id
            )
            fill_quantity = command.quantity.decimal / Decimal("2")
            if distinct:
                step = _rules(
                    proposal.symbol, SIMULATION_TIME
                ).evidence.step_size.decimal
                fill_quantity = (fill_quantity // (events_per_grid * step)) * step
                if fill_quantity <= 0:
                    raise ValueError(
                        "distinct burst exceeds the number of available quantity increments"
                    )
            quote_quantity = fill_quantity * command.price.decimal
            count = events_per_grid if distinct else 1
            expected[proposal.grid_id] = fill_quantity * count, quote_quantity * count
            event_ms = int(SIMULATION_TIME.value.timestamp() * 1000)
            event = execution_report(
                s=proposal.symbol,
                c=client_ids[command.command_id],
                i=int(venue_ids[command.command_id]),
                t=5000 + index,
                E=event_ms,
                T=event_ms,
                q=format(command.quantity.decimal, "f"),
                p=format(command.price.decimal, "f"),
                x="TRADE",
                X="PARTIALLY_FILLED",
                l=format(fill_quantity, "f"),
                z=format(fill_quantity, "f"),
                L=format(command.price.decimal, "f"),
                n="0",
                N=None,
                Z=format(quote_quantity, "f"),
                Y=format(quote_quantity, "f"),
            )
            message = {"event": event}
            frames_by_grid[proposal.grid_id] = TestnetUserDataFrame(
                raw_payload=json.dumps(message, separators=(",", ":")),
                message=message,
                event=event,
                subscription_id=1,
                received_at=SIMULATION_TIME,
            )

        # With one producer per grid, no more than one outstanding frame
        # per declared event and one sentinel per producer can be queued.
        ingress_queue: queue.Queue[tuple[TestnetUserDataFrame, float] | None] = (
            queue.Queue(maxsize=grid_count * (events_per_grid + 1))
        )
        lateness: list[list[float]] = [[] for _ in range(grid_count)]
        starting_reserved = {
            g.grid_id: admission.allocation_projection(
                campaign_id, generation.generation_id, g.grid_id
            ).balance("USDT", Account.RESERVED)
            for g in manifest.grids
        }
        profiles = {p.allocation_id: p for p in plan.proposals}
        budgets = {g.grid_id: g.allocated_quote.decimal for g in manifest.grids}
        posting_counts = dict.fromkeys(profiles, 0)
        load_times = []
        queries: list[float] = []
        history = []
        wal = Path(str(database) + "-wal")
        observed_at = time.perf_counter()
        queue_ages: list[float] = []
        commit_latencies: list[float] = []
        max_queue_depth = 0
        dequeue_mark: list[float] = []
        producer_failures: list[BaseException] = []
        queue_lock = threading.Lock()

        def produce(index: int, frame: TestnetUserDataFrame) -> None:
            nonlocal max_queue_depth
            try:
                start = time.perf_counter() + index * symbol_delay_seconds
                for offset in range(events_per_grid):
                    due = start + offset * interval_ms / 1000
                    remaining = due - time.perf_counter()
                    if remaining > 0:
                        time.sleep(remaining)
                    if distinct:
                        event = dict(frame.event)
                        event.update(
                            t=5000 + index + grid_count * offset,
                            z=format(Decimal(event["l"]) * (offset + 1), "f"),
                            Z=format(Decimal(event["Y"]) * (offset + 1), "f"),
                        )
                        message = {"event": event}
                        frame = replace(
                            frame,
                            event=event,
                            message=message,
                            raw_payload=json.dumps(message, separators=(",", ":")),
                        )
                    queued_at = time.perf_counter()
                    lateness[index].append(max(0, queued_at - due))
                    ingress_queue.put((frame, queued_at))
                    with queue_lock:
                        max_queue_depth = max(max_queue_depth, ingress_queue.qsize())
            except BaseException as exc:  # surfaced on the coordinator thread
                producer_failures.append(exc)
            finally:
                ingress_queue.put(None)

        producer_threads = [
            threading.Thread(
                target=produce,
                args=(index, frames_by_grid[proposal.grid_id]),
                daemon=True,
            )
            for index, proposal in enumerate(plan.proposals)
        ]
        for thread in producer_threads:
            thread.start()

        def frames():
            received_sentinels = 0
            while received_sentinels < grid_count:
                try:
                    item = ingress_queue.get(timeout=5)
                except queue.Empty as exc:
                    raise RuntimeError(
                        f"private event ingress starved after {received_sentinels}/{grid_count} producers ended"
                    ) from exc
                if item is None:
                    received_sentinels += 1
                    continue
                frame, queued_at = item
                mark = time.perf_counter()
                dequeue_mark[:] = [mark]
                queue_ages.append(mark - queued_at)
                yield frame

        settled_count = 0
        applied_count = 0
        duplicate_count = 0
        settlement_statuses: list[str] = []
        commits: list[float] = []
        locks: list[float] = []

        def measured_ingress():
            connect = runner.settlement._connect
            load = runner.settlement._allocation_projection
            append = runner.settlement._append_batch

            def timed_load(*args):
                start = time.perf_counter()
                projection = load(*args)
                load_times.append(time.perf_counter() - start)
                return projection

            def checked_append(connection, batch, projection):
                # This workload has equal-sized, fee-free partial BUYs.
                # Derive the expected cumulative delta from the declared
                # order and fixture schedule, independently of the ledger.
                key = batch.allocation_id
                profile = profiles[key]
                posting_counts[key] += 1
                count = events_per_grid if distinct else 1
                base, quote = expected[profile.grid_id]
                acquired = base / count * posting_counts[key]
                spent = quote / count * posting_counts[key]
                buckets = (
                    Account.AVAILABLE,
                    Account.INVENTORY,
                    Account.RESERVED,
                    Account.RETAINED,
                )
                total = sum(projection.balance("USDT", bucket) for bucket in buckets)
                if (
                    projection.balance(
                        profile.symbol.removesuffix("USDT"), Account.INVENTORY
                    )
                    != acquired
                    or total != budgets[profile.grid_id] - spent
                    or projection.balance("USDT", Account.RESERVED)
                    != starting_reserved[profile.grid_id] - spent
                ):
                    raise AssertionError(
                        f"native balance or reservation mismatch on {key} posting {posting_counts[key]}"
                    )
                append(connection, batch, projection)

            with (
                patch.object(
                    runner.settlement,
                    "_connect",
                    lambda: _MeasuredConnection(connect(), commits, locks, queries),
                ),
                patch.object(runner.settlement, "_allocation_projection", timed_load),
                patch.object(runner.settlement, "_append_batch", checked_append),
            ):
                yield from runner.ingest_private_frames(frames())

        for observation, settlement_receipt in measured_ingress():
            if observation.execution is not None:
                grid_id = next(
                    key
                    for key, frame in frames_by_grid.items()
                    if frame.event["c"] == observation.execution.client_order_id
                )
                trades[grid_id].setdefault(
                    observation.execution.trade_id, observation.execution
                )
            if settlement_receipt is not None:
                settlement_statuses.append(settlement_receipt.status)
                settled_count += 1
                applied_count += settlement_receipt.status == "APPLIED"
                duplicate_count += settlement_receipt.status == "DUPLICATE"
            if dequeue_mark:
                commit_latencies.append(time.perf_counter() - dequeue_mark[-1])
            if settled_count in {
                grid_count,
                grid_count * (events_per_grid // 2),
                grid_count * events_per_grid,
            }:
                history.append(
                    {
                        "transactions": settled_count,
                        "last_receipt_ms": (time.perf_counter() - observed_at) * 1000,
                        "projection_load_p95_ms": _percentile(load_times, 0.95) * 1000,
                        "query_p95_ms": _percentile(queries, 0.95) * 1000,
                        "commit_p95_ms": _percentile(commits, 0.95) * 1000,
                        "lock_p95_ms": _percentile(locks, 0.95) * 1000,
                        "rss_bytes": _current_rss_bytes(),
                        "wal_bytes": wal.stat().st_size if wal.exists() else 0,
                    }
                )
        for thread in producer_threads:
            thread.join()
        if producer_failures:
            raise RuntimeError(
                "recorded private event producer failed"
            ) from producer_failures[0]
        expected_applied = grid_count * (events_per_grid if distinct else 1)
        if any(
            value != expected_applied // grid_count for value in posting_counts.values()
        ):
            raise AssertionError(
                "independent posting count differed from admitted workload"
            )
        if len(commits) != settled_count or len(locks) != settled_count:
            raise AssertionError(
                "each observed execution must have one measured durable transaction"
            )
        if (
            settled_count != grid_count * events_per_grid
            or applied_count != expected_applied
            or duplicate_count != settled_count - expected_applied
        ):
            raise AssertionError(
                "private replay produced unexpected settlement counts: "
                f"settled={settled_count}, applied={applied_count}, duplicates={duplicate_count}, "
                f"statuses={settlement_statuses}, expected={grid_count * events_per_grid}"
            )

        # Build typed REST overlap at the simulated cutoff from durable owner/order facts.
        now = SIMULATION_TIME

        def evidence(path: str, body: Any) -> TestnetRestEvidence:
            return TestnetRestEvidence(
                method="GET",
                path=path,
                body=body,
                raw_payload=json.dumps(body),
                received_at=now,
                status_code=200,
            )

        overlap_symbols = []
        observed_assets: dict[str, Decimal] = {
            "USDT": manifest.unallocated_quote.decimal
        }
        for proposal in plan.proposals:
            executions = tuple(trades[proposal.grid_id].values())
            execution = executions[-1]
            expected_base, expected_quote = expected[proposal.grid_id]
            symbol_commands = [
                command
                for item, command in command_entries
                if item.grid_id == proposal.grid_id
            ]
            open_rows = []
            for command in symbol_commands:
                owner = runner.settlement.order_owner(command.command_id)
                filled_execution = (
                    execution
                    if command.command_id
                    == next(
                        cmd.command_id
                        for item, cmd in command_entries
                        if item.grid_id == proposal.grid_id
                    )
                    else None
                )
                row = _order_update(
                    owner, command, venue_ids[command.command_id], filled_execution, now
                )
                if distinct and filled_execution:
                    row = replace(
                        row,
                        cumulative_base_quantity=_ex(
                            expected_base, "native_asset_quantity"
                        ),
                        cumulative_quote_quantity=_ex(
                            expected_quote, "native_asset_quantity"
                        ),
                    )
                open_rows.append(row)
            overlap_symbols.append(
                TestnetSymbolOverlapEvidence(
                    symbol=proposal.symbol,
                    requested_from_trade_id=None,
                    open_orders=tuple(open_rows),
                    executions=executions,
                    open_orders_evidence=evidence("/api/v3/openOrders", []),
                    my_trades_pages=(evidence("/api/v3/myTrades", []),),
                    trade_history_complete=True,
                )
            )
            asset = proposal.symbol.removesuffix("USDT")
            projection = admission.allocation_projection(
                campaign_id, generation.generation_id, proposal.grid_id
            )
            # Derive the signed fixture snapshot from original allocation and declared fills.
            funding = next(
                grid.allocated_quote.decimal
                for grid in manifest.grids
                if grid.grid_id == proposal.grid_id
            )
            if (
                projection.balance("USDT") != funding - expected_quote
                or projection.balance(asset) != expected_base
            ):
                raise AssertionError("independent native balance oracle failed")
            observed_assets["USDT"] += funding - expected_quote
            observed_assets[asset] = (
                observed_assets.get(asset, Decimal("0")) + expected_base
            )
        account_state = TestnetAccountState(
            schema_version="testnet-account-state/v1",
            environment="testnet",
            account_scope_id=runner.account_scope_id,
            generation_id=generation.generation_id,
            observation_kind="account_snapshot",
            balances=tuple(
                TestnetAssetBalance(
                    asset=asset,
                    free=_ex(value, "native_asset_quantity"),
                    locked=_ex("0", "native_asset_quantity"),
                )
                for asset, value in sorted(observed_assets.items())
            ),
            exchange_update_time=now,
            received_time=now,
            source_channel="recorded-testnet-rest-account-snapshot",
            source_event_identity=content_identity(
                "ticket173-account-snapshot/v1", grid_count
            ),
            source_payload_sha256=content_identity(
                "ticket173-account-payload/v1", grid_count
            ),
        )
        overlap = TestnetCampaignOverlapEvidence(
            symbols=tuple(sorted(overlap_symbols, key=lambda item: item.symbol)),
            account_state=account_state,
            account_evidence=evidence("/api/v3/account", {}),
        )
        reconciliation = runner.reconcile_overlap(overlap, cutoff=now)
        checkpoint = reconciliation.checkpoint
        if not checkpoint.ready_for_admission:
            raise AssertionError(f"checkpoint failed readiness: {checkpoint}")
        for proposal in plan.proposals:
            projection = admission.allocation_projection(
                campaign_id, generation.generation_id, proposal.grid_id
            )
            asset = proposal.symbol.removesuffix("USDT")
            assert (
                projection.balance(asset, Account.INVENTORY)
                == expected[proposal.grid_id][0]
            )

        if len(reconciliation.receipts) != expected_applied or any(
            receipt.status != "DUPLICATE" for receipt in reconciliation.receipts
        ):
            raise AssertionError(
                "overlap did not identify every private trade exactly once"
            )
        revision = _git_revision()
        report_payload = read_testnet_report_checkpoint(
            database,
            observation=account_state,
            cutoff=now,
            source_revision=revision,
            source_coverage_complete=True,
        ).to_payload()
        spool = TestnetReportSpool(spool_dir, max_batches=1)
        reader = TestnetReportReader(
            spool_dir,
            directory / "reader",
            account_id=manifest.logical_account_id,
            account_scope_id=runner.account_scope_id,
        )
        spool.publish(report_payload, published_at=now)
        if reader.scan().last_good_payload != report_payload:
            raise AssertionError(
                "offline reader did not rebuild the first committed report"
            )
        next_time = DomainTime(now.value + timedelta(seconds=1))
        next_state = replace(
            account_state,
            exchange_update_time=next_time,
            received_time=next_time,
            source_event_identity=content_identity(
                "ticket173-account-snapshot/v2", grid_count
            ),
            source_payload_sha256=content_identity(
                "ticket173-account-payload/v2", grid_count
            ),
        )
        next_report = read_testnet_report_checkpoint(
            database,
            observation=next_state,
            cutoff=next_time,
            source_revision=revision,
            source_coverage_complete=True,
        ).to_payload()
        outage_started = time.perf_counter()
        try:
            spool.publish(next_report, published_at=next_time)
        except ValueError as exc:
            if "capacity" not in str(exc):
                raise
        else:
            raise AssertionError(
                "bounded report spool did not expose the simulated sink outage"
            )
        if reader.last_good_payload() != report_payload:
            raise AssertionError(
                "exporter outage changed the reader's last-good checkpoint"
            )
        restored_spool = TestnetReportSpool(spool_dir, max_batches=2)
        restored_spool.publish(next_report, published_at=next_time)
        recovery_ms = max(recovery_ms, (time.perf_counter() - outage_started) * 1000)
        imported = reader.scan()
        fresh_import = TestnetReportReader(
            spool_dir,
            directory / "fresh-reader",
            account_id=manifest.logical_account_id,
            account_scope_id=runner.account_scope_id,
        ).scan()
        if (
            imported.last_good_payload != next_report
            or fresh_import.last_good_payload != next_report
        ):
            raise AssertionError(
                "incremental or empty-reader import did not recover the latest report"
            )

        backup_started = time.perf_counter()
        with (
            closing(sqlite3.connect(database)) as source,
            closing(sqlite3.connect(backup_path)) as destination,
        ):
            source.backup(destination)
        backup_capture_ms = (time.perf_counter() - backup_started) * 1000
        restore_started = time.perf_counter()
        restored_runner = TestnetCampaignRunner(
            backup_path,
            campaign_id=campaign_id,
            generation_id=generation.generation_id,
            clock=lambda: SIMULATION_TIME,
        )
        restored_projection = tuple(
            restored_runner.admission.allocation_projection(
                campaign_id, generation.generation_id, proposal.grid_id
            ).fingerprint
            for proposal in plan.proposals
        )
        restore_ms = (time.perf_counter() - restore_started) * 1000
        canonical_projection = tuple(
            admission.allocation_projection(
                campaign_id, generation.generation_id, proposal.grid_id
            ).fingerprint
            for proposal in plan.proposals
        )
        if restored_projection != canonical_projection:
            raise AssertionError(
                "SQLite backup restore changed a canonical allocation projection"
            )

        wall_elapsed = time.perf_counter() - started_wall
        cpu_elapsed = time.process_time() - started_cpu
        sizes = _resource_sizes(directory, database, spool_dir, backup_path)
        normalized = {
            "checkpoint_id": checkpoint.checkpoint_id,
            "manifest_id": manifest.manifest_id,
            "grid_balances": [
                [grid_id, [[asset, amount.to_payload()] for asset, amount in balances]]
                for grid_id, balances in checkpoint.grid_balances
            ],
            "canonical_account_balances": [
                [asset, amount.to_payload()]
                for asset, amount in checkpoint.canonical_account_balances
            ],
            "execution_ids": sorted(
                fill.execution_identity
                for rows in trades.values()
                for fill in rows.values()
            ),
            "dispatch_states": [
                runner.dispatch_journal.fact(command.command_id).state.value
                for _, command in command_entries
            ],
        }
        result: dict[str, object] = {
            "grid_count": grid_count,
            "symbols": [profile.symbol for profile in manifest.grids],
            "workload": {
                "events_per_grid": events_per_grid,
                "distinct": distinct,
                "private_frames_total": settled_count,
                "common_burst": interval_ms == 0,
                "producer_interval_ms": interval_ms,
                "per_symbol_delay_seconds": symbol_delay_seconds,
                "simulated_candle_window_seconds": 300,
                "simulated_event_span_seconds": 0,
            },
            "measurement": (
                measurement := {
                    "wall_elapsed_seconds": wall_elapsed,
                    "cpu_seconds": cpu_elapsed,
                    "peak_process_rss_bytes": sampler.peak,
                    "queue_max_depth": max_queue_depth,
                    "producer_lateness_max_ms": max(map(max, lateness)) * 1000,
                    "settlement_history": history,
                    "queue_age_p50_ms": _percentile(queue_ages, 0.50) * 1000,
                    "queue_age_p95_ms": _percentile(queue_ages, 0.95) * 1000,
                    "queue_age_p99_ms": _percentile(queue_ages, 0.99) * 1000,
                    "transaction_count": len(commits),
                    "begin_immediate_p95_ms": _percentile(locks, 0.95) * 1000,
                    "sqlite_commit_p50_ms": _percentile(commits, 0.50) * 1000,
                    "sqlite_commit_p95_ms": _percentile(commits, 0.95) * 1000,
                    "sqlite_commit_p99_ms": _percentile(commits, 0.99) * 1000,
                    "sqlite_commit_max_ms": max(commits) * 1000,
                    "dequeue_to_settlement_latency_p50_ms": _percentile(
                        commit_latencies, 0.50
                    )
                    * 1000,
                    "dequeue_to_settlement_latency_p99_ms": _percentile(
                        commit_latencies, 0.99
                    )
                    * 1000,
                    "queue_age_max_ms": max(queue_ages, default=0.0) * 1000,
                    "dequeue_to_settlement_latency_p95_ms": _percentile(
                        commit_latencies, 0.95
                    )
                    * 1000,
                    "recovery_and_export_restore_ms": recovery_ms,
                    "backup_capture_ms": backup_capture_ms,
                    "database_restore_ms": restore_ms,
                    "duplicate_private_events": duplicate_count,
                    **sizes,
                }
            ),
            "correctness": {
                "checkpoint_ready": checkpoint.ready_for_admission,
                "resolved_lost_ack": recovered.state.value,
                "applied_private_executions": applied_count,
                "independent_posting_checks": sum(posting_counts.values()),
                "rest_duplicates": [
                    receipt.status for receipt in reconciliation.receipts
                ],
                "exporter_outage_preserved_last_good": True,
                "incremental_and_empty_import_match": True,
                "sqlite_backup_projections_match": restored_projection
                == canonical_projection,
                "normalized": normalized,
            },
            "thresholds": THRESHOLDS,
        }

        def measured(name: str) -> float:
            value = measurement[name]
            if not isinstance(value, (int, float)):
                raise TypeError(f"non-numeric measurement: {name}")
            return value

        threshold_results = {
            "queue_age_p95": measured("queue_age_p95_ms")
            <= THRESHOLDS["queue_age_p95_ms"],
            "queue_age_max": measured("queue_age_max_ms")
            <= THRESHOLDS["queue_age_max_ms"],
            "dequeue_to_settlement_p95": (
                measured("dequeue_to_settlement_latency_p95_ms")
                <= THRESHOLDS["dequeue_to_settlement_p95_ms"]
            ),
            "process_peak_rss": measured("peak_process_rss_bytes")
            <= THRESHOLDS["process_peak_rss_bytes"],
            "database_wal": measured("database_bytes") + measured("wal_bytes")
            <= THRESHOLDS["database_wal_bytes"],
            "recovery": measured("recovery_and_export_restore_ms")
            <= THRESHOLDS["recovery_ms"],
            "database_restore": measured("database_restore_ms")
            <= THRESHOLDS["recovery_ms"],
            "report_restore": measured("recovery_and_export_restore_ms")
            <= THRESHOLDS["export_restore_ms"],
        }
        result["threshold_results"] = threshold_results
        result["smoke_verdict"] = "PASS" if all(threshold_results.values()) else "FAIL"
        return result


def _run_pair(
    grid_count: int,
    events_per_grid: int,
    *,
    distinct: bool = False,
    interval_ms: int = 0,
) -> dict[str, Any]:
    with (
        tempfile.TemporaryDirectory(prefix=f"ticket173-{grid_count}-a-") as left,
        tempfile.TemporaryDirectory(prefix=f"ticket173-{grid_count}-b-") as right,
    ):
        first = run_campaign_smoke(
            Path(left),
            grid_count=grid_count,
            events_per_grid=events_per_grid,
            distinct=distinct,
            interval_ms=interval_ms,
        )
        second = run_campaign_smoke(
            Path(right),
            grid_count=grid_count,
            events_per_grid=events_per_grid,
            distinct=distinct,
            interval_ms=interval_ms,
        )
    if first["correctness"]["normalized"] != second["correctness"]["normalized"]:
        raise AssertionError(
            f"{grid_count}-grid correctness was not deterministic across fresh stores"
        )
    first["correctness"]["fresh_store_replay_matches"] = True
    first["repeat"] = {
        key: second[key]
        for key in ("measurement", "threshold_results", "smoke_verdict")
    }
    first["repeat"]["independent_posting_checks"] = second["correctness"][
        "independent_posting_checks"
    ]
    first["both_runs_passed"] = all(
        run["smoke_verdict"] == "PASS" for run in (first, second)
    )
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events-per-grid", type=int, default=8)
    parser.add_argument(
        "--distinct",
        action="store_true",
        help="split the partial BUY into unique trades",
    )
    parser.add_argument(
        "--interval-ms",
        type=int,
        default=0,
        help="per-producer wall interval between trades",
    )
    parser.add_argument(
        "--counts", type=int, nargs="+", default=[1, 2, 5], choices=[1, 2, 5]
    )
    args = parser.parse_args(argv)
    report = {
        "schema_version": "testnet-campaign-scale-smoke/v1",
        "source_revision": _git_revision(),
        "working_tree_dirty": bool(
            subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=ROOT,
                capture_output=True,
                check=True,
                text=True,
            ).stdout.strip()
        ),
        "environment": "local-offline-recorded-transport",
        "hardware": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "logical_processors": os.cpu_count(),
            "total_memory_bytes": _total_memory_bytes(),
        },
        "sustained_minute_cadence_qualified": False,
        "simulated_timing_is_not_wall_cadence": True,
        "runs": (
            runs := [
                _run_pair(
                    count,
                    args.events_per_grid,
                    distinct=args.distinct,
                    interval_ms=args.interval_ms,
                )
                for count in args.counts
            ]
        ),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if all(run["both_runs_passed"] for run in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
