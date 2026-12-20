"""Read-only local API for checksum-verified Testnet report checkpoints."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, field_validator

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_report_spool import TestnetReportReader


def _validate_exact_json_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError("checkpoint must be a JSON object with string keys")
    pending: list[tuple[Any, int]] = [(value, 0)]
    visited = 0
    while pending:
        item, depth = pending.pop()
        visited += 1
        if visited > 100_000 or depth > 64:
            raise ValueError("checkpoint JSON exceeds its structural bound")
        if item is None or type(item) in (str, int, bool):
            continue
        if isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
            continue
        if isinstance(item, dict) and all(isinstance(key, str) for key in item):
            pending.extend((child, depth + 1) for child in item.values())
            continue
        raise ValueError(
            "checkpoint values must use JSON scalars; exact quantities are strings"
        )
    return value


class TestnetReportLatestResponse(BaseModel):
    """Strict transport shape; nested exact native values remain decimal strings."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["CURRENT", "MORE_AVAILABLE", "BLOCKED", "UNCONFIGURED"]
    sequence: StrictInt
    checkpoint: dict[str, Any] | None
    last_good_age_microseconds: StrictInt | None
    publication_lag_microseconds: StrictInt | None
    missing_sequence_range: tuple[StrictInt, StrictInt] | None
    producer_health: Literal["UNKNOWN"]
    reason: StrictStr | None

    @field_validator("checkpoint", mode="before")
    @classmethod
    def _checkpoint_uses_exact_json(cls, value: Any) -> Any:
        return None if value is None else _validate_exact_json_object(value)


class TestnetReportPortableResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["testnet-portable-checkpoint/v1"]
    checkpoint_id: StrictStr
    sequence: StrictInt
    checkpoint: dict[str, Any]

    @field_validator("checkpoint", mode="before")
    @classmethod
    def _checkpoint_uses_exact_json(cls, value: Any) -> Any:
        return _validate_exact_json_object(value)


router = APIRouter(tags=["testnet-reports"])

_CONFIG_KEYS = (
    "GRIDLAB_TESTNET_REPORT_SPOOL_DIR",
    "GRIDLAB_TESTNET_REPORT_READER_DIR",
    "GRIDLAB_TESTNET_REPORT_ACCOUNT_ID",
    "GRIDLAB_TESTNET_REPORT_ACCOUNT_SCOPE_ID",
)


def _configured_reader() -> TestnetReportReader | None:
    values = tuple(os.environ.get(key, "").strip() for key in _CONFIG_KEYS)
    if not all(values):
        return None
    spool_directory, reader_directory, account_id, scope_id = values
    return TestnetReportReader(
        spool_directory,
        reader_directory,
        account_id=account_id,
        account_scope_id=scope_id,
    )


def _unconfigured() -> TestnetReportLatestResponse:
    return TestnetReportLatestResponse(
        status="UNCONFIGURED",
        sequence=0,
        checkpoint=None,
        last_good_age_microseconds=None,
        publication_lag_microseconds=None,
        missing_sequence_range=None,
        producer_health="UNKNOWN",
        reason="report_reader_not_configured",
    )


def _reason_code(reason: str | None) -> str | None:
    if reason is None:
        return None
    if "gap" in reason or "expected sequence" in reason:
        return "report_sequence_gap"
    if "no published manifest" in reason or "publication" in reason:
        return "report_publication_incomplete"
    if "checksum" in reason or "size" in reason:
        return "report_integrity_failure"
    return "report_chain_blocked"


def _load_latest(reader: TestnetReportReader):
    return reader.scan(observed_at=DomainTime(datetime.now(timezone.utc)))


@router.get(
    "/api/studio/testnet-reports/latest",
    response_model=TestnetReportLatestResponse,
)
def latest_testnet_report() -> TestnetReportLatestResponse:
    try:
        reader = _configured_reader()
        if reader is None:
            return _unconfigured()
        scan = _load_latest(reader)
        return TestnetReportLatestResponse(
            status=scan.status,
            sequence=scan.sequence,
            checkpoint=scan.last_good_payload,
            last_good_age_microseconds=scan.last_good_age_microseconds,
            publication_lag_microseconds=scan.publication_lag_microseconds,
            missing_sequence_range=scan.missing_sequence_range,
            producer_health="UNKNOWN",
            reason=_reason_code(scan.reason),
        )
    except (OSError, TypeError, ValueError):
        # Do not expose server-side filesystem paths or local reader internals.
        return TestnetReportLatestResponse(
            status="BLOCKED",
            sequence=0,
            checkpoint=None,
            last_good_age_microseconds=None,
            publication_lag_microseconds=None,
            missing_sequence_range=None,
            producer_health="UNKNOWN",
            reason="report_reader_state_unavailable",
        )


@router.get(
    "/api/studio/testnet-reports/portable",
    response_model=TestnetReportPortableResponse,
)
def portable_testnet_report(
    checkpoint_id: str = Query(min_length=1, max_length=256),
) -> Response:
    try:
        reader = _configured_reader()
        if reader is None:
            raise HTTPException(
                status_code=503, detail="Testnet report reader is not configured"
            )
        scan = _load_latest(reader)
    except HTTPException:
        raise
    except (OSError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=503, detail="Testnet report reader is unavailable"
        ) from exc

    checkpoint: Any = scan.last_good_payload
    if (
        not isinstance(checkpoint, dict)
        or checkpoint.get("source_checkpoint_id") != checkpoint_id
    ):
        raise HTTPException(
            status_code=404, detail="Verified Testnet checkpoint was not found"
        )
    try:
        envelope = TestnetReportPortableResponse(
            schema_version="testnet-portable-checkpoint/v1",
            checkpoint_id=checkpoint_id,
            sequence=scan.sequence,
            checkpoint=checkpoint,
        )
        body = json.dumps(
            envelope.model_dump(mode="json"),
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=503, detail="Verified Testnet checkpoint is not portable"
        ) from exc
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="testnet-checkpoint-{scan.sequence}.json"'
        },
    )
