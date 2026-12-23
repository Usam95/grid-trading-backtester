"""Bounded replay evidence for the actual prepared Paper campaign."""

import hashlib
import json
from collections import Counter
from itertools import zip_longest
from pathlib import Path

from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.runtime.hourly_capture import HourlyCapture, verified_lines
from gridlab.runtime.paired_replay_codec import decode_payload, encode_payload
from gridlab.runtime.paper_campaign_history import PreparedPaperCampaign

MAX_OPENING_BYTES = 8 * 1024 * 1024
SCHEMA = "paper-opening-capture/v1"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _records(prepared):
    if type(prepared) is not PreparedPaperCampaign:
        raise TypeError("prepared Paper campaign required")
    preview = prepared.preview
    if len(preview.plans) not in (1, 2, 5) or not (
        len(preview.plans) == len(preview.warmups) == len(prepared.histories)
        == len(preview.preflight.grids)
    ):
        raise ValueError("invalid Paper opening grid count")
    clock = prepared.clock
    if len(clock.sample_identities) < 2:
        raise ValueError("missing Paper clock calibration identities")
    samples = None
    if prepared.clock_samples:
        if len(prepared.clock_samples) != 3:
            raise ValueError("Paper clock capture requires all three samples")
        admitted = Counter(clock.sample_identities)
        samples = []
        for sample in prepared.clock_samples:
            if _sha(sample.raw_payload) != sample.payload_sha256:
                raise ValueError("Paper clock sample checksum mismatch")
            selected = admitted[sample.identity] > 0
            if selected:
                admitted[sample.identity] -= 1
            samples.append({
                "identity": sample.identity, "admitted_for_calibration": selected,
                "evidence": encode_payload("server_clock", sample),
            })
        if any(admitted.values()):
            raise ValueError("Paper clock sample identity mismatch")
    yield {
        "kind": "opening", "schema": SCHEMA, "campaign": preview.campaign,
        "preview_digest": preview.digest, "decision_time": identity_payload(preview.decision_time),
        "duration_ms": preview.duration_ms, "budgets": identity_payload(preview.budgets),
        "clock": {"server_time": identity_payload(clock.server_time), "midpoint": clock.midpoint,
                  **identity_payload(clock.report())},
        "uncertainty_us": identity_payload(clock.uncertainty),
        "offset_us": identity_payload(clock.offset),
        "clock_samples": samples,
    }
    for history, warmup, plan, grid in zip(
        prepared.histories, preview.warmups, preview.plans, preview.preflight.grids, strict=True
    ):
        if not (history.symbol == warmup.symbol == plan.symbol == grid.symbol
                and history.candles == warmup.candles):
            raise ValueError("Paper opening symbol or candle binding mismatch")
        if _sha(history.response_payload.encode()) != history.response_payload_sha256:
            raise ValueError("Paper candle response checksum mismatch")
        if len(history.row_payloads) != len(history.row_payload_sha256) or any(
            _sha(row.encode()) != digest
            for row, digest in zip(history.row_payloads, history.row_payload_sha256, strict=True)
        ):
            raise ValueError("Paper candle row checksum mismatch")
        expected_source = content_identity("engineering-paper-rest-kline-history/v1", {
            "endpoint": history.endpoint, "symbol": history.symbol, "interval": history.interval,
            "response_payload_sha256": history.response_payload_sha256,
            "server_time_evidence_identity": history.server_time_evidence.identity,
            "selected_sequences": tuple(c.source_sequence for c in history.candles),
        })
        expected_generation = content_identity("engineering-paper-campaign-generation/v1", {
            "campaign": preview.campaign, "symbol": history.symbol, "history": expected_source,
        })
        if (history.source_identity != expected_source
                or warmup.generation_identity != expected_generation
                or plan.generation_identity != expected_generation):
            raise ValueError("Paper opening generation binding mismatch")
        for evidence in (history.server_time_evidence, grid.exchange_info):
            if _sha(evidence.raw_payload) != evidence.payload_sha256:
                raise ValueError("Paper opening public evidence checksum mismatch")
        yield {
            "kind": "grid", "schema": SCHEMA, "symbol": history.symbol, "grid_id": grid.grid_id,
            "allocation": identity_payload(grid.allocation), "generation": expected_generation,
            "epoch_id": plan.activation.epoch.epoch_id,
            "configuration_id": plan.configuration.configuration_id,
            "execution_policy_id": plan.execution_policy.identity,
            "plan": identity_payload(plan),
            "history": {
                "source_identity": history.source_identity, "endpoint": history.endpoint,
                "interval": history.interval,
                "request_started_at": identity_payload(history.request_started_at),
                "response_received_at": identity_payload(history.response_received_at),
                "request_duration_seconds": history.request_duration_seconds,
                "response_payload": history.response_payload,
                "response_payload_sha256": history.response_payload_sha256,
                "row_payloads": history.row_payloads, "row_payload_sha256": history.row_payload_sha256,
                "candles": identity_payload(history.candles),
                "server_time": encode_payload("server_clock", history.server_time_evidence),
            },
            "venue_rules": encode_payload("venue_rules", grid.exchange_info),
        }


def _lines(prepared):
    total = 0
    for position, record in enumerate(_records(prepared), 1):
        body = {"position": position, "record": record}
        line = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        total += len(line)
        if total > MAX_OPENING_BYTES:
            raise ValueError("Paper opening capture exceeds byte budget")
        yield line


def write_opening_capture(path: Path, prepared: PreparedPaperCampaign) -> dict:
    """Write a new immutable capture directory from prepared public inputs."""
    lines = tuple(_lines(prepared))
    with HourlyCapture(path, max_part_bytes=MAX_OPENING_BYTES) as capture:
        for line in lines:
            capture.write(line, at=prepared.preview.decision_time.value)
    return verify_opening_capture(path, prepared)


def verify_opening_capture(path: Path, prepared: PreparedPaperCampaign) -> dict:
    """Verify every sealed byte against the actual prepared inputs."""
    expected = tuple(_lines(prepared))
    manifest_path = path / "segments.json"
    if path.is_symlink() or manifest_path.is_symlink():
        raise ValueError("Paper opening capture links are unsupported")
    with manifest_path.open("rb") as file:
        manifest_bytes = file.read(65537)
    if len(manifest_bytes) > 65536:
        raise ValueError("Paper opening manifest exceeds byte budget")
    manifest = json.loads(manifest_bytes)
    parts = manifest.get("parts")
    if not isinstance(parts, list) or not 1 <= len(parts) <= len(expected):
        raise ValueError("invalid Paper opening part inventory")
    if any(type(p.get("raw_bytes")) is not int or not 1 <= p["raw_bytes"] <= MAX_OPENING_BYTES
           for p in parts) or sum(p["raw_bytes"] for p in parts) > MAX_OPENING_BYTES:
        raise ValueError("Paper opening capture exceeds byte budget")
    digest = hashlib.sha256()
    for actual, wanted in zip_longest(verified_lines(path), expected):
        if actual != wanted or actual is None:
            raise ValueError("Paper opening capture differs from prepared inputs")
        digest.update(actual)
        record = json.loads(actual)["record"]
        if record["kind"] == "opening":
            for sample in record["clock_samples"] or ():
                decode_payload("server_clock", sample["evidence"])
        if record["kind"] == "grid":
            decode_payload("server_clock", record["history"]["server_time"])
            decode_payload("venue_rules", record["venue_rules"])
    return {"schema": SCHEMA, "preview_digest": prepared.preview.digest,
            "records": len(expected), "sha256": digest.hexdigest()}
