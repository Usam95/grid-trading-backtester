"""Opt-in public capture and reconciled journal export for engineering campaigns."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from gridlab.runtime import binance_public as public
from gridlab.runtime.isolated import _decode_ingress_item
from gridlab.runtime.hourly_capture import HourlyCapture
from gridlab.runtime.paired_replay_codec import decode_payload, encode_payload

MAX_SYMBOLS = 5
MAX_CAPTURE_BYTES = 64 * 1024 * 1024
MAX_PUBLIC_CAMPAIGN_BYTES = 64 * 1024 ** 3
# Terminal journals need more room than a short diagnostic capture. Keep each
# campaign export below one third of the pilot VM's 30 GB OS disk.
MAX_JOURNAL_EXPORT_BYTES = 8 * 1024 ** 3


def _journal_time(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    if at.tzinfo is None or at.utcoffset() != timedelta(0):
        raise ValueError("journal recording time must be UTC")
    return at


def _validate_private_payload(value: object) -> None:
    """Reject transport material in typed private facts before persisting it."""
    if isinstance(value, dict):
        for key, item in value.items():
            if re.search(
                r"(?i)(api.?key|secret|signature|authorization|listen.?key|raw.?payload$)", key
            ):
                raise ValueError("private capture contains forbidden transport fields")
            _validate_private_payload(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _validate_private_payload(item)
    elif isinstance(value, str):
        if re.search(
            r"(?i)((?:signature|api.?key|listen.?key|secret)\s*=|bearer\s|authorization:|[\r\n])",
            value,
        ):
            raise ValueError("private capture contains forbidden transport material")


def export_journal(
    database: Path,
    output: Path,
    *,
    testnet: bool,
    hourly: bool = False,
    max_bytes: int | None = None,
) -> int:
    """Stream typed durable facts from a consistent read-only SQLite snapshot."""
    byte_budget = MAX_CAPTURE_BYTES if max_bytes is None else max_bytes
    if type(byte_budget) is not int or not 1 <= byte_budget <= MAX_PUBLIC_CAMPAIGN_BYTES:
        raise ValueError("invalid journal export byte budget")
    statement = (
        "SELECT execution_json, status, recorded_at FROM testnet_campaign_executions ORDER BY rowid"
        if testnet
        else "SELECT item_json, transition_json, journal_fingerprint, committed_at FROM runtime_journal "
        "ORDER BY processing_sequence"
    )
    count = 0
    written = 0
    with (
        closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db,
        HourlyCapture(output) if hourly else output.open("xb") as target,
    ):
        for row in db.execute(statement):
            recorded_at = _journal_time(row[-1])
            source = json.loads(row[0])
            if testnet:
                from gridlab.runtime.testnet_campaign_settlement import _decode_execution

                # The typed settlement projection excludes raw signed request
                # material and retains exact economic and account identities.
                kind = "testnet_settlement_input"
                payload = encode_payload(kind, _decode_execution(source))
                metadata = {"settlement_status": row[1]}
            else:
                kind = "runtime_ingress"
                payload = encode_payload(kind, _decode_ingress_item(source))
                metadata = {
                    "transition": json.loads(row[1]) if row[1] else None,
                    "journal_fingerprint": row[2],
                }
            if decode_payload(kind, payload) != source:
                raise ValueError("stored journal payload did not round-trip exactly")
            line = (
                json.dumps(
                    {
                        "position": count + 1,
                        "kind": kind,
                        "payload": payload,
                        "recorded_at": recorded_at.isoformat(),
                        **metadata,
                    },
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode()
                + b"\n"
            )
            written += len(line)
            if written > byte_budget:
                raise RuntimeError("runtime journal export exceeded its byte budget")
            if isinstance(target, HourlyCapture):
                target.write(line, at=recorded_at)
            else:
                target.write(line)
            count += 1
    return count


def export_terminal_journal(database, output, *, mode, campaign_id, generation_id, control_path=None):
    """Bind the hourly export to a quiescent journal, independently of market coverage."""
    from gridlab.runtime.capture_watermarks import record_watermarks, verify_watermarks

    watermark = record_watermarks(
        database, mode=mode, campaign_id=campaign_id, generation_id=generation_id,
        control_path=control_path,
    )
    rows = export_journal(
        database,
        output,
        testnet=mode == "testnet",
        hourly=True,
        max_bytes=MAX_JOURNAL_EXPORT_BYTES,
    )
    verify_watermarks(database, watermark, control_path=control_path)
    table = "testnet_campaign_executions" if mode == "testnet" else "runtime_journal"
    if rows != watermark["tables"][table]["rows"]:
        raise ValueError("terminal journal row count changed")
    return {
        "watermark": watermark, "rows": rows,
        "segments_sha256": hashlib.sha256((output / "segments.json").read_bytes()).hexdigest(),
    }


def seal_testnet_journal(database, directory, campaign_id, generation_id):
    report = export_terminal_journal(
        database, directory / "settlements", mode="testnet",
        campaign_id=campaign_id, generation_id=generation_id,
    )
    with (directory / "terminal.json").open("x", encoding="utf-8") as file:
        json.dump(report, file, sort_keys=True, indent=2)
    if not report["watermark"]["complete"]:
        raise RuntimeError("Testnet terminal journal evidence incomplete")


class CampaignCapture:
    """Supervise isolated public connector workers for one campaign."""

    def __init__(
        self,
        directory: Path,
        origin: public.BinancePublicMarketDataEnvironment,
        symbols: tuple[str, ...],
        *,
        clock,
        connector_factory=public.BinancePublicMarketDataConnector,
        on_failure=None,
        max_public_bytes=MAX_CAPTURE_BYTES,
    ) -> None:
        if (
            not 1 <= len(symbols) <= MAX_SYMBOLS
            or len(set(symbols)) != len(symbols)
            or any(not re.fullmatch(r"[A-Z0-9]{1,20}", symbol) for symbol in symbols)
        ):
            raise ValueError("capture requires one to five distinct Binance symbols")
        if type(max_public_bytes) is not int or not len(symbols) <= max_public_bytes <= MAX_PUBLIC_CAMPAIGN_BYTES:
            raise ValueError("invalid public campaign byte budget")
        self.directory = directory
        self.origin = origin
        self.symbols = symbols
        self.clock = clock
        self.connector_factory = connector_factory
        self.on_failure = on_failure
        self.max_public_bytes = max_public_bytes
        self.stop = threading.Event()
        self.failed = threading.Event()
        self._failure_lock = threading.Lock()
        self._private_lock = threading.Lock()
        self._private = None
        self._private_position = 0
        self._private_bytes = 0
        self._inputs = None
        self._input_position = 0
        self._input_bytes = 0
        self._pool = ThreadPoolExecutor(max_workers=len(symbols))
        self._workers = {}

    def __enter__(self):
        try:
            self.directory.mkdir(parents=False, exist_ok=False)
            if self.origin is public.BinancePublicMarketDataEnvironment.TESTNET:
                self._inputs = HourlyCapture(self.directory / "strategy-inputs").__enter__()
                self._private = HourlyCapture(
                    self.directory / "private-observations",
                    clock=lambda: self.clock().value,
                ).__enter__()
            for symbol in self.symbols:
                self._workers[symbol] = self._pool.submit(self._capture, symbol)
                self._workers[symbol].add_done_callback(self._source_finished)
        except BaseException:
            self.stop.set()
            self._pool.shutdown(wait=True, cancel_futures=True)
            if self._inputs is not None:
                self._inputs.__exit__(RuntimeError, None, None)
            if self._private is not None:
                self._private.__exit__(RuntimeError)
                self._private = None
            raise
        return self

    def _source_finished(self, future) -> None:
        # A connector that exits while the campaign is still active has
        # stopped recording, even when it returned a valid partial file.
        if future.cancelled() or future.exception() is not None or not self.stop.is_set():
            self._fail()

    def _fail(self) -> None:
        with self._failure_lock:
            if self.failed.is_set():
                return
            self.failed.set()
        self.stop.set()
        if self.on_failure is not None:
            try:
                self.on_failure()
            except Exception:
                # The failed flag and stop signal remain set for the owner.
                pass

    def record_input(self, symbol, source, record, observed_at) -> None:
        """Record actual grid consumption in poll order, including rejected inputs."""
        from gridlab.runtime.paired_capture import _KINDS

        if self.failed.is_set():
            return
        try:
            if self._inputs is None or symbol not in self.symbols:
                raise ValueError("unbound Testnet strategy stream")
            if source not in ("pump", "rest_window"):
                raise ValueError("unexpected Testnet strategy source")
            kind = _KINDS[type(record)]
            if source == "rest_window" and (
                kind != "public_market" or record.closed_kline is None
            ):
                raise ValueError("invalid Testnet window")
            if kind == "public_market" and record.symbol != symbol:
                raise ValueError("cross-grid market input")
            row = {
                "schema": "testnet-strategy-input/v1",
                "position": self._input_position + 1,
                "symbol": symbol,
                "observed_at": observed_at.identity_payload(),
                "source": source,
                "kind": kind,
                "payload": encode_payload(kind, record),
            }
            self._append_input(row, observed_at)
        except Exception:
            # Preserve the campaign's authenticated cancellation and reconciliation path.
            self._fail()

    def _append_input(self, row, observed_at):
        line = (json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n").encode()
        if self._input_bytes + len(line) > self.max_public_bytes // 2:
            raise ValueError("strategy input budget exhausted")
        self._inputs.write(line, at=observed_at.value)
        self._input_bytes += len(line)
        self._input_position += 1

    def record_safety(self, receipt, *, symbol=None, sent_at=None):
        """Only exact public Testnet responses are eligible for the input journal."""
        from gridlab.runtime.testnet_private_api import TestnetRestEvidence

        def unique(pairs):
            result = dict(pairs)
            if len(result) != len(pairs):
                raise ValueError("duplicate public response field")
            return result

        if self.failed.is_set():
            return
        try:
            path = "/api/v3/time" if symbol is None else "/api/v3/exchangeInfo"
            if (
                self._inputs is None or type(receipt) is not TestnetRestEvidence
                or receipt.method != "GET" or receipt.status_code != 200 or receipt.path != path
            ):
                raise ValueError("invalid public safety response")
            raw = receipt.raw_payload
            body = json.loads(raw, object_pairs_hook=unique)
            if not isinstance(body, dict) or body != receipt.body:
                raise ValueError("inconsistent public response")
            _validate_private_payload(body)
            if symbol is None:
                if (
                    set(body) != {"serverTime"} or type(body["serverTime"]) is not int
                    or sent_at is None or sent_at.value > receipt.received_at.value
                ):
                    raise ValueError("invalid public clock sample")
            elif (
                symbol not in self.symbols or sent_at is not None
                or [item["symbol"] for item in body["symbols"]] != [symbol]
            ):
                raise ValueError("invalid public rule scope")
            self._append_input({
                "schema": "testnet-strategy-input/v1",
                "position": self._input_position + 1,
                "symbol": symbol,
                "observed_at": receipt.received_at.identity_payload(),
                "source": "public_rest",
                "kind": "clock" if symbol is None else "rules",
                "payload": {
                    "path": path, "raw": raw,
                    "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                    "sent_at": sent_at.identity_payload() if sent_at else None,
                },
            }, receipt.received_at)
        except Exception:
            self._fail()

    def record_private(self, observation) -> None:
        kind = "testnet_private_observation"
        try:
            payload = encode_payload(kind, observation)
            reason = observation.reconciliation_required
            if reason not in (None, "authenticated_balance_delta_requires_full_snapshot"):
                raise ValueError("unapproved private reconciliation reason")
            _validate_private_payload(payload)
            self._write_private(kind, payload, at=observation.received_at.value)
        except (TypeError, ValueError):
            self._fail()

    def record_private_boundary(self, *, kind: str, gap_id: str, observed_at) -> None:
        if kind not in {"gap", "overlap"}:
            raise ValueError("invalid private capture boundary")
        try:
            if not re.fullmatch(r"[0-9a-f]{32}", gap_id):
                raise ValueError("invalid private capture gap identity")
            payload = {"gap_id": gap_id, "observed_at": observed_at.identity_payload()}
            _validate_private_payload(payload)
            self._write_private(kind, payload, at=observed_at.value)
        except (TypeError, ValueError):
            self._fail()

    def _write_private(self, kind: str, payload: dict, *, at: datetime) -> None:
        if self._private is None:
            raise RuntimeError("private recording requires an active Testnet capture")
        try:
            with self._private_lock:
                line = (
                    json.dumps(
                        {
                            "position": self._private_position + 1,
                            "kind": kind,
                            "payload": payload,
                        },
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode()
                    + b"\n"
                )
                if self._private_bytes + len(line) > MAX_CAPTURE_BYTES:
                    raise OSError("private capture byte budget exceeded")
                self._private.write(line, at=at)
                self._private.flush()
                self._private_position += 1
                self._private_bytes += len(line)
        except (OSError, ValueError):
            self._fail()

    def _capture(self, symbol: str) -> dict:
        from dataclasses import replace

        from gridlab.runtime.paired_capture import capture_writer, verify_capture
        from gridlab.runtime.paired_replay_codec import CapturedRestPage
        from gridlab.runtime.paper_launch import _market_data_config, _market_policy

        policy = _market_policy()
        # Bound five workers to the existing one-second cadence instead of
        # multiplying the Paper shakedown's faster polling rate.
        policy = replace(policy, rest_poll_interval_seconds=1, rest_weight_budget_per_minute=240)
        config = replace(
            _market_data_config(policy),
            symbol=symbol,
            raw_trade_stream_enabled=True,
            market_data_environment=self.origin,
        )
        path = self.directory / symbol
        with capture_writer(
            path, self.origin, symbol,
            max_bytes=self.max_public_bytes // (2 if self._inputs else 1) // len(self.symbols),
            hourly=True,
            utc_clock=(lambda: self.clock().value) if self.clock is not None else None,
        ) as write:
            connector = self.connector_factory(
                config, wall_clock=self.clock, bootstrap_observer=write,
                page_observer=lambda generation, page: write(CapturedRestPage(generation, page)),
            )
            with closing(connector.records(stop_event=self.stop, max_reconnects=0)) as records:
                for record in records:
                    write(record)
        return verify_capture(path)

    def __exit__(self, exc_type, exc_value, traceback):
        self.stop.set()
        self._pool.shutdown(wait=True, cancel_futures=False)
        reports = {}
        for symbol, future in self._workers.items():
            try:
                reports[symbol] = future.result()
            except Exception as exc:
                self._fail()
                reports[symbol] = {
                    "public_coverage_complete": False,
                    "error_type": type(exc).__name__,
                }
        if self._inputs is not None:
            try:
                self._inputs.__exit__(
                    RuntimeError if self.failed.is_set() else exc_type, exc_value, traceback
                )
                from gridlab.runtime.strategy_capture_check import verify_strategy_inputs
                strategy = verify_strategy_inputs(self.directory / "strategy-inputs", self.symbols)
            except Exception as exc:
                strategy = {"complete": False, "error_type": type(exc).__name__}
                self._fail()
            finally:
                self._inputs = None
            try:
                with (self.directory / "strategy-coverage.json").open("x", encoding="utf-8") as file:
                    json.dump(strategy, file, sort_keys=True, indent=2)
            except OSError:
                self._fail()
        try:
            if self._private is not None:
                with self._private_lock:
                    self._private.__exit__(
                        RuntimeError if self.failed.is_set() else exc_type, exc_value, traceback
                    )
        except Exception:
            self._fail()
            if exc_type is None:
                raise
        finally:
            self._private = None
            with (self.directory / "public-coverage.json").open("x", encoding="utf-8") as file:
                json.dump(reports, file, sort_keys=True, indent=2)
        if self.failed.is_set() and exc_type is None:
            raise RuntimeError("campaign capture failed; coverage is incomplete")
