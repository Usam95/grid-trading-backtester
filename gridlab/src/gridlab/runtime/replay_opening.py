"""Offline validation and restoration of Paper and Testnet opening captures."""

from __future__ import annotations

import base64
from decimal import Decimal
import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.hourly_capture import verified_lines
from gridlab.runtime.paired_replay_codec import decode_payload
from gridlab.runtime.testnet_rules import testnet_exchange_info_source, venue_rules_from_exchange_info

_PAPER = "paper-opening-capture/v1"
_TESTNET = "testnet-opening-capture/v1"
_MAX_OPENING_BYTES = 8 * 1024 * 1024
_SHA = re.compile(r"sha256:[0-9a-f]{64}\Z")
_SECRET_PARTS = {"apikey", "apisecret", "secret", "signature", "authorization", "listenkey", "password"}


def _secret_scan(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError("opening record contains a non-text key")
            normalized = "".join(character for character in key.lower() if character.isalnum())
            if normalized in _SECRET_PARTS or normalized.endswith("apisecret"):
                raise ValueError("opening record contains a credential field")
            _secret_scan(child)
    elif isinstance(value, list):
        for child in value:
            _secret_scan(child)


def _digest(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError(f"invalid {label} identity")
    return value


def _json_line(line: bytes, position: int) -> dict:
    value = json.loads(line)
    if (not isinstance(value, dict) or type(value.get("position")) is not int
            or value["position"] != position or not isinstance(value.get("record"), dict)):
        raise ValueError("opening record position or shape mismatch")
    _secret_scan(value)
    return value["record"]


def _unpack_payload(kind: str, payload: object) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("invalid typed opening evidence payload")
    body = decode_payload(kind, payload)
    return body


def _bytes_field(value: object, label: str) -> bytes:
    if (not isinstance(value, dict) or value.get("encoding") != "base64"
            or not isinstance(value.get("data"), str)):
        raise ValueError(f"invalid encoded {label}")
    try:
        return base64.b64decode(value["data"], validate=True)
    except (ValueError, TypeError) as error:
        raise ValueError(f"invalid encoded {label}") from error


def _when(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("opening timestamp is missing")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("invalid opening timestamp") from error
    if result.utcoffset() is None:
        raise ValueError("opening timestamp must include UTC offset")
    return result


def _public_body(record: dict, expected_path: str) -> dict:
    if (record.get("method") != "GET" or record.get("path") != expected_path
            or record.get("status") != 200 or not isinstance(record.get("raw_payload"), str)):
        raise ValueError("opening public response provenance mismatch")
    raw = record["raw_payload"].encode("utf-8")
    if len(raw) > _MAX_OPENING_BYTES or hashlib.sha256(raw).hexdigest() != record.get("sha256"):
        raise ValueError("opening public response checksum mismatch")
    body = json.loads(raw)
    _secret_scan(body)
    return body


def _paper(records: list[dict]) -> dict:
    if len(records) < 2:
        raise ValueError("Paper opening capture has no grid records")
    header = records[0]
    if (header.get("kind") != "opening" or header.get("schema") != _PAPER
            or not isinstance(header.get("campaign"), str)):
        raise ValueError("Paper opening header is invalid")
    preview_id = _digest(header.get("preview_digest"), "Paper preview")
    samples = header.get("clock_samples")
    clock = header.get("clock")
    if not isinstance(samples, list) or len(samples) != 3 or not isinstance(clock, dict):
        raise ValueError("Paper opening calibration samples are missing")
    selected_ids = set(clock.get("sample_identities", ()))
    for sample in samples:
        if not isinstance(sample, dict) or type(sample.get("admitted_for_calibration")) is not bool:
            raise ValueError("Paper opening clock sample is malformed")
        evidence = _unpack_payload("server_clock", sample.get("evidence"))
        raw_sample = _bytes_field(evidence.get("raw_payload"), "Paper clock source")
        if hashlib.sha256(raw_sample).hexdigest() != evidence.get("payload_sha256"):
            raise ValueError("Paper opening clock source checksum mismatch")
        sample_id = content_identity("binance-server-time-evidence/v1", {
            key: evidence[key] for key in ("policy_identity", "endpoint", "request_started_at", "received_at",
                                           "server_time", "payload_sha256")})
        if sample.get("identity") != sample_id or sample["admitted_for_calibration"] != (sample_id in selected_ids):
            raise ValueError("Paper opening clock calibration binding mismatch")
    server_clock = _when(clock.get("server_time"))
    if not selected_ids or not any(sample["identity"] in selected_ids for sample in samples):
        raise ValueError("Paper opening has no admitted clock sample")
    admitted_server_times = {
        _when(sample["evidence"]["body"]["server_time"])
        for sample in samples if sample["admitted_for_calibration"]
    }
    if server_clock not in admitted_server_times:
        raise ValueError("Paper clock is not anchored to an admitted source sample")
    grids: dict[str, dict] = {}
    for record in records[1:]:
        if record.get("kind") != "grid" or record.get("schema") != _PAPER:
            raise ValueError("Paper opening contains an unexpected record")
        symbol = record.get("symbol")
        if not isinstance(symbol, str) or symbol in grids:
            raise ValueError("Paper opening symbol is missing or duplicated")
        history = record.get("history")
        plan = record.get("plan")
        allocation = record.get("allocation")
        if (not isinstance(history, dict) or not isinstance(plan, dict)
                or not isinstance(allocation, (str, int, float))):
            raise ValueError("Paper opening grid material is incomplete")
        if (history.get("symbol", symbol) != symbol or history.get("interval") != "1m"
                or not isinstance(history.get("endpoint"), str)
                or not history["endpoint"].startswith(("https://api.binance.com/", "https://data-api.binance.vision/"))
                or not history["endpoint"].endswith("/api/v3/klines")):
            raise ValueError("Paper opening history provenance mismatch")
        response = history.get("response_payload")
        response_raw = response.encode("utf-8") if isinstance(response, str) else b""
        if (not response_raw or hashlib.sha256(response_raw).hexdigest() != history.get("response_payload_sha256")):
            raise ValueError("Paper opening candle response checksum mismatch")
        try:
            rows = json.loads(response_raw)
        except json.JSONDecodeError as error:
            raise ValueError("Paper opening candle response is invalid") from error
        row_payloads, row_hashes = history.get("row_payloads"), history.get("row_payload_sha256")
        if (not isinstance(rows, list) or not isinstance(row_payloads, list) or not isinstance(row_hashes, list)
                or len(row_payloads) != len(row_hashes) or not rows or not row_payloads):
            raise ValueError("Paper opening candle row inventory mismatch")
        row_values = []
        cursor = 0
        for row, digest in zip(row_payloads, row_hashes, strict=True):
            if not isinstance(row, str) or hashlib.sha256(row.encode()).hexdigest() != digest:
                raise ValueError("Paper opening candle row checksum mismatch")
            parsed_row = json.loads(row, parse_float=Decimal)
            while cursor < len(rows) and rows[cursor] != parsed_row:
                cursor += 1
            if cursor >= len(rows):
                raise ValueError("Paper opening selected candles are absent from response")
            cursor += 1
            row_values.append(parsed_row)
        server = _unpack_payload("server_clock", history.get("server_time"))
        raw_server = _bytes_field(server.get("raw_payload"), "server-time source")
        if hashlib.sha256(raw_server).hexdigest() != server.get("payload_sha256"):
            raise ValueError("Paper opening server-time checksum mismatch")
        server_identity = content_identity("binance-server-time-evidence/v1", {
            key: server[key] for key in ("policy_identity", "endpoint", "request_started_at", "received_at",
                                         "server_time", "payload_sha256")})
        expected_source = content_identity("engineering-paper-rest-kline-history/v1", {
            "endpoint": history["endpoint"], "symbol": symbol, "interval": history["interval"],
            "response_payload_sha256": history["response_payload_sha256"],
            "server_time_evidence_identity": server_identity,
            "selected_sequences": tuple(candle["source_sequence"] for candle in history.get("candles", ())),
        })
        if expected_source != history.get("source_identity"):
            raise ValueError("Paper opening history identity mismatch")
        generation = content_identity("engineering-paper-campaign-generation/v1", {
            "campaign": header["campaign"], "symbol": symbol, "history": expected_source,
        })
        if generation != record.get("generation") or generation != plan.get("generation_identity"):
            raise ValueError("Paper opening generation binding mismatch")
        rules = _unpack_payload("venue_rules", record.get("venue_rules"))
        raw_rules = _bytes_field(rules.get("raw_payload"), "exchange-rule source")
        if hashlib.sha256(raw_rules).hexdigest() != rules.get("payload_sha256"):
            raise ValueError("Paper opening venue-rule checksum mismatch")
        if not str(rules.get("endpoint", "")).startswith(("https://api.binance.com/", "https://data-api.binance.vision/")):
            raise ValueError("Paper opening is not bound to production-public rules")
        candles = history.get("candles")
        if not isinstance(candles, list) or len(candles) != len(row_values):
            raise ValueError("Paper opening candle normalization mismatch")
        normalized = []
        last_sequence = None
        for candle, selected_row in zip(candles, row_values, strict=True):
            if not isinstance(candle, dict) or candle.get("symbol") != symbol:
                raise ValueError("Paper opening candle symbol mismatch")
            sequence = candle.get("source_sequence")
            if type(sequence) is not int or (last_sequence is not None and sequence != last_sequence + 60_000):
                raise ValueError("Paper opening candle continuity mismatch")
            if (sequence != selected_row[0] or candle.get("open_time_ms") != selected_row[0]
                    or candle.get("close_time_ms") != selected_row[6]
                    or any(Decimal(candle[field]) != Decimal(str(selected_row[index]))
                           for field, index in (("open", 1), ("high", 2), ("low", 3), ("close", 4), ("volume", 5)))):
                raise ValueError("Paper opening candle differs from its public source row")
            last_sequence = sequence
            if (candle.get("open_time_ms") != sequence or candle.get("close_time_ms") != sequence + 59_999
                    or (len(normalized) and sequence != normalized[-1]["sequence"] + 60_000)):
                raise ValueError("Paper opening normalized candle continuity mismatch")
            normalized.append({"sequence": sequence, "opened_at_ms": candle.get("open_time_ms"),
                               "closed_at_ms": candle.get("close_time_ms"), "open": candle.get("open"),
                               "high": candle.get("high"), "low": candle.get("low"),
                               "close": candle.get("close"), "volume": candle.get("volume")})
        config = plan.get("configuration")
        quote_asset = config.get("quote_asset") if isinstance(config, dict) else "USDT"
        base_asset = config.get("base_asset") if isinstance(config, dict) else symbol.removesuffix(quote_asset)
        # A PaperRuntimeSession derives these identities from its own persisted
        # start evidence. The opening capture alone does not establish them.
        grids[symbol] = {"generation_id": generation, "run_id": None, "grid_id": record["grid_id"],
                         "allocation_id": None, "initial_holdings": [
                             {"asset": base_asset, "account": "available", "quantity": "0"},
                             {"asset": quote_asset, "account": "available", "quantity": str(allocation)}],
                         "preview_identity": preview_id,
                         "grid_plan_epoch_id": record.get("epoch_id"),
                         "venue_rules_identity": content_identity("binance-exchange-info-evidence/v1", {
                             key: rules[key] for key in ("policy_identity", "endpoint", "symbol", "received_at",
                                                         "payload_sha256", "symbol_status", "base_asset",
                                                         "quote_asset", "filter_types")}),
                         "candles": normalized}
    return {"campaign_id": header["campaign"], "preview_identity": preview_id, "symbols": grids}


def _testnet(records: list[dict]) -> dict:
    if len(records) < 4:
        raise ValueError("Testnet opening capture has no complete grid or candle evidence")
    header = records[0]
    if header.get("kind") != "opening" or header.get("schema") != _TESTNET:
        raise ValueError("Testnet opening header is invalid")
    preview_id = _digest(header.get("preview_set_digest"), "Testnet preview")
    generation = _digest(header.get("generation_id"), "Testnet account generation")
    campaign = header.get("campaign_id")
    if not isinstance(campaign, str) or not campaign:
        raise ValueError("Testnet campaign identity is missing")
    checkpoint = header.get("checkpoint")
    if (not isinstance(checkpoint, dict) or checkpoint.get("account_scope_id") != header.get("account_scope_id")
            or checkpoint.get("generation_id") != generation
            or content_identity("testnet-campaign-checkpoint/v1", checkpoint) != header.get("checkpoint_id")):
        raise ValueError("Testnet opening checkpoint identity mismatch")
    samples = header.get("clock_samples")
    clock = header.get("clock_evidence")
    if not isinstance(samples, list) or not 1 <= len(samples) <= 3 or not isinstance(clock, dict):
        raise ValueError("Testnet opening clock evidence is incomplete")
    for sample in samples:
        if not isinstance(sample, dict) or not isinstance(sample.get("sent_at"), str):
            raise ValueError("Testnet opening clock sample is malformed")
        source = _public_body(sample.get("response", {}), "/api/v3/time")
        if type(source.get("serverTime")) is not int or source["serverTime"] <= 0:
            raise ValueError("Testnet opening server-time observation is invalid")
    last_sample = samples[-1]
    last_server_ms = last_sample["response"]["raw_payload"]
    try:
        last_server_ms = json.loads(last_server_ms)["serverTime"]
    except (TypeError, KeyError, json.JSONDecodeError) as error:
        raise ValueError("Testnet opening server-time observation is malformed") from error
    observed_venue_time = datetime.fromtimestamp(last_server_ms / 1000, tz=timezone.utc)
    if (clock.get("request_sent_at") != last_sample.get("sent_at")
            or clock.get("response_received_at") != last_sample.get("response", {}).get("received_at")
            or clock.get("venue_time") != observed_venue_time.isoformat().replace("+00:00", "Z")):
        raise ValueError("Testnet opening clock identity binding mismatch")
    preview_grids = header.get("preview_grids")
    if preview_grids is not None:
        expected = content_identity("testnet-campaign-preview-set/v1", {
            "campaign_id": campaign, "account_scope_id": header["account_scope_id"],
            "account_generation_id": generation, "manifest_id": header["manifest_id"], "grids": preview_grids,
        })
        if expected != preview_id:
            raise ValueError("Testnet opening preview digest mismatch")
    grids: dict[str, dict] = {}
    candle_events: dict[str, list[dict]] = defaultdict(list)
    for record in records[1:]:
        if record.get("schema") != _TESTNET:
            raise ValueError("Testnet opening contains an unexpected record")
        if record.get("kind") == "grid":
            symbol, grid_id = record.get("symbol"), record.get("grid_id")
            if not isinstance(symbol, str) or not isinstance(grid_id, str) or symbol in grids:
                raise ValueError("Testnet opening grid is missing or duplicated")
            if (record.get("preview_digest") is None or record.get("run_id") is None
                    or record.get("allocation_id") is None):
                raise ValueError("Testnet opening grid binding is incomplete")
            preview = record.get("preview")
            proposal_epoch = record.get("proposal", {}).get("epoch")
            expected_epoch_id = (content_identity(proposal_epoch.get("schema_version"), proposal_epoch)
                                 if isinstance(proposal_epoch, dict) else None)
            if (not isinstance(preview, dict) or preview.get("symbol") != symbol
                    or preview.get("generation_id") != generation or preview.get("run_id") != record["run_id"]
                    or preview.get("allocation_id") != record["allocation_id"]
                    or preview.get("epoch_id") != expected_epoch_id):
                raise ValueError("Testnet opening preview binding mismatch")
            if content_identity("venue-rules/v1", record.get("venue_rules")) != record.get("venue_rules_identity"):
                raise ValueError("Testnet opening venue-rule identity mismatch")
            source_record = record.get("rules", {})
            source = _public_body(source_record, "/api/v3/exchangeInfo")
            if source.get("symbols") is not None and not any(item.get("symbol") == symbol for item in source["symbols"]):
                raise ValueError("Testnet opening exchange rule symbol mismatch")
            try:
                observed_at = _when(source_record.get("received_at"))
                derived_rules = venue_rules_from_exchange_info(
                    source, symbol=symbol, source=testnet_exchange_info_source(symbol),
                    observed_at=DomainTime(observed_at))
            except (TypeError, ValueError, KeyError) as error:
                raise ValueError("Testnet opening exchange rules cannot be verified") from error
            if content_identity("venue-rules/v1", derived_rules) != record.get("venue_rules_identity"):
                raise ValueError("Testnet opening exchange rule content mismatch")
            allocation = record.get("allocation")
            balances = allocation.get("balances") if isinstance(allocation, dict) else None
            if not isinstance(balances, list):
                raise ValueError("Testnet opening allocation balances are invalid")
            holdings = []
            for balance in balances:
                if not isinstance(balance, dict) or not isinstance(balance.get("native_asset"), str):
                    raise ValueError("Testnet opening balance is invalid")
                quantity = balance.get("quantity")
                if not isinstance(quantity, str):
                    raise ValueError("Testnet opening balance quantity is invalid")
                holdings.append({"asset": balance["native_asset"], "account": balance.get("account"),
                                 "quantity": quantity})
            grids[symbol] = {"generation_id": record.get("window", {}).get("generation_identity"),
                             "account_generation_id": generation, "run_id": record["run_id"],
                             "grid_id": grid_id, "allocation_id": record["allocation_id"],
                             "initial_holdings": holdings, "preview_identity": record["preview_digest"],
                             "grid_plan_epoch_id": preview["epoch_id"],
                             "venue_rules_identity": record["venue_rules_identity"], "candles": []}
        elif record.get("kind") == "candle":
            grid_id = record.get("grid_id")
            candle_events[grid_id].append(_unpack_payload("public_market", record.get("event")))
        else:
            raise ValueError("Testnet opening contains an unknown record type")
    by_id = {grid["grid_id"]: symbol for symbol, grid in grids.items()}
    if len(by_id) != len(grids) or set(candle_events) != set(by_id):
        raise ValueError("Testnet opening candle/grid inventory mismatch")
    for grid_id, events in candle_events.items():
        symbol = by_id.get(grid_id)
        if symbol is None or not events:
            raise ValueError("Testnet opening candle has no grid")
        if len(events) > 2000:
            raise ValueError("Testnet opening candle inventory exceeds its bound")
        prior = None
        for event in events:
            if event.get("symbol") != symbol or event.get("generation_identity") != grids[symbol]["generation_id"]:
                raise ValueError("Testnet opening candle source binding mismatch")
            raw = event.get("source_payload")
            if not isinstance(raw, str) or hashlib.sha256(raw.encode()).hexdigest() != event.get("source_payload_sha256"):
                raise ValueError("Testnet opening candle source checksum mismatch")
            row = json.loads(raw)
            candle = event.get("closed_kline")
            if not isinstance(row, list) or len(row) != 12 or not isinstance(candle, dict):
                raise ValueError("Testnet opening candle source format mismatch")
            opened = candle.get("open_time_ms")
            if (type(opened) is not int or row[0] != opened or row[6] != opened + 59_999
                    or event.get("source_sequence") != opened
                    or (prior is not None and opened != prior + 60_000)):
                raise ValueError("Testnet opening candle continuity mismatch")
            if any(Decimal(str(row[index])) != Decimal(str(candle[field]))
                   for index, field in ((1, "open"), (2, "high"), (3, "low"), (4, "close"), (5, "volume"))):
                raise ValueError("Testnet opening candle prices differ from their public source")
            prior = opened
            grids[symbol]["candles"].append({"sequence": event.get("source_sequence"),
                "opened_at_ms": opened, "closed_at_ms": candle.get("close_time_ms"),
                "open": candle.get("open"), "high": candle.get("high"), "low": candle.get("low"),
                "close": candle.get("close"), "volume": candle.get("volume")})
    grid_entries = tuple({"grid_id": grid["grid_id"], "symbol": symbol,
                          "run_id": grid["run_id"], "allocation_id": grid["allocation_id"],
                          "effective_profile_id": next(record["effective_profile_id"] for record in records
                              if record.get("kind") == "grid" and record.get("grid_id") == grid["grid_id"]),
                          "preview_digest": next(record["preview_digest"] for record in records
                              if record.get("kind") == "grid" and record.get("grid_id") == grid["grid_id"])}
                         for symbol, grid in sorted(grids.items(), key=lambda pair: pair[1]["grid_id"]))
    expected_preview_id = content_identity("testnet-campaign-preview-set/v1", {
        "campaign_id": campaign, "account_scope_id": header["account_scope_id"],
        "account_generation_id": generation, "manifest_id": header["manifest_id"],
        "grids": grid_entries,
    })
    if expected_preview_id != preview_id:
        raise ValueError("Testnet opening preview-set identity mismatch")
    return {"campaign_id": campaign, "account_generation_id": generation,
            "account_scope_id": header.get("account_scope_id"), "preview_identity": preview_id,
            "symbols": grids}


def restore_opening(path: Path, origin: str) -> dict:
    """Verify a sealed opening capture offline and return JSON-safe per-symbol state.

    ``origin`` is explicitly ``production_public`` for Paper or ``testnet`` for
    Testnet. No transport, credentials, or prepared runtime objects are needed.
    """
    if origin not in {"production_public", "testnet"}:
        raise ValueError("unsupported opening origin")
    if not isinstance(path, Path):
        raise TypeError("opening path must be a Path")
    records = []
    total = 0
    for position, line in enumerate(verified_lines(path), 1):
        total += len(line)
        if total > _MAX_OPENING_BYTES:
            raise ValueError("opening capture exceeds restoration budget")
        records.append(_json_line(line, position))
    if not records:
        raise ValueError("opening capture is empty")
    expected_schema = _PAPER if origin == "production_public" else _TESTNET
    if records[0].get("schema") != expected_schema:
        raise ValueError("opening capture origin mismatch")
    restored = _paper(records) if origin == "production_public" else _testnet(records)
    return {"origin": origin, **restored}
