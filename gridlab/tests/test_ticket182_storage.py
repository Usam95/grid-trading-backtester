from datetime import timedelta, timezone
import json
import os
from pathlib import Path

import pytest

from gridlab.runtime import replay_storage as storage


def make_bundle(path: Path, *, payload=b"events"):
    path.mkdir(parents=True)
    (path / "bundle.json").write_text(json.dumps({
        "schema": "fixture-replay/v1", "dependencies": [], "records": 1,
    }, sort_keys=True), encoding="utf-8")
    (path / "segments").mkdir()
    (path / "segments" / "0001.gz").write_bytes(payload)


def validator(path):
    manifest = json.loads((path / "bundle.json").read_bytes())
    return manifest["schema"] == "fixture-replay/v1" and (path / "segments/0001.gz").is_file()


def test_publish_download_are_verified_private_and_idempotent(tmp_path):
    source, store, download = tmp_path / "source", tmp_path / "store", tmp_path / "download"
    make_bundle(source)
    identity = storage.publish(source, store, budget_bytes=1_000_000, validate=validator)
    assert identity.startswith("sha256:")
    assert storage.publish(source, store, budget_bytes=1_000_000, validate=validator) == identity
    result = storage.download(store, identity, download, budget_bytes=1_000_000, validate=validator)
    assert result == download
    assert sorted(p.relative_to(download).as_posix() for p in download.rglob("*") if p.is_file()) == [
        "bundle.json", "segments/0001.gz"
    ]
    assert (download / "bundle.json").read_bytes() == (source / "bundle.json").read_bytes()
    assert storage.download(store, identity, download, budget_bytes=1_000_000, validate=validator) == download
    if os.name != "nt":
        assert store.stat().st_mode & 0o077 == 0
        assert (store / "catalogue.sqlite3").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("retained", [0, 7])
def test_resume_charges_only_unwritten_bytes(tmp_path, retained):
    source = tmp_path / "source"
    target = tmp_path / "target"
    data = b"partial file"
    source.write_bytes(data)
    target.with_suffix(".partial").write_bytes(data[:retained])
    expected = {"size": len(data), "sha256": storage._sha(data)}
    remaining = len(data) - retained
    assert storage._copy_resume(source, target, expected, remaining) == remaining
    assert target.read_bytes() == data


def test_resume_partial_publication_and_reject_tamper_or_validator_failure(tmp_path):
    source, store = tmp_path / "source", tmp_path / "store"
    make_bundle(source, payload=os.urandom(200_000))
    files, _ = storage._inventory(source, budget=1_000_000)
    identity = storage._identity(files)
    staged = store / ".staging" / identity[7:] / "segments" / "0001.gz.partial"
    store.mkdir(mode=0o700)
    staged.parent.mkdir(parents=True, mode=0o700)
    staged.parent.parent.chmod(0o700)
    staged.write_bytes((source / "segments/0001.gz").read_bytes()[:777])
    assert storage.publish(source, store, budget_bytes=1_000_000, validate=validator) == identity
    published = store / "bundles" / identity[7:]
    (published / "segments/0001.gz").chmod(0o600)
    (published / "segments/0001.gz").write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        storage.download(store, identity, tmp_path / "bad", budget_bytes=1_000_000, validate=validator)
    with pytest.raises(ValueError, match="validator"):
        storage.publish(source, tmp_path / "reject", budget_bytes=1_000_000, validate=lambda _: False)


def test_budget_paths_and_source_immutability(tmp_path):
    source, store = tmp_path / "source", tmp_path / "store"
    make_bundle(source, payload=b"x" * 10000)
    original = (source / "bundle.json").read_bytes()
    with pytest.raises(ValueError, match="budget"):
        storage.publish(source, store, budget_bytes=1024, validate=validator)
    assert (source / "bundle.json").read_bytes() == original
    assert storage.publish(source, store, budget_bytes=1_000_000, validate=validator)
    linked = tmp_path / "linked"
    make_bundle(linked)
    try:
        (linked / "escape").symlink_to(source, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable on this host")
    with pytest.raises(ValueError, match="symlink"):
        storage.publish(linked, tmp_path / "linked-store", budget_bytes=1_000_000, validate=validator)


def test_expiry_waits_for_retention_shared_dependencies_and_holds(tmp_path, monkeypatch):
    real_datetime = storage.datetime

    class ControlledDateTime(real_datetime):
        current = real_datetime.now(timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current

    monkeypatch.setattr(storage, "datetime", ControlledDateTime)
    store = tmp_path / "store"
    first = tmp_path / "first"
    make_bundle(first)
    published = ControlledDateTime.now(timezone.utc)
    identity = storage.publish(first, store, budget_bytes=1_000_000, validate=validator)
    ControlledDateTime.current = published + timedelta(days=20)
    second = tmp_path / "second"
    make_bundle(second)
    metadata = json.loads((second / "bundle.json").read_bytes())
    metadata["dependencies"] = [identity]
    (second / "bundle.json").write_text(json.dumps(metadata, sort_keys=True), encoding="utf-8")
    second_id = storage.publish(second, store, budget_bytes=1_000_000, validate=validator)
    assert not storage.expiry_eligible(store, identity, at=published + timedelta(days=31))
    assert storage.expiry_eligible(store, identity, at=published + timedelta(days=51))
    assert not storage.expiry_eligible(store, second_id, at=published + timedelta(days=61), holds=(second_id,))


def test_expired_held_bundle_still_protects_shared_dependency(tmp_path, monkeypatch):
    real_datetime = storage.datetime

    class ControlledDateTime(real_datetime):
        current = real_datetime.now(timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current

    monkeypatch.setattr(storage, "datetime", ControlledDateTime)
    store = tmp_path / "store"
    base = tmp_path / "base"
    make_bundle(base)
    base_id = storage.publish(base, store, budget_bytes=1_000_000, validate=validator)
    ControlledDateTime.current += timedelta(days=20)
    held = tmp_path / "held"
    make_bundle(held)
    manifest = json.loads((held / "bundle.json").read_bytes())
    manifest["dependencies"] = [base_id]
    manifest["holds"] = ["sha256:" + "a" * 64]
    (held / "bundle.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    storage.publish(held, store, budget_bytes=1_000_000, validate=validator)
    at = ControlledDateTime.current + timedelta(days=61)
    assert not storage.expiry_eligible(store, base_id, at=at)
