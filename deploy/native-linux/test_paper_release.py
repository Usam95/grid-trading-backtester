"""Offline release construction and integrity checks using a tiny fixture."""

import hashlib
import json
import sys
import tarfile
import types
import zipfile

import pytest

import paper_release as release


def fixture_repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    deploy = repo / "deploy/native-linux"
    deploy.mkdir(parents=True)
    for name in (*release._SCRIPTS, "paper_sources.py"):
        (deploy / name).write_text("# fixture " + name, encoding="utf-8")
    source = repo / "gridlab/src/gridlab/example.py"
    source.parent.mkdir(parents=True)
    source.write_text("value = 1\n", encoding="utf-8")
    wheel = tmp_path / release._WHEEL
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("websockets/__init__.py", "version = 'fixture'\n")
    raw = wheel.read_bytes()
    (repo / "uv.lock").write_text(
        '[[package]]\nname = "websockets"\n'
        f'wheels = [{{ url = "https://example/{release._WHEEL}", '
        f'hash = "sha256:{hashlib.sha256(raw).hexdigest()}", size = {len(raw)} }}]\n',
        encoding="utf-8",
    )
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"schema": "paper-operators/v1", "runs": {
        "pilot01": {"account_uids": [1000], "grid_uids": {"BTCUSDT": [1001]}}
    }}), encoding="utf-8")
    helper = types.ModuleType("paper_sources")

    def stage(_, dest):
        path = dest / "gridlab/example.py"
        path.parent.mkdir()
        path.write_bytes(source.read_bytes())
        return ("gridlab/example.py",)

    helper.stage_sources = stage
    monkeypatch.setitem(sys.modules, "paper_sources", helper)

    def git(_, *args):
        if args == ("rev-parse", "HEAD"):
            return ("a" * 40).encode()
        if args[0] == "show":
            return (repo / args[1].split(":", 1)[1]).read_bytes().replace(b"\r\n", b"\n")
        raise AssertionError(args)

    monkeypatch.setattr(release, "_git", git)
    return repo, wheel, policy


def test_offline_build_is_deterministic_and_verifies_members(tmp_path, monkeypatch):
    repo, wheel, policy = fixture_repo(tmp_path, monkeypatch)
    first, second = tmp_path / "first.tar", tmp_path / "second.tar"
    digest = release.build(repo, wheel, policy, first)
    assert release.build(repo, wheel, policy, second) == digest
    root = tmp_path / "release"
    root.mkdir()
    with tarfile.open(first) as archive:
        for member in archive:
            path = root / member.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.extractfile(member).read())
    identities = release.verify_release(root)
    assert all(value.startswith("sha256:") for value in identities.values())
    (root / "unexpected.py").write_text("pass", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected"):
        release.verify_release(root)
    (root / "unexpected.py").unlink()
    (root / "gridlab/example.py").write_text("value = 2", encoding="utf-8")
    with pytest.raises(ValueError, match="mismatch"):
        release.verify_release(root)


def test_rejects_bad_wheel_policy_and_archive_digest(tmp_path, monkeypatch):
    repo, wheel, policy = fixture_repo(tmp_path, monkeypatch)
    wheel.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="wheel"):
        release.build(repo, wheel, policy, tmp_path / "bad.tar")
    with pytest.raises(ValueError, match="digest"):
        release.install(wheel, "0" * 64, tmp_path / "install", "python3.12")
    assert not (tmp_path / "install").exists()
    with pytest.raises(ValueError):
        release._policy(b'{"schema":"paper-operators/v1","runs":{"pilot":{"account_uids":[0],"grid_uids":{"BTCUSDT":[1]}}}}')


@pytest.mark.parametrize("name", ["../escape", "/absolute", "a/../b", "a\\b", "C:/x"])
def test_archive_names_reject_traversal(name):
    with pytest.raises(ValueError):
        release._name(name)
