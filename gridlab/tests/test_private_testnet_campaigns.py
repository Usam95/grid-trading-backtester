"""Private stage controls and signed fixture placements. No external orders."""
from contextlib import nullcontext
from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path

import pytest

from gridlab.runtime.testnet_campaign_application import (
    CampaignApplication,
    CampaignBlocked,
    _account_owner,
    _require_previous_stage,
    _validated_stage,
    run_campaign,
)
from test_stage_b_lifecycle import FixtureVenue, _quote, _small_manifest


@pytest.mark.parametrize("advance,missing", [(0.08, 0), (0, 0.047)])
def test_early_exchange_stop_keeps_monitor_until_cancellation(tmp_path, advance, missing):
    from types import SimpleNamespace
    from gridlab.runtime.testnet_observation_monitor import ObservationEvidence, TestnetObservationMonitor
    from test_ticket168_testnet_shared_admission import NOW

    elapsed = [0.0]
    monitor = TestnetObservationMonitor(
        tmp_path / "readiness.json", ("BTCUSDT",), started_at_monotonic=0,
        started_at_utc=NOW.value, monotonic=lambda: elapsed[0], wall_clock=lambda: NOW.value,
        duration_seconds=10, checkpoint_seconds=10, executable_campaign=True,
    )
    ready = ObservationEvidence("ready")
    for i in range(10):
        elapsed[0] = float(i)
        monitor.sample(ready, {"BTCUSDT": ready})
    elapsed[0] = 9.953
    def stopped(reason):
        refusal = ObservationEvidence("refused", (reason,))
        monitor.sample(refusal, {"BTCUSDT": refusal})
    app = SimpleNamespace(status={}, monitor=monitor, sample_readiness=stopped)
    assert CampaignApplication._observe_deadline_stop(app, "deadline")
    elapsed[0] += advance
    CampaignApplication._finish_readiness(app, "deadline")
    joint = monitor.snapshot()["readiness"]["intersection"]
    assert joint["unknown"] == pytest.approx(missing)
    assert joint["refused"] == pytest.approx(0.047 - missing)
    assert joint["ready"] == pytest.approx(9.953)


def test_control_reader_reuses_connection_and_sees_external_commits(tmp_path, monkeypatch):
    import sqlite3
    from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
    from test_ticket168_testnet_shared_admission import NOW

    path = tmp_path / "campaign.sqlite3"
    store = SQLiteTestnetAdmissionStore(path)
    original = store._connect
    opened = []
    def connect():
        opened.append(original())
        return opened[-1]
    monkeypatch.setattr(store, "_connect", connect)
    with store.control_reads() as reader:
        assert store.stop_for_grid("btc") is None
        assert not store.stopped_grids(("btc", "eth"))
        with pytest.raises(sqlite3.OperationalError):
            reader.execute("DELETE FROM testnet_campaign_stops")
        with original() as writer:
            writer.execute("INSERT INTO testnet_campaign_stops(scope,grid_id,requested_at) VALUES (?,?,?)",
                           ("account", None, NOW.identity_payload()))
        writer.close()
        assert store.stop_for_grid("btc").grid_id is None
        assert store.stopped_grids(("btc", "eth")) == {"btc", "eth"}
        assert len(opened) == 1 and not reader.in_transaction
    with pytest.raises(sqlite3.ProgrammingError):
        reader.execute("SELECT 1")


def test_terminal_book_mark_only_accepts_current_verified_quotes():
    from datetime import timedelta
    from types import SimpleNamespace
    from gridlab.canonical.events import DomainTime
    from test_ticket168_testnet_shared_admission import NOW
    calls = []

    def book_ticker(symbol):
        calls.append(symbol)
        body = {"symbol": symbol, "bidPrice": "1471.22", "askPrice": "1471.23"}
        return SimpleNamespace(method="GET", path="/api/v3/ticker/bookTicker", status_code=200,
                               received_at=NOW, body=body, raw_payload=json.dumps(body))
    io = SimpleNamespace(rest=SimpleNamespace(book_ticker=book_ticker), clock=lambda: NOW)
    owner = SimpleNamespace(io=io)
    mark = CampaignApplication._terminal_book_mark(owner, "ETHUSDT")
    assert mark.observation.current_rate.decimal == Decimal("1471.22")
    io.clock = lambda: DomainTime(NOW.value - timedelta(seconds=6))
    with pytest.raises(ValueError):
        CampaignApplication._terminal_book_mark(owner, "ETHUSDT")
    assert calls == ["ETHUSDT", "ETHUSDT"]


def test_stalled_owner_only_reports_bounded_code_locations():
    from types import SimpleNamespace
    from threading import Event
    from gridlab.runtime.testnet_campaign_application import _watch_campaign
    from test_ticket168_testnet_shared_admission import NOW

    heartbeat = Event()
    app = SimpleNamespace(_sample_origin=4.0, status={}, monotonic=lambda: 5.0)
    monitor = SimpleNamespace(heartbeat=heartbeat.set, snapshot=lambda: {"write_failures": 0})
    with _watch_campaign(app, monitor, 10, NOW):
        assert heartbeat.wait(2)
    row = app.status["slow_sample_sites"][0]
    assert set(row) == {"last_sample_monotonic", "age_ms", "sites"}
    assert row["age_ms"] == 1000 and len(row["sites"]) <= 4
    assert all(module.startswith("gridlab.") and isinstance(line, int)
               for module, name, line in row["sites"])


def test_event_log_slow_flush_keeps_order_and_isolates_mutable_fields(tmp_path, monkeypatch):
    from threading import Event
    from gridlab.runtime import testnet_campaign_application as application

    started, release = Event(), Event()
    original = application._append_event
    path = tmp_path / "events.jsonl"

    def stall(*args, **kwargs):
        started.set()
        assert release.wait(5)
        original(*args, **kwargs)

    monkeypatch.setattr(application, "_append_event", stall)
    log = application._CampaignEvents()
    facts = {"timing": [1]}
    try:
        log(path, "readiness_sample", facts=facts)
        assert started.wait(1)
        facts["timing"].append(2)
        log(path, "account_read_batch", facts=facts)
    finally:
        release.set()
        log.close()
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["type"] for r in rows] == ["readiness_sample", "account_read_batch"]
    assert [r["facts"]["timing"] for r in rows] == [[1], [1, 2]]


def test_event_log_flush_failure_is_not_silently_discarded(tmp_path, monkeypatch):
    from gridlab.runtime import testnet_campaign_application as application

    def fail(*args, **kwargs):
        raise OSError("fixture disk unavailable")
    monkeypatch.setattr(application, "_append_event", fail)
    log = application._CampaignEvents()
    log(tmp_path / "events.jsonl", "readiness_sample")
    with pytest.raises(OSError):
        log.close()


def test_paired_read_failure_discards_the_other_success():
    import time
    from types import SimpleNamespace
    from gridlab.runtime.testnet_campaign_application import _ActiveReads
    from test_ticket168_testnet_shared_admission import NOW

    def open_orders(symbol):
        if symbol == "ETHUSDT":
            raise TimeoutError("fixture")
        return SimpleNamespace(received_at=NOW)

    reads = _ActiveReads(SimpleNamespace(open_orders=open_orders), lambda: None, time.monotonic)
    with pytest.raises(TimeoutError):
        reads.prepare_pair({"BTCUSDT": None, "ETHUSDT": None})
    assert reads.drained(0) and not reads.prefetched
    assert [row["operation"] for row in reads.attempts] == ["open_orders"] * 2


def test_five_symbol_prefetch_is_bounded_to_pairs():
    import time
    from threading import Barrier, Lock
    from types import SimpleNamespace
    from gridlab.runtime.testnet_campaign_application import _ActiveReads
    from test_ticket168_testnet_shared_admission import NOW

    calls = []
    lock = Lock()
    barrier = Barrier(2, timeout=3)

    class Rest:
        def open_orders(self, **kwargs):
            with lock:
                calls.append(("open", kwargs["symbol"]))
            barrier.wait()
            return SimpleNamespace(received_at=NOW, body=kwargs)

        def my_trades(self, **kwargs):
            with lock:
                calls.append(("trades", kwargs["symbol"]))
            barrier.wait()
            return SimpleNamespace(received_at=NOW, body=kwargs)

    cursors = {symbol: None for symbol in ("ADA", "BTC", "ETH", "SOL", "XRP")}
    reads = _ActiveReads(Rest(), lambda: None, time.monotonic)
    reads.prepare_five(cursors)
    assert len(calls) == 8
    assert len(reads.prefetched) == 8
    assert all(symbol != "XRP" for _, symbol in calls)
    assert reads.drained(0)


def test_five_symbol_prefetch_discards_first_pair_if_second_pair_fails():
    import time
    from types import SimpleNamespace
    from gridlab.runtime.testnet_campaign_application import _ActiveReads
    from test_ticket168_testnet_shared_admission import NOW

    class Rest:
        def open_orders(self, **kwargs):
            if kwargs["symbol"] == "SOL":
                raise TimeoutError("fixture")
            return SimpleNamespace(received_at=NOW)

        def my_trades(self, **kwargs):
            return SimpleNamespace(received_at=NOW)

    reads = _ActiveReads(Rest(), lambda: None, time.monotonic)
    with pytest.raises(TimeoutError):
        reads.prepare_five({symbol: None for symbol in ("ADA", "BTC", "ETH", "SOL", "XRP")})
    assert reads.drained(0)
    assert not reads.prefetched


@pytest.mark.parametrize("interrupt", [False, True])
def test_paired_overlap_reads_drain_and_never_reuse_across_batches(interrupt):
    import time
    from threading import Barrier, get_ident
    from types import SimpleNamespace
    from gridlab.runtime.testnet_campaign_application import _ActiveReads, _ReadInterrupted
    from test_ticket168_testnet_shared_admission import NOW

    calls = []
    owner = get_ident()
    barrier = Barrier(2, timeout=3)

    class Rest:
        def open_orders(self, **kw):
            calls.append(("open", kw["symbol"]))
            barrier.wait()
            return SimpleNamespace(received_at=NOW, body=kw)

        def my_trades(self, **kw):
            calls.append(("trades", kw["symbol"]))
            barrier.wait()
            return SimpleNamespace(received_at=NOW, body=kw)

    def service():
        assert get_ident() == owner
        if interrupt and calls:
            raise _ReadInterrupted("superseded")

    reads = _ActiveReads(Rest(), service, time.monotonic)
    cursors = {"BTCUSDT": 7, "ETHUSDT": None}
    if interrupt:
        with pytest.raises(_ReadInterrupted):
            reads.prepare_pair(cursors)
        assert reads.drained(0) and len(calls) == 2 and not reads.prefetched
        return
    reads.prepare_pair(cursors)
    assert sorted(calls[:2]) == [("open", key) for key in cursors]
    for symbol, cursor in cursors.items():
        assert reads.open_orders(symbol=symbol).body["symbol"] == symbol
        assert reads.my_trades(symbol=symbol, order_id=None, from_id=cursor, limit=1000).body["from_id"] == cursor
    assert len(calls) == len(reads.attempts) == 4 and not reads.prefetched


def test_private_dual_reconciliation_runs_owner_settlement_after_paired_reads(tmp_path):
    class FastClock(FixtureVenue):
        def drain_private(self):
            return ()

        def sleep(self, seconds):
            super().sleep(seconds)
            if self.orders:
                self.seconds += 3600

    class Owner(CampaignApplication):
        def refresh_one_grid(self, *args):
            self.account_recheck_requested = True
            return super().refresh_one_grid(*args)

        def reconcile(self, *, reads=None, **kwargs):
            result = super().reconcile(reads=reads, **kwargs)
            if reads is not None:
                batches.append([r["operation"] for r in reads.attempts])
                assert reads.drained(0) and not reads.prefetched
            return result

    batches = []
    directory = tmp_path / "dual"
    full = _small_manifest()
    manifest = replace(full, grids=tuple(
        replace(grid, level_count_including_bounds=3,
                allocated_quote=_quote("65" if grid.symbol == "BTCUSDT" else "60"))
        for grid in full.grids
    ), unallocated_quote=_quote("25"))
    venue = FastClock(manifest, directory, btc_recovery=1.6)
    marker = tmp_path / (_account_owner(venue.account_evidence) + ".json")
    marker.write_text(json.dumps(dict(active=False, qualified=True, readiness_passed=True,
                                      stage="t03", duration_seconds=1800,
                                      **_prior_files(tmp_path / "prior", "t03", 1800, marker.stem))))
    assert run_campaign(
        stage="t04", manifest=manifest, campaign_id="dual", directory=directory,
        seconds=3600, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
        lock_root=tmp_path, application_factory=lambda *args: Owner(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )
    assert batches[0] == ["open_orders", "open_orders", "my_trades", "my_trades", "account"]
    assert len(venue.placement_params) == len(venue.cancel_params) == 2


@pytest.mark.parametrize("sell_fills", [False, True, "recover"])
def test_late_btc_fill_below_range_dispatches_only_backed_paired_sell(tmp_path, sell_fills):
    from types import SimpleNamespace

    from gridlab.canonical.safety import AllowedCommandClass
    from gridlab.canonical.values import ExactDecimal
    from gridlab.runtime.market_data import BestBidOffer
    from gridlab.runtime.testnet_rules import testnet_exchange_info_source
    from test_ticket167_testnet_symbol_decisions import _window

    class LateVenue(FixtureVenue):
        def sleep(self, seconds):
            super().sleep(seconds)
            if self.orders:
                self.seconds = max(self.seconds, 826)

        def drain_private(self):
            if sell_fills and len(self.trades) == 1:
                for row in self.orders.values():
                    if row["symbol"] == "BTCUSDT" and row["side"] == "SELL":
                        frame = self.fill(row)
                        return frame, frame
            return super().drain_private() if self.seconds >= 826 else ()

    def market_for(profile, rules):
        def market(at):
            sequence = int(at.value.timestamp() // 60)
            symbol = profile.symbol
            window = _window(symbol, "fixture-" + symbol, at, sequence * 10)
            reference = Decimal("1550" if symbol == "ETHUSDT" else "47961.68")
            if venue.trades and symbol == "BTCUSDT":
                reference = Decimal("46762.63")
                if len(venue.trades) == 2:
                    reference = Decimal("51000")
                    if sell_fills == "recover" and venue.seconds >= 828.8:
                        reference = Decimal("47961.68")

            def price(ratio):
                return ExactDecimal.parse(format(reference * Decimal(ratio), "f"), kind="price")

            window = replace(window, candles=tuple(
                replace(c, open=price("1"), close=price("1"), high=price("1.001"), low=price("0.999"))
                for c in window.candles
            ))
            quote = BestBidOffer("market-bbo/v1", "fixture-depth", sequence, symbol, at, at,
                                 str(reference - Decimal(".01")), "1", str(reference + Decimal(".01")), "1")
            return SimpleNamespace(candles=window, rules=rules, best_bid_offer=quote, refusal_reason=None)
        return market

    class LateOwner(CampaignApplication):
        def poll_market(self):
            super().poll_market()
            if self.status.get("state") == "STOPPING":
                terminal_drains.append(venue.seconds)

        def react(self, *args):
            before = len(venue.placement_params)
            super().react(*args)
            if len(venue.placement_params) > before:
                sampled_post_dispatch.append(self._sample_origin == venue.seconds)

        def refresh_one_grid(self, routes, at):
            if venue.seconds > 600:
                for key, rules in self.pinned_rules.items():
                    evidence = replace(rules.evidence, observed_at=at, source=testnet_exchange_info_source(rules.symbol))
                    self.current_rules[key] = replace(rules, evidence=evidence)

    template = _small_manifest()
    manifest = replace(template, unallocated_quote=_quote("25"), grids=tuple(
        replace(g, level_count_including_bounds=4 if g.symbol == "BTCUSDT" else 3,
                allocated_quote=_quote("65" if g.symbol == "BTCUSDT" else "60"), fee_reserve_quote=_quote("5"))
        for g in template.grids
    ))
    directory = tmp_path / "late-btc"
    venue = LateVenue(manifest, directory, btc_recovery=1.6)
    for grid in venue.grids.values():
        grid.proposal_inputs = market_for(grid.profile, grid.rules)
    evidence = []
    sampled_post_dispatch = []
    terminal_drains = []

    def owner(*args):
        app = LateOwner(*args, monotonic=lambda: venue.seconds, sleep=venue.sleep)
        dispatch = app.runner.dispatch_fill_reaction

        def capture(*args, **kwargs):
            evidence.append(kwargs["decision_input"].safety_evaluation)
            result = dispatch(*args, **kwargs)
            venue.seconds += 0.62
            return result

        app.runner.dispatch_fill_reaction = capture
        return app

    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="late-btc", directory=directory,
        seconds=831, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
        lock_root=tmp_path / "authority", application_factory=owner,
    )
    safety = evidence[0]
    assert sampled_post_dispatch == ([True, True] if sell_fills == "recover" else [True])
    assert terminal_drains
    assert not safety.placement_allowed and "range_exhausted" in safety.reason_codes
    assert AllowedCommandClass.INVENTORY_REDUCING in safety.allowed_command_classes
    from gridlab.runtime.testnet_shared_admission import _permits_fill_command

    sell_command = SimpleNamespace(side="SELL", exact_order_intent=SimpleNamespace(role="paired_sell"))
    buy_command = SimpleNamespace(side="BUY", exact_order_intent=SimpleNamespace(role="replacement_buy"))
    at = safety.decision_time
    assert _permits_fill_command(safety, at, "BUY", sell_command)
    assert not _permits_fill_command(safety, at, "SELL", buy_command)
    assert not _permits_fill_command(replace(safety, global_stop_latched=True), at, "BUY", sell_command)
    assert not _permits_fill_command(replace(safety, allowed_command_classes=()), at, "BUY", sell_command)
    buy, sell, *replacements = [row for row in venue.placement_params if row["symbol"] == "BTCUSDT"]
    if sell_fills == "recover":
        [replacement] = replacements
        assert replacement["side"] == "BUY" and replacement["price"] == buy["price"]
        assert replacement["quantity"] == buy["quantity"]
    else:
        assert not replacements
    assert buy["price"] == "46762.63" and sell["price"] == "47548.72"
    assert sell["side"] == "SELL" and sell["type"] == "LIMIT_MAKER"
    assert Decimal(sell["quantity"]) == Decimal(buy["quantity"]) == Decimal("0.00032")
    terminal = json.loads((directory / "financial-terminal.json").read_text())
    assert not terminal["unexplained_native_differences"]
    btc = next(g for g in terminal["grids"] if g["symbol"] == "BTCUSDT")
    if sell_fills:
        assert len(btc["fills"]) == 2 and len(btc["completed_cycles"]) == 1
        assert not Decimal(btc["balances"].get("BTC", "0"))
        status = json.loads((directory / "status.json").read_text())
        assert status["reason"] == "deadline" and status["reconciled"]
        assert any(row.get("last_deferral") == "replacement_exposure_held"
                   for row in status["fill_reactions"].values())
        return
    assert len(btc["fills"]) == 1 and not btc["completed_cycles"]
    assert Decimal(btc["balances"]["BTC"]) == Decimal("0.00032")


def test_connector_preserves_incident_kind_without_raw_transport_detail():
    from types import SimpleNamespace

    from gridlab.runtime import testnet_campaign_venue as venue
    from gridlab.runtime.market_data import MarketIncident
    from test_ticket168_testnet_shared_admission import NOW

    incident = venue.BinanceConnectorIncident("generation", MarketIncident("stream_gap", "raw-detail"), False)
    records = iter([incident, None])
    emitted = []
    grid = SimpleNamespace(
        _pump_terminated=False, _pump=SimpleNamespace(poll=lambda **kwargs: next(records)),
        _emit=emitted.append, profile=SimpleNamespace(symbol="BTCUSDT"),
        generation="generation", _monotonic=lambda: 0, _clock=lambda: NOW, _pending=None, _refresh_due=5,
    )
    venue.TestnetCampaignGridIO.poll(grid)
    [event] = emitted
    assert event.reason == "stream_gap" and event.details == {"fatal": False}


@pytest.mark.parametrize("service", [True, False])
def test_slow_maintenance_keeps_sampling_without_mutating_report_cutoff(monkeypatch, service):
    from datetime import timedelta
    from types import SimpleNamespace

    from gridlab.canonical.events import DomainTime
    from gridlab.runtime import testnet_campaign_application as app
    from test_ticket168_testnet_shared_admission import NOW

    timeline = []
    task = SimpleNamespace(result=lambda: "done")
    monkeypatch.setattr(app, "_start_testnet_read_task", lambda operation: task)

    def wait(tasks, timeout):
        timeline.append("wait")
        return SimpleNamespace(done=timeline.count("wait") > 14)

    monkeypatch.setattr(app, "wait", wait)
    def sample(hold):
        owner._sample_origin = owner.monotonic()
        timeline.append(("sample", hold))

    owner = SimpleNamespace(
        _maintenance_window=((), 10, DomainTime(NOW.value + timedelta(seconds=10))),
        io=SimpleNamespace(clock=lambda: NOW, grids={}), account_recheck_requested=False,
        monotonic=lambda: timeline.count("wait") / 10,
        _sample_origin=-0.35, sample_readiness=sample,
        poll=lambda: timeline.append("poll"),
    )
    assert CampaignApplication._maintenance_read(owner, lambda: None, service_frames=service) == "done"
    assert ("poll" in timeline) == service
    assert timeline.index(("sample", None if service else "report_snapshot_in_progress")) < 3
    assert timeline.count(("sample", None if service else "report_snapshot_in_progress")) >= 3


def test_campaign_reuses_only_completed_gets_and_never_replays_failures(monkeypatch):
    from unittest.mock import MagicMock

    from gridlab.runtime import testnet_transport as transport

    monkeypatch.setattr(transport.urllib.request, "getproxies", lambda: {"https": "http://proxy.test:8080"})
    monkeypatch.setattr(transport.urllib.request, "proxy_bypass", lambda host: False)
    factory = MagicMock()
    monkeypatch.setattr(transport.http.client, "HTTPSConnection", factory)
    conn = factory.return_value
    response = conn.getresponse.return_value.__enter__.return_value
    response.status, response.headers, response.will_close = 200, {}, False
    response.read.side_effect = [b"{}", b"", b"{}", b""]
    client = transport.CampaignReadTransport()
    client.request("GET", "/api/v3/account", api_key="fixture", query="signature=fixture")
    client.request("GET", "/api/v3/time", timeout_seconds=1)
    factory.assert_called_once_with("proxy.test", 8080, timeout=10.0)
    conn.set_tunnel.assert_called_once_with("testnet.binance.vision", 443)
    conn.sock.settimeout.assert_called_once_with(1)
    assert "X-MBX-APIKEY" not in conn.request.call_args.kwargs["headers"]
    conn.getresponse.side_effect = ConnectionError("signature=fixture")
    with pytest.raises(transport.TestnetTransportError) as caught:
        client.request("GET", "/api/v3/account", query="signature=fixture")
    assert "fixture" not in str(caught.value)
    assert conn.request.call_count == 3 and conn.close.called
    fallback = MagicMock()
    monkeypatch.setattr(transport.UrllibTestnetRestTransport, "request", fallback)
    client.request("POST", "/api/v3/order")
    fallback.assert_called_once()
    client.close()
    with pytest.raises(transport.TestnetTransportError):
        client.request("GET", "/api/v3/time")


def test_slow_initial_dispatch_samples_between_signed_orders(tmp_path):
    class SlowStartup(CampaignApplication):
        def publish(self, state, **fields):
            super().publish(state, **fields)
            if state == "STARTING":
                venue.seconds += .65

    class SlowPlacements(FixtureVenue):
        def request(self, method, path, **kwargs):
            receipt = super().request(method, path, **kwargs)
            if method == "POST" and path == "/api/v3/order":
                self.seconds += 0.72
            return receipt

    directory = tmp_path / "slow-start"
    manifest = _small_manifest()
    venue = SlowPlacements(manifest, directory)
    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="slow-start", directory=directory,
        seconds=5, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
        lock_root=tmp_path, application_factory=lambda *args: SlowStartup(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )
    assert len(venue.placement_params) == 2
    snapshot = json.loads((directory / "readiness.terminal.json").read_text())
    assert snapshot["readiness"]["intersection"]["unknown_observed_seconds"] == 0


@pytest.mark.parametrize("refresh,revalidate", [(True, False), (False, True), (False, False)])
def test_campaign_obeys_clock_policy_before_next_routine_check(monkeypatch, refresh, revalidate):
    from types import SimpleNamespace

    from gridlab.runtime import testnet_campaign_venue as venue

    clock = SimpleNamespace(refresh_due=refresh, validation_retry_due=revalidate)
    test_io = SimpleNamespace(
        _monotonic=lambda: 6, _clock_future=None, _next_clock_check=12,
        clock_discipline=clock, grids={}, _market_event_overflow=False,
    )
    work = []
    monkeypatch.setattr(venue, "_start_testnet_read_task", lambda task: work.append(task) or object())
    venue.TestnetCampaignIO.poll(test_io)
    assert len(work) == int(refresh or revalidate)
    if work:
        assert test_io._clock_future is not None


@pytest.mark.parametrize("receipt_age,close_age,expected", [(5, 61, 5), (9, 61, 2.5), (5, 69, 2.5)])
def test_post_close_wait_requires_both_lifetimes(receipt_age, close_age, expected):
    from datetime import timedelta
    from types import SimpleNamespace
    from gridlab.canonical.events import DomainTime
    from gridlab.runtime.testnet_campaign_venue import _settlement_wait
    from test_ticket168_testnet_shared_admission import NOW

    bar = SimpleNamespace(closed_at=DomainTime(NOW.value - timedelta(seconds=close_age)))
    row = SimpleNamespace(received_time=DomainTime(NOW.value - timedelta(seconds=receipt_age)),
                          closed_kline=SimpleNamespace(candle_bar=bar))
    assert _settlement_wait((row,), NOW) == expected


@pytest.mark.parametrize("age,problem,defer", [(5, None, True), (8, None, False), (11, None, False),
                                               (8, "conflicting_closed_candle", False)])
def test_minute_boundary_refresh_only_defers_when_window_stays_fresh(monkeypatch, age, problem, defer):
    from datetime import timedelta
    from types import SimpleNamespace

    from gridlab.canonical.events import DomainTime
    from gridlab.runtime import testnet_campaign_venue as venue
    from test_ticket168_testnet_shared_admission import NOW

    clock = DomainTime(NOW.value.replace(second=59, microsecond=0))
    bar = SimpleNamespace(received_time=DomainTime(clock.value - timedelta(seconds=age)),
                          closed_kline=SimpleNamespace(candle_bar=SimpleNamespace(
                              closed_at=DomainTime(clock.value - timedelta(seconds=59)))))
    grid = SimpleNamespace(
        _pump_terminated=False, _pump=SimpleNamespace(poll=lambda **kwargs: None),
        generation="fixture", _monotonic=lambda: 0, _clock=lambda: clock,
        _pending=None, _refresh_due=0, bars=[bar], problem=problem,
    )
    monkeypatch.setattr(venue, "_start_testnet_read_task", lambda task: task)
    venue.TestnetCampaignGridIO.poll(grid)
    assert (grid._pending is None) is defer
    assert grid._refresh_due == (6 if defer else 9)


def test_pong_arriving_during_sample_cannot_backdate_private_readiness():
    from datetime import timedelta
    from types import SimpleNamespace

    from gridlab.canonical.events import DomainTime
    from test_ticket168_testnet_shared_admission import NOW

    newer = DomainTime(NOW.value + timedelta(milliseconds=1))
    owner = SimpleNamespace(
        last_account=SimpleNamespace(received_at=NOW), last_checkpoint=None,
        io=SimpleNamespace(clock_ready=True, private_ready=True, grids={}, private_observed_at=newer),
        shared_hold=lambda at: None,
        runner=SimpleNamespace(admission=SimpleNamespace(stopped_grids=lambda grids: ())),
    )
    shared, _, components = CampaignApplication.readiness_facts(owner, NOW, {})
    assert shared.classification == components["private"].classification == "refused"
    shared, _, components = CampaignApplication.readiness_facts(owner, newer, {})
    assert shared.classification == components["private"].classification == "ready"


def test_dispatch_reserve_and_pending_overlap_block_placement():
    from datetime import timedelta
    from types import SimpleNamespace

    from gridlab.canonical.events import DomainTime
    from test_ticket168_testnet_shared_admission import NOW

    app = SimpleNamespace(
        account_recheck_requested=False,
        io=SimpleNamespace(clock_ready=True, private_ready=True),
        last_account=SimpleNamespace(received_at=NOW),
        last_checkpoint=SimpleNamespace(ready_for_admission=True),
        runner=SimpleNamespace(settlement=SimpleNamespace(requires_reconciliation=lambda: False)),
    )
    assert CampaignApplication.shared_hold(app, NOW) is None
    at = DomainTime(NOW.value + timedelta(seconds=4))
    assert CampaignApplication.shared_hold(app, at) == "account_dispatch_margin"
    app.account_recheck_requested = True
    assert CampaignApplication.shared_hold(app, NOW) == "account_overlap_in_progress"


@pytest.mark.parametrize("locked", [5, 8])
def test_control_status_retries_are_bounded(tmp_path, monkeypatch, locked):
    from gridlab.runtime.testnet_observation import _write_json
    status = tmp_path / "status.json"
    status.write_text("{}")
    replace = Path.replace
    attempts = 0

    def blocked(source, target):
        nonlocal attempts
        attempts += 1
        if attempts <= locked:
            raise PermissionError("locked")
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", blocked)
    if locked == 8:
        with pytest.raises(PermissionError):
            _write_json(status, {"state":"STOPPED"})
        assert json.loads(status.read_text()) == {}
    else:
        _write_json(status, {"state":"STOPPED"})
        assert json.loads(status.read_text()) == {"state":"STOPPED"}
    assert attempts == min(locked + 1, 8)


def test_periodic_status_is_bounded_and_drained_before_stop(tmp_path, monkeypatch):
    from threading import Event
    from gridlab.runtime import testnet_campaign_application as application

    entered, release = Event(), Event()
    writes = []
    def delayed(path, payload):
        entered.set()
        assert release.wait(5)
        writes.append(payload["orders"][0]["id"])

    monkeypatch.setattr(application, "_write_json", delayed)
    state = {"orders": [{"id": 1}]}
    with application._ActiveStatus(tmp_path / "status.json") as writer:
        try:
            writer.offer(state)
            assert entered.wait(2)
            for value in range(2, 101):
                state["orders"][0]["id"] = value
                writer.offer(state)
            assert not writes
        finally:
            release.set()
    assert writes == [1]


def test_blocked_display_cannot_delay_stop_or_overwrite_terminal(tmp_path, monkeypatch):
    from threading import Event
    import time
    from gridlab.runtime import testnet_campaign_application as application

    entered, release = Event(), Event()
    write = application._write_json
    path = tmp_path / "status.json"
    def blocked(target, payload):
        entered.set()
        release.wait(4)
        write(target, payload)

    monkeypatch.setattr(application, "_write_json", blocked)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            with application._ActiveStatus(path) as writer:
                writer.offer({"state":"ACTIVE","order_authority":True})
                assert entered.wait(1)
        assert time.monotonic() - started < 2
        write(path, {"state":"STOPPED","order_authority":False})
    finally:
        release.set()
    writer.pending.result(timeout=3)
    assert application._display_status(tmp_path) == {"state":"STOPPED","order_authority":False}


def test_status_io_failure_revokes_success(tmp_path, monkeypatch):
    from gridlab.runtime import testnet_campaign_application as application

    def broken(path, payload):
        raise PermissionError("test")

    monkeypatch.setattr(application, "_write_json", broken)
    with pytest.raises(PermissionError):
        with application._ActiveStatus(tmp_path / "status.json") as writer:
            writer.offer({})


def test_private_manifest_scope_and_protected_holdings():
    from gridlab.runtime.testnet_profiles import load_testnet_account_manifest

    root = Path(__file__).resolve().parents[1] / "examples/testnet-multi-grid/supervised"
    for stage, name, seconds in (("t02", "btc", 1800), ("t03", "eth", 1800), ("t04", "both", 3600),
                                 ("t05", "both", 7200), ("t06", "both", 10800)):
        manifest = load_testnet_account_manifest(root / f"private-{name}.json", executable_campaign=True)
        _validated_stage(stage, manifest, seconds)
        if stage == "t06":
            with pytest.raises(CampaignBlocked):
                _validated_stage(stage, manifest, 21600)
        assert manifest.unallocated_quote.decimal >= Decimal("545.1740276")
        with pytest.raises(CampaignBlocked):
            _validated_stage(stage, manifest, seconds - 1)


def _prior_files(path, stage, duration, owner, *, manifest=None, balances=None):
    from datetime import datetime, timedelta, timezone
    from gridlab.canonical._identity import content_identity
    path.mkdir(exist_ok=True)
    manifest = manifest or dict(environment="testnet", manifest_id="fixture", grids=[{"symbol": "ETHUSDT"}])
    balances = balances or {"USDT": "100", "ETH": "1"}
    identity = dict(campaign_id=path.name, generation_id="g", source_revision="1" * 40,
                    manifest_id=manifest["manifest_id"])
    report = dict(state="terminal", terminal_reason="deadline", duration_seconds=duration,
        elapsed_seconds=duration, not_observed_seconds=0, checkpoint_count=duration//300,
        checkpoints_expected=duration//300, write_failures=0, monitor_error=None,
        missed_intervals=dict(count=0, omitted=0, recent=[]), readiness=dict(intersection=dict(
            ready=duration, refused=0, unknown=0, unknown_observed_seconds=0, passes_threshold=True)))
    files = {
        "opening": dict(**identity, stage=stage, account_owner=owner, manifest=manifest),
        "status": dict(**identity, state="STOPPED", reason="deadline", reconciled=True, order_authority=False,
                       readiness_passed=True, private_handoff_pending=False, orders=[dict(execution_state="FILLED")]),
        "readiness": report, "readiness.terminal": report,
        "financial-terminal": dict(**identity, source_coverage_complete=True, conflict_execution_ids=[],
            canonical_account_balances=balances, observed_account_balances=balances,
            quarantined_command_ids=[], unresolved_execution_ids=[], reconciliation_hold_reasons=[], reason_codes=[],
            unexplained_native_differences={}, unsettled_native_deltas={}, account_stop_state=dict(status="STOPPED"),
            report_readiness=dict(consistent=True, status="CONSISTENT", reason_codes=[])),
    }
    start = datetime(2026, 12, 14, tzinfo=timezone.utc)
    end = (start + timedelta(seconds=duration)).isoformat()
    ledger = files["financial-terminal"]
    ledger["source_checkpoint_id"] = content_identity("testnet-offline-source-checkpoint/v1", ledger)
    files["status"].update(started_at=start.isoformat(), deadline=end)
    scopes = ["intersection", "shared", *(grid["symbol"] for grid in manifest["grids"])]
    joint = report["readiness"]["intersection"]
    report["readiness"] = {scope: dict(joint) for scope in scopes}
    report.update(**identity, schema_version="testnet-executable-campaign-monitor/v1",
                  started_at_utc=start.isoformat(), checkpoint_seconds=300,
                  deadline_at_utc=end, window_end_at_utc=end)
    for i in range(300, duration+1, 300):
        files[f"readiness.checkpoint-{i:05d}"] = report | dict(
            state="checkpoint", elapsed_seconds=i, checkpoint_count=i//300,
            readiness={scope: dict(joint, ready=i, passes_threshold=False) for scope in scopes},
            window_end_at_utc=(start+timedelta(seconds=i)).isoformat())
    for key, body in files.items():
        (path / (key + ".json")).write_text(json.dumps(body))
    return dict(campaign_id=path.name, evidence_directory=str(path))


@pytest.mark.parametrize("lengths,allowed", [([2, 1], True), ([2.001], False), ([2, 1.001], False)])
def test_private_terminal_gap_limits_and_financial_veto(tmp_path, lengths, allowed):
    from gridlab.runtime.testnet_private_policy import review
    _prior_files(tmp_path, "t05", 7200, "owner")
    report = json.loads((tmp_path / "readiness.json").read_text())
    total = sum(lengths)
    report["readiness"]["intersection"].update(unknown=total, unknown_observed_seconds=total,
        ready=7200-total, passes_threshold=False)
    report["readiness"]["shared"] = dict(report["readiness"]["intersection"])
    report["readiness"]["ETHUSDT"] = dict(report["readiness"]["intersection"])
    rows = [dict(scope="shared", reasons=["sample_expired"], start_elapsed_seconds=10*i,
                 end_elapsed_seconds=10*i+v) for i, v in enumerate(lengths)]
    report["missed_intervals"].update(count=len(rows)*2, recent=rows + [dict(row, scope="ETHUSDT") for row in rows])

    def evaluate():
        for name in ("readiness", "readiness.terminal"):
            (tmp_path / (name + ".json")).write_text(json.dumps(report))
        for elapsed in range(300, 7201, 300):
            point = tmp_path / f"readiness.checkpoint-{elapsed:05d}.json"
            body = json.loads(point.read_text())
            body.update(missed_intervals=report["missed_intervals"],
                        readiness={k: dict(v, ready=elapsed-total) for k, v in report["readiness"].items()})
            point.write_text(json.dumps(body))
        return review(tmp_path, "t05", tmp_path.name, "owner")

    assert (not evaluate()) is allowed
    report["write_failures"] = 1
    assert "evidence_failure" in evaluate()
    report["write_failures"] = 0
    rows[0]["reasons"] = ["source_expired"]
    assert "readiness_or_gap" in evaluate()
    ledger = tmp_path / "financial-terminal.json"
    ledger.write_text(json.dumps(json.loads(ledger.read_text()) | {"unexplained_native_differences": {"BTC": "0.00000001"}}))
    assert "financial_inconsistency" in evaluate()


@pytest.mark.parametrize("fault", [
    "foreign_campaign", "foreign_checkpoint", "missing_scope", "missing_coverage",
    "regressing_coverage", "foreign_manifest", "balance_difference", "missing_balances",
    "wrong_digest", "unreported_gap", "stale_interval", "missing_checkpoint_identity",
    "inconsistent_scope",
])
def test_private_rejects_inconsistent_evidence_at_both_review_boundaries(tmp_path, fault):
    from gridlab.canonical._identity import content_identity
    from gridlab.runtime.testnet_private_policy import review

    marker = _prior_files(tmp_path / "prior", "t05", 7200, "owner")
    directory = tmp_path / "prior"
    status = json.loads((directory / "status.json").read_text())
    authority = tmp_path / "authority.json"
    authority.write_text(json.dumps(dict(**marker, stage="t05", duration_seconds=7200,
                                          active=False, qualified=True, readiness_passed=True)))

    def closeout():
        return review(directory, "t05", "prior", "owner", status)

    assert closeout() == []
    _require_previous_stage("t06", authority, owner="owner")
    point = directory / "readiness.checkpoint-00600.json"
    data = json.loads(point.read_text())
    ledger_file = directory / "financial-terminal.json"
    ledger = json.loads(ledger_file.read_text())
    if fault == "foreign_campaign":
        for name in ("readiness", "readiness.terminal"):
            file = directory / f"{name}.json"
            file.write_text(json.dumps(json.loads(file.read_text()) | {"campaign_id": "foreign"}))
    elif fault == "foreign_checkpoint":
        data["generation_id"] = "foreign"
    elif fault == "missing_checkpoint_identity":
        del data["source_revision"]
    elif fault == "foreign_manifest":
        data["manifest_id"] = "foreign"
    elif fault == "missing_scope":
        del data["readiness"]["shared"]
    elif fault == "missing_coverage":
        del data["readiness"]
    elif fault == "inconsistent_scope":
        data["readiness"]["shared"].update(ready=599, refused=1)
    elif fault == "regressing_coverage":
        data["readiness"]["intersection"].update(ready=299, refused=301)
    elif fault == "unreported_gap":
        data["readiness"]["intersection"].update(ready=595, unknown=5, unknown_observed_seconds=5)
    elif fault == "stale_interval":
        data["missed_intervals"] = dict(count=1, omitted=0, recent=[dict(
            scope="shared", reasons=["sample_expired"], start_elapsed_seconds=4, end_elapsed_seconds=5)])
    elif fault == "wrong_digest":
        ledger["source_checkpoint_id"] = "stale"
    else:
        if fault == "balance_difference":
            ledger["observed_account_balances"]["ETH"] = "1.00000001"
        else:
            del ledger["observed_account_balances"]
        del ledger["source_checkpoint_id"]
        ledger["source_checkpoint_id"] = content_identity("testnet-offline-source-checkpoint/v1", ledger)
    point.write_text(json.dumps(data))
    ledger_file.write_text(json.dumps(ledger))
    assert closeout()
    with pytest.raises(CampaignBlocked):
        _require_previous_stage("t06", authority, owner="owner")


def test_private_checkpoint_clips_overlapping_scopes_and_keeps_unknown_in_denominator(tmp_path):
    from gridlab.runtime.testnet_private_policy import review

    _prior_files(tmp_path, "t07", 1800, "owner")
    for path in tmp_path.glob("readiness*.json"):
        point = json.loads(path.read_text())
        elapsed = point["elapsed_seconds"]
        rows = []
        for scope, start, end in (("shared", 299, 300.5), ("ETHUSDT", 299.5, 301)):
            end = min(elapsed, end)
            rows.append(dict(scope=scope, reasons=["sample_expired"],
                             start_elapsed_seconds=start, end_elapsed_seconds=end))
            point["readiness"][scope].update(
                ready=elapsed-(end-start), unknown=end-start, unknown_observed_seconds=end-start,
                passes_threshold=False,
            )
        unknown = min(elapsed, 301) - 299
        point["readiness"]["intersection"].update(
            ready=elapsed-unknown, unknown=unknown, unknown_observed_seconds=unknown,
            passes_threshold=False,
        )
        point["missed_intervals"].update(count=2, recent=rows)
        path.write_text(json.dumps(point))

    assert review(tmp_path, "t07", tmp_path.name, "owner") == []
    point = tmp_path / "readiness.checkpoint-00300.json"
    payload = json.loads(point.read_text())
    payload["missed_intervals"]["recent"][0]["start_elapsed_seconds"] = 298.999
    point.write_text(json.dumps(payload))
    assert review(tmp_path, "t07", tmp_path.name, "owner")


def test_private_rejects_missing_inconsistent_or_failed_checkpoint_and_stop_write(tmp_path):
    from gridlab.runtime.testnet_private_policy import review
    _prior_files(tmp_path, "t07", 1800, "owner")
    def errors():
        return review(tmp_path, "t07", tmp_path.name, "owner")
    assert not errors()
    file = tmp_path / "readiness.checkpoint-00600.json"
    good = json.loads(file.read_text())
    file.rename(tmp_path / "held")
    assert errors()
    for bad in (dict(write_failures=1), dict(monitor_error="PermissionError"),
                dict(elapsed_seconds=599), dict(checkpoint_count=5), dict(state="terminal"),
                dict(started_at_utc="other"), dict(window_end_at_utc="other")):
        file.write_text(json.dumps(good | bad))
        assert errors()
    file.write_text(json.dumps(good))
    status = tmp_path / "status.json"
    status.write_text(json.dumps(json.loads(status.read_text()) | dict(stop_publication_failed=True)))
    assert "evidence_failure" in errors()


def test_shorter_t06_can_follow_only_reconciled_superseded_window(tmp_path):
    marker = tmp_path / "authority.json"
    dirs = (tmp_path / "passed", tmp_path / "superseded")
    _prior_files(dirs[0], "t05", 7200, "owner")
    _prior_files(dirs[1], "t06", 21600, "owner")
    marker.write_text(json.dumps(dict(active=False, qualified=False, readiness_passed=False,
                                     stage="t06", duration_seconds=21600, campaign_id="superseded")))
    path = dirs[1] / "status.json"
    status = json.loads(path.read_text()) | dict(readiness_passed=False, reason="account_stop")
    path.write_text(json.dumps(status))
    _require_previous_stage("t06", marker, retry=dirs, owner="owner")
    for change in (dict(reconciled=False), dict(reason="deadline"), dict(order_authority=True)):
        path.write_text(json.dumps(status | change))
        with pytest.raises(CampaignBlocked):
            _require_previous_stage("t06", marker, retry=dirs, owner="owner")


def test_retry_requires_both_account_bound_closeouts(tmp_path):
    marker = tmp_path / "authority.json"
    marker.write_text(json.dumps(dict(active=False, qualified=False, readiness_passed=False,
                                     stage="t04", duration_seconds=3600, campaign_id="failed")))
    dirs = (tmp_path / "passed", tmp_path / "failed")
    for path, stage, passed in zip(dirs, ("t03", "t04"), (True, False)):
        path.mkdir()
        (path / "opening.json").write_text(json.dumps(dict(account_owner="owner", stage=stage, campaign_id=path.name)))
        (path / "status.json").write_text(json.dumps(dict(campaign_id=path.name, state="STOPPED",
            reconciled=True, order_authority=False, readiness_passed=passed, reason="deadline" if passed else "account_stop")))
    _prior_files(dirs[0], "t03", 1800, "owner")
    _require_previous_stage("t04", marker, retry=dirs, owner="owner")
    for stage, owner in (("t05", "owner"), ("t04", "different")):
        with pytest.raises(CampaignBlocked):
            _require_previous_stage(stage, marker, retry=dirs, owner=owner)
    for path in dirs:
        status = path / "status.json"
        original = status.read_text()
        status.write_text(json.dumps(json.loads(original) | {"reconciled": False}))
        with pytest.raises(CampaignBlocked):
            _require_previous_stage("t04", marker, retry=dirs, owner="owner")
        status.write_text(original)


def test_private_stages_require_exact_previous_success(tmp_path):
    marker = tmp_path / "authority.json"
    for stage, previous, duration in (("t02", "stage-a", 900), ("t03", "t02", 1800),
                                      ("t04", "t03", 1800), ("t05", "t04", 3600), ("t06", "t05", 7200)):
        good = dict(active=False, qualified=True, readiness_passed=True, stage=previous, duration_seconds=duration)
        good.update(_prior_files(tmp_path / previous, previous, duration, "owner"))
        marker.write_text(json.dumps(good))
        _require_previous_stage(stage, marker, owner="owner")
        for change in (dict(active=True), dict(stage=stage), dict(duration_seconds=1),
                       dict(qualified=False), dict(readiness_passed=False)):
            marker.write_text(json.dumps(good | change))
            with pytest.raises(CampaignBlocked):
                _require_previous_stage(stage, marker)


@pytest.mark.parametrize("stage,symbol,previous,duration", [
    ("t02", "BTCUSDT", "stage-a", 900), ("t03", "ETHUSDT", "t02", 1800),
    ("t07", "ETHUSDT", "t06", 10800), ("t07b", "ETHUSDT", "t07", 1800),
    ("t07btc", "BTCUSDT", "t07", 1800), ("t07btc2", "BTCUSDT", "t07btc", 1800),
])
def test_single_symbol_maker_preview_and_closeout(tmp_path, stage, symbol, previous, duration):
    full = _small_manifest()
    grid = next(g for g in full.grids if g.symbol == symbol)
    grid = replace(grid, level_count_including_bounds=3,
                   allocated_quote=_quote("65" if symbol == "BTCUSDT" else "60"),
                   fee_reserve_quote=_quote("5"))
    manifest = replace(full, grids=(grid,), unallocated_quote=_quote(str(150 - grid.allocated_quote.decimal)))
    with pytest.raises(CampaignBlocked):
        _validated_stage(stage, full, 1800)
    with pytest.raises(CampaignBlocked):
        _validated_stage(stage, manifest, 1801)

    class FastClock(FixtureVenue):
        def drain_private(self):
            return ()

        def sleep(self, seconds):
            super().sleep(seconds)
            if self.orders:
                self.seconds += 1800

    directory = tmp_path / stage
    venue = FastClock(manifest, directory, btc_recovery=1.6 if symbol == "BTCUSDT" else None)
    marker = tmp_path / (_account_owner(venue.account_evidence) + ".json")
    marker.write_text(json.dumps(dict(active=False, qualified=True, readiness_passed=True,
                                      stage=previous, duration_seconds=duration,
                                      **_prior_files(tmp_path / "prior", previous, duration, marker.stem))))
    if stage in ("t07b", "t07btc2"):
        from datetime import timedelta
        from gridlab.canonical.events import DomainTime
        from gridlab.runtime.testnet_epoch_budget import AccountEpochBudget
        from test_testnet_recenter import write_transition
        AccountEpochBudget(marker, DomainTime(venue.clock().value - timedelta(days=1)))
        write_transition(tmp_path / "prior", venue.clock().value, symbol=symbol)
    if stage.startswith("t07"):
        ledger_path = tmp_path / "prior" / "financial-terminal.json"
        ledger = json.loads(ledger_path.read_text())
        if stage == "t07btc2":
            from datetime import timedelta
            prior_status = tmp_path / "prior" / "status.json"
            old = json.loads(prior_status.read_text())
            old["strategy"]["diagnostic-eth"]["recenter"].update(
                closes=["100", "100"], closed_at=(venue.clock().value - timedelta(minutes=6)).isoformat(),
            )
            prior_status.write_text(json.dumps(old))
        ledger["observed_account_balances"] = {
            row["asset"]:row["free"] for row in venue.account_evidence.body["balances"]
        }
        from gridlab.canonical._identity import content_identity
        ledger["canonical_account_balances"] = dict(ledger["observed_account_balances"])
        ledger.pop("source_checkpoint_id")
        ledger["source_checkpoint_id"] = content_identity("testnet-offline-source-checkpoint/v1", ledger)
        ledger_path.write_text(json.dumps(ledger))
    assert run_campaign(
        stage=stage, manifest=manifest, campaign_id=stage, directory=directory,
        seconds=1800, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
        lock_root=tmp_path, application_factory=lambda *args: CampaignApplication(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )
    [order] = venue.placement_params
    assert (order["type"], order["side"], order["symbol"]) == ("LIMIT_MAKER", "BUY", symbol)
    reference = Decimal("1550" if symbol == "ETHUSDT" else "47824.54")
    assert reference * Decimal("0.995") < Decimal(order["price"]) < reference
    status = json.loads((directory / "status.json").read_text())
    assert status["reconciled"] and not status["order_authority"]
    assert status["orders"][0]["execution_state"] == "CANCELLED"
    if stage in ("t07b", "t07btc2"):
        [reservation] = json.loads(marker.with_suffix(".epochs.json").read_text())["reservations"]
        assert reservation["campaign"] == stage
        assert reservation["source"] == status["predecessor"]["epochs"][-1]
    else:
        assert not marker.with_suffix(".epochs.json").exists()
    if stage == "t07btc2":
        assert status["predecessor"]["direction"] == "up"
        assert "prior_at" in status["predecessor"]
