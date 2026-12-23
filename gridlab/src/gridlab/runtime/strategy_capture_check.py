"""Bounded offline verification of the Testnet strategy-input journal."""

import hashlib
import json
import math
import re
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime.campaign_capture import _validate_private_payload
from gridlab.runtime.hourly_capture import MAX_MANIFEST_BYTES, verified_lines
from gridlab.runtime.paired_capture import MAX_INDEX_BYTES, _DiskIndex
from gridlab.runtime.paired_replay_codec import decode_payload, encode_payload
from gridlab.runtime.paper_launch import _market_data_config, _market_policy

_KINDS = {"public_market", "rest_aggregate", "depth_snapshot", "derived_bbo",
          "source_open", "source_close", "source_incident"}
_MAX_LINE = 4 * 1024 ** 2


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate strategy capture JSON field")
    return result


def _invalid(value):
    raise ValueError("nonfinite strategy capture JSON")


def _json(raw):
    def finite(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("nonfinite strategy capture JSON")
        return result
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid, parse_float=finite)


def _time(value):
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if timestamp.utcoffset() != timedelta(0):
        raise ValueError("strategy capture time must be UTC")
    return timestamp


def _source(raw, digest):
    if type(raw) is not str or hashlib.sha256(raw.encode()).hexdigest() != digest:
        raise ValueError("strategy capture source digest mismatch")
    return _json(raw)


def verify_strategy_inputs(path, symbols):
    """Verify a sealed prefix. Missing boundaries or required evidence remain incomplete."""
    symbols = tuple(islice(symbols, 6))
    with tempfile.TemporaryDirectory(prefix="strategy-verify-") as directory:
        with closing(sqlite3.connect(str(Path(directory) / "index.sqlite"))) as db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA cache_size=-8192")
            db.execute("PRAGMA page_size=4096")
            db.execute(f"PRAGMA max_page_count={MAX_INDEX_BYTES // 4096}")
            db.execute("CREATE TABLE facts(kind TEXT, id TEXT, value TEXT NOT NULL, "
                       "PRIMARY KEY(kind,id)) WITHOUT ROWID")
            try:
                return _verify_strategy_inputs(path, symbols, db)
            except sqlite3.DatabaseError as exc:
                raise ValueError("strategy verification index exceeded or unavailable") from exc


def _verify_strategy_inputs(path, symbols, db):
    if (not 1 <= len(symbols) <= 5 or len(set(symbols)) != len(symbols)
            or any(type(s) is not str or not re.fullmatch(r"[A-Z0-9]{1,20}", s) for s in symbols)):
        raise ValueError("invalid strategy capture symbols")
    manifest_path = path / "segments.json"
    if manifest_path.is_symlink() or manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError("invalid strategy capture manifest")
    manifest = _json(manifest_path.read_bytes())
    issues = {s: set() for s in symbols}
    counts = {s: Counter() for s in symbols}
    active = dict.fromkeys(symbols)
    closed = dict.fromkeys(symbols, False)
    recent = {s: _DiskIndex(db, s + ":events") for s in symbols}
    aggregates = {s: {origin: _DiskIndex(db, s + ":" + origin) for origin in ("stream", "rest")}
                  for s in symbols}
    last = {s: {} for s in symbols}
    clock_count = 0
    position = 0

    def aggregate(symbol, identity, data, origin):
        key = identity + ":" + str(data["a"])
        facts = tuple(data[k] for k in ("a", "p", "q", "f", "l", "T", "m"))
        indexes = aggregates[symbol]
        other = indexes["rest" if origin == "stream" else "stream"]
        if indexes[origin].setdefault(key, facts) != facts or (
            key in other and other.setdefault(key, facts) != facts
        ):
            raise ValueError("conflicting strategy aggregate sources")

    def unconfirmed(symbol):
        return db.execute(
            "SELECT 1 FROM facts s WHERE s.kind=? AND NOT EXISTS "
            "(SELECT 1 FROM facts r WHERE r.kind=? AND r.id=s.id) LIMIT 1",
            (symbol + ":stream", symbol + ":rest"),
        ).fetchone() is not None

    for raw in verified_lines(path, require_complete=False):
        if len(raw) > _MAX_LINE:
            raise ValueError("strategy capture record exceeds byte budget")
        row = _json(raw)
        position += 1
        if row.get("schema") != "testnet-strategy-input/v1" or type(row.get("position")) is not int or row["position"] != position:
            raise ValueError("invalid strategy capture sequence")
        _time(row["observed_at"])
        if set(row) != {"schema", "position", "symbol", "observed_at", "source", "kind", "payload"}:
            raise ValueError("unexpected strategy input fields")
        symbol, source, kind, payload = (row[k] for k in ("symbol", "source", "kind", "payload"))
        if source == "public_rest":
            if kind not in {"clock", "rules"} or (kind == "clock" and symbol is not None) or (
                kind == "rules" and symbol not in issues
            ):
                raise ValueError("invalid public safety scope")
            expected = "/api/v3/time" if kind == "clock" else "/api/v3/exchangeInfo"
            if set(payload) != {"path", "raw", "sha256", "sent_at"} or payload["path"] != expected:
                raise ValueError("invalid public safety route")
            body = _source(payload["raw"], payload["sha256"])
            if not isinstance(body, dict):
                raise ValueError("invalid public safety response")
            _validate_private_payload(body)
            if kind == "clock":
                if (set(body) != {"serverTime"} or type(body["serverTime"]) is not int
                        or body["serverTime"] <= 0 or payload["sent_at"] is None
                        or _time(payload["sent_at"]) > _time(row["observed_at"])):
                    raise ValueError("invalid public clock sample")
                clock_count += 1
            else:
                if payload["sent_at"] is not None or not isinstance(body.get("symbols"), list) or [
                    item.get("symbol") for item in body["symbols"] if isinstance(item, dict)
                ] != [symbol] or len(body["symbols"]) != 1:
                    raise ValueError("invalid public rule scope")
                counts[symbol]["rules"] += 1
            continue
        if source not in {"pump", "rest_window"} or symbol not in issues or kind not in _KINDS:
            raise ValueError("invalid strategy input source or scope")
        body = decode_payload(kind, payload)
        generation = body.get("generation", {})
        if source == "rest_window" and (kind != "public_market" or not body.get("closed_kline")):
            raise ValueError("invalid REST window input")
        if kind == "source_open":
            if active[symbol] is not None or generation.get("source_name") != "binance-testnet-public":
                raise ValueError("invalid Testnet generation opening")
            if closed[symbol]:
                issues[symbol].add("generation_continuity_unverified")
            if any(not stream.startswith(symbol.lower() + "@") for stream in generation["subscriptions"]):
                raise ValueError("cross-grid generation subscription")
            active[symbol] = generation["source_identity"]
            closed[symbol] = False
            last[symbol].clear()
        identity = body.get("generation_identity", generation.get("source_identity"))
        if active[symbol] is None or identity != active[symbol]:
            raise ValueError("strategy input generation mismatch")
        for item in (body, body.get("source_event", {}), body.get("snapshot", {}),
                     body.get("observation", {}).get("aggregate_trade", {})):
            if item.get("symbol", symbol) != symbol:
                raise ValueError("cross-grid strategy input")
        if kind == "public_market":
            raw_event = _source(body["source_payload"], body["source_payload_sha256"])
            if body["kind"] not in {"TRADE", "AGGREGATE_TRADE", "KLINE", "BBO", "DEPTH_DIFF"}:
                raise ValueError("unsupported market input kind")
            config = replace(_market_data_config(_market_policy()), symbol=symbol,
                             raw_trade_stream_enabled=True,
                             market_data_environment=public.BinancePublicMarketDataEnvironment.TESTNET)
            if body.get("rest_depth_quote") is not None:
                from gridlab.runtime.testnet_bbo import (
                    TESTNET_REST_DEPTH_BBO_STREAM, testnet_rest_depth_quote,
                )

                if source != "pump" or body["stream_name"] != TESTNET_REST_DEPTH_BBO_STREAM:
                    raise ValueError("invalid REST quote source")
                sent = body["canonical_event"]["payload"]["request_started_at"]
                normalized = testnet_rest_depth_quote(
                    symbol=symbol, generation_identity=identity,
                    request_started_at=DomainTime(_time(sent)),
                    response_received_at=DomainTime(_time(body["received_time"])),
                    source_payload=body["source_payload"],
                )
                if encode_payload(kind, normalized)["digest"] != payload["digest"]:
                    raise ValueError("REST quote conflicts with source")
            elif source == "rest_window":
                candle = body["closed_kline"]
                if (not isinstance(raw_event, list) or len(raw_event) < 7 or
                    [candle[k] for k in ("open_time_ms", "open", "high", "low", "close", "volume", "close_time_ms")]
                    != raw_event[:7]):
                    raise ValueError("REST candle conflicts with source")
                normalized = public.parse_binance_public_klines_rest_page(
                    public.BinanceHttpResponse(200, {}, ("[" + body["source_payload"] + "]").encode()),
                    config=config, received_time=DomainTime(_time(body["received_time"])),
                    venue_server_time_ms=candle["close_time_ms"] + 1,
                    generation_identity=identity,
                )
                if len(normalized) != 1 or encode_payload(kind, normalized[0])["digest"] != payload["digest"]:
                    raise ValueError("REST candle normalization conflicts with source")
            else:
                normalized = public.normalize_binance_public_message(
                    body["source_payload"], config=config,
                    received_time=DomainTime(_time(body["received_time"])), generation_identity=identity,
                )
                if normalized is None or encode_payload(kind, normalized)["digest"] != payload["digest"]:
                    raise ValueError("market input conflicts with source")
            counts[symbol]["market:" + body["kind"]] += 1
            key = json.dumps((identity, source, body["kind"], body["source_event_key"]), separators=(",", ":"))
            fingerprint = body["content_fingerprint"]
            old = key in recent[symbol]
            if recent[symbol].setdefault(key, fingerprint) != fingerprint:
                raise ValueError("divergent strategy input overlap")
            event_kind = body["kind"]
            if source == "pump" and event_kind in {"TRADE", "AGGREGATE_TRADE"}:
                sequence = body["source_sequence"]
                previous = last[symbol].get(event_kind)
                if previous is not None and sequence > previous + 1:
                    issues[symbol].add("market_sequence_gap:" + event_kind)
                if previous is not None and sequence < previous and not old:
                    issues[symbol].add("unverified_old_overlap:" + event_kind)
                last[symbol][event_kind] = max(previous or 0, sequence)
            if source == "pump" and event_kind == "AGGREGATE_TRADE":
                aggregate(symbol, identity, raw_event["data"], "stream")
            if source == "pump" and event_kind == "DEPTH_DIFF":
                previous = last[symbol].get(event_kind)
                if previous is not None and raw_event["data"]["U"] > previous + 1:
                    issues[symbol].add("depth_sequence_gap")
                last[symbol][event_kind] = max(previous or 0, body["source_sequence"])
        elif kind == "depth_snapshot":
            snapshot = body["snapshot"]
            data = _source(snapshot["source_payload"], snapshot["source_payload_sha256"])
            if any(data[k] != snapshot[n] for k, n in (
                ("lastUpdateId", "last_update_id"), ("bids", "bids"), ("asks", "asks")
            )):
                raise ValueError("depth snapshot conflicts with source")
            if body["bridge_status"] != "ACCEPT":
                issues[symbol].add("depth_snapshot_bridge_unverified")
        elif kind == "rest_aggregate":
            observation = body["observation"]
            if observation["endpoint"] != public.BINANCE_TESTNET_AGGREGATE_TRADES_REST_ENDPOINT:
                raise ValueError("aggregate REST source is not Testnet")
            data = _source(observation["source_row_payload"], observation["source_row_payload_sha256"])
            normalized_trade = observation["aggregate_trade"]
            if any(data[k] != normalized_trade[n] for k, n in (
                ("a", "aggregate_id"), ("f", "first_trade_id"), ("l", "last_trade_id"),
                ("p", "price"), ("q", "quantity"), ("m", "buyer_is_maker")
            )):
                raise ValueError("aggregate REST conflicts with source")
            # Compare exact source lexemes with the stream when both are observed.
            aggregate(symbol, data, "rest")
        elif kind == "derived_bbo":
            event = body["source_event"]
            _source(event["source_payload"], event["source_payload_sha256"])
            if event["generation_identity"] != identity or event["symbol"] != symbol:
                raise ValueError("derived BBO source binding mismatch")
        elif kind == "source_incident":
            issues[symbol].add("source_incident")
        elif kind == "source_close":
            if unconfirmed(symbol):
                issues[symbol].add("aggregate_rest_unconfirmed")
            if body["quality"] != "HEALTHY":
                issues[symbol].add("degraded_generation")
            active[symbol] = None
            closed[symbol] = True
        counts[symbol][kind] += 1
    if not manifest["complete"]:
        for values in issues.values():
            values.add("incomplete_manifest")
    for symbol in symbols:
        if unconfirmed(symbol):
            issues[symbol].add("aggregate_rest_unconfirmed")
        if active[symbol] is not None or not closed[symbol]:
            issues[symbol].add("missing_terminal_boundary")
        for required in ("rules", "source_open", "source_close", "depth_snapshot", "derived_bbo",
                         "rest_aggregate", "market:TRADE", "market:AGGREGATE_TRADE",
                         "market:KLINE", "market:BBO", "market:DEPTH_DIFF"):
            if not counts[symbol][required]:
                issues[symbol].add("missing_" + required)
        if not clock_count:
            issues[symbol].add("missing_clock")
    return {"positions": position, "clock_samples": clock_count,
            "symbols": {s: {"counts": dict(counts[s]), "issues": sorted(issues[s])} for s in symbols},
            "complete": not any(issues.values())}
