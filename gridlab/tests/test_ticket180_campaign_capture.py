import json
import sqlite3
import threading
from datetime import datetime, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime import campaign_capture as capture
from gridlab.runtime.hourly_capture import verified_lines
from gridlab.runtime.testnet_campaign_ingress import TestnetPrivateObservation as Observation

NOW = DomainTime(datetime(2026, 12, 23, 12, tzinfo=timezone.utc))


def test_campaign_replays_consumed_pump_inputs_in_grid_order(tmp_path):
    from types import SimpleNamespace
    from test_ticket180_paired_capture import _records
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO as Grid

    class Waiting(capture.CampaignCapture):
        def _capture(self, symbol):
            self.stop.wait(5)
            return {"public_coverage_complete": False}

    symbols = ("BTCUSDT", "ETHUSDT")
    root = tmp_path / "capture"
    with Waiting(root, public.BinancePublicMarketDataEnvironment.TESTNET,
                 symbols, clock=lambda: NOW) as recorder:
        for symbol in symbols:
            stream = iter(_records(symbol))
            grid = Grid(SimpleNamespace(symbol=symbol), None, rest=None, clock=lambda: NOW,
                        pump=SimpleNamespace(poll=lambda **_: next(stream, None)),
                        bootstrap=None, monotonic=lambda: -1)
            grid.observe_input = recorder.record_input
            grid.poll()
            assert grid.generation == "generation-1"
    rows = [json.loads(line) for line in verified_lines(root / "strategy-inputs")]
    report = json.loads((root / "strategy-coverage.json").read_text())
    assert report["positions"] == 4 and not report["complete"]
    for symbol in symbols:
        assert report["symbols"][symbol]["counts"]["market:TRADE"] == 1
        assert "missing_terminal_boundary" in report["symbols"][symbol]["issues"]
    assert [row["position"] for row in rows] == [1, 2, 3, 4]
    assert [row["symbol"] for row in rows] == [s for s in symbols for _ in range(2)]
    for row in rows[1::2]:
        body = capture.decode_payload("public_market", row["payload"])
        assert body["generation_identity"] == "generation-1"
        assert json.loads(body["source_payload"])["data"]["s"] == row["symbol"]
        assert row["observed_at"] == NOW.identity_payload()
        assert row["source"] == "pump"


def test_large_public_budget_requires_explicit_opt_in(tmp_path):
    args = (tmp_path / "capture", public.BinancePublicMarketDataEnvironment.TESTNET, ("BTCUSDT",))
    default = capture.CampaignCapture(*args, clock=lambda: NOW)
    large = capture.CampaignCapture(*args, clock=lambda: NOW,
                                    max_public_bytes=capture.MAX_PUBLIC_CAMPAIGN_BYTES)
    assert default.max_public_bytes == capture.MAX_CAPTURE_BYTES
    assert large.max_public_bytes == capture.MAX_PUBLIC_CAMPAIGN_BYTES
    with pytest.raises(ValueError, match="budget"):
        capture.CampaignCapture(*args, clock=lambda: NOW,
                                max_public_bytes=capture.MAX_PUBLIC_CAMPAIGN_BYTES + 1)


@pytest.mark.parametrize("fault", ["wrong_grid", "budget", "transport"])
def test_input_capture_failure_stops_campaign_without_persisting_fault(tmp_path, fault):
    from test_ticket180_paired_capture import _records

    class Waiting(capture.CampaignCapture):
        def _capture(self, symbol):
            self.stop.wait(5)
            return {"public_coverage_complete": False}

    root = tmp_path / "capture"
    instance = Waiting(
        root, public.BinancePublicMarketDataEnvironment.TESTNET, ("BTCUSDT", "ETHUSDT"),
        clock=lambda: NOW, max_public_bytes=100 if fault == "budget" else 65536,
    )
    _, event = _records("ETHUSDT" if fault == "wrong_grid" else "BTCUSDT")
    with pytest.raises(RuntimeError, match="capture failed"):
        with instance:
            instance.record_input("BTCUSDT", "pump", object() if fault == "transport" else event, NOW)
            assert instance.stop.is_set()
            assert instance.failed.is_set()
    manifest = json.loads((root / "strategy-inputs" / "segments.json").read_text())
    assert not manifest["complete"]
    assert manifest["positions"] == 0


@pytest.mark.parametrize("bad", [None, "signed", "wrong_symbol", "duplicate", "mismatch"])
def test_public_safety_capture_is_route_and_body_bound(tmp_path, bad):
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence

    class Waiting(capture.CampaignCapture):
        def _capture(self, symbol):
            self.stop.wait(5)
            return {"public_coverage_complete": False}

    root = tmp_path / "capture"
    instance = Waiting(root, public.BinancePublicMarketDataEnvironment.TESTNET,
                       ("BTCUSDT",), clock=lambda: NOW)
    body = {"symbols": [{"symbol": "ETHUSDT" if bad == "wrong_symbol" else "BTCUSDT"}]}
    raw = json.dumps(body)
    if bad == "duplicate":
        raw = '{"symbols":[],' + raw[1:]
    receipt = TestnetRestEvidence(
        "GET", "/api/v3/account" if bad == "signed" else "/api/v3/exchangeInfo",
        {} if bad == "mismatch" else body, raw, NOW, 200,
    )
    if bad:
        with pytest.raises(RuntimeError, match="capture failed"):
            with instance:
                instance.record_safety(receipt, symbol="BTCUSDT")
                assert instance.failed.is_set()
        return
    with instance:
        instance.record_safety(receipt, symbol="BTCUSDT")
        instance.record_safety(TestnetRestEvidence(
            "GET", "/api/v3/time", {"serverTime": 123}, '{"serverTime":123}', NOW, 200,
        ), sent_at=NOW)
    rules, clock = [json.loads(line) for line in verified_lines(root / "strategy-inputs")]
    assert rules["payload"]["raw"] == raw
    assert clock["payload"]["sent_at"] == NOW.identity_payload()
    assert clock["position"] == 2


def test_worker_failure_stops_peers_and_seals_incomplete(tmp_path):
    stopped = threading.Event()

    class BrokenCapture(capture.CampaignCapture):
        def _capture(self, symbol):
            if symbol == "BTCUSDT":
                raise OSError("private detail")
            assert self.stop.wait(2)
            return {"public_coverage_complete": False}

    instance = BrokenCapture(
        tmp_path / "capture",
        public.BinancePublicMarketDataEnvironment.TESTNET,
        ("BTCUSDT", "ETHUSDT"),
        clock=lambda: NOW,
        on_failure=stopped.set,
    )
    with pytest.raises(RuntimeError, match="capture failed"):
        with instance:
            assert stopped.wait(2)
    assert instance.failed.is_set()
    report = json.loads((tmp_path / "capture" / "public-coverage.json").read_text())
    assert report["BTCUSDT"] == {"public_coverage_complete": False, "error_type": "OSError"}
    with pytest.raises(ValueError, match="incomplete"):
        list(verified_lines(tmp_path / "capture" / "private-observations"))


def test_private_reason_and_boundary_reject_transport_material(tmp_path):
    class WaitingCapture(capture.CampaignCapture):
        def _capture(self, symbol):
            self.stop.wait(2)
            return {"public_coverage_complete": False}

    instance = WaitingCapture(
        tmp_path / "capture",
        public.BinancePublicMarketDataEnvironment.TESTNET,
        ("BTCUSDT",),
        clock=lambda: NOW,
    )
    with pytest.raises(RuntimeError, match="capture failed"):
        with instance:
            instance.record_private(Observation(NOW, reconciliation_required="signature=secret"))
    assert instance.failed.is_set()
    assert (
        list(verified_lines(tmp_path / "capture" / "private-observations", require_complete=False))
        == []
    )


def test_private_boundary_uses_observed_hour(tmp_path):
    class WaitingCapture(capture.CampaignCapture):
        def _capture(self, symbol):
            self.stop.wait(2)
            return {"public_coverage_complete": False}

    instance = WaitingCapture(
        tmp_path / "capture",
        public.BinancePublicMarketDataEnvironment.TESTNET,
        ("BTCUSDT",),
        clock=lambda: NOW,
    )
    with instance:
        instance.record_private_boundary(kind="gap", gap_id="a" * 32, observed_at=NOW)
    lines = list(verified_lines(tmp_path / "capture" / "private-observations"))
    assert json.loads(lines[0])["payload"]["observed_at"] == NOW.identity_payload()


def test_export_uses_durable_journal_clock_and_rejects_naive_time(tmp_path, monkeypatch):
    db = tmp_path / "journal.sqlite"
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TABLE runtime_journal (item_json, transition_json, journal_fingerprint, committed_at, processing_sequence)"
        )
        connection.execute(
            "INSERT INTO runtime_journal VALUES (?, ?, ?, ?, ?)",
            ('{"value":1}', None, "fingerprint", NOW.identity_payload(), 1),
        )
    monkeypatch.setattr(capture, "_decode_ingress_item", lambda value: value)
    monkeypatch.setattr(capture, "encode_payload", lambda kind, value: value)
    monkeypatch.setattr(capture, "decode_payload", lambda kind, value: value)
    output = tmp_path / "export"
    assert capture.export_journal(db, output, testnet=False, hourly=True) == 1
    line = json.loads(next(verified_lines(output)))
    assert line["recorded_at"] == "2026-12-23T12:00:00+00:00"
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE runtime_journal SET committed_at = '2026-12-23T12:00:00'")
    with pytest.raises(ValueError, match="UTC"):
        capture.export_journal(db, tmp_path / "bad", testnet=False)


def test_terminal_journal_export_uses_campaign_budget(tmp_path, monkeypatch):
    from gridlab.runtime import capture_watermarks

    db = tmp_path / "journal.sqlite"
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TABLE runtime_journal (item_json, transition_json, journal_fingerprint, committed_at, processing_sequence)"
        )
        connection.execute(
            "INSERT INTO runtime_journal VALUES (?, ?, ?, ?, ?)",
            ('{"value":"' + "x" * 100 + '"}', None, "fingerprint", NOW.identity_payload(), 1),
        )
    monkeypatch.setattr(capture, "_decode_ingress_item", lambda value: value)
    monkeypatch.setattr(capture, "encode_payload", lambda kind, value: value)
    monkeypatch.setattr(capture, "decode_payload", lambda kind, value: value)
    monkeypatch.setattr(capture, "MAX_CAPTURE_BYTES", 1)
    monkeypatch.setattr(capture, "MAX_JOURNAL_EXPORT_BYTES", 4096, raising=False)
    watermark = {"tables": {"runtime_journal": {"rows": 1}}}
    monkeypatch.setattr(capture_watermarks, "record_watermarks", lambda *args, **kwargs: watermark)
    monkeypatch.setattr(capture_watermarks, "verify_watermarks", lambda *args, **kwargs: True)

    export_journal = capture.export_journal
    budgets = []

    def export_with_budget(database, output, *, testnet, hourly=False, max_bytes=None):
        budgets.append(max_bytes)
        return export_journal(
            database, output, testnet=testnet, hourly=hourly, max_bytes=max_bytes
        )

    monkeypatch.setattr(capture, "export_journal", export_with_budget)
    report = capture.export_terminal_journal(
        db, tmp_path / "terminal", mode="paper", campaign_id="run", generation_id="generation"
    )

    assert budgets == [4096]
    assert report["rows"] == 1
    assert report["watermark"] is watermark
    assert len(list(verified_lines(tmp_path / "terminal"))) == 1

    monkeypatch.setattr(capture, "MAX_JOURNAL_EXPORT_BYTES", 1)
    incomplete = tmp_path / "over-budget"
    with pytest.raises(RuntimeError, match="journal export exceeded its byte budget"):
        capture.export_terminal_journal(
            db, incomplete, mode="paper", campaign_id="run", generation_id="generation"
        )
    manifest = json.loads((incomplete / "segments.json").read_text())
    assert manifest["complete"] is False
    assert list(verified_lines(incomplete, require_complete=False)) == []
