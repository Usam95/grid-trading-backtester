"""Bounded, immutable JSON checkpoint of canonical Paper preview inputs."""

from __future__ import annotations

import base64
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_safety_source import BinanceExchangeInfoEvidenceV1
from gridlab.runtime.isolated import _decode_market_data_event, _encode_market_data_event
from gridlab.runtime.market_data import MarketKline
from gridlab.runtime.paper_campaign import CampaignPreview, preview_campaign
from gridlab.runtime.paper_campaign_plan import PaperGridWarmup
from gridlab.runtime.paper_campaign_preflight import PaperCampaignBudgets, PaperGridPreflight

_LIMIT = 8 * 1024 * 1024
_MAX_CANDLES = 2000
_MAX_EXCHANGE_BYTES = 1024 * 1024
_VERSION = "paper-campaign-preview-checkpoint/v1"


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate checkpoint field")
        result[key] = value
    return result


def _time(value: str) -> DomainTime:
    result = DomainTime(datetime.fromisoformat(value.replace("Z", "+00:00")))
    if result.identity_payload() != value:
        raise ValueError("noncanonical checkpoint time")
    return result


def _keys(value: Any, keys: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("invalid checkpoint fields")


def _document(preview: CampaignPreview) -> dict:
    grids = []
    for grid in preview.preflight.grids:
        info = grid.exchange_info
        if len(info.raw_payload) > _MAX_EXCHANGE_BYTES:
            raise ValueError("exchange evidence too large")
        grids.append(
            {
                "grid_id": grid.grid_id,
                "symbol": grid.symbol,
                "base_asset": grid.base_asset,
                "quote_asset": grid.quote_asset,
                "allocation": str(grid.allocation),
                "exchange_info": {
                    "policy_identity": info.policy_identity,
                    "endpoint": info.endpoint,
                    "symbol": info.symbol,
                    "received_at": info.received_at.identity_payload(),
                    "raw_payload": base64.b64encode(info.raw_payload).decode("ascii"),
                    "payload_sha256": info.payload_sha256,
                    "symbol_status": info.symbol_status,
                    "base_asset": info.base_asset,
                    "quote_asset": info.quote_asset,
                    "filter_types": list(info.filter_types),
                },
            }
        )
    if sum(len(w.candles) for w in preview.warmups) > _MAX_CANDLES:
        raise ValueError("too many checkpoint candles")
    return {
        "version": _VERSION,
        "digest": preview.digest,
        "campaign": preview.campaign,
        "decision_time": preview.decision_time.identity_payload(),
        "duration_ms": preview.duration_ms,
        "budgets": asdict(preview.budgets),
        "grids": grids,
        "warmups": [
            {
                "symbol": w.symbol,
                "generation_identity": w.generation_identity,
                "candles": [_encode_market_data_event(c) for c in w.candles],
            }
            for w in preview.warmups
        ],
    }


def write_preview(path: Path, preview: CampaignPreview) -> None:
    """Write once. A failed or partial write cannot be accepted by read_preview."""
    rebuilt = preview_campaign(
        preview.campaign,
        preview.preflight.grids,
        preview.warmups,
        preview.budgets,
        preview.decision_time,
        preview.duration_ms,
    )
    if rebuilt != preview:
        raise ValueError("preview differs from canonical reconstruction")
    raw = json.dumps(
        _document(preview), sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if len(raw) > _LIMIT:
        raise ValueError("checkpoint too large")
    with path.open("xb") as target:
        target.write(raw)
        target.flush()
        os.fsync(target.fileno())


def read_preview(path: Path, expected_digest: str) -> CampaignPreview:
    """Rebuild only a checkpoint matching the separately pinned preview digest."""
    with path.open("rb") as source:
        raw = source.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("checkpoint too large")
    try:
        doc = json.loads(raw, object_pairs_hook=_unique)
        _keys(
            doc,
            {
                "version",
                "digest",
                "campaign",
                "decision_time",
                "duration_ms",
                "budgets",
                "grids",
                "warmups",
            },
        )
        if doc["version"] != _VERSION or doc["digest"] != expected_digest:
            raise ValueError("checkpoint identity mismatch")
        if not isinstance(doc["grids"], list) or len(doc["grids"]) not in (1, 2, 5):
            raise ValueError("invalid checkpoint grids")
        grids = []
        for g in doc["grids"]:
            _keys(
                g, {"grid_id", "symbol", "base_asset", "quote_asset", "allocation", "exchange_info"}
            )
            info = dict(g["exchange_info"])
            _keys(
                info,
                {
                    "policy_identity",
                    "endpoint",
                    "symbol",
                    "received_at",
                    "raw_payload",
                    "payload_sha256",
                    "symbol_status",
                    "base_asset",
                    "quote_asset",
                    "filter_types",
                },
            )
            if len(info["raw_payload"]) > 4 * ((_MAX_EXCHANGE_BYTES + 2) // 3):
                raise ValueError("exchange evidence too large")
            info["raw_payload"] = base64.b64decode(info["raw_payload"], validate=True)
            if hashlib.sha256(info["raw_payload"]).hexdigest() != info["payload_sha256"]:
                raise ValueError("exchange evidence checksum mismatch")
            info["received_at"] = _time(info["received_at"])
            info["filter_types"] = tuple(info["filter_types"])
            grids.append(
                PaperGridPreflight(
                    g["grid_id"],
                    g["symbol"],
                    g["base_asset"],
                    g["quote_asset"],
                    Decimal(g["allocation"]),
                    BinanceExchangeInfoEvidenceV1(**info),
                )
            )
        if not isinstance(doc["warmups"], list) or len(doc["warmups"]) != len(grids):
            raise ValueError("invalid checkpoint warmups")
        warmups = []
        count = 0
        for w in doc["warmups"]:
            _keys(w, {"symbol", "generation_identity", "candles"})
            if not isinstance(w["candles"], list):
                raise ValueError("invalid checkpoint candles")
            count += len(w["candles"])
            if count > _MAX_CANDLES:
                raise ValueError("too many checkpoint candles")
            candles = tuple(_decode_market_data_event(c) for c in w["candles"])
            if not all(isinstance(c, MarketKline) for c in candles):
                raise ValueError("checkpoint requires klines")
            warmups.append(PaperGridWarmup(w["symbol"], w["generation_identity"], candles))
        _keys(
            doc["budgets"],
            {
                "connections",
                "rest_weight_per_minute",
                "queue_items",
                "queue_bytes",
                "depth_recovery_seconds",
            },
        )
        preview = preview_campaign(
            doc["campaign"],
            tuple(grids),
            tuple(warmups),
            PaperCampaignBudgets(**doc["budgets"]),
            _time(doc["decision_time"]),
            doc["duration_ms"],
        )
        if preview.digest != expected_digest or _document(preview) != doc:
            raise ValueError("checkpoint does not match canonical preview")
        return preview
    except (KeyError, TypeError, InvalidOperation, OverflowError, UnicodeError) as exc:
        raise ValueError("invalid Paper preview checkpoint") from exc
