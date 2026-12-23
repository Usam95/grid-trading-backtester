import json
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.runtime.hourly_capture import HourlyCapture, verified_lines
from gridlab.runtime import hourly_capture


def test_rollover_preserves_every_original_byte_including_gaps(tmp_path):
    root = tmp_path / "capture"
    start = datetime(2026, 12, 24, 10, 59, 59, tzinfo=timezone.utc)
    lines = [
        b'{ "price": "0.001000", "raw": "\\u20ac" }\r\n',
        b'{"kind":"gap","from":17,"to":19}\n',
        b'{"private":{"commission":"0.00002000"}}\n',
        b'{"timer":"expire","sequence":42}\n',
    ]
    with HourlyCapture(root, max_part_bytes=65) as capture:
        for line, seconds in zip(lines, (0, 0, 1, 1), strict=True):
            capture.write(line, at=start + timedelta(seconds=seconds))
    assert list(verified_lines(root)) == lines
    parts = json.loads((root / "segments.json").read_text())["parts"]
    assert [part["hour"] for part in parts] == ["20261224T10"] * 2 + ["20261224T11"] * 2
    assert [part["first_position"] for part in parts] == [1, 2, 3, 4]
    assert sum(part["raw_bytes"] for part in parts) == len(b"".join(lines))
    path = root / parts[0]["name"]
    path.write_bytes(path.read_bytes() + b"corruption")
    with pytest.raises(ValueError, match="compressed capture checksum"):
        list(verified_lines(root))


def test_interrupted_capture_preserves_prefix_and_is_incomplete(tmp_path):
    root = tmp_path / "partial"
    with pytest.raises(OSError):
        with HourlyCapture(root) as capture:
            capture.write(b'{"kind":"trade"}\n')
            raise OSError("capture stopped")
    with pytest.raises(ValueError, match="incomplete"):
        list(verified_lines(root))
    assert list(verified_lines(root, require_complete=False)) == [b'{"kind":"trade"}\n']


def test_sealed_prefix_available_before_process_exit(tmp_path):
    root = tmp_path / "running"
    with HourlyCapture(root, max_part_bytes=3) as capture:
        capture.write(b"1\n")
        capture.write(b"2\n")
        manifest = json.loads((root / "segments.json").read_bytes())
        assert manifest["codec_version"].startswith("zlib-")
        assert manifest["complete"] is False
        assert list(verified_lines(root, require_complete=False)) == [b"1\n"]
        with pytest.raises(ValueError, match="incomplete"):
            list(verified_lines(root))
    assert list(verified_lines(root)) == [b"1\n", b"2\n"]


def test_linked_parts_reject_tampering_and_path_traversal(tmp_path):
    root = tmp_path / "capture"
    with HourlyCapture(root, max_part_bytes=4) as capture:
        capture.write(b"1\n")
        capture.write(b"2\n")
        capture.write(b"3\n")
    path = root / "segments.json"
    manifest = json.loads(path.read_text())
    assert manifest["parts"][1]["previous_part_identity"] == manifest["parts"][0]["part_identity"]
    manifest["parts"][1]["previous_part_identity"] = "0" * 64
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="identity chain"):
        list(verified_lines(root))
    manifest["parts"][0]["hour"] = "../outside"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="part hour"):
        list(verified_lines(root))


def test_legacy_read_and_truncated_gzip_with_matching_compressed_hash(tmp_path):
    root = tmp_path / "capture"
    with HourlyCapture(root) as capture:
        capture.write(b'{"kind":"trade"}\n')
    path = root / "segments.json"
    manifest = json.loads(path.read_text())
    manifest["schema"] = hourly_capture.LEGACY_SCHEMA
    part = manifest["parts"][0]
    del part["part_identity"], part["previous_part_identity"]
    path.write_text(json.dumps(manifest))
    assert list(verified_lines(root)) == [b'{"kind":"trade"}\n']
    compressed = root / part["name"]
    data = compressed.read_bytes()[:-4]
    compressed.write_bytes(data)
    part.update(gzip_bytes=len(data), gzip_sha256=hashlib.sha256(data).hexdigest())
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="truncated gzip"):
        list(verified_lines(root))


def test_uncompressed_budget_is_checked_before_yield(tmp_path):
    root = tmp_path / "capture"
    with HourlyCapture(root) as capture:
        capture.write(b"x" * 10000 + b"\n")
    path = root / "segments.json"
    manifest = json.loads(path.read_text())
    manifest["schema"] = hourly_capture.LEGACY_SCHEMA
    manifest["parts"][0]["raw_bytes"] = 4
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="uncompressed capture size"):
        next(verified_lines(root))
