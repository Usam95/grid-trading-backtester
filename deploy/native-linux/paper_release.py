"""Build and install an offline, content-bound Engineering Paper release."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile

_LIMIT = 128 * 1024 * 1024
_MANIFEST = "release-manifest.json"
_SHA = re.compile(r"[0-9a-f]{64}")
_TARGET = "linux-x86_64-cpython-3.12"
_WHEEL = "websockets-16.1.1-py3-none-any.whl"
_SCRIPTS = ("paper_service.py", "paper_cli.py", "paper_release.py", "gridlab-paper.service")


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode()


def _identity(value) -> str:
    return "sha256:" + _hash(_canonical(value))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def _name(name: str) -> str:
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or path.as_posix() != name
            or any(p in (".", "..", ".git") for p in path.parts)
            or any(c in name for c in "\\:\x00")):
        raise ValueError("unsafe release path")
    return name


def _read(path: Path) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("release input must be a regular file")
    with path.open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError("release input exceeds limit")
    return data


def _policy(raw: bytes) -> None:
    doc = _json(raw)
    if not isinstance(doc, dict) or set(doc) != {"schema", "runs"} or doc["schema"] != "paper-operators/v1":
        raise ValueError("invalid Paper policy")
    if not isinstance(doc["runs"], dict) or not doc["runs"]:
        raise ValueError("empty Paper policy")
    for run, entry in doc["runs"].items():
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", run) or not isinstance(entry, dict) or set(entry) != {"account_uids", "grid_uids"}:
            raise ValueError("invalid Paper run policy")
        if not isinstance(entry["grid_uids"], dict) or not entry["grid_uids"]:
            raise ValueError("invalid Paper grid policy")
        groups = [entry["account_uids"], *entry["grid_uids"].values()]
        if any(symbol not in {"BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"}
               for symbol in entry["grid_uids"]):
            raise ValueError("invalid Paper symbol")
        if any(not isinstance(group, list) or not group or len(set(group)) != len(group)
               or any(type(uid) is not int or not 0 < uid < 2**32 - 1 for uid in group) for group in groups):
            raise ValueError("invalid Paper operator UID")


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.PIPE)


def _wheel_files(raw: bytes, lock: bytes) -> dict[str, bytes]:
    packages = tomllib.loads(lock.decode())["package"]
    candidates = [wheel for package in packages if package["name"] == "websockets"
                  for wheel in package.get("wheels", []) if wheel["url"].endswith("/" + _WHEEL)]
    if len(candidates) != 1 or candidates[0]["hash"] != "sha256:" + _hash(raw) or candidates[0]["size"] != len(raw):
        raise ValueError("websockets wheel differs from uv.lock")
    result = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            name = _name(member.filename)
            if name in {"websockets/py.typed", "websockets/speedups.c", "websockets/speedups.pyi"}:
                # The verified pure wheel carries optional non-runtime source and typing files.
                continue
            if (not (name.startswith("websockets/") and name.endswith(".py")
                     or name.startswith("websockets-16.1.1.dist-info/"))
                    or name.endswith((".pth", ".so", ".pyc")) or name in result
                    or stat.S_ISLNK(member.external_attr >> 16) or member.file_size > _LIMIT):
                raise ValueError("unexpected wheel member")
            result[name] = archive.read(member)
    return result


def build(repo: Path, wheel: Path, policy: Path, output: Path) -> str:
    # Import the staging helper only in the reviewed build environment.
    sys.path.insert(0, str(repo / "deploy/native-linux"))
    try:
        from paper_sources import stage_sources
    finally:
        sys.path.pop(0)
    revision = _git(repo, "rev-parse", "HEAD").decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("invalid source revision")
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp)
        sources = stage_sources(repo, stage)
        inputs = ["gridlab/src/" + name for name in sources]
        inputs += ["deploy/native-linux/" + name for name in (*_SCRIPTS, "paper_sources.py")]
        inputs.append("uv.lock")
        # Compare actual source bytes with HEAD, including generated empty package stubs.
        for name in inputs:
            original = _read(repo / name)
            if _git(repo, "show", f"{revision}:{name}") != original.replace(b"\r\n", b"\n"):
                raise ValueError("release source differs from committed revision: " + name)
        for name in _SCRIPTS:
            shutil.copyfile(repo / "deploy/native-linux" / name, stage / name)
        for path in stage.rglob("*"):
            if path.is_file():
                path.write_bytes(_read(path).replace(b"\r\n", b"\n"))
        lock = _read(repo / "uv.lock").replace(b"\r\n", b"\n")
        wheel_raw = _read(wheel)
        for name, data in _wheel_files(wheel_raw, lock).items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (stage / "wheels").mkdir()
        (stage / "wheels" / _WHEEL).write_bytes(wheel_raw)
        (stage / "uv.lock").write_bytes(lock)
        raw_policy = _read(policy)
        _policy(raw_policy)
        (stage / "paper-policy.json").write_bytes(raw_policy)
        members = {p.relative_to(stage).as_posix(): {"sha256": _hash(p.read_bytes()), "size": p.stat().st_size}
                   for p in sorted(stage.rglob("*")) if p.is_file()}
        source_inputs = {name: _hash(_read(repo / name).replace(b"\r\n", b"\n")) for name in sorted(inputs)}
        source_id = _identity({"revision": revision, "inputs": source_inputs})
        manifest = {"schema": "paper-release/v1", "target": _TARGET, "revision": revision,
                    "source_identity": source_id, "source_inputs": source_inputs, "profile_schema": "paper-operators/v1",
                    "runtime_schema": "paper-campaign-preview-checkpoint/v1", "migrations": [],
                    "members": members}
        manifest["build_identity"] = _identity(manifest)
        (stage / _MANIFEST).write_bytes(_canonical(manifest))
        with output.open("xb") as target, tarfile.open(fileobj=target, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for path in sorted(p for p in stage.rglob("*") if p.is_file()):
                data = path.read_bytes()
                info = tarfile.TarInfo(path.relative_to(stage).as_posix())
                info.size, info.mode, info.mtime = len(data), 0o444, 0
                archive.addfile(info, io.BytesIO(data))
    return _hash(_read(output))


def verify_release(root: Path) -> dict:
    """Verify every release member before returning its bound identities."""
    manifest = _json(_read(root / _MANIFEST))
    if (not isinstance(manifest, dict) or set(manifest) != {"schema", "target", "revision", "source_identity", "source_inputs",
            "build_identity", "profile_schema", "runtime_schema", "migrations", "members"}
            or manifest["schema"] != "paper-release/v1" or manifest["target"] != _TARGET
            or manifest["profile_schema"] != "paper-operators/v1"
            or manifest["runtime_schema"] != "paper-campaign-preview-checkpoint/v1" or manifest["migrations"] != []):
        raise ValueError("incompatible Paper release")
    body = {key: value for key, value in manifest.items() if key != "build_identity"}
    if (manifest["build_identity"] != _identity(body)
            or manifest["source_identity"] != _identity({"revision": manifest["revision"], "inputs": manifest["source_inputs"]})):
        raise ValueError("invalid release identity")
    members = manifest["members"]
    if not isinstance(members, dict) or not set(_SCRIPTS) | {"uv.lock", "paper-policy.json"} <= members.keys():
        raise ValueError("incomplete release")
    actual = set()
    for directory, dirs, files in os.walk(root, followlinks=False):
        parent = Path(directory)
        if parent == root and "python" in dirs:
            dirs.remove("python")  # The host-created venv is checked separately below.
        if any((parent / name).is_symlink() for name in dirs):
            raise ValueError("linked release directory")
        for name in files:
            path = parent / name
            actual.add(path.relative_to(root).as_posix())
    if actual != set(members) | {_MANIFEST}:
        raise ValueError("unexpected release files")
    for name, expected in members.items():
        data = _read(root / _name(name))
        if expected != {"sha256": _hash(data), "size": len(data)}:
            raise ValueError("release member mismatch: " + name)
    _policy(_read(root / "paper-policy.json"))
    python = root / "python"
    if python.is_symlink():
        raise ValueError("linked release venv")
    if python.is_symlink():
        raise ValueError("linked release venv")
    if python.exists():
        config = _read(python / "pyvenv.cfg").decode().lower()
        if "include-system-site-packages = false" not in config:
            raise ValueError("unsafe release venv")
        for site in python.glob("lib/python*/site-packages"):
            if site.is_symlink() or any(site.iterdir()):
                raise ValueError("unexpected venv packages")
    return {"source_identity": manifest["source_identity"], "build_identity": manifest["build_identity"]}


def install(archive: Path, sha256: str, destination: Path, python: str) -> dict:
    if not _SHA.fullmatch(sha256):
        raise ValueError("invalid archive digest")
    raw = _read(archive)
    if _hash(raw) != sha256:
        raise ValueError("archive digest mismatch")
    version = subprocess.check_output([python, "-I", "-c", "import sys,platform; print(sys.platform,platform.machine(),sys.version_info[:2])"]).decode().strip()
    if version != "linux x86_64 (3, 12)":
        raise ValueError("unsupported installation host")
    # Never overwrite an existing release or state directory.
    destination.mkdir(parents=False, exist_ok=False)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as source:
        seen = set()
        total = 0
        for member in source:
            name = _name(member.name)
            total += member.size
            if not member.isfile() or name in seen or name.split("/")[0] == "python" or total > _LIMIT or len(seen) >= 3000:
                raise ValueError("invalid archive member")
            seen.add(name)
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            stream = source.extractfile(member)
            if stream is None:
                raise ValueError("unreadable archive member")
            with stream, target.open("xb") as output:
                shutil.copyfileobj(stream, output)
            target.chmod(0o444)
    result = verify_release(destination)
    subprocess.run([python, "-I", "-m", "venv", "--without-pip", str(destination / "python")], check=True)
    verify_release(destination)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    builder = commands.add_parser("build")
    for name in ("repo", "wheel", "policy", "output"):
        builder.add_argument("--" + name, type=Path, required=True)
    installer = commands.add_parser("install")
    installer.add_argument("--archive", type=Path, required=True)
    installer.add_argument("--sha256", required=True)
    installer.add_argument("--destination", type=Path, required=True)
    installer.add_argument("--python", default="python3.12")
    args = parser.parse_args()
    if args.command == "build":
        print(build(args.repo.resolve(), args.wheel, args.policy, args.output))
    else:
        print(json.dumps(install(args.archive, args.sha256, args.destination.resolve(), args.python)))


if __name__ == "__main__":
    main()
