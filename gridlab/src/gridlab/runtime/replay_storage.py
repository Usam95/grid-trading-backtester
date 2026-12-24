"""Private, resumable local storage for immutable offline replay bundles."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import stat

_MAX_FILES = 20_000
_MAX_MANIFEST = 4 * 1024 * 1024
_RETENTION = timedelta(days=30)


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _relative(name: str) -> str:
    pure = PurePosixPath(name)
    if (not pure.parts or pure.is_absolute() or pure.as_posix() != name
            or PureWindowsPath(name).drive
            or any(part in ("", ".", "..", ".staging") for part in pure.parts)
            or any(character in name for character in "\\:\x00")):
        raise ValueError("unsafe bundle member path")
    return name


def _private_directory(path: Path, *, create: bool) -> None:
    for ancestor in (path.absolute(), *path.absolute().parents):
        if ancestor.exists() and _link(ancestor):
            raise ValueError("storage path crosses a link")
    if path.exists():
        if _link(path) or not path.is_dir():
            raise ValueError("storage path must be a private directory")
        if os.name != "nt" and path.stat().st_mode & 0o077:
            raise ValueError("storage directory permissions are too broad")
    elif create:
        path.mkdir(parents=True, mode=0o700)
        if os.name != "nt":
            path.chmod(0o700)
    else:
        raise FileNotFoundError(path)


def _link(path: Path) -> bool:
    if path.is_symlink():
        return True
    attributes = getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _overlap(first: Path, second: Path) -> bool:
    a, b = first.resolve(), second.resolve()
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _inventory(root: Path, *, budget: int) -> tuple[dict, int]:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("bundle source must be a directory")
    files = {}
    total = 0
    for parent, directories, names in os.walk(root, followlinks=False):
        base = Path(parent)
        if any((base / name).is_symlink() for name in directories):
            raise ValueError("bundle symlink is forbidden")
        directories.sort()
        for name in sorted(names):
            path = base / name
            relative = _relative(path.relative_to(root).as_posix())
            if path.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError("bundle members must be regular files")
            size = path.stat().st_size
            total += size
            if len(files) >= _MAX_FILES or total > budget:
                raise ValueError("replay bundle exceeds storage budget")
            digest = hashlib.sha256()
            with path.open("rb") as source:
                while block := source.read(1024 * 1024):
                    digest.update(block)
            files[relative] = {"size": size, "sha256": digest.hexdigest()}
    if "bundle.json" not in files:
        raise ValueError("bundle.json is required")
    if files["bundle.json"]["size"] > _MAX_MANIFEST:
        raise ValueError("bundle manifest exceeds limit")
    return files, total


def _identity(files: dict) -> str:
    return "sha256:" + _sha(_canonical({"schema": "local-replay-bundle/v1", "files": files}))


def _db(store: Path) -> sqlite3.Connection:
    database = store / "catalogue.sqlite3"
    if database.is_symlink() or (database.exists() and database.stat().st_nlink != 1):
        raise ValueError("linked replay catalogue")
    if database.exists() and _link(database):
        raise ValueError("catalogue link is forbidden")
    connection = sqlite3.connect(database, timeout=30)
    database.chmod(0o600)
    connection.execute("PRAGMA synchronous=FULL")
    connection.execute("""CREATE TABLE IF NOT EXISTS replay_bundles (
        identity TEXT PRIMARY KEY, published_at TEXT NOT NULL, expires_at TEXT NOT NULL,
        files_json TEXT NOT NULL, dependencies_json TEXT NOT NULL, held INTEGER NOT NULL,
        verified INTEGER NOT NULL CHECK(verified=1))""")
    return connection


def _dependencies(root: Path) -> list[str]:
    data = root.joinpath("bundle.json").read_bytes()
    try:
        manifest = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("invalid source bundle manifest") from exc
    raw = manifest.get("dependencies", []) if isinstance(manifest, dict) else []
    if not isinstance(raw, list) or len(raw) > _MAX_FILES:
        raise ValueError("invalid bundle dependencies")
    values = []
    for dependency in raw:
        identity = dependency if isinstance(dependency, str) else (
            dependency.get("content_identity") if isinstance(dependency, dict) else None
        )
        if (not isinstance(identity, str) or len(identity) != 71 or not identity.startswith("sha256:")
                or any(c not in "0123456789abcdef" for c in identity[7:])):
            raise ValueError("invalid dependency identity")
        values.append(identity)
    if len(set(values)) != len(values):
        raise ValueError("duplicate bundle dependency")
    return sorted(values)


def _copy_resume(source: Path, target: Path, expected: dict, remaining: int) -> int:
    _private_directory(target.parent, create=True)
    source_size = expected["size"]
    if target.exists():
        if target.is_symlink() or target.stat().st_size != source_size or _file_sha(target) != expected["sha256"]:
            raise ValueError("staged member checksum mismatch")
        return 0
    partial = target.with_name(target.name + ".partial")
    if partial.is_symlink() or (partial.exists() and (
            _link(partial) or not partial.is_file() or partial.stat().st_nlink != 1)):
        raise ValueError("invalid replay staging file")
    offset = partial.stat().st_size if partial.exists() else 0
    original_offset = offset
    if offset > source_size:
        raise ValueError("staged prefix exceeds source")
    if offset:
        # Compare prefix with exact source bytes in bounded memory.
        digest_a, digest_b = hashlib.sha256(), hashlib.sha256()
        with source.open("rb") as original, partial.open("rb") as staged:
            left = offset
            while left:
                block = original.read(min(left, 1024 * 1024))
                saved = staged.read(len(block))
                if not block or block != saved:
                    raise ValueError("staged prefix conflicts with source")
                digest_a.update(block)
                digest_b.update(saved)
                left -= len(block)
        if digest_a.digest() != digest_b.digest():
            raise ValueError("staged prefix verification failed")
    mode = "ab" if partial.exists() else "xb"
    with source.open("rb") as original, partial.open(mode) as staged:
        original.seek(offset)
        while block := original.read(1024 * 1024):
            if len(block) > remaining - (offset - original_offset):
                raise ValueError("storage budget exhausted")
            staged.write(block)
            offset += len(block)
        staged.flush()
        os.fsync(staged.fileno())
    if offset != source_size or _file_sha(partial) != expected["sha256"]:
        raise ValueError("staged member checksum mismatch")
    partial.replace(target)
    target.chmod(0o400)
    return source_size - original_offset


def _verify_directory(root: Path, expected: dict, identity: str, validate: Callable[[Path], object]) -> int:
    actual, total = _inventory(root, budget=_MAX_MANIFEST * _MAX_FILES)
    if actual != expected or _identity(actual) != identity:
        raise ValueError("replay bundle inventory or identity mismatch")
    if validate(root) is False:
        raise ValueError("offline replay validator rejected bundle")
    return total


def publish(source: Path, store: Path, *, budget_bytes: int, validate: Callable[[Path], object]) -> str:
    """Resume verified local staging and atomically publish an immutable bundle."""
    if type(budget_bytes) is not int or budget_bytes <= 0 or not callable(validate):
        raise ValueError("invalid storage budget or validator")
    if _overlap(source, store):
        raise ValueError("source and storage locations must be separate")
    _private_directory(store, create=True)
    files, total = _inventory(source, budget=budget_bytes)
    if validate(source) is False:
        raise ValueError("offline replay validator rejected source")
    identity = _identity(files)
    key = identity[7:]
    dependencies = _dependencies(source)
    held = bool(_json_bundle_holds(source))
    stage_root = store / ".staging" / key
    destination = store / "bundles" / key
    _private_directory(destination.parent, create=True)
    if destination.is_symlink() or destination.is_junction():
        raise ValueError("linked replay publication")
    with closing(_db(store)) as db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT files_json FROM replay_bundles WHERE identity=?", (identity,)).fetchone()
        if prior is not None:
            _verify_directory(destination, json.loads(prior[0]), identity, validate)
            db.commit()
            return identity
        used = sum(path.stat().st_size for path in store.rglob("*") if path.is_file())
        if used > budget_bytes:
            raise ValueError("storage budget exhausted")
        if destination.exists():
            _verify_directory(destination, files, identity, validate)
            now = datetime.now(timezone.utc)
            db.execute("INSERT INTO replay_bundles VALUES(?,?,?,?,?,?,1)",
                       (identity, now.isoformat(), (now + _RETENTION).isoformat(),
                        _canonical(files).decode(), _canonical(dependencies).decode(),
                        int(held)))
            db.commit()
            return identity
        _private_directory(stage_root, create=True)
        for relative, expected in files.items():
            used += _copy_resume(source / relative, stage_root / relative, expected, budget_bytes - used)
        _verify_directory(stage_root, files, identity, validate)
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        stage_root.replace(destination)
        now = datetime.now(timezone.utc)
        db.execute("INSERT INTO replay_bundles VALUES(?,?,?,?,?,?,1)",
                   (identity, now.isoformat(), (now + _RETENTION).isoformat(),
                    _canonical(files).decode(), _canonical(dependencies).decode(),
                    int(held)))
        db.commit()
    return identity


def _json_bundle_holds(root: Path) -> list:
    manifest = json.loads((root / "bundle.json").read_bytes())
    holds = manifest.get("holds", []) if isinstance(manifest, dict) else []
    if (not isinstance(holds, list) or len(holds) > _MAX_FILES
            or any(not isinstance(item, str) or len(item) != 71 or not item.startswith("sha256:")
                   or any(c not in "0123456789abcdef" for c in item[7:]) for item in holds)):
        raise ValueError("invalid bundle holds")
    return holds


def download(store: Path, identity: str, destination: Path, *, budget_bytes: int,
             validate: Callable[[Path], object]) -> Path:
    """Verify a stored bundle, copy it privately, and validate before admission."""
    if (not isinstance(identity, str) or not identity.startswith("sha256:") or len(identity) != 71
            or any(c not in "0123456789abcdef" for c in identity[7:])
            or type(budget_bytes) is not int or budget_bytes <= 0 or not callable(validate)):
        raise ValueError("invalid download request")
    _private_directory(store, create=False)
    if _overlap(store, destination):
        raise ValueError("download destination and store must be separate")
    with closing(_db(store)) as db:
        row = db.execute("SELECT files_json,verified FROM replay_bundles WHERE identity=?", (identity,)).fetchone()
    if row is None or row[1] != 1:
        raise KeyError(identity)
    expected = json.loads(row[0])
    source = store / "bundles" / identity[7:]
    _private_directory(source, create=False)
    _verify_directory(source, expected, identity, validate)
    if destination.exists() and not _link(destination):
        _verify_directory(destination, expected, identity, validate)
        return destination
    if destination.is_symlink() or (destination.exists() and _link(destination)):
        raise ValueError("download destination is a link")
    total = sum(item["size"] for item in expected.values())
    stored = sum(path.stat().st_size for path in store.rglob("*") if path.is_file())
    if stored + total > budget_bytes:
        raise ValueError("storage budget exhausted")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stage = destination.with_name(destination.name + ".partial-" + identity[7:])
    _private_directory(stage, create=True)
    stored += sum(path.stat().st_size for path in stage.rglob("*") if path.is_file())
    try:
        for relative, item in expected.items():
            stored += _copy_resume(source / relative, stage / relative, item, budget_bytes - stored)
        _verify_directory(stage, expected, identity, validate)
        for path in sorted(stage.rglob("*"), reverse=True):
            if path.is_dir():
                path.chmod(0o500)
        stage.chmod(0o500)
        stage.replace(destination)
    except BaseException:
        # Keep the verified or partial staging tree for an idempotent retry.
        raise
    return destination


def expiry_eligible(store: Path, identity: str, *, at: datetime,
                    holds: Iterable[str] = ()) -> bool:
    """Report eligibility only. Deletion remains owned by retention policy."""
    if at.tzinfo is None or at.utcoffset() != timedelta(0):
        raise ValueError("expiry time must be UTC")
    _private_directory(store, create=False)
    with closing(_db(store)) as db:
        rows = db.execute("SELECT identity,expires_at,dependencies_json,held FROM replay_bundles WHERE verified=1").fetchall()
    selected = next((row for row in rows if row[0] == identity), None)
    if selected is None or at < datetime.fromisoformat(selected[1]) or selected[3]:
        return False
    by_identity = {row[0]: row for row in rows}
    protected = set(holds)
    protected.update(row[0] for row in rows
                     if row[3] or at < datetime.fromisoformat(row[1]))
    # A held/unexpired bundle protects its dependencies, including transitive
    # shared dependencies. Unknown references remain explicit protected IDs.
    pending = list(protected)
    while pending:
        parent = pending.pop()
        row = by_identity.get(parent)
        if row is None:
            continue
        for dependency in json.loads(row[2]):
            if dependency not in protected:
                protected.add(dependency)
                pending.append(dependency)
    return identity not in protected
