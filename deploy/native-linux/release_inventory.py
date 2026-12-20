"""Inventory an exact Git source archive and verify its offline release copy."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile


_REQUIRED_INPUTS = (
    "uv.lock",
    "pyproject.toml",
    "gridlab/pyproject.toml",
    "deploy/native-linux/campaign.py",
    "deploy/native-linux/operations.py",
    "deploy/native-linux/gridlab-campaign.service",
    "deploy/native-linux/gridlab-observer.service",
)
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _sha256(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _open_regular(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"expected regular file: {path.name}")
    return path.open("rb")


def _archive_path(name):
    parts = PurePosixPath(name).parts
    if (
        not parts
        or name != "/".join(parts)
        or any(part in (".", "..") or part.casefold() == ".git" for part in parts)
        or PurePosixPath(name).is_absolute()
        or PureWindowsPath(name).drive
        or any(character in name for character in "\\:\x00")
    ):
        raise ValueError("archive contains an unsafe path")
    return name


def _check_path_type(files, directories):
    if files.keys() & directories:
        raise ValueError("archive file conflicts with a directory")
    for name in (*files, *directories):
        if any(parent.as_posix() in files for parent in PurePosixPath(name).parents):
            raise ValueError("archive contains a non-directory parent")


def _archive_inventory(path, revision):
    with _open_regular(path) as source:
        size = source.seek(0, 2)
        source.seek(0)
        digest = _sha256(source)
        source.seek(0)
        with tarfile.open(fileobj=source, mode="r:") as archive:
            files = {}
            directories = set()
            seen = set()
            for member in archive:
                name = _archive_path(member.name)
                if name in seen:
                    raise ValueError("archive path is duplicated")
                seen.add(name)
                if member.isdir():
                    directories.add(name)
                elif member.isfile():
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise ValueError("archive file is unreadable")
                    with stream:
                        files[name] = {"size": member.size, "sha256": _sha256(stream)}
                else:
                    raise ValueError("archive contains a link or unsupported member")
            if archive.pax_headers.get("comment") != revision:
                raise ValueError("archive revision does not match")
    _check_path_type(files, directories)
    if not set(_REQUIRED_INPUTS) <= files.keys():
        raise ValueError("archive lacks required deployment inputs")
    return {
        "schema_version": 1,
        "source_revision": revision,
        "archive": {"size": size, "sha256": digest},
        "deployment_inputs": list(_REQUIRED_INPUTS),
        "directories": sorted(directories),
        "files": files,
    }


def create(repository, revision, archive, inventory):
    if not _SHA.fullmatch(revision):
        raise ValueError("revision must be one full lowercase Git SHA")
    if (
        repository.resolve() in archive.resolve().parents
        or repository.resolve() in inventory.resolve().parents
    ):
        raise ValueError("place release outputs outside the source checkout")
    if archive.resolve() == inventory.resolve() or any(
        path.exists() or path.is_symlink() for path in (archive, inventory)
    ):
        raise ValueError("place release outputs at two unused paths")
    with tempfile.TemporaryDirectory() as temporary:
        candidate = Path(temporary) / "source.tar"
        with candidate.open("wb") as stream:
            subprocess.run(
                ["git", "-C", str(repository), "archive", "--format=tar", revision],
                stdout=stream,
                check=True,
            )
        inventory_bytes = (
            json.dumps(
                _archive_inventory(candidate, revision), sort_keys=True, indent=2
            )
            + "\n"
        ).encode("utf-8")
        with archive.open("xb") as target, candidate.open("rb") as source:
            shutil.copyfileobj(source, target, length=1024 * 1024)
        with inventory.open("xb") as target:
            target.write(inventory_bytes)
        return hashlib.sha256(inventory_bytes).hexdigest()


def _verify_tree(tree, expected):
    def visit(directory):
        for path in directory.iterdir():
            mode = path.lstat().st_mode
            name = _archive_path(path.relative_to(tree).as_posix())
            if stat.S_ISDIR(mode):
                actual_directories.add(name)
                visit(path)
            elif stat.S_ISREG(mode):
                with _open_regular(path) as stream:
                    actual_files[name] = {
                        "sha256": _sha256(stream),
                        "size": os.fstat(stream.fileno()).st_size,
                    }
            else:
                raise ValueError("source tree contains a link or unsupported path")

    if tree.absolute() != tree.resolve(strict=True) or not tree.is_dir():
        raise ValueError("source tree must be a real directory")
    actual_files = {}
    actual_directories = set()
    visit(tree)
    if actual_files != expected["files"] or actual_directories != set(
        expected["directories"]
    ):
        raise ValueError("source tree differs from the release inventory")


def verify(archive, inventory, trusted_digest, tree=None):
    if not _DIGEST.fullmatch(trusted_digest):
        raise ValueError("inventory digest must be one lowercase SHA-256")
    with _open_regular(inventory) as stream:
        inventory_bytes = stream.read()
    if hashlib.sha256(inventory_bytes).hexdigest() != trusted_digest:
        raise ValueError("inventory digest does not match")
    data = json.loads(inventory_bytes)
    revision = data["source_revision"]
    if not _SHA.fullmatch(revision) or data != _archive_inventory(archive, revision):
        raise ValueError("archive differs from the release inventory")
    if tree is not None:
        _verify_tree(tree, data)
    return revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    package = commands.add_parser("create")
    package.add_argument("repository", type=Path)
    package.add_argument("revision")
    check = commands.add_parser("verify")
    check.add_argument("trusted_digest")
    check.add_argument("--tree", type=Path)
    for command in (package, check):
        command.add_argument("archive", type=Path)
        command.add_argument("inventory", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            print(create(args.repository, args.revision, args.archive, args.inventory))
        else:
            print(verify(args.archive, args.inventory, args.trusted_digest, args.tree))
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ) as error:
        parser.exit(1, f"source release rejected ({type(error).__name__})\n")


if __name__ == "__main__":
    main()
