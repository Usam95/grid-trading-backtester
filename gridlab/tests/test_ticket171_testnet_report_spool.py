from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import gridlab.runtime.testnet_report_spool as spool_module
from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_report_spool import (
    TestnetReportReader,
    TestnetReportSpool,
)


def _payload(sequence: int) -> dict[str, object]:
    return {
        "schema_version": "testnet-offline-checkpoint/v1",
        "account_id": "testnet-logical-account",
        "account_scope_id": "scope-123",
        "generation_id": "generation-1",
        "source_checkpoint_id": f"checkpoint-{sequence}",
        "source_positions": {"settlement": sequence},
        "cutoff": "2026-01-01T10:00:00Z",
        "source_times": {"received": "2026-01-01T10:00:02Z"},
        "source_revision": "abc123",
        "balances": {"USDT": "12.3400", "ETH": "0.015"},
    }


def test_spool_publishes_manifest_last_and_reader_rebuilds_incrementally(tmp_path: Path) -> None:
    spool_path = tmp_path / "spool"
    reader_path = tmp_path / "reader"
    spool = TestnetReportSpool(spool_path, max_payload_bytes=4096, max_batches=4)
    reader = TestnetReportReader(
        spool_path,
        reader_path,
        account_id="testnet-logical-account",
        account_scope_id="scope-123",
        max_batches_per_scan=1,
    )

    first = spool.publish(
        _payload(1),
        published_at=DomainTime(datetime(2026, 1, 1, 10, 0, 5, tzinfo=timezone.utc)),
    )
    assert first.sequence == 1
    assert first.payload_path.exists()
    assert first.manifest_path.exists()
    assert first.manifest["predecessor_manifest_id"] is None
    assert first.manifest["payload_size_bytes"] == first.payload_path.stat().st_size

    # An identical retry is idempotent and cannot fork the publication chain.
    assert spool.publish(_payload(1)) == first
    second = spool.publish(
        _payload(2),
        published_at=DomainTime(datetime(2026, 1, 1, 10, 0, 10, tzinfo=timezone.utc)),
    )
    assert second.sequence == 2
    assert second.manifest["predecessor_manifest_id"] == first.manifest["manifest_id"]

    observed_at = DomainTime(datetime(2026, 1, 1, 10, 1, 5, tzinfo=timezone.utc))
    scan1 = reader.scan(observed_at=observed_at)
    assert scan1.accepted == (_payload(1),)
    assert scan1.sequence == 1
    assert scan1.status == "MORE_AVAILABLE"
    assert scan1.last_good_age_microseconds == 65_000_000
    assert scan1.publication_lag_microseconds == 5_000_000
    scan2 = reader.scan(observed_at=observed_at)
    assert scan2.accepted == (_payload(2),)
    assert scan2.sequence == 2
    assert scan2.last_good_age_microseconds == 65_000_000
    assert scan2.publication_lag_microseconds == 10_000_000
    assert reader.scan(observed_at=observed_at).accepted == ()

    restarted = TestnetReportReader(
        spool_path,
        reader_path,
        account_id="testnet-logical-account",
        account_scope_id="scope-123",
        max_batches_per_scan=1,
    ).scan(observed_at=observed_at)
    assert restarted.accepted == ()
    assert restarted.sequence == 2
    assert restarted.last_good_age_microseconds == 65_000_000

    # Reader-state v1 predates the optional published_at field and remains readable.
    reader_state_path = reader_path / "reader-state.json"
    prior_state = json.loads(reader_state_path.read_text(encoding="utf-8"))
    prior_state.pop("published_at")
    reader_state_path.write_text(json.dumps(prior_state), encoding="utf-8")
    old_state = TestnetReportReader(
        spool_path,
        reader_path,
        account_id="testnet-logical-account",
        account_scope_id="scope-123",
    ).scan(observed_at=observed_at)
    assert old_state.accepted == ()
    assert old_state.sequence == 2
    assert old_state.last_good_age_microseconds == 65_000_000
    assert old_state.publication_lag_microseconds is None

    rebuilt = TestnetReportReader(
        spool_path,
        tmp_path / "fresh-reader",
        account_id="testnet-logical-account",
        account_scope_id="scope-123",
        max_batches_per_scan=4,
    ).scan()
    assert rebuilt.accepted == (_payload(1), _payload(2))
    assert rebuilt.last_good_payload == _payload(2)


@pytest.mark.parametrize("failure", ["corrupt", "gap", "partial", "old_schema"])
def test_reader_preserves_last_good_checkpoint_on_invalid_next_batch(
    tmp_path: Path, failure: str
) -> None:
    spool_path = tmp_path / "spool"
    spool = TestnetReportSpool(spool_path, max_payload_bytes=4096, max_batches=4)
    spool.publish(_payload(1))
    reader = TestnetReportReader(
        spool_path,
        tmp_path / "reader",
        account_id="testnet-logical-account",
        account_scope_id="scope-123",
        max_batches_per_scan=1,
    )
    assert reader.scan().sequence == 1
    second = spool.publish(_payload(2))
    if failure == "gap":
        spool.publish(_payload(3))
        second.manifest_path.unlink()
        second.payload_path.unlink()

    if failure == "corrupt":
        second.payload_path.write_bytes(b'{"broken":')
    elif failure == "partial":
        second.manifest_path.unlink()
    elif failure == "old_schema":
        manifest = json.loads(second.manifest_path.read_text(encoding="utf-8"))
        payload = _payload(2)
        payload["schema_version"] = "testnet-offline-checkpoint/v0"
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        second.payload_path.write_bytes(encoded)
        manifest["payload_size_bytes"] = len(encoded)
        manifest["payload_sha256"] = "sha256:" + hashlib.sha256(encoded).hexdigest()
        manifest.pop("manifest_id")
        manifest["manifest_id"] = "sha256:" + hashlib.sha256(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        second.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    before = reader.state_path.read_bytes()
    result = reader.scan()
    assert result.accepted == ()
    assert result.sequence == 1
    assert result.status == "BLOCKED"
    if failure == "gap":
        assert result.missing_sequence_range == (2, 2)
    else:
        assert result.missing_sequence_range is None
    assert reader.state_path.read_bytes() == before
    assert reader.last_good_payload() == _payload(1)


def test_spool_refuses_oversized_payload_and_bounded_backlog(tmp_path: Path) -> None:
    spool = TestnetReportSpool(tmp_path / "spool", max_payload_bytes=512, max_batches=1)
    with pytest.raises(ValueError, match="payload exceeds"):
        spool.publish({**_payload(1), "extra": "x" * 1024})
    spool.publish(_payload(1))
    with pytest.raises(ValueError, match="spool capacity"):
        spool.publish(_payload(2))


def test_spool_rejects_conflicting_replay_of_source_checkpoint_identity(tmp_path: Path) -> None:
    spool = TestnetReportSpool(tmp_path / "spool", max_payload_bytes=4096, max_batches=4)
    spool.publish(_payload(1))
    conflicting = _payload(2)
    conflicting["source_checkpoint_id"] = "checkpoint-1"
    with pytest.raises(ValueError, match="already published"):
        spool.publish(conflicting)


def test_reader_pins_account_and_scope_before_advancing(tmp_path: Path) -> None:
    spool_path = tmp_path / "spool"
    spool = TestnetReportSpool(spool_path, max_payload_bytes=4096, max_batches=4)
    spool.publish(_payload(1))
    reader = TestnetReportReader(
        spool_path,
        tmp_path / "reader",
        account_id="another-logical-account",
        account_scope_id="scope-123",
    )

    result = reader.scan()
    assert result.accepted == ()
    assert result.sequence == 0
    assert result.status == "BLOCKED"
    assert reader.last_good_payload() is None


def test_spool_resumes_sealed_payload_when_manifest_publication_was_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool_path = tmp_path / "spool"
    spool = TestnetReportSpool(spool_path, max_payload_bytes=4096, max_batches=4)
    atomic_write = spool_module._atomic_write

    def interrupt_manifest(path: Path, data: bytes) -> None:
        if path.name.endswith(".manifest.json"):
            raise OSError("simulated local publication interruption")
        atomic_write(path, data)

    monkeypatch.setattr(spool_module, "_atomic_write", interrupt_manifest)
    with pytest.raises(OSError, match="interruption"):
        spool.publish(_payload(1))
    assert (spool_path / "00000000000000000001.payload.json").exists()
    assert not (spool_path / "00000000000000000001.manifest.json").exists()

    monkeypatch.setattr(spool_module, "_atomic_write", atomic_write)
    resumed = TestnetReportSpool(
        spool_path,
        max_payload_bytes=4096,
        max_batches=4,
    ).publish(_payload(1))
    assert resumed.sequence == 1
    assert resumed.manifest_path.exists()
