"""JSON payload codecs for typed inputs and reference outcomes."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from typing import Any

from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.canonical.events import CanonicalEvent
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeRestPage,
    BinanceConnectorIncident,
    BinanceDepthDerivedBBOObservationRecord,
    BinanceDepthSnapshotRecord,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinancePublicMarketEvent,
)
from gridlab.runtime.binance_safety_source import (
    BinanceExchangeInfoEvidenceV1,
    BinanceServerTimeEvidenceV1,
)
from gridlab.runtime.contracts import CommandDispatchObservation
from gridlab.runtime.isolated import (
    OperatorCommandRequest, RuntimeIngressItem, RuntimeJournalEntry, _encode_ingress_item,
)

@dataclass(frozen=True, slots=True)
class CapturedRestPage:
    generation_identity: str
    page: BinanceAggregateTradeRestPage

    def identity_payload(self):
        # Row objects are reconstructed from the exact source bytes on verification.
        return {
            "generation_identity": self.generation_identity,
            "page_identity": self.page.page_identity,
            "request_identity": self.page.request_identity,
            **{f.name: getattr(self.page, f.name) for f in fields(self.page) if f.name != "observations"},
        }


_TYPES = {
    "rest_page": CapturedRestPage,
    "public_market": BinancePublicMarketEvent,
    "rest_aggregate": BinanceAggregateTradeObservationRecord,
    "depth_snapshot": BinanceDepthSnapshotRecord,
    "derived_bbo": BinanceDepthDerivedBBOObservationRecord,
    "source_open": BinanceGenerationStarted,
    "source_close": BinanceGenerationClosed,
    "source_incident": BinanceConnectorIncident,
    "server_clock": BinanceServerTimeEvidenceV1,
    "venue_rules": BinanceExchangeInfoEvidenceV1,
    "canonical_ingress": CanonicalEvent,
    "runtime_ingress": RuntimeIngressItem,
    "operator_request": OperatorCommandRequest,
    "runtime_decision": RuntimeJournalEntry,
    "dispatch_outcome": CommandDispatchObservation,
}


def _producer_type(kind: str):
    if kind == "testnet_execution":
        from gridlab.runtime.testnet import TestnetExecutionReport

        return TestnetExecutionReport
    if kind == "testnet_settlement_input":
        from gridlab.runtime.testnet_campaign_settlement import TestnetExecution

        return TestnetExecution
    if kind == "testnet_private_observation":
        from gridlab.runtime.testnet_campaign_ingress import TestnetPrivateObservation

        return TestnetPrivateObservation
    return _TYPES.get(kind)


def _wire(value: Any) -> Any:
    if isinstance(value, RuntimeIngressItem):
        return _encode_ingress_item(value)
    if isinstance(value, CanonicalEvent):
        return {
            **value.identity_payload(),
            "received_time": value.received_time.identity_payload(),
        }
    if isinstance(value, bytes):
        return {"encoding": "base64", "data": base64.b64encode(value).decode("ascii")}
    if hasattr(value, "identity_payload"):
        return _wire(value.identity_payload())
    if is_dataclass(value):
        return {field.name: _wire(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        if any(type(key) is not str for key in value):
            raise ValueError("replay objects require string keys")
        return {key: _wire(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_wire(item) for item in value]
    return identity_payload(value)


def encode_payload(kind: str, record: object) -> dict[str, Any]:
    """Encode an allowlisted producer record without retaining a transport object."""
    expected = _producer_type(kind)
    if expected is None or type(record) is not expected:
        raise ValueError("unsupported replay payload kind or producer type")
    body = _wire(record)
    json.dumps(body, allow_nan=False)
    schema = f"paired-{kind.replace('_', '-')}/v1"
    return {"schema": schema, "body": body, "digest": content_identity(schema, body)}


def decode_payload(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Verify wire identity and return normalized JSON for offline consumption."""
    schema = f"paired-{kind.replace('_', '-')}/v1"
    if _producer_type(kind) is None or payload.get("schema") != schema:
        raise ValueError("unsupported replay payload codec")
    body = payload.get("body")
    if not isinstance(body, dict):
        raise ValueError("replay payload body must be an object")
    json.dumps(body, allow_nan=False)
    if payload.get("digest") != content_identity(schema, body):
        raise ValueError("replay payload digest mismatch")
    return body
