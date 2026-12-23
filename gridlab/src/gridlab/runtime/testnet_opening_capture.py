"""Bounded, credential-free evidence of a prepared Testnet campaign opening.

Only public REST responses and public market events are retained verbatim.
Account evidence is represented by the canonical checkpoint and its identity.
This capture grants no placement authority.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from pathlib import Path

from gridlab.accounting.allocation import AllocationProjection
from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.canonical.safety import ClockEvidence
from gridlab.runtime.binance_public import BinancePublicMarketEvent
from gridlab.runtime.hourly_capture import HourlyCapture, verified_lines
from gridlab.runtime.paired_replay_codec import decode_payload, encode_payload
from gridlab.runtime.testnet_campaign_runner import TestnetInitialCampaignPlan
from gridlab.runtime.testnet_campaign_settlement import TestnetCampaignCheckpoint
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignProposalInputs
from gridlab.runtime.testnet_private_api import TestnetRestEvidence
from gridlab.runtime.testnet_profiles import TestnetAccountManifest
from gridlab.runtime.testnet_rules import testnet_exchange_info_source, venue_rules_from_exchange_info

SCHEMA = "testnet-opening-capture/v1"
MAX_OPENING_BYTES = 8 * 1024 * 1024
MAX_BARS_PER_GRID = 2000
_SECRET_KEYS = {"apikey", "apisecret", "secret", "signature", "authorization", "listenkey", "password", "token"}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _public_json(value: object) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or "".join(c for c in key.lower() if c.isalnum()) in _SECRET_KEYS:
                raise ValueError("sensitive field in public opening evidence")
            _public_json(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _public_json(item)


def _rest(receipt: TestnetRestEvidence, path: str) -> dict:
    if (type(receipt) is not TestnetRestEvidence or receipt.method != "GET"
            or receipt.path != path or receipt.status_code != 200):
        raise ValueError("successful public Testnet response required")
    if len(receipt.raw_payload.encode()) > MAX_OPENING_BYTES:
        raise ValueError("public response exceeds opening budget")
    if json.loads(receipt.raw_payload) != receipt.body:
        raise ValueError("public response body differs from raw evidence")
    _public_json(receipt.body)
    return {"method": receipt.method, "path": receipt.path, "status": receipt.status_code,
            "received_at": identity_payload(receipt.received_at), "raw_payload": receipt.raw_payload,
            "sha256": _sha(receipt.raw_payload.encode())}


def _records(*, plan, manifest, markets, allocations, checkpoint, clock_evidence,
             rule_sources, public_bars, clock_samples):
    if (type(plan) is not TestnetInitialCampaignPlan or type(manifest) is not TestnetAccountManifest
            or type(checkpoint) is not TestnetCampaignCheckpoint or type(clock_evidence) is not ClockEvidence):
        raise TypeError("typed Testnet opening inputs required")
    preview = plan.preview_set
    grids = {grid.grid_id: grid for grid in preview.grids}
    proposals = {proposal.grid_id: proposal for proposal in plan.proposals}
    profiles = {profile.grid_id: profile for profile in manifest.grids}
    symbols = {profile.symbol for profile in manifest.grids}
    if (not 1 <= len(grids) <= 5 or len(grids) != len(preview.grids)
            or len(proposals) != len(plan.proposals) or set(grids) != set(proposals)
            or set(grids) != set(profiles) or set(markets) != set(grids)
            or set(allocations) != set(grids) or set(rule_sources) != symbols
            or set(public_bars) != symbols):
        raise ValueError("opening evidence must cover each pinned grid exactly once")
    if (preview.manifest_id != manifest.manifest_id or preview.account_scope_id != checkpoint.account_scope_id
            or preview.account_generation_id != checkpoint.generation_id or not checkpoint.ready_for_admission):
        raise ValueError("Testnet opening checkpoint or manifest mismatch")
    expected_preview = content_identity("testnet-campaign-preview-set/v1", {
        "campaign_id": preview.campaign_id, "account_scope_id": preview.account_scope_id,
        "account_generation_id": preview.account_generation_id, "manifest_id": manifest.manifest_id,
        "grids": tuple({"grid_id": grid.grid_id, "symbol": grid.symbol, "run_id": grid.run_id,
                        "allocation_id": grid.allocation_id, "effective_profile_id": grid.effective_profile_id,
                        "preview_digest": grid.preview.preview_digest} for grid in preview.grids),
    })
    if preview.preview_set_digest != expected_preview:
        raise ValueError("Testnet opening preview digest mismatch")
    samples = tuple(clock_samples)
    if not 1 <= len(samples) <= 3:
        raise ValueError("one to three observed public clock samples required")
    clocks = []
    for sent_at, receipt in samples:
        source = _rest(receipt, "/api/v3/time")
        if (not isinstance(receipt.body, dict) or set(receipt.body) != {"serverTime"}
                or type(receipt.body["serverTime"]) is not int or receipt.body["serverTime"] <= 0
                or sent_at.value > receipt.received_at.value):
            raise ValueError("invalid public clock sample")
        clocks.append({"sent_at": identity_payload(sent_at), "response": source})
    sent_at, receipt = samples[-1]
    venue_time = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=receipt.body["serverTime"])
    if (clock_evidence.request_sent_at != sent_at or clock_evidence.response_received_at != receipt.received_at
            or clock_evidence.venue_time.value != venue_time):
        raise ValueError("Testnet opening clock evidence does not match the observed sample")
    yield {"kind": "opening", "schema": SCHEMA, "campaign_id": preview.campaign_id,
           "account_scope_id": preview.account_scope_id, "generation_id": preview.account_generation_id,
           "manifest_id": manifest.manifest_id, "preview_set_digest": preview.preview_set_digest,
           "checkpoint_id": checkpoint.checkpoint_id, "checkpoint": identity_payload(checkpoint),
           "clock_evidence": identity_payload(clock_evidence), "clock_samples": clocks}
    fingerprints = dict(checkpoint.allocation_fingerprints)
    for grid_id in sorted(grids):
        grid, proposal, profile = grids[grid_id], proposals[grid_id], profiles[grid_id]
        market, allocation = markets[grid_id], allocations[grid_id]
        if type(market) is not TestnetCampaignProposalInputs or type(allocation) is not AllocationProjection:
            raise TypeError("typed Testnet market and allocation required")
        window = market.candles
        if (window is None or market.refusal_reason is not None or market.best_bid_offer is None
                or not grid.symbol == proposal.symbol == profile.symbol == window.symbol == market.rules.symbol
                or market.best_bid_offer.symbol != grid.symbol
                or not grid.run_id == proposal.run_id == allocation.run_id
                or not grid.allocation_id == proposal.allocation_id == allocation.allocation_id
                or grid.effective_profile_id != profile.effective_profile_id
                or proposal.effective_profile_id != profile.effective_profile_id
                or proposal.epoch.epoch_id != grid.preview.epoch_id
                or grid.preview.generation_id != preview.account_generation_id
                or grid.preview.symbol != grid.symbol or grid.preview.run_id != grid.run_id
                or grid.preview.allocation_id != grid.allocation_id
                or grid.preview.configuration_id != proposal.strategy_configuration.configuration_id
                or grid.preview.venue_rules_id != market.rules.evidence.evidence_id
                or proposal.epoch.venue_rules != market.rules.evidence
                or fingerprints.get(grid_id) != allocation.fingerprint):
            raise ValueError("Testnet opening grid binding mismatch")
        receipt = rule_sources[grid.symbol]
        rules = _rest(receipt, "/api/v3/exchangeInfo")
        actual_rules = venue_rules_from_exchange_info(receipt.body, symbol=grid.symbol,
            source=testnet_exchange_info_source(grid.symbol), observed_at=receipt.received_at)
        if actual_rules != market.rules.evidence:
            raise ValueError("Testnet opening rule evidence mismatch")
        bars = tuple(public_bars[grid.symbol])
        if not 1 <= len(bars) <= MAX_BARS_PER_GRID or len(bars) != len(window.candles):
            raise ValueError("invalid Testnet opening candle inventory")
        for event, candle in zip(bars, window.candles, strict=True):
            if (type(event) is not BinancePublicMarketEvent or event.symbol != grid.symbol
                    or event.generation_identity != window.generation_identity or event.closed_kline is None
                    or event.closed_kline.candle_bar != candle
                    or _sha(event.source_payload.encode()) != event.source_payload_sha256):
                raise ValueError("Testnet opening candle evidence mismatch")
            _public_json(json.loads(event.source_payload))
        # Exact order terms are safe to retain without the wire parameter collection.
        terms = []
        for term in grid.preview.order_intents:
            payload = term.to_payload()
            payload.pop("wire_parameters")
            terms.append(payload)
        yield {"kind": "grid", "schema": SCHEMA, "grid_id": grid_id, "symbol": grid.symbol,
               "run_id": grid.run_id, "allocation_id": grid.allocation_id,
               "effective_profile_id": grid.effective_profile_id,
               "allocation": identity_payload(allocation), "proposal": {
                   "epoch": identity_payload(proposal.epoch), "cause": identity_payload(proposal.cause),
                   "decision": identity_payload(proposal.decision),
                   "configuration": identity_payload(proposal.strategy_configuration),
                   "local_max_open_buy_notional": identity_payload(proposal.local_max_open_buy_notional)},
               "preview_digest": grid.preview.preview_digest, "preview": {
                   **{key: value for key, value in grid.preview.to_payload().items() if key != "order_intents"},
                   "order_intents": terms},
               "rules": rules, "venue_rules": identity_payload(market.rules.evidence),
               "venue_rules_identity": content_identity("venue-rules/v1", market.rules.evidence),
               "window": {"generation_identity": window.generation_identity, "interval": window.interval,
                          "received_at": identity_payload(window.received_at)},
               "best_bid_offer": identity_payload(market.best_bid_offer)}
        for event in bars:
            yield {"kind": "candle", "schema": SCHEMA, "grid_id": grid_id,
                   "event": encode_payload("public_market", event)}


def _lines(**inputs):
    total = 0
    for position, record in enumerate(_records(**inputs), 1):
        line = json.dumps({"position": position, "record": record}, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode() + b"\n"
        total += len(line)
        if total > MAX_OPENING_BYTES:
            raise ValueError("Testnet opening capture exceeds byte budget")
        yield line


def write_testnet_opening_capture(path: Path, **inputs) -> dict:
    """Seal a new capture from the exact inputs used for the campaign preview."""
    lines = tuple(_lines(**inputs))
    at = inputs["checkpoint"].cutoff.value
    with HourlyCapture(path, max_part_bytes=MAX_OPENING_BYTES) as capture:
        for line in lines:
            capture.write(line, at=at)
    return verify_testnet_opening_capture(path, **inputs)


def verify_testnet_opening_capture(path: Path, **inputs) -> dict:
    """Verify sealed bytes against the original typed opening inputs."""
    expected = tuple(_lines(**inputs))
    manifest_path = path / "segments.json"
    if path.is_symlink() or manifest_path.is_symlink():
        raise ValueError("Testnet opening capture links are unsupported")
    with manifest_path.open("rb") as file:
        raw = file.read(65537)
    if len(raw) > 65536:
        raise ValueError("Testnet opening manifest exceeds byte budget")
    parts = json.loads(raw).get("parts")
    if (not isinstance(parts, list) or not 1 <= len(parts) <= len(expected)
            or any(not isinstance(p, dict) or type(p.get("raw_bytes")) is not int
                   or not 1 <= p["raw_bytes"] <= MAX_OPENING_BYTES for p in parts)
            or sum(p["raw_bytes"] for p in parts) > MAX_OPENING_BYTES):
        raise ValueError("invalid Testnet opening part inventory")
    digest = hashlib.sha256()
    for actual, wanted in zip_longest(verified_lines(path), expected):
        if actual != wanted or actual is None:
            raise ValueError("Testnet opening capture differs from prepared inputs")
        digest.update(actual)
        record = json.loads(actual)["record"]
        if record["kind"] == "candle":
            decode_payload("public_market", record["event"])
        elif record["kind"] == "grid":
            if content_identity("venue-rules/v1", record["venue_rules"]) != record["venue_rules_identity"]:
                raise ValueError("Testnet opening venue rules identity mismatch")
    return {"schema": SCHEMA, "preview_set_digest": inputs["plan"].preview_set.preview_set_digest,
            "checkpoint_id": inputs["checkpoint"].checkpoint_id, "records": len(expected),
            "sha256": digest.hexdigest()}
