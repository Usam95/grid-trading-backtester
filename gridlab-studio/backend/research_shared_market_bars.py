"""Versioned storage helpers for exact bars shared across trial artifacts."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from backend.research_artifacts import (
    ResultArtifactIntegrityError,
    SHARED_MARKET_BARS_STORAGE_VERSION,
    SHARED_MARKET_BARS_STORAGE_VERSION_V1,
    SHARED_MARKET_RESULT_ARTIFACT_SCHEMA,
    artifact_manifest_identity,
    canonical_json,
    decompress_json,
    shared_market_artifact_schema,
    shared_market_compression_level,
    stream_compressed_json,
    stream_compressed_json_at_level,
)

SHARED_MARKET_ARTIFACT_SCHEMA = SHARED_MARKET_RESULT_ARTIFACT_SCHEMA
SUPPORTED_SHARED_MARKET_BARS_STORAGE_VERSIONS = frozenset(
    {SHARED_MARKET_BARS_STORAGE_VERSION_V1, SHARED_MARKET_BARS_STORAGE_VERSION}
)

_MARKET_FIELDS = ("bar_index", "timestamp", "open", "high", "low", "close", "volume")
_TRIAL_FIELDS = ("bar_index", "equity_at_end", "event_anchor_ids")
_EXACT_FIELDS = frozenset((*_MARKET_FIELDS, "equity_at_end", "event_anchor_ids"))


def shared_market_content_key(
    *,
    dataset_identity: str,
    range_identity: str,
    chunk_index: int,
    start_bar_index: int,
    end_bar_index: int,
    bar_count: int,
    content_digest: str,
    storage_version: str = SHARED_MARKET_BARS_STORAGE_VERSION,
) -> str:
    """Bind a market chunk address to its verified source and exact OHLCV bytes."""
    if not dataset_identity or not range_identity:
        raise ResultArtifactIntegrityError(
            "shared market bars require dataset and range identities"
        )
    identity = {
        "storage_schema_version": storage_version,
        "dataset_identity": dataset_identity,
        "range_identity": range_identity,
        "chunk_index": chunk_index,
        "start_bar_index": start_bar_index,
        "end_bar_index": end_bar_index,
        "bar_count": bar_count,
        "content_digest": content_digest,
    }
    return hashlib.sha256(canonical_json(identity)).hexdigest()


def split_exact_bar_chunk_for_storage(
    chunk: Mapping[str, Any],
    *,
    dataset_identity: str,
    range_identity: str,
    storage_version: str = SHARED_MARKET_BARS_STORAGE_VERSION,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split one verified legacy chunk into shared OHLCV and trial-owned values."""
    payload = chunk.get("payload_blob")
    if (
        not isinstance(payload, bytes)
        or type(chunk.get("payload_byte_length")) is not int
        or len(payload) != chunk["payload_byte_length"]
        or hashlib.sha256(payload).hexdigest() != chunk.get("payload_digest")
    ):
        raise ResultArtifactIntegrityError(
            "exact bar source payload failed integrity check"
        )
    try:
        bars = decompress_json(payload)
    except (OSError, EOFError, ValueError) as exc:
        raise ResultArtifactIntegrityError(
            "exact bar source payload cannot be decoded"
        ) from exc
    start = chunk.get("start_bar_index")
    end = chunk.get("end_bar_index")
    count = chunk.get("bar_count")
    raw = canonical_json(bars)
    if (
        not isinstance(bars, list)
        or type(start) is not int
        or type(end) is not int
        or type(count) is not int
        or count < 1
        or len(bars) != count
        or end != start + count - 1
        or len(raw) != chunk.get("content_byte_length")
        or hashlib.sha256(raw).hexdigest() != chunk.get("content_digest")
    ):
        raise ResultArtifactIntegrityError(
            "exact bar source content failed integrity check"
        )

    market_bars: list[dict[str, Any]] = []
    trial_values: list[dict[str, Any]] = []
    for offset, bar in enumerate(bars):
        if (
            not isinstance(bar, dict)
            or set(bar) != _EXACT_FIELDS
            or type(bar.get("bar_index")) is not int
            or bar["bar_index"] != start + offset
            or not isinstance(bar.get("event_anchor_ids"), list)
        ):
            raise ResultArtifactIntegrityError(
                f"exact bar source fields are unsupported at index {start + offset}"
            )
        market_bars.append({key: bar[key] for key in _MARKET_FIELDS})
        trial_values.append({key: bar[key] for key in _TRIAL_FIELDS})

    chunk_index = chunk.get("chunk_index")
    if type(chunk_index) is not int or chunk_index < 0:
        raise ResultArtifactIntegrityError("exact bar chunk index is invalid")
    compression_level = shared_market_compression_level(storage_version)
    if compression_level is None:
        raise ResultArtifactIntegrityError(
            "shared market storage version is unsupported"
        )
    market_raw = canonical_json(market_bars)
    market_payload = stream_compressed_json_at_level(
        market_bars, compresslevel=compression_level
    )
    market_digest = hashlib.sha256(market_raw).hexdigest()
    content_key = shared_market_content_key(
        dataset_identity=dataset_identity,
        range_identity=range_identity,
        chunk_index=chunk_index,
        start_bar_index=start,
        end_bar_index=end,
        bar_count=count,
        content_digest=market_digest,
        storage_version=storage_version,
    )
    market_chunk = {
        "content_key": content_key,
        "storage_version": storage_version,
        "dataset_identity": dataset_identity,
        "range_identity": range_identity,
        "chunk_index": chunk_index,
        "start_bar_index": start,
        "end_bar_index": end,
        "bar_count": count,
        "content_digest": market_digest,
        "content_byte_length": len(market_raw),
        "payload_digest": hashlib.sha256(market_payload).hexdigest(),
        "payload_byte_length": len(market_payload),
        "payload_blob": market_payload,
    }
    values_raw = canonical_json(trial_values)
    values_payload = stream_compressed_json_at_level(
        trial_values, compresslevel=compression_level
    )
    values_chunk = {
        "storage_version": storage_version,
        "chunk_index": chunk_index,
        "market_content_key": content_key,
        "start_bar_index": start,
        "end_bar_index": end,
        "bar_count": count,
        "logical_content_digest": str(chunk["content_digest"]),
        "logical_content_byte_length": int(chunk["content_byte_length"]),
        "logical_payload_digest": str(chunk["payload_digest"]),
        "logical_payload_byte_length": int(chunk["payload_byte_length"]),
        "content_digest": hashlib.sha256(values_raw).hexdigest(),
        "content_byte_length": len(values_raw),
        "payload_digest": hashlib.sha256(values_payload).hexdigest(),
        "payload_byte_length": len(values_payload),
        "payload_blob": values_payload,
    }
    return market_chunk, values_chunk


def prepare_shared_market_artifact_record(
    record: dict[str, Any],
    *,
    dataset_identity: str,
    range_identity: str,
    storage_version: str = SHARED_MARKET_BARS_STORAGE_VERSION,
    schema_version: str | None = None,
) -> dict[str, Any]:
    """Build a versioned shared-market artifact while retaining old readers."""
    if not dataset_identity or not range_identity:
        return record
    chunks = record.get("exact_bar_chunks")
    if not isinstance(chunks, list) or not chunks:
        return record
    expected_schema = shared_market_artifact_schema(storage_version)
    if expected_schema is None or (
        schema_version is not None and schema_version != expected_schema
    ):
        raise ResultArtifactIntegrityError(
            "shared market storage version is unsupported"
        )
    schema_version = expected_schema
    compression_level = shared_market_compression_level(storage_version)
    assert compression_level is not None

    market_chunks: dict[str, dict[str, Any]] = {}
    trial_value_chunks: list[dict[str, Any]] = []
    for chunk in chunks:
        market_chunk, trial_chunk = split_exact_bar_chunk_for_storage(
            chunk,
            dataset_identity=dataset_identity,
            range_identity=range_identity,
            storage_version=storage_version,
        )
        existing = market_chunks.get(str(market_chunk["content_key"]))
        if existing is not None and existing != market_chunk:
            raise ResultArtifactIntegrityError(
                "shared market content key resolved to conflicting chunk bytes"
            )
        market_chunks[str(market_chunk["content_key"])] = market_chunk
        trial_value_chunks.append(trial_chunk)

    prepared = dict(record)
    prepared["schema_version"] = schema_version
    prepared["storage_schema_version"] = storage_version
    prepared["shared_market_chunks"] = list(market_chunks.values())
    prepared["shared_trial_value_chunks"] = trial_value_chunks

    section_payloads = {
        section: decompress_json(payload)
        for section, payload in record["section_bytes"].items()
    }
    performance = section_payloads.get("performance")
    engine = performance.get("engine") if isinstance(performance, dict) else None
    price_curve = engine.get("price_curve") if isinstance(engine, dict) else None
    decoded_market_chunks = [
        decode_shared_market_chunk(
            chunk,
            dataset_identity=dataset_identity,
            range_identity=range_identity,
        )
        for chunk in prepared["shared_market_chunks"]
    ]
    market_bars = [bar for chunk in decoded_market_chunks for bar in chunk]
    if (
        isinstance(engine, dict)
        and isinstance(price_curve, list)
        and len(price_curve) == len(market_bars)
        and price_curve == [bar["close"] for bar in market_bars]
        and all(bar["bar_index"] == index for index, bar in enumerate(market_bars))
    ):
        descriptors = [
            {
                key: chunk[key]
                for key in (
                    "content_key",
                    "chunk_index",
                    "start_bar_index",
                    "end_bar_index",
                    "bar_count",
                    "content_digest",
                    "content_byte_length",
                    "payload_digest",
                    "payload_byte_length",
                )
            }
            for chunk in prepared["shared_market_chunks"]
        ]
        reference_payload = {
            "storage_schema_version": storage_version,
            "dataset_identity": dataset_identity,
            "range_identity": range_identity,
            "bar_count": len(market_bars),
            "chunks": descriptors,
        }
        engine.pop("price_curve")
        engine["price_curve_reference"] = {
            **reference_payload,
            "manifest_identity": hashlib.sha256(
                canonical_json(reference_payload)
            ).hexdigest(),
        }

    prepared["section_bytes"] = {}
    prepared["sections"] = {}
    for section, payload in section_payloads.items():
        data = stream_compressed_json_at_level(payload, compresslevel=compression_level)
        prepared["section_bytes"][section] = data
        prepared["sections"][section] = {
            "digest": hashlib.sha256(data).hexdigest(),
            "byte_length": len(data),
        }

    manifest = canonical_json(prepared["sections"])
    prepared["manifest_digest"] = hashlib.sha256(manifest).hexdigest()
    prepared["manifest_byte_length"] = len(manifest)
    prepared["artifact_byte_length"] = sum(
        len(data) for data in prepared["section_bytes"].values()
    ) + int(prepared.get("exact_bar_chunk_byte_length", 0))
    identity_digest, identity_length = artifact_manifest_identity(prepared)
    prepared["manifest_identity_digest"] = identity_digest
    prepared["manifest_identity_byte_length"] = identity_length
    return prepared


def decode_shared_market_chunk(
    market_chunk: Mapping[str, Any],
    *,
    dataset_identity: str,
    range_identity: str,
) -> list[dict[str, Any]]:
    """Verify and decode one immutable shared OHLCV chunk."""
    storage_version = market_chunk.get("storage_version")
    if (
        not isinstance(storage_version, str)
        or storage_version not in SUPPORTED_SHARED_MARKET_BARS_STORAGE_VERSIONS
        or market_chunk.get("dataset_identity") != dataset_identity
        or market_chunk.get("range_identity") != range_identity
    ):
        raise ResultArtifactIntegrityError(
            "shared market chunk source identity mismatch"
        )
    chunk_index = market_chunk.get("chunk_index")
    start = market_chunk.get("start_bar_index")
    end = market_chunk.get("end_bar_index")
    count = market_chunk.get("bar_count")
    content_digest = market_chunk.get("content_digest")
    payload = market_chunk.get("payload_blob")
    if (
        type(chunk_index) is not int
        or type(start) is not int
        or type(end) is not int
        or type(count) is not int
        or count < 1
        or end != start + count - 1
        or not isinstance(content_digest, str)
        or not isinstance(payload, bytes)
        or type(market_chunk.get("payload_byte_length")) is not int
        or len(payload) != market_chunk["payload_byte_length"]
        or hashlib.sha256(payload).hexdigest() != market_chunk.get("payload_digest")
    ):
        raise ResultArtifactIntegrityError("shared market chunk metadata is invalid")
    expected_key = shared_market_content_key(
        dataset_identity=dataset_identity,
        range_identity=range_identity,
        chunk_index=chunk_index,
        start_bar_index=start,
        end_bar_index=end,
        bar_count=count,
        content_digest=content_digest,
        storage_version=str(storage_version),
    )
    if market_chunk.get("content_key") != expected_key:
        raise ResultArtifactIntegrityError("shared market chunk content key is invalid")
    try:
        bars = decompress_json(payload)
    except (OSError, EOFError, ValueError) as exc:
        raise ResultArtifactIntegrityError(
            "shared market chunk cannot be decoded"
        ) from exc
    raw = canonical_json(bars)
    if (
        not isinstance(bars, list)
        or len(bars) != count
        or len(raw) != market_chunk.get("content_byte_length")
        or hashlib.sha256(raw).hexdigest() != content_digest
        or any(
            not isinstance(bar, dict)
            or set(bar) != set(_MARKET_FIELDS)
            or type(bar.get("bar_index")) is not int
            or bar["bar_index"] != start + offset
            for offset, bar in enumerate(bars)
        )
    ):
        raise ResultArtifactIntegrityError(
            "shared market chunk content failed integrity check"
        )
    return bars


def expand_shared_exact_bar_chunk(
    market_chunk: Mapping[str, Any],
    trial_values_chunk: Mapping[str, Any],
    expected_descriptor: Mapping[str, Any],
    *,
    dataset_identity: str,
    range_identity: str,
) -> list[dict[str, Any]]:
    """Rebuild legacy exact-bar rows and verify their original descriptor."""
    market_bars = decode_shared_market_chunk(
        market_chunk, dataset_identity=dataset_identity, range_identity=range_identity
    )
    for field in ("chunk_index", "start_bar_index", "end_bar_index", "bar_count"):
        if trial_values_chunk.get(field) != expected_descriptor.get(field):
            raise ResultArtifactIntegrityError(
                f"shared trial-value chunk disagrees with its manifest: {field}"
            )
    if (
        not isinstance(trial_values_chunk.get("storage_version"), str)
        or trial_values_chunk.get("storage_version")
        not in SUPPORTED_SHARED_MARKET_BARS_STORAGE_VERSIONS
        or trial_values_chunk.get("storage_version")
        != market_chunk.get("storage_version")
        or trial_values_chunk.get("market_content_key")
        != market_chunk.get("content_key")
        or trial_values_chunk.get("chunk_index") != market_chunk.get("chunk_index")
        or trial_values_chunk.get("logical_content_digest")
        != expected_descriptor.get("content_digest")
        or trial_values_chunk.get("logical_content_byte_length")
        != expected_descriptor.get("content_byte_length")
        or trial_values_chunk.get("logical_payload_digest")
        != expected_descriptor.get("payload_digest")
        or trial_values_chunk.get("logical_payload_byte_length")
        != expected_descriptor.get("payload_byte_length")
    ):
        raise ResultArtifactIntegrityError(
            "shared trial-value chunk disagrees with its manifest"
        )
    payload = trial_values_chunk.get("payload_blob")
    if (
        not isinstance(payload, bytes)
        or type(trial_values_chunk.get("payload_byte_length")) is not int
        or len(payload) != trial_values_chunk["payload_byte_length"]
        or hashlib.sha256(payload).hexdigest()
        != trial_values_chunk.get("payload_digest")
    ):
        raise ResultArtifactIntegrityError(
            "shared trial-value payload failed integrity check"
        )
    try:
        values = decompress_json(payload)
    except (OSError, EOFError, ValueError) as exc:
        raise ResultArtifactIntegrityError(
            "shared trial-value payload cannot be decoded"
        ) from exc
    raw_values = canonical_json(values)
    start = int(expected_descriptor["start_bar_index"])
    count = int(expected_descriptor["bar_count"])
    if (
        not isinstance(values, list)
        or len(values) != count
        or len(raw_values) != trial_values_chunk.get("content_byte_length")
        or hashlib.sha256(raw_values).hexdigest()
        != trial_values_chunk.get("content_digest")
        or any(
            not isinstance(value, dict)
            or set(value) != set(_TRIAL_FIELDS)
            or type(value.get("bar_index")) is not int
            or value["bar_index"] != start + offset
            or not isinstance(value.get("event_anchor_ids"), list)
            for offset, value in enumerate(values)
        )
    ):
        raise ResultArtifactIntegrityError(
            "shared trial-value content failed integrity check"
        )
    expanded = [
        {
            "bar_index": market["bar_index"],
            "timestamp": market["timestamp"],
            "open": market["open"],
            "high": market["high"],
            "low": market["low"],
            "close": market["close"],
            "volume": market["volume"],
            "equity_at_end": value["equity_at_end"],
            "event_anchor_ids": value["event_anchor_ids"],
        }
        for market, value in zip(market_bars, values, strict=True)
    ]
    logical_raw = canonical_json(expanded)
    if (
        len(expanded) != count
        or len(logical_raw) != expected_descriptor.get("content_byte_length")
        or hashlib.sha256(logical_raw).hexdigest()
        != expected_descriptor.get("content_digest")
        or any(
            bar["bar_index"] != start + offset for offset, bar in enumerate(expanded)
        )
    ):
        raise ResultArtifactIntegrityError(
            "expanded exact bars failed logical integrity check"
        )
    logical_payload = stream_compressed_json(expanded)
    if len(logical_payload) != expected_descriptor.get(
        "payload_byte_length"
    ) or hashlib.sha256(logical_payload).hexdigest() != expected_descriptor.get(
        "payload_digest"
    ):
        raise ResultArtifactIntegrityError(
            "expanded exact bars failed legacy payload check"
        )
    return expanded
