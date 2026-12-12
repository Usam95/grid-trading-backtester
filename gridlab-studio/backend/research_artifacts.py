"""Immutable, lazily readable search-trial result artifacts.

This module deliberately contains no SQLite code.  It defines the stable
identity, compact summary, and deterministic compressed partitions shared by
the durable store and the Results projections.  Legacy jobs continue to use
their embedded ``trial.result`` through the compatibility adapter in
``studio_runs``.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import fields, is_dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, NoReturn

from backend.research_grid_trade_evidence import (
    GRID_TRADE_EVIDENCE_SCHEMA_VERSION,
    legacy_grid_trade_unavailable,
)

RESULT_ARTIFACT_SCHEMA = "research-trial-artifact/v1"
SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2 = (
    "research-trial-artifact/shared-market-bars-v2"
)
SHARED_MARKET_RESULT_ARTIFACT_SCHEMA = (
    "research-trial-artifact/shared-market-bars-v3"
)
SHARED_MARKET_RESULT_ARTIFACT_SCHEMAS = frozenset(
    {
        SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2,
        SHARED_MARKET_RESULT_ARTIFACT_SCHEMA,
    }
)
SHARED_MARKET_BARS_STORAGE_VERSION_V1 = "shared-market-bars/v1"
SHARED_MARKET_BARS_STORAGE_VERSION = "shared-market-bars/v2"
SHARED_MARKET_STORAGE_VERSION_BY_ARTIFACT_SCHEMA = {
    SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2: (
        SHARED_MARKET_BARS_STORAGE_VERSION_V1
    ),
    SHARED_MARKET_RESULT_ARTIFACT_SCHEMA: SHARED_MARKET_BARS_STORAGE_VERSION,
}
SHARED_MARKET_ARTIFACT_SCHEMA_BY_STORAGE_VERSION = {
    storage_version: artifact_schema
    for artifact_schema, storage_version in
    SHARED_MARKET_STORAGE_VERSION_BY_ARTIFACT_SCHEMA.items()
}
SHARED_MARKET_COMPRESSION_LEVEL_BY_STORAGE_VERSION = {
    SHARED_MARKET_BARS_STORAGE_VERSION_V1: 9,
    SHARED_MARKET_BARS_STORAGE_VERSION: 1,
}


def is_shared_market_artifact_schema(value: Any) -> bool:
    return isinstance(value, str) and value in SHARED_MARKET_RESULT_ARTIFACT_SCHEMAS


def shared_market_storage_version(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return SHARED_MARKET_STORAGE_VERSION_BY_ARTIFACT_SCHEMA.get(value)


def shared_market_artifact_schema(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return SHARED_MARKET_ARTIFACT_SCHEMA_BY_STORAGE_VERSION.get(value)


def shared_market_compression_level(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    return SHARED_MARKET_COMPRESSION_LEVEL_BY_STORAGE_VERSION.get(value)
# A legacy embedded result can predate the typed evidence envelope entirely.
# Migration may add this marker to the new immutable projection, but the exact
# source JSON remains preserved in the legacy payload table and the marker
# never grants candidate or capacity eligibility.
LEGACY_RESULT_SCHEMA_IDENTITY = "legacy-research-result/unqualified/v1"
# Ticket 74 deliberately keeps an explicit, read-only escape hatch for a
# database that has not completed its expand-migrate-contract pass.  The
# store owns the adapter implementation; this stable name is shared with
# migration reports and operational evidence.
LEGACY_RESULT_COMPATIBILITY_POLICY = "read-only-preserved-source-v1"
ARTIFACT_SECTIONS = (
    "overview",
    "grid_and_trades",
    "performance",
    "regimes_and_adaptation",
    "robustness",
    "evidence_and_audit",
    "compare",
)
ARTIFACT_IDENTITY_SECTIONS = frozenset(("overview",))
EXACT_BAR_CHUNK_SIZE = 1024
EXACT_BAR_CHUNK_RAW_BYTE_BUDGET = 1024 * 1024
EXACT_BAR_CHUNK_COMPRESSED_BYTE_BUDGET = 1024 * 1024
EXACT_BAR_MANIFEST_BYTE_BUDGET = 256 * 1024
EXACT_BAR_TOTAL_COMPRESSED_BYTE_BUDGET = 64 * 1024 * 1024
GRID_TRADE_INITIAL_SECTION_BYTE_BUDGET = 1024 * 1024
_REGIME_EVIDENCE_SUMMARY_KEYS = (
    "schema_version",
    "evidence_id",
    "detail_evidence_id",
    "source_bar_count",
    "source_indicator_count",
    "source_record_count",
    "retained_event_count",
    "indicator_evidence_id",
)


class ResultArtifactIntegrityError(ValueError):
    """An artifact is missing, corrupt, or bound to a different result."""


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot persist {type(value).__name__} as exact JSON")


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        default=_json_default,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


_CANONICAL_JSON_ENCODER = json.JSONEncoder(
    default=_json_default,
    ensure_ascii=True,
    sort_keys=True,
    separators=(",", ":"),
)
_JSON_DIGEST_CHUNK_BYTES = 64 * 1024
_GZIP_OS_BYTE = gzip.compress(b"", mtime=0)[9]


def _iter_canonical_json(value: Any) -> Iterator[str]:
    """Yield canonical JSON fragments without assembling the encoded value."""
    # ``_one_shot=True`` selects CPython's incremental C encoder. It yields
    # fragments without returning one complete result byte string, while
    # avoiding the per-token overhead of the pure-Python fallback.
    yield from _CANONICAL_JSON_ENCODER.iterencode(value, _one_shot=True)


def _iter_canonical_json_bytes(value: Any) -> Iterator[bytes]:
    """Batch encoded fragments to keep streaming hash overhead bounded."""
    chunk = bytearray()
    for fragment in _iter_canonical_json(value):
        encoded = fragment.encode("utf-8")
        if chunk and len(chunk) + len(encoded) > _JSON_DIGEST_CHUNK_BYTES:
            yield bytes(chunk)
            chunk.clear()
        chunk.extend(encoded)
    if chunk:
        yield bytes(chunk)


def canonical_json_digest_and_length(value: Any) -> tuple[str, int]:
    """Hash canonical JSON while retaining no complete encoded result body."""
    digest = hashlib.sha256()
    byte_length = 0
    for encoded in _iter_canonical_json_bytes(value):
        digest.update(encoded)
        byte_length += len(encoded)
    return digest.hexdigest(), byte_length


def _iter_identity_json(value: Any) -> Iterator[str]:
    """Stream the JSON emitted by ``gridlab``'s identity-payload rules.

    ``content_identity`` historically normalized mappings, dataclasses, enums,
    decimals, and datetimes before calling ``json.dumps``.  Repeating those
    rules while yielding fragments keeps result identities byte-compatible
    without constructing a second normalized result tree.
    """
    if hasattr(value, "identity_payload"):
        yield from _iter_identity_json(value.identity_payload())
        return
    if is_dataclass(value):
        yield from _iter_identity_json(
            {
                field.name: getattr(value, field.name)
                for field in fields(value)
                if field.name not in {"presentation"}
            }
        )
        return
    if isinstance(value, Enum):
        yield from _iter_identity_json(value.value)
        return
    if isinstance(value, Decimal):
        yield json.dumps(format(value, "f"), ensure_ascii=True)
        return
    if isinstance(value, datetime):
        yield json.dumps(value.isoformat().replace("+00:00", "Z"), ensure_ascii=True)
        return
    if isinstance(value, timedelta):
        yield str(int(value.total_seconds() * 1_000_000))
        return
    if isinstance(value, Mapping):
        items = sorted(
            ((str(key), item) for key, item in value.items()),
            key=lambda item: item[0],
        )
        yield "{"
        for index, (key, item) in enumerate(items):
            if index:
                yield ","
            yield json.dumps(key, ensure_ascii=True)
            yield ":"
            yield from _iter_identity_json(item)
        yield "}"
        return
    if isinstance(value, (tuple, list)):
        yield "["
        for index, item in enumerate(value):
            if index:
                yield ","
            yield from _iter_identity_json(item)
        yield "]"
        return
    yield json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _identity_digest(namespace: str, value: Any) -> str:
    digest = hashlib.sha256()
    envelope = {"namespace": namespace, "value": value}
    for fragment in _iter_identity_json(envelope):
        digest.update(fragment.encode("utf-8"))
    return f"sha256:{digest.hexdigest()}"


def _identity_json_compatible(value: Any) -> bool:
    """Whether identity normalization is byte-equivalent to canonical JSON."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, Mapping):
        return all(
            type(key) is str and _identity_json_compatible(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return all(_identity_json_compatible(item) for item in value)
    return False


def _identity_scalar(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def result_digest_length_and_identity(
    *,
    project_id: str,
    job_id: str,
    family_identity: str,
    candidate_ordinal: int,
    configuration_identity: str,
    engine_configuration_identity: str | None,
    result: dict[str, Any],
) -> tuple[str, int, str]:
    """Hash the result and result identity in one traversal when possible.

    Results produced by the typed engine are JSON-ready mappings.  In that
    common case the result identity's normalized result is byte-equivalent to
    its canonical result value, so one encoder pass can feed both digests.
    Unusual direct callers retain the exact normalization fallback.
    """
    if not _identity_json_compatible(result):
        result_digest, result_byte_length = canonical_json_digest_and_length(result)
        return (
            result_digest,
            result_byte_length,
            result_identity(
                project_id=project_id,
                job_id=job_id,
                family_identity=family_identity,
                candidate_ordinal=candidate_ordinal,
                configuration_identity=configuration_identity,
                engine_configuration_identity=engine_configuration_identity,
                result=result,
            ),
        )

    result_hasher = hashlib.sha256()
    identity_digest = hashlib.sha256()
    identity_fields = (
        ("candidate_ordinal", candidate_ordinal),
        ("configuration_identity", configuration_identity),
        ("engine_configuration_identity", engine_configuration_identity),
        ("family_identity", family_identity),
        ("job_id", job_id),
        ("project_id", project_id),
    )
    prefix = '{"namespace":"research-selected-result/v1","value":{'
    identity_digest.update(prefix.encode("utf-8"))
    for index, (key, value) in enumerate(identity_fields):
        if index:
            identity_digest.update(b",")
        identity_digest.update(_identity_scalar(key).encode("utf-8"))
        identity_digest.update(b":")
        identity_digest.update(_identity_scalar(value).encode("utf-8"))
    identity_digest.update(b',"result":')
    result_byte_length = 0
    for encoded in _iter_canonical_json_bytes(result):
        result_hasher.update(encoded)
        identity_digest.update(encoded)
        result_byte_length += len(encoded)
    result_schema = result.get("schema_version")
    identity_digest.update(b',"result_schema":')
    identity_digest.update(_identity_scalar(result_schema).encode("utf-8"))
    identity_digest.update(b"}}")
    return (
        result_hasher.hexdigest(),
        result_byte_length,
        f"research-result:sha256:{identity_digest.hexdigest()}",
    )


def compressed_json(value: Any) -> bytes:
    # A fixed mtime makes the bytes, digest, and integrity manifest stable
    # across processes and restarts.  This is intentionally one section at a
    # time: the builder never retains a complete-result JSON byte string.
    return gzip.compress(canonical_json(value), mtime=0)


def stream_compressed_json(value: Any) -> bytes:
    """Compress canonical JSON fragments without materializing raw JSON."""
    return stream_compressed_json_at_level(value, compresslevel=9)


def stream_compressed_json_at_level(value: Any, *, compresslevel: int) -> bytes:
    """Compress canonical JSON fragments with a deterministic gzip level."""
    if not 1 <= compresslevel <= 9:
        raise ValueError("gzip compression level must be between 1 and 9")
    output = io.BytesIO()
    with gzip.GzipFile(
        fileobj=output,
        mode="wb",
        mtime=0,
        compresslevel=compresslevel,
    ) as archive:
        for chunk in _iter_canonical_json_bytes(value):
            archive.write(chunk)
    payload = bytearray(output.getvalue())
    # gzip.GzipFile uses OS=255 while gzip.compress uses zlib's platform byte.
    # Normalize the header so the section bytes remain v1-compatible.
    payload[9] = _GZIP_OS_BYTE
    return bytes(payload)


def decompress_json(payload: bytes) -> Any:
    return json.loads(gzip.decompress(payload).decode("utf-8"))


def result_identity(
    *,
    project_id: str,
    job_id: str,
    family_identity: str,
    candidate_ordinal: int,
    configuration_identity: str,
    engine_configuration_identity: str | None,
    result: Any | None,
) -> str:
    digest = _identity_digest(
        "research-selected-result/v1",
        {
            "project_id": project_id,
            "job_id": job_id,
            "family_identity": family_identity,
            "candidate_ordinal": candidate_ordinal,
            "configuration_identity": configuration_identity,
            "engine_configuration_identity": engine_configuration_identity,
            "result_schema": (
                result.get("schema_version") if isinstance(result, dict) else None
            ),
            "result": result,
        },
    )
    return f"research-result:{digest}"


def trial_result_id(job: Any, trial: Any, result: Any | None = None) -> str:
    """Preserve the Ticket 57 result identity for embedded and new rows."""
    existing = getattr(trial, "result_id", None)
    computed = result_identity(
        project_id=job.project_id,
        job_id=job.id,
        family_identity=job.identity.family,
        candidate_ordinal=trial.ordinal,
        configuration_identity=trial.configuration_identity,
        engine_configuration_identity=trial.engine_configuration_identity,
        result=result,
    )
    if existing:
        if result is not None and str(existing) != computed:
            raise ResultArtifactIntegrityError(
                f"trial result identity does not match its result: {job.id}:{trial.ordinal}"
            )
        return str(existing)
    return computed


def artifact_identity(
    result_id: str, result_digest: str, result_byte_length: int
) -> str:
    """Bind the artifact address to the exact result digest and byte length."""
    digest = hashlib.sha256(
        f"{result_id}:{result_digest}:{result_byte_length}".encode("utf-8")
    ).hexdigest()
    return f"research-artifact:{digest}"


def artifact_manifest_identity_payload(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the durable identity envelope for a section manifest."""
    payload = {
        "schema_version": record.get("schema_version"),
        "result_id": record.get("result_id"),
        "result_schema_identity": record.get("result_schema_identity"),
        "result_digest": record.get("result_digest"),
        "result_byte_length": record.get("result_byte_length"),
        "project_id": record.get("project_id"),
        "source_job_id": record.get("source_job_id", record.get("job_id")),
        "source_trial_ordinal": record.get(
            "source_trial_ordinal", record.get("ordinal")
        ),
        "configuration_identity": record.get("configuration_identity"),
        "engine_configuration_identity": record.get("engine_configuration_identity"),
        "dataset_identity": record.get("dataset_identity"),
        "range_identity": record.get("range_identity"),
        "benchmark_identity": record.get("benchmark_identity"),
        "engine_identity": record.get("engine_identity"),
        "build_identity": record.get("build_identity"),
        "execution_identity": record.get("execution_identity"),
        "sections": record.get("sections"),
    }
    if record.get("schema_version") == SHARED_MARKET_RESULT_ARTIFACT_SCHEMA:
        payload["storage_schema_version"] = record.get("storage_schema_version")
    return payload


def exact_bar_manifest_identity(
    *,
    identity: Mapping[str, Any],
    bar_count: int,
    chunk_size_bars: int,
    chunks: Sequence[Mapping[str, Any]],
) -> str:
    payload = {
        "identity": dict(identity),
        "bar_count": bar_count,
        "chunk_size_bars": chunk_size_bars,
        "chunks": chunks,
    }
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def _externalize_grid_trade_exact_bars(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Move exact source bars out of the initial section into immutable chunks."""
    source = payload.get("exact_source")
    exact_bars = payload.get("exact_bars")
    if (
        not isinstance(source, dict)
        or source.get("status") != "computed"
        or not isinstance(exact_bars, list)
        or not exact_bars
    ):
        return payload, []
    bar_count = source.get("bar_count")
    if type(bar_count) is not int or bar_count != len(exact_bars):
        raise ResultArtifactIntegrityError(
            "exact bar count does not match its source manifest"
        )

    chunks: list[dict[str, Any]] = []
    descriptors: list[dict[str, Any]] = []
    total_payload_bytes = 0
    for chunk_index, start in enumerate(range(0, bar_count, EXACT_BAR_CHUNK_SIZE)):
        values = exact_bars[start : start + EXACT_BAR_CHUNK_SIZE]
        raw = canonical_json(values)
        if len(raw) > EXACT_BAR_CHUNK_RAW_BYTE_BUDGET:
            unavailable = {
                "status": "unavailable",
                "reason_code": "exact_source_storage_budget_exceeded",
                "detail": (
                    "An exact-bar chunk exceeds the declared 1 MiB uncompressed chunk budget."
                ),
            }
            return {
                **payload,
                "exact_source": unavailable,
                "exact_bars": [],
            }, []
        compressed = stream_compressed_json(values)
        if len(compressed) > EXACT_BAR_CHUNK_COMPRESSED_BYTE_BUDGET:
            return {
                **payload,
                "exact_source": {
                    "status": "unavailable",
                    "reason_code": "exact_source_storage_budget_exceeded",
                    "detail": "An exact-bar chunk exceeds the declared 1 MiB compressed chunk budget.",
                },
                "exact_bars": [],
            }, []
        total_payload_bytes += len(compressed)
        if total_payload_bytes > EXACT_BAR_TOTAL_COMPRESSED_BYTE_BUDGET:
            unavailable = {
                "status": "unavailable",
                "reason_code": "exact_source_storage_budget_exceeded",
                "detail": (
                    "Exact bars exceed the declared 64 MiB compressed artifact budget."
                ),
            }
            return {
                **payload,
                "exact_source": unavailable,
                "exact_bars": [],
            }, []
        content_digest = hashlib.sha256(raw).hexdigest()
        payload_digest = hashlib.sha256(compressed).hexdigest()
        descriptor = {
            "chunk_index": chunk_index,
            "start_bar_index": start,
            "end_bar_index": start + len(values) - 1,
            "bar_count": len(values),
            "content_digest": content_digest,
            "content_byte_length": len(raw),
            "payload_digest": payload_digest,
            "payload_byte_length": len(compressed),
        }
        descriptors.append(descriptor)
        chunks.append({**descriptor, "payload_blob": compressed})

    source = {
        **source,
        "chunk_size_bars": EXACT_BAR_CHUNK_SIZE,
        "manifest_identity": exact_bar_manifest_identity(
            identity=payload.get("identity", {}),
            bar_count=bar_count,
            chunk_size_bars=EXACT_BAR_CHUNK_SIZE,
            chunks=descriptors,
        ),
        "chunks": descriptors,
    }
    if len(canonical_json(source)) > EXACT_BAR_MANIFEST_BYTE_BUDGET:
        return {
            **payload,
            "exact_source": {
                "status": "unavailable",
                "reason_code": "exact_source_storage_budget_exceeded",
                "detail": "The exact-bar manifest exceeds its declared 256 KiB budget.",
            },
            "exact_bars": [],
        }, []
    prepared = {**payload, "exact_source": source, "exact_bars": []}
    if len(canonical_json(prepared)) > GRID_TRADE_INITIAL_SECTION_BYTE_BUDGET:
        return {
            "status": "unavailable",
            "schema_version": GRID_TRADE_EVIDENCE_SCHEMA_VERSION,
            "reason_code": "serialization_budget_exceeded",
            "detail": (
                "The initial grid and trade section exceeds its declared 1 MiB JSON budget."
            ),
        }, []
    return prepared, chunks


def _verify_exact_bar_chunks(
    payload: Mapping[str, Any], chunks: Sequence[Mapping[str, Any]]
) -> None:
    source = payload.get("exact_source")
    if not isinstance(source, Mapping) or source.get("status") != "computed":
        if chunks:
            raise ResultArtifactIntegrityError(
                "exact bar chunks exist without a computed source manifest"
            )
        return
    descriptors = source.get("chunks")
    if not isinstance(descriptors, list):
        raise ResultArtifactIntegrityError("exact bar chunk manifest is invalid")
    persisted_descriptors = [
        {key: chunk[key] for key in chunk if key != "payload_blob"} for chunk in chunks
    ]
    if descriptors != persisted_descriptors:
        raise ResultArtifactIntegrityError(
            "exact bar chunk manifest disagrees with its immutable payloads"
        )
    if not chunks:
        if source.get("bar_count", 0) != 0:
            raise ResultArtifactIntegrityError(
                "computed exact source has no persisted chunks"
            )
        return
    expected_manifest = exact_bar_manifest_identity(
        identity=payload.get("identity", {}),
        bar_count=int(source.get("bar_count", -1)),
        chunk_size_bars=int(source.get("chunk_size_bars", -1)),
        chunks=descriptors,
    )
    if source.get("manifest_identity") != expected_manifest:
        raise ResultArtifactIntegrityError(
            "exact bar chunk manifest identity failed integrity check"
        )
    expected_start = 0
    for chunk in chunks:
        compressed = chunk.get("payload_blob")
        if (
            not isinstance(compressed, bytes)
            or len(compressed) != chunk.get("payload_byte_length")
            or hashlib.sha256(compressed).hexdigest() != chunk.get("payload_digest")
        ):
            raise ResultArtifactIntegrityError("exact bar chunk payload is corrupt")
        try:
            raw = gzip.decompress(compressed)
            values = json.loads(raw.decode("utf-8"))
        except (OSError, EOFError, ValueError, json.JSONDecodeError) as exc:
            raise ResultArtifactIntegrityError(
                "exact bar chunk payload cannot be decoded"
            ) from exc
        if (
            len(raw) != chunk.get("content_byte_length")
            or hashlib.sha256(raw).hexdigest() != chunk.get("content_digest")
            or not isinstance(values, list)
            or len(values) != chunk.get("bar_count")
            or chunk.get("start_bar_index") != expected_start
            or chunk.get("end_bar_index") != expected_start + len(values) - 1
            or any(
                not isinstance(value, Mapping)
                or value.get("bar_index") != expected_start + offset
                for offset, value in enumerate(values)
            )
        ):
            raise ResultArtifactIntegrityError(
                "exact bar chunk content failed integrity check"
            )
        expected_start += len(values)
    if expected_start != source.get("bar_count"):
        raise ResultArtifactIntegrityError(
            "exact bar chunks do not cover the declared source range"
        )


def artifact_manifest_identity(record: Mapping[str, Any]) -> tuple[str, int]:
    """Hash the stable identity envelope without including mutable payloads."""
    encoded = canonical_json(artifact_manifest_identity_payload(record))
    return hashlib.sha256(encoded).hexdigest(), len(encoded)


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _compact_mapping(value: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    source = _mapping(value)
    return {key: source[key] for key in keys if key in source}


def _grid_trade_summary(value: Any) -> dict[str, Any]:
    """Compact, identity-free availability of the Ticket 58 section for catalogue state."""
    if isinstance(value, Mapping) and value.get("status") == "computed":
        return {"status": "computed"}
    reason = value.get("reason_code") if isinstance(value, Mapping) else None
    return {
        "status": "unavailable",
        "reason_code": reason or "legacy_artifact_without_grid_trade_trace",
    }


def compact_result_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Return only the small facts needed for lifecycle/catalogue reads."""
    engine = _mapping(result.get("engine"))
    paired = _mapping(result.get("paired_cycles"))
    dataset = _mapping(result.get("dataset"))
    selection = _mapping(dataset.get("selection"))
    selected_dataset = _mapping(selection.get("dataset")) or selection
    snapshot = _mapping(dataset.get("snapshot"))
    interval_evidence = _mapping(result.get("interval_evidence")) or _mapping(
        dataset.get("interval_evidence")
    )
    if not interval_evidence:
        interval_evidence = _compact_mapping(
            dataset,
            (
                "required_interval",
                "dataset_identity",
                "range_identity",
                "source_dataset_identity",
                "source_range_identity",
                "source_interval",
                "replay_interval",
                "target_interval",
            ),
        )
    summary = {
        "schema_version": result.get("schema_version"),
        "engine": _compact_mapping(
            engine,
            (
                "symbol",
                "bars",
                "initial_cash",
                "final_equity",
                "fees_paid",
                "executed_quote_notional",
                "turnover_ratio",
                "max_concurrent_effective_orders",
            ),
        )
        | {"metrics": _mapping(engine.get("metrics"))},
        "provenance": _compact_mapping(
            result.get("provenance"),
            (
                "computed",
                "source",
                "schema_identity",
                "required_sections",
                "unverified_sections",
                "limitations",
                "build_identity",
                "source_revision",
                "source_status",
                "source_tree_identity",
                "dependency_lock_identity",
                "evidence_schema_identity",
                "execution_identity",
                "portable_reuse",
            ),
        ),
        "hard_gates": _compact_mapping(
            result.get("hard_gates", result.get("gates")),
            (
                "all_passed",
                "provenance_computed",
                "unverified_sections_empty",
                "required_evidence_sections_present",
            ),
        ),
        "submitted_configuration": _compact_mapping(
            result.get("submitted_configuration"),
            ("submitted_identity", "effective_identity", "summary"),
        ),
        "dataset": {
            **_compact_mapping(
                dataset,
                (
                    "dataset_identity",
                    "range_identity",
                    "symbol",
                    "quote_asset",
                    "base_asset",
                ),
            ),
            "selection": _compact_mapping(
                selected_dataset,
                ("dataset_id", "symbol", "quote_asset", "base_asset", "range_identity"),
            )
            | _compact_mapping(selection, ("dataset_identity", "range_identity")),
            "snapshot": _compact_mapping(
                snapshot,
                (
                    "dataset_id",
                    "dataset_identity",
                    "range_identity",
                    "symbol",
                    "quote_asset",
                    "base_asset",
                ),
            ),
        },
        "paired_cycles": _compact_mapping(
            paired,
            ("status", "available", "completed_cycle_count", "unavailable_reason"),
        ),
        "terminal_disposal": _compact_mapping(
            result.get("terminal_disposal"),
            (
                "terminal_disposal_status",
                "final_base_holdings",
                "final_base_holdings_status",
                "terminal_disposal_wave_id",
                "disposed_base_quantity",
                "disposal_quote_proceeds",
            ),
        ),
        "warnings": list(result.get("warnings", []))
        if isinstance(result.get("warnings"), list)
        else [],
        "staged_search": _compact_mapping(
            result.get("staged_search"),
            (
                "stage",
                "evidence_level",
                "evidence_stage_identity",
                "replayed_from_ordinal",
            ),
        ),
        "available_sections": list(ARTIFACT_SECTIONS),
        "grid_and_trades": _grid_trade_summary(result.get("grid_trade_evidence")),
        "has_regime_evidence": bool(
            result.get("epochs")
            or result.get("transition_evidence")
            or result.get("posture_evidence")
            or result.get("regime_evidence")
            or (
                isinstance(engine.get("indicator_snapshots"), list)
                and engine.get("indicator_snapshots")
            )
            or (
                isinstance(engine.get("indicator_snapshots"), dict)
                and _mapping(engine.get("indicator_snapshots")).get("source_count", 0)
            )
        ),
    }
    if result.get("regime_evidence") is not None:
        summary["regime_evidence"] = _compact_mapping(
            result.get("regime_evidence"), _REGIME_EVIDENCE_SUMMARY_KEYS
        )
    if interval_evidence:
        summary["interval_evidence"] = interval_evidence
    return summary


def iter_partition_payloads(
    result: dict[str, Any],
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield sections in manifest order without retaining all section maps."""
    engine = _mapping(result.get("engine"))
    overview = compact_result_summary(result)
    yield "overview", overview
    audit = {
        "schema_version": result.get("schema_version"),
        "provenance": result.get("provenance", {}),
        "hard_gates": result.get("hard_gates", result.get("gates", {})),
        "submitted_configuration": result.get("submitted_configuration", {}),
        "dataset": result.get("dataset", {}),
        "engine_identity": engine.get("effective_identity"),
        "warnings": result.get("warnings", []),
        "staged_search": result.get("staged_search", {}),
        "build_provenance": result.get("build_provenance", {}),
    }
    if result.get("regime_evidence") is not None:
        audit["regime_evidence"] = result.get("regime_evidence")
    grid_trade = result.get("grid_trade_evidence")
    yield (
        "grid_and_trades",
        grid_trade
        if grid_trade is not None
        else legacy_grid_trade_unavailable().model_dump(mode="json"),
    )
    yield (
        "performance",
        {
            "engine": _compact_mapping(
                engine,
                (
                    "symbol",
                    "bars",
                    "start",
                    "end",
                    "initial_cash",
                    "final_equity",
                    "fees_paid",
                    "metrics",
                    "rejections",
                    "benchmarks",
                    "execution_provenance",
                    "equity_curve",
                    "price_curve",
                ),
            )
        },
    )
    yield (
        "regimes_and_adaptation",
        {
            "indicator_snapshots": engine.get("indicator_snapshots", []),
            "epochs": result.get("epochs", []),
            "transition_evidence": result.get("transition_evidence", []),
            "posture_evidence": result.get("posture_evidence"),
            "regime_evidence": result.get("regime_evidence"),
        },
    )
    yield "robustness", _mapping(result.get("robustness"))
    yield "evidence_and_audit", audit
    yield (
        "compare",
        {
            "status": "backend_projection",
            "message": "Benchmark comparison is computed by the backend result projection.",
        },
    )


def partition_payloads(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Compatibility adapter returning all sections for callers/tests."""
    return dict(iter_partition_payloads(result))


def build_artifact_record(
    job: Any, trial: Any, result: dict[str, Any], *, verify: bool = True
) -> dict[str, Any]:
    """Build immutable metadata and compressed section bytes for one trial."""
    result_digest, result_byte_length, result_id = result_digest_length_and_identity(
        project_id=job.project_id,
        job_id=job.id,
        family_identity=job.identity.family,
        candidate_ordinal=trial.ordinal,
        configuration_identity=trial.configuration_identity,
        engine_configuration_identity=trial.engine_configuration_identity,
        result=result,
    )
    existing_result_id = getattr(trial, "result_id", None)
    if existing_result_id and str(existing_result_id) != result_id:
        raise ResultArtifactIntegrityError(
            f"trial result identity does not match its result: {job.id}:{trial.ordinal}"
        )
    section_records: dict[str, dict[str, Any]] = {}
    section_bytes: dict[str, bytes] = {}
    exact_bar_chunks: list[dict[str, Any]] = []
    summary: dict[str, Any] | None = None
    for section, payload in iter_partition_payloads(result):
        if section == "grid_and_trades":
            payload, exact_bar_chunks = _externalize_grid_trade_exact_bars(payload)
        data = stream_compressed_json(payload)
        section_bytes[section] = data
        section_records[section] = {
            "digest": hashlib.sha256(data).hexdigest(),
            "byte_length": len(data),
        }
        if section == "overview":
            summary = payload
    if summary is None:
        raise ResultArtifactIntegrityError(
            "research artifact overview was not constructed"
        )
    manifest = canonical_json(section_records)
    manifest_digest = hashlib.sha256(manifest).hexdigest()
    exact_bar_chunk_byte_length = sum(
        int(chunk["payload_byte_length"]) for chunk in exact_bar_chunks
    )
    artifact_byte_length = (
        sum(len(data) for data in section_bytes.values()) + exact_bar_chunk_byte_length
    )
    artifact_id = artifact_identity(result_id, result_digest, result_byte_length)
    build_provenance = getattr(job.identity, "build_provenance", None)
    if build_provenance is not None and hasattr(build_provenance, "model_dump"):
        build_provenance = build_provenance.model_dump(mode="json")
    record = {
        "artifact_id": artifact_id,
        "result_id": result_id,
        "schema_version": RESULT_ARTIFACT_SCHEMA,
        "result_schema_identity": result.get("schema_version"),
        "result_digest": result_digest,
        "result_byte_length": result_byte_length,
        "artifact_byte_length": artifact_byte_length,
        "manifest_digest": manifest_digest,
        "manifest_byte_length": len(manifest),
        "sections": section_records,
        "section_bytes": section_bytes,
        "exact_bar_chunks": exact_bar_chunks,
        "exact_bar_chunk_byte_length": exact_bar_chunk_byte_length,
        "summary": summary,
        "project_id": job.project_id,
        "source_job_id": job.id,
        "source_trial_ordinal": trial.ordinal,
        "configuration_identity": trial.configuration_identity,
        "engine_configuration_identity": trial.engine_configuration_identity,
        "dataset_identity": job.identity.dataset,
        "range_identity": job.identity.range,
        "benchmark_identity": job.identity.benchmark,
        "engine_identity": job.identity.engine_identity,
        "build_identity": job.identity.build_identity,
        "build_provenance": build_provenance,
        "execution_identity": _mapping(result.get("provenance")).get(
            "execution_identity"
        ),
        "stage": getattr(trial, "stage", None),
        "evidence_level": getattr(trial, "evidence_level", None),
        "evidence_stage_identity": getattr(trial, "evidence_stage_identity", None),
        "finalist_source_ordinal": getattr(trial, "finalist_source_ordinal", None),
    }
    manifest_identity_digest, manifest_identity_byte_length = (
        artifact_manifest_identity(record)
    )
    record["manifest_identity_digest"] = manifest_identity_digest
    record["manifest_identity_byte_length"] = manifest_identity_byte_length
    if verify:
        verify_artifact_record(record, result=result)
    return record


def verify_artifact_record(
    record: dict[str, Any],
    *,
    expected_job: Any | None = None,
    expected_trial: Any | None = None,
    result: dict[str, Any] | None = None,
    sections_to_verify: Iterable[str] | None = None,
) -> None:
    """Verify an artifact envelope before publication, reuse, or lazy read.

    The artifact is intentionally partitioned, but partitioning must not turn
    the summary or manifest into a second, independently mutable source of
    truth.  Publication and staging verify every section.  Lazy reads verify
    the compact identity sections plus the requested section only.
    """

    def fail(message: str) -> NoReturn:
        raise ResultArtifactIntegrityError(message)

    sections = record.get("sections")
    section_bytes = record.get("section_bytes")
    if not isinstance(sections, dict) or set(sections) != set(ARTIFACT_SECTIONS):
        fail(f"research artifact sections are incomplete: {record.get('artifact_id')}")
    if not isinstance(section_bytes, dict):
        fail(
            f"research artifact section payloads are incomplete: {record.get('artifact_id')}"
        )
    requested_sections = (
        set(ARTIFACT_SECTIONS)
        if sections_to_verify is None
        else {str(section) for section in sections_to_verify}
    )
    unknown_sections = requested_sections - set(ARTIFACT_SECTIONS)
    if unknown_sections:
        fail(
            f"research artifact section is unknown: {record.get('artifact_id')}:{sorted(unknown_sections)[0]}"
        )
    if not requested_sections.issubset(set(section_bytes)):
        missing = requested_sections - set(section_bytes)
        fail(
            f"research artifact section is missing: {record.get('artifact_id')}:{sorted(missing)[0]}"
        )
    if not set(section_bytes).issubset(set(ARTIFACT_SECTIONS)):
        fail(
            f"research artifact section payloads are incomplete: {record.get('artifact_id')}"
        )

    overview_payload: dict[str, Any] | None = None
    grid_trade_payload: dict[str, Any] | None = None
    audit_payload: dict[str, Any] | None = None
    for section in ARTIFACT_SECTIONS:
        descriptor = sections.get(section)
        if (
            not isinstance(descriptor, dict)
            or set(descriptor) != {"digest", "byte_length"}
            or not isinstance(descriptor.get("digest"), str)
            or type(descriptor.get("byte_length")) is not int
            or descriptor["byte_length"] < 0
        ):
            fail(
                f"research artifact section descriptor is invalid: {record.get('artifact_id')}:{section}"
            )
        if section not in requested_sections:
            continue
        payload = section_bytes.get(section)
        if not isinstance(payload, bytes):
            fail(
                f"research artifact section is missing: {record.get('artifact_id')}:{section}"
            )
        if (
            len(payload) != descriptor["byte_length"]
            or hashlib.sha256(payload).hexdigest() != descriptor["digest"]
        ):
            fail(
                f"research artifact section failed integrity check: {record.get('artifact_id')}:{section}"
            )
        try:
            decoded_payload = decompress_json(payload)
        except (OSError, EOFError, ValueError, json.JSONDecodeError) as exc:
            fail(
                f"research artifact section cannot be decoded: {record.get('artifact_id')}:{section}"
            )
            raise AssertionError from exc
        if not isinstance(decoded_payload, dict):
            fail(
                f"research artifact section is not an object: {record.get('artifact_id')}:{section}"
            )
        if section == "overview":
            overview_payload = decoded_payload
        elif section == "grid_and_trades":
            grid_trade_payload = decoded_payload
        elif section == "evidence_and_audit":
            audit_payload = decoded_payload

    if overview_payload is None:
        fail(
            f"research artifact overview section is incomplete: {record.get('artifact_id')}"
        )
    if requested_sections == set(ARTIFACT_SECTIONS) and audit_payload is None:
        fail(
            f"research artifact audit section is incomplete: {record.get('artifact_id')}"
        )

    exact_bar_chunks = record.get("exact_bar_chunks")
    if exact_bar_chunks is not None and "grid_and_trades" in requested_sections:
        if grid_trade_payload is None or not isinstance(exact_bar_chunks, list):
            fail(
                f"research artifact exact-bar chunks are incomplete: {record.get('artifact_id')}"
            )
        try:
            _verify_exact_bar_chunks(grid_trade_payload, exact_bar_chunks)
        except ResultArtifactIntegrityError as exc:
            fail(f"research artifact exact-bar manifest failed integrity: {exc}")

    summary = record.get("summary")
    if (
        not isinstance(summary, dict)
        or overview_payload != summary
        or summary.get("schema_version") != record.get("result_schema_identity")
        or summary.get("available_sections") != list(ARTIFACT_SECTIONS)
    ):
        fail(
            f"research artifact summary disagrees with overview: {record.get('artifact_id')}"
        )
    audit = audit_payload
    if audit is not None and (
        not isinstance(audit.get("provenance"), dict)
        or not isinstance(audit.get("submitted_configuration"), dict)
        or not isinstance(audit.get("dataset"), dict)
        or audit.get("schema_version") != summary.get("schema_version")
        or _compact_mapping(
            audit.get("provenance"),
            (
                "computed",
                "source",
                "schema_identity",
                "required_sections",
                "unverified_sections",
                "limitations",
                "build_identity",
                "source_revision",
                "source_status",
                "source_tree_identity",
                "dependency_lock_identity",
                "evidence_schema_identity",
                "execution_identity",
                "portable_reuse",
            ),
        )
        != summary.get("provenance")
        or _compact_mapping(
            audit.get("hard_gates"),
            (
                "all_passed",
                "provenance_computed",
                "unverified_sections_empty",
                "required_evidence_sections_present",
            ),
        )
        != summary.get("hard_gates")
        or _compact_mapping(
            audit.get("submitted_configuration"),
            ("submitted_identity", "effective_identity", "summary"),
        )
        != summary.get("submitted_configuration")
        or compact_result_summary({"dataset": audit.get("dataset", {})}).get("dataset")
        != summary.get("dataset")
        or (
            ("regime_evidence" in summary or "regime_evidence" in audit)
            and _compact_mapping(
                audit.get("regime_evidence"), _REGIME_EVIDENCE_SUMMARY_KEYS
            )
            != summary.get("regime_evidence")
        )
        or audit.get("warnings", []) != summary.get("warnings")
        or _compact_mapping(
            audit.get("staged_search"),
            (
                "stage",
                "evidence_level",
                "evidence_stage_identity",
                "replayed_from_ordinal",
            ),
        )
        != summary.get("staged_search")
    ):
        fail(
            f"research artifact evidence section disagrees with summary: {record.get('artifact_id')}"
        )
    manifest = canonical_json(sections)
    declared_artifact_bytes = sum(
        int(descriptor["byte_length"])
        for descriptor in sections.values()
        if isinstance(descriptor, dict) and type(descriptor.get("byte_length")) is int
    ) + int(record.get("exact_bar_chunk_byte_length", 0))
    loaded_artifact_bytes = sum(len(payload) for payload in section_bytes.values())
    loaded_exact_chunk_bytes = (
        sum(
            int(chunk.get("payload_byte_length", 0))
            for chunk in exact_bar_chunks
            if isinstance(chunk, Mapping)
        )
        if isinstance(exact_bar_chunks, list)
        else None
    )
    manifest_identity_digest = record.get("manifest_identity_digest")
    manifest_identity_byte_length = record.get("manifest_identity_byte_length")
    if manifest_identity_digest is not None:
        expected_identity_digest, expected_identity_length = artifact_manifest_identity(
            record
        )
        if (
            manifest_identity_digest != expected_identity_digest
            or manifest_identity_byte_length != expected_identity_length
        ):
            fail(
                "research artifact identity manifest failed integrity check: "
                f"{record.get('artifact_id')}"
            )
    schema_version = record.get("schema_version")
    if (
        not isinstance(schema_version, str)
        or schema_version
        not in ({RESULT_ARTIFACT_SCHEMA} | SHARED_MARKET_RESULT_ARTIFACT_SCHEMAS)
        or is_shared_market_artifact_schema(schema_version)
        and record.get("storage_schema_version")
        != shared_market_storage_version(schema_version)
        or not isinstance(record.get("artifact_id"), str)
        or not isinstance(record.get("result_id"), str)
        or not isinstance(record.get("result_digest"), str)
        or len(record["result_digest"]) != 64
        or not isinstance(record.get("manifest_digest"), str)
        or len(record["manifest_digest"]) != 64
        or not isinstance(record.get("result_schema_identity"), str)
        or type(record.get("result_byte_length")) is not int
        or record["result_byte_length"] < 0
        or type(record.get("artifact_byte_length")) is not int
        or record["artifact_byte_length"] < 0
        or type(record.get("manifest_byte_length")) is not int
        or record["manifest_byte_length"] < 0
        or hashlib.sha256(manifest).hexdigest() != record.get("manifest_digest")
        or len(manifest) != record.get("manifest_byte_length")
        or declared_artifact_bytes != record.get("artifact_byte_length")
        or requested_sections == set(ARTIFACT_SECTIONS)
        and loaded_exact_chunk_bytes is not None
        and loaded_artifact_bytes + loaded_exact_chunk_bytes
        != record.get("artifact_byte_length")
        or requested_sections == set(ARTIFACT_SECTIONS)
        and loaded_exact_chunk_bytes is None
        and record.get("exact_bar_chunk_byte_length", 0) == 0
        and loaded_artifact_bytes != record.get("artifact_byte_length")
        or artifact_identity(
            str(record.get("result_id")),
            str(record.get("result_digest")),
            int(record.get("result_byte_length", -1)),
        )
        != record.get("artifact_id")
    ):
        fail(
            f"research artifact manifest failed integrity check: {record.get('artifact_id')}"
        )

    if result is not None:
        expected_result_id: str | None = None
        if expected_job is not None and expected_trial is not None:
            (
                expected_digest,
                expected_byte_length,
                expected_result_id,
            ) = result_digest_length_and_identity(
                project_id=expected_job.project_id,
                job_id=expected_job.id,
                family_identity=expected_job.identity.family,
                candidate_ordinal=expected_trial.ordinal,
                configuration_identity=expected_trial.configuration_identity,
                engine_configuration_identity=(
                    expected_trial.engine_configuration_identity
                ),
                result=result,
            )
        else:
            expected_digest, expected_byte_length = canonical_json_digest_and_length(
                result
            )
        if (
            record.get("result_schema_identity") != result.get("schema_version")
            or record.get("result_digest") != expected_digest
            or record.get("result_byte_length") != expected_byte_length
            or summary != compact_result_summary(result)
        ):
            fail(
                f"research artifact result envelope disagrees with result: {record.get('artifact_id')}"
            )
        if expected_job is not None and expected_trial is not None:
            try:
                if expected_result_id is None:
                    expected_result_id = trial_result_id(
                        expected_job, expected_trial, result
                    )
            except ResultArtifactIntegrityError:
                raise
            if record.get("result_id") != expected_result_id:
                fail(
                    f"research artifact result identity disagrees with result: {record.get('artifact_id')}"
                )

    if expected_job is not None and expected_trial is not None:
        expected_identities = {
            "project_id": expected_job.project_id,
            "configuration_identity": expected_trial.configuration_identity,
            "dataset_identity": expected_job.identity.dataset,
            "range_identity": expected_job.identity.range,
            "benchmark_identity": expected_job.identity.benchmark,
            "engine_identity": expected_job.identity.engine_identity,
            "build_identity": expected_job.identity.build_identity,
        }
        for key, value in expected_identities.items():
            if record.get(key) != value:
                fail(
                    f"research artifact {key} identity disagrees: {record.get('artifact_id')}"
                )
        expected_build_provenance = getattr(
            expected_job.identity, "build_provenance", None
        )
        if expected_build_provenance is not None:
            expected_build_payload = (
                expected_build_provenance.model_dump(mode="json")
                if hasattr(expected_build_provenance, "model_dump")
                else dict(expected_build_provenance)
            )
            if record.get("build_provenance") != expected_build_payload:
                fail(
                    f"research artifact build provenance disagrees: {record.get('artifact_id')}"
                )
            provenance = summary.get("provenance")
            if not isinstance(provenance, dict):
                fail(
                    f"research artifact provenance is missing: {record.get('artifact_id')}"
                )
            for key in (
                "build_identity",
                "source_revision",
                "source_status",
                "source_tree_identity",
                "dependency_lock_identity",
                "evidence_schema_identity",
                "execution_identity",
            ):
                if provenance.get(key) != expected_build_payload.get(key):
                    fail(
                        f"research artifact {key} provenance disagrees: {record.get('artifact_id')}"
                    )
            expected_execution = getattr(
                expected_trial, "execution_identity", None
            ) or getattr(expected_trial, "planned_execution_identity", None)
            if (
                expected_execution is not None
                and record.get("execution_identity") != expected_execution
            ):
                fail(
                    f"research artifact execution identity disagrees: {record.get('artifact_id')}"
                )
        submitted = summary.get("submitted_configuration")
        if (
            isinstance(submitted, dict)
            and submitted.get("effective_identity") is not None
        ):
            if submitted.get("effective_identity") != record.get(
                "engine_configuration_identity"
            ):
                fail(
                    f"research artifact submitted configuration identity disagrees: {record.get('artifact_id')}"
                )
        dataset = summary.get("dataset")
        if isinstance(dataset, dict):
            if dataset.get("dataset_identity") not in {
                None,
                record.get("dataset_identity"),
            }:
                fail(
                    f"research artifact dataset identity disagrees: {record.get('artifact_id')}"
                )
            if dataset.get("range_identity") not in {
                None,
                record.get("range_identity"),
            }:
                fail(
                    f"research artifact range identity disagrees: {record.get('artifact_id')}"
                )
            selection_summary = dataset.get("selection")
            if isinstance(selection_summary, dict):
                if selection_summary.get("dataset_identity") not in {
                    None,
                    record.get("dataset_identity"),
                }:
                    fail(
                        f"research artifact selected dataset identity disagrees: {record.get('artifact_id')}"
                    )
                if selection_summary.get("range_identity") not in {
                    None,
                    record.get("range_identity"),
                }:
                    fail(
                        f"research artifact selected range identity disagrees: {record.get('artifact_id')}"
                    )
            snapshot_summary = dataset.get("snapshot")
            if isinstance(selection_summary, dict) and isinstance(
                snapshot_summary, dict
            ):
                selection_dataset_id = selection_summary.get("dataset_id")
                snapshot_dataset_id = snapshot_summary.get(
                    "dataset_id", snapshot_summary.get("dataset_identity")
                )
                if (
                    selection_dataset_id is not None
                    and snapshot_dataset_id is not None
                    and selection_dataset_id != snapshot_dataset_id
                ):
                    fail(
                        f"research artifact nested dataset identity disagrees: {record.get('artifact_id')}"
                    )
        if (
            expected_trial.engine_configuration_identity is not None
            and record.get("engine_configuration_identity")
            != expected_trial.engine_configuration_identity
        ):
            fail(
                f"research artifact engine configuration identity disagrees: {record.get('artifact_id')}"
            )
        for key in ("result_id", "artifact_id", "artifact_byte_length"):
            expected = getattr(expected_trial, key, None)
            if expected is not None and record.get(key) != expected:
                fail(
                    f"research artifact {key} disagrees with trial ledger: {record.get('artifact_id')}"
                )
        if (
            expected_trial.artifact_digest is not None
            and record.get("manifest_digest") != expected_trial.artifact_digest
        ):
            fail(
                f"research artifact digest disagrees with trial ledger: {record.get('artifact_id')}"
            )
        if expected_trial.artifact_sections and set(sections) != set(
            expected_trial.artifact_sections
        ):
            fail(
                f"research artifact sections disagree with trial ledger: {record.get('artifact_id')}"
            )
        if expected_trial.result_summary and expected_trial.result_summary != summary:
            fail(
                f"research artifact summary disagrees with trial ledger: {record.get('artifact_id')}"
            )
        if expected_trial.evidence_stage_identity != record.get(
            "evidence_stage_identity"
        ):
            fail(
                f"research artifact evidence stage identity disagrees: {record.get('artifact_id')}"
            )
        staged = summary.get("staged_search")
        if expected_trial.evidence_stage_identity:
            if (
                not isinstance(staged, dict)
                or staged.get("stage") != expected_trial.stage
                or staged.get("evidence_level") != expected_trial.evidence_level
                or staged.get("evidence_stage_identity")
                != expected_trial.evidence_stage_identity
                or staged.get("replayed_from_ordinal")
                != expected_trial.finalist_source_ordinal
            ):
                fail(
                    f"research artifact staged evidence identity disagrees: {record.get('artifact_id')}"
                )


def artifact_trial_fields(record: dict[str, Any]) -> dict[str, Any]:
    """Return the result-free compact fields written into the trial ledger."""
    return {
        "result": None,
        "result_id": record["result_id"],
        "artifact_id": record["artifact_id"],
        "artifact_digest": record["manifest_digest"],
        "artifact_byte_length": record["artifact_byte_length"],
        "artifact_sections": list(record["sections"]),
        "result_summary": record["summary"],
    }
