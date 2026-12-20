"""Offline regression fixtures for source release inventory."""

import hashlib
import io
import subprocess
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from release_inventory import _archive_inventory, _REQUIRED_INPUTS, create, verify


class ReleaseInventoryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.repository = root / "checkout"
        self.repository.mkdir()
        self.archive = root / "source.tar"
        self.inventory = root / "source.json"
        self.tree = root / "unpacked"
        self.tree.mkdir()
        self.git("init", "--quiet")
        for path in _REQUIRED_INPUTS:
            file = self.repository / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(f"fixture {path}\n", encoding="utf-8")
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=GridLab Test",
            "-c",
            "user.email=usam.sersultanov@gmail.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-m",
            "source fixture",
        )
        self.revision = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repository), *args],
            text=True,
        )

    def package(self):
        return create(self.repository, self.revision, self.archive, self.inventory)

    def test_from_revision_and_verify_exact_tree(self):
        original = (self.repository / "uv.lock").read_bytes()
        (self.repository / "uv.lock").write_bytes(b"working tree changes")
        (self.repository / ".env.testnet.local").write_bytes(b"untracked test fixture")
        digest = self.package()
        self.assertEqual(self.revision, verify(self.archive, self.inventory, digest))
        with tarfile.open(self.archive) as source:
            self.assertNotIn(".env.testnet.local", source.getnames())
            source.extractall(self.tree, filter="data")
        self.assertEqual(original, (self.tree / "uv.lock").read_bytes())
        self.assertEqual(
            self.revision, verify(self.archive, self.inventory, digest, self.tree)
        )
        (self.tree / "extra").write_bytes(b"unexpected extra file")
        with self.assertRaisesRegex(ValueError, "tree differs"):
            verify(self.archive, self.inventory, digest, self.tree)
        (self.tree / "extra").unlink()
        (self.tree / "uv.lock").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "tree differs"):
            verify(self.archive, self.inventory, digest, self.tree)

    def test_refuses_untrusted_inventory_and_tampered_archive(self):
        digest = self.package()
        with self.assertRaisesRegex(ValueError, "inventory digest"):
            verify(self.archive, self.inventory, hashlib.sha256(b"forged").hexdigest())
        with self.archive.open("ab") as stream:
            stream.write(b"altered bytes after tar end")
        with self.assertRaisesRegex(ValueError, "archive differs"):
            verify(self.archive, self.inventory, digest)

    def test_refuses_unsafe_or_nonregular_archive_paths(self):
        cases = (
            ("../outside", tarfile.REGTYPE, "unsafe path"),
            ("/outside", tarfile.REGTYPE, "unsafe path"),
            ("C:/outside", tarfile.REGTYPE, "unsafe path"),
            ("nested\\outside", tarfile.REGTYPE, "unsafe path"),
            ("x", tarfile.SYMTYPE, "link or unsupported member"),
            ("x", tarfile.LNKTYPE, "link or unsupported member"),
        )
        for name, kind, message in cases:
            with self.subTest(path=name, kind=kind):
                with tarfile.open(
                    self.archive, "w", pax_headers={"comment": self.revision}
                ) as archive:
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    archive.addfile(info, io.BytesIO())
                with self.assertRaisesRegex(ValueError, message):
                    _archive_inventory(self.archive, self.revision)


if __name__ == "__main__":
    unittest.main()
