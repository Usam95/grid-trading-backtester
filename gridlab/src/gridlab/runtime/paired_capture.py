"""Bounded public-feed capture and offline verification for engineering runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterable
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from gridlab.canonical.events import DomainTime
from gridlab.canonical._identity import content_identity

from gridlab.runtime import binance_public as public
from gridlab.runtime.capture_intervals import CaptureIntervals
from gridlab.runtime.binance_safety_source import (
    BinanceSafetySourceCollector,
    UrllibBinanceSafetyRestTransport,
)
from gridlab.runtime.paired_experiment import manifest_identity
from gridlab.runtime.hourly_capture import HourlyCapture, MAX_MANIFEST_BYTES, verified_lines
from gridlab.runtime.paired_replay_codec import CapturedRestPage, _wire, decode_payload, encode_payload
from gridlab.runtime.paper_clock import calibrate_paper_clock
from gridlab.runtime.paper_launch import _market_data_config, _market_policy, _safety_source_policy

_KINDS = {
    CapturedRestPage: "rest_page",
    public.BinancePublicMarketEvent: "public_market",
    public.BinanceDepthSnapshotRecord: "depth_snapshot",
    public.BinanceDepthDerivedBBOObservationRecord: "derived_bbo",
    public.BinanceAggregateTradeObservationRecord: "rest_aggregate",
    public.BinanceGenerationStarted: "source_open",
    public.BinanceGenerationClosed: "source_close",
    public.BinanceConnectorIncident: "source_incident",
}
_REQUIRED = {
    "source_open", "source_close", "depth_snapshot", "derived_bbo", "rest_aggregate", "rest_page",
    "market:TRADE", "market:AGGREGATE_TRADE", "market:KLINE", "market:BBO", "market:DEPTH_DIFF",
}
_MAX_BYTES = 64 * 1024 * 1024
MAX_HOURLY_STREAM_BYTES = 64 * 1024 ** 3
MAX_VERIFICATION_IDS = 2_000_000
MAX_INDEX_BYTES = 8 * 1024 ** 3
MAX_REPORTED_MATCHES = 10_000
_TRADE_FIELDS = ("a", "p", "q", "f", "l", "T", "m")


def _reject_json_constant(value):
    raise ValueError(f"non-finite JSON constant: {value}")


def _finite_json_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("non-finite JSON number")
    return result


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate public capture field")
    return result


def _checked_source(raw: str, digest: str) -> dict:
    if hashlib.sha256(raw.encode()).hexdigest() != digest:
        raise ValueError("public source digest mismatch")
    return json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_reject_json_constant,
                      parse_float=_finite_json_float)


class _DiskIndex:
    """Disposable indexed facts for hourly verification."""

    def __init__(self, db, kind):
        self.db = db
        self.kind = kind

    def __contains__(self, key):
        return self.db.execute(
            "SELECT 1 FROM facts WHERE kind=? AND id=?", (self.kind, key)
        ).fetchone() is not None

    def setdefault(self, key, value):
        encoded = json.dumps(value, separators=(",", ":"), allow_nan=False)
        row = self.db.execute(
            "SELECT value FROM facts WHERE kind=? AND id=?", (self.kind, key)
        ).fetchone()
        if row is None:
            self.db.execute("INSERT INTO facts VALUES (?, ?, ?)", (self.kind, key, encoded))
            return value
        return json.loads(row[0]) if isinstance(value, list) else (
            tuple(json.loads(row[0])) if isinstance(value, tuple) else json.loads(row[0])
        )


def _disk_summary(db):
    def scalar(sql):
        return db.execute(sql).fetchone()[0]

    if scalar("SELECT count(*) FROM facts s JOIN facts r ON r.kind='rest' AND r.id=s.id "
              "WHERE s.kind='stream' AND s.value != r.value"):
        raise ValueError("REST and WebSocket aggregate trades disagree")
    join = " FROM facts s JOIN facts r ON r.kind='rest' AND r.id=s.id WHERE s.kind='stream'"
    match_count = scalar("SELECT count(*)" + join)
    matches = [row[0] for row in db.execute(
        "SELECT s.id" + join + " ORDER BY s.id LIMIT ?", (MAX_REPORTED_MATCHES,)
    )]
    missing = scalar("SELECT count(*) FROM facts s WHERE s.kind='stream' AND NOT EXISTS "
                     "(SELECT 1 FROM facts r WHERE r.kind='rest' AND r.id=s.id)")

    def has_gap(kind):
        count, low, high = db.execute(
            "SELECT count(*), min(id), max(id) FROM facts WHERE kind=?", (kind,)
        ).fetchone()
        return bool(count and high - low + 1 != count)

    return matches, match_count, bool(missing), has_gap("individual"), has_gap("rest")


def _observe_trade(index, row: dict) -> None:
    key = row["a"]
    facts = tuple(row[field] for field in _TRADE_FIELDS)
    if isinstance(index, dict) and key not in index and len(index) >= MAX_VERIFICATION_IDS:
        raise ValueError("aggregate verification index exceeds supported budget")
    if index.setdefault(key, facts) != facts:
        raise ValueError("conflicting aggregate trade observations")


def _append(output, value: dict, remaining: int) -> int:
    encoded = json.dumps(value, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if len(encoded) > remaining:
        raise RuntimeError("public capture exceeded its byte budget")
    output.write(encoded)
    return remaining - len(encoded)


def _experiment_binding(manifest: dict, origin: str, symbol: str) -> dict:
    identity = manifest_identity(manifest)
    mode = "TESTNET" if origin == "testnet" else "ENGINEERING_PAPER"
    run = manifest["runs"][mode]
    grids = [grid for grid in run["grids"] if grid["symbol"] == symbol]
    if len(grids) != 1:
        raise ValueError("capture symbol is absent from the paired manifest")
    return {
        "manifest_identity": identity, "experiment_id": manifest["experiment_id"],
        "run_id": run["run_id"], "grid_id": grids[0]["grid_id"],
        "market_generation_id": grids[0]["market_generation_id"],
    }


def capture_records(
    path: Path,
    origin: public.BinancePublicMarketDataEnvironment,
    symbol: str,
    records: Iterable[public.BinanceConnectorRecord],
    *,
    max_bytes: int = _MAX_BYTES,
    manifest: dict | None = None,
    hourly: bool = False,
    utc_clock=None,
) -> None:
    """Write one bounded, append-only stream. An interrupted file lacks its trailer."""
    with capture_writer(path, origin, symbol, max_bytes=max_bytes, manifest=manifest,
                        hourly=hourly, utc_clock=utc_clock) as write:
        for record in records:
            write(record)


@contextmanager
def capture_writer(path, origin, symbol, *, max_bytes=_MAX_BYTES, manifest=None,
                   hourly=False, utc_clock=None):
    """Single-producer recorder shared by offline capture and the Paper connector."""
    origin = public.BinancePublicMarketDataEnvironment(origin)
    limit = MAX_HOURLY_STREAM_BYTES if hourly else _MAX_BYTES
    if type(max_bytes) is not int or not 1 <= max_bytes <= limit:
        raise ValueError("invalid public capture byte budget")
    header: dict[str, object] = {
        "schema": "paired-public-capture/v1", "origin": origin.value, "symbol": symbol,
    }
    if manifest is not None:
        header["binding"] = _experiment_binding(manifest, origin.value, symbol)
    if hourly:
        target = HourlyCapture(path, clock=utc_clock) if utc_clock else HourlyCapture(path)
    else:
        target = path.open("xb")
    with target as output:
        remaining = _append(output, header, max_bytes)
        position = 0
        started = time.monotonic_ns()
        def write(record):
            nonlocal position, remaining
            kind = _KINDS[type(record)]
            if (manifest is not None and kind == "source_open"
                    and record.generation.source_identity != header["binding"]["market_generation_id"]):
                raise ValueError("source generation conflicts with paired manifest")
            position += 1
            remaining = _append(output, {
                "position": position, "offset_us": (time.monotonic_ns() - started) // 1_000,
                "kind": kind, "payload": encode_payload(kind, record),
            }, remaining)

        yield write
        _append(output, {"end_position": position}, remaining)


def verify_capture(path: Path, *, manifest: dict | None = None) -> dict:
    """Verify source binding, integrity, coverage and terminal record."""
    if path.is_file() and path.stat().st_size > _MAX_BYTES:
        raise ValueError("capture exceeds supported byte budget")
    counts: Counter[str] = Counter()
    issues: set[str] = set()
    stream_trades: dict = {}
    rest_trades: dict = {}
    individual: dict[int, str] = {}
    depth_cursor = None
    with ExitStack() as resources:
        db = None
        if path.is_dir():
            directory = resources.enter_context(tempfile.TemporaryDirectory(prefix="capture-verify-"))
            db = resources.enter_context(closing(sqlite3.connect(str(Path(directory) / "index.sqlite"))))
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA cache_size=-8192")
            db.execute("PRAGMA page_size=4096")
            db.execute(f"PRAGMA max_page_count={MAX_INDEX_BYTES // 4096}")
            db.execute("CREATE TABLE facts(kind TEXT, id INTEGER, value TEXT NOT NULL, "
                       "PRIMARY KEY(kind,id)) WITHOUT ROWID")
            stream_trades = _DiskIndex(db, "stream")
            rest_trades = _DiskIndex(db, "rest")
            individual = _DiskIndex(db, "individual")
        if path.is_symlink() or (path.is_dir() and (path / "segments.json").is_symlink()):
            raise ValueError("capture links are unsupported")
        if path.is_dir() and (path / "segments.json").stat().st_size > MAX_MANIFEST_BYTES:
            raise ValueError("hourly capture manifest exceeds supported byte budget")
        if path.is_dir() and json.loads(
            (path / "segments.json").read_text(encoding="utf-8")
        )["complete"] is not True:
            issues.add("hourly capture is incomplete")
        source = (
            iter(verified_lines(path, require_complete=False))
            if path.is_dir() else iter(resources.enter_context(path.open("rb")))
        )
        header_bytes = next(source, b"")
        header = json.loads(header_bytes, object_pairs_hook=_unique_fields, parse_constant=_reject_json_constant,
                            parse_float=_finite_json_float)
        total_bytes = len(header_bytes)
        if header["schema"] != "paired-public-capture/v1":
            raise ValueError("unsupported public capture schema")
        origin = public.BinancePublicMarketDataEnvironment(header["origin"])
        intervals = CaptureIntervals(header["symbol"], origin.value)
        config = replace(
            _market_data_config(_market_policy()), symbol=header["symbol"],
            raw_trade_stream_enabled=True, market_data_environment=origin,
        )
        if manifest is not None and header.get("binding") != _experiment_binding(
            manifest, origin.value, header["symbol"]
        ):
            raise ValueError("public capture does not match the paired experiment manifest")
        expected_source = (
            "binance-public" if origin is public.BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
            else "binance-testnet-public"
        )
        generation = None
        page_rows = _DiskIndex(db, "page") if db is not None else {}
        binding = header.get("binding")
        if binding and manifest is None:
            issues.add("paired manifest not supplied for verification")
        generation_open = False
        finished = False
        position = 0
        offset = 0
        for raw in source:
            total_bytes += len(raw)
            if total_bytes > (MAX_HOURLY_STREAM_BYTES if path.is_dir() else _MAX_BYTES):
                raise ValueError("capture exceeds supported byte budget")
            row = json.loads(raw, object_pairs_hook=_unique_fields,
                             parse_constant=_reject_json_constant, parse_float=_finite_json_float)
            if finished:
                raise ValueError("records follow the capture trailer")
            if "end_position" in row:
                if type(row["end_position"]) is not int or row["end_position"] != position:
                    raise ValueError("capture trailer does not match record count")
                finished = True
                continue
            position += 1
            if (type(row["position"]) is not int or type(row["offset_us"]) is not int
                    or row["position"] != position or row["offset_us"] < offset):
                raise ValueError("public capture sequence or clock regressed")
            offset = row["offset_us"]
            kind = row["kind"]
            if kind not in _KINDS.values():
                raise ValueError("nonpublic record in public capture")
            body = decode_payload(kind, row["payload"])
            nested_generation = body.get("generation", {})
            if kind == "source_open":
                if generation_open or nested_generation["source_name"] != expected_source:
                    raise ValueError("capture generation conflicts with origin or prior boundary")
                if generation is not None:
                    issues.add("multiple generations require continuity review")
                generation = nested_generation["source_identity"]
                if binding and binding.get("market_generation_id") != generation:
                    raise ValueError("source generation conflicts with paired manifest")
                if nested_generation["endpoint"] != config.websocket_endpoint:
                    raise ValueError("source endpoint conflicts with origin")
                if manifest and datetime.fromisoformat(nested_generation["started_at"]) > datetime.fromisoformat(manifest["starts_at"]):
                    issues.add("source opened after experiment start")
                depth_cursor = None
                generation_open = True
            record_generation = body.get("generation_identity", nested_generation.get("source_identity"))
            if not generation_open or record_generation != generation:
                raise ValueError("record does not belong to an open capture generation")
            for record in (body, body.get("source_event", {}), body.get("snapshot", {}),
                           body.get("observation", {}).get("aggregate_trade", {})):
                if record.get("symbol", header["symbol"]) != header["symbol"]:
                    raise ValueError("wrong symbol in public capture")
            if kind == "public_market":
                raw_frame = _checked_source(body["source_payload"], body["source_payload_sha256"])
                normalized = public.normalize_binance_public_message(
                    body["source_payload"], config=config,
                    received_time=DomainTime(datetime.fromisoformat(body["received_time"])),
                    generation_identity=generation,
                )
                if normalized is None or encode_payload(kind, normalized)["digest"] != row["payload"]["digest"]:
                    raise ValueError("normalized public event conflicts with retained source")
                data = raw_frame["data"]
                if body["kind"] == "TRADE":
                    key = data["t"]
                    if db is None and key not in individual and len(individual) >= MAX_VERIFICATION_IDS:
                        raise ValueError("individual verification index exceeds supported budget")
                    if individual.setdefault(key, body["content_fingerprint"]) != body["content_fingerprint"]:
                        raise ValueError("divergent individual trade overlap")
                if body["kind"] == "DEPTH_DIFF":
                    if depth_cursor is None or data["U"] > depth_cursor + 1:
                        issues.add("depth diff sequence gap")
                    depth_cursor = max(depth_cursor or 0, data["u"])
                if body["kind"] == "AGGREGATE_TRADE":
                    _observe_trade(stream_trades, raw_frame.get("data", raw_frame))
                counts[f"market:{body['kind']}"] += 1
            elif kind == "depth_snapshot":
                snapshot = body["snapshot"]
                raw_snapshot = _checked_source(snapshot["source_payload"], snapshot["source_payload_sha256"])
                if (raw_snapshot["lastUpdateId"] != snapshot["last_update_id"]
                        or raw_snapshot["bids"] != snapshot["bids"] or raw_snapshot["asks"] != snapshot["asks"]):
                    raise ValueError("normalized depth snapshot conflicts with retained source")
                depth_cursor = snapshot["last_update_id"]
                if body["bridge_status"] != "ACCEPT":
                    issues.add("depth snapshot bridge unverified")
            elif kind == "rest_page":
                page = public.parse_binance_aggregate_trade_rest_page(
                    public.BinanceHttpResponse(200, {}, body["source_payload"].encode()),
                    symbol=header["symbol"], requested_from_id=body["requested_from_id"],
                    limit=body["limit"], request_started_at=DomainTime(datetime.fromisoformat(body["request_started_at"])),
                    response_received_at=DomainTime(datetime.fromisoformat(body["response_received_at"])),
                    request_duration_seconds=body["request_duration_seconds"],
                    max_response_bytes=config.max_aggregate_trade_response_bytes,
                    market_data_environment=origin,
                )
                if encode_payload(kind, CapturedRestPage(generation, page)) != row["payload"]:
                    raise ValueError("REST page conflicts with retained source")
                for item in page.observations:
                    if db is None and len(page_rows) >= MAX_VERIFICATION_IDS:
                        raise ValueError("REST page index exceeds supported budget")
                    key = f"{generation}/{page.page_identity}/{item.page_position}"
                    page_rows.setdefault(key, content_identity("rest-page-row/v1", _wire(item)))
            elif kind == "rest_aggregate":
                observation = body["observation"]
                key = f"{generation}/{observation['page_identity']}/{observation['page_position']}"
                if key not in page_rows:
                    issues.add("REST observation lacks source page")
                elif page_rows.setdefault(key, None) != content_identity("rest-page-row/v1", observation):
                    raise ValueError("REST observation conflicts with page position")
                expected_endpoint = (
                    public.BINANCE_AGGREGATE_TRADES_REST_ENDPOINT
                    if origin is public.BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
                    else public.BINANCE_TESTNET_AGGREGATE_TRADES_REST_ENDPOINT
                )
                if observation["endpoint"] != expected_endpoint:
                    raise ValueError("aggregate REST endpoint does not match capture origin")
                trade = _checked_source(
                    observation["source_row_payload"], observation["source_row_payload_sha256"]
                )
                aggregate = observation["aggregate_trade"]
                if any(trade[source] != aggregate[field] for source, field in (
                    ("a", "aggregate_id"), ("f", "first_trade_id"), ("l", "last_trade_id"),
                    ("p", "price"), ("q", "quantity"), ("m", "buyer_is_maker"),
                )):
                    raise ValueError("REST trade conflicts with normalized aggregate")
                _observe_trade(rest_trades, trade)
            elif kind == "source_incident":
                issues.add(body["incident"]["kind"])
            elif kind == "source_close":
                generation_open = False
                if manifest and datetime.fromisoformat(nested_generation["ended_at"]) < datetime.fromisoformat(manifest["ends_at"]):
                    issues.add("source closed before experiment end")
                if body["quality"] != "HEALTHY":
                    issues.add("degraded source generation")
            intervals.observe(kind, body, position, offset)
            counts[kind] += 1
        if db is not None:
            matches, match_count, missing, individual_gap, rest_gap = _disk_summary(db)
    if not finished or generation_open:
        issues.add("capture ended without a complete terminal boundary")
    if db is None:
        overlap = stream_trades.keys() & rest_trades.keys()
        if any(stream_trades[key] != rest_trades[key] for key in overlap):
            raise ValueError("REST and WebSocket aggregate trades disagree")
        matches = sorted(overlap)
        match_count = len(matches)
        missing = bool(stream_trades.keys() - rest_trades.keys())
        individual_gap = bool(individual and max(individual) - min(individual) + 1 != len(individual))
        rest_gap = bool(rest_trades and max(rest_trades) - min(rest_trades) + 1 != len(rest_trades))
    if not match_count:
        issues.add("no matching REST and WebSocket aggregate trades")
    if individual_gap:
        issues.add("individual trade ID gap")
    if missing:
        issues.add("WebSocket aggregates lack REST confirmation")
    if rest_gap:
        issues.add("REST aggregate ID gap")
    issues.update(f"missing {kind}" for kind in _REQUIRED - counts.keys())
    diagnostics = intervals.report()
    if diagnostics["incident_counts"].get("divergent_duplicate"):
        issues.add("divergent duplicate evidence")
    return {
        "origin": origin.value, "symbol": header["symbol"], "counts": dict(counts),
        "intervals": diagnostics,
        "issues": sorted(issues), "binding": header.get("binding"),
        "matching_aggregate_ids": matches[:MAX_REPORTED_MATCHES] if db is not None else matches,
        "matching_aggregate_count": match_count,
        "matching_aggregate_ids_truncated": db is not None and match_count > MAX_REPORTED_MATCHES,
        "public_coverage_complete": not issues,
    }


def _capture(args: argparse.Namespace, manifest: dict | None) -> None:
    collector = BinanceSafetySourceCollector(
        transport=UrllibBinanceSafetyRestTransport(), policy=_safety_source_policy(),
    )
    clock = calibrate_paper_clock(collector.sample_server_time)
    origin = public.BinancePublicMarketDataEnvironment(args.origin)
    config = replace(
        _market_data_config(_market_policy()), symbol=args.symbol,
        raw_trade_stream_enabled=True, market_data_environment=origin,
    )
    stop = threading.Event()
    timer = threading.Timer(args.seconds, stop.set)
    timer.start()
    try:
        with capture_writer(
            args.path, origin, args.symbol, manifest=manifest, hourly=args.hourly,
            utc_clock=lambda: clock.now().value,
        ) as write:
            connector = public.BinancePublicMarketDataConnector(
                config, wall_clock=clock.now,
                page_observer=lambda generation, page: write(CapturedRestPage(generation, page)),
                bootstrap_observer=write,
                generation_identity_factory=(
                    (lambda: _experiment_binding(manifest, origin.value, args.symbol)["market_generation_id"])
                    if manifest else None
                ),
            )
            with closing(connector.records(stop_event=stop, max_reconnects=0)) as records:
                for record in records:
                    write(record)
    finally:
        stop.set()
        timer.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--origin", choices=[origin.value for origin in public.BinancePublicMarketDataEnvironment])
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--hourly", action="store_true", help="write hourly gzip parts to a new directory")
    parser.add_argument("--seconds", type=int, choices=range(1, 121), default=30)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8")) if args.manifest else None
    if args.origin:
        _capture(args, manifest)
    print(json.dumps(verify_capture(args.path, manifest=manifest), sort_keys=True))


if __name__ == "__main__":
    main()
