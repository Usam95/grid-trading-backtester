import pytest

from gridlab.runtime import testnet_report_spool as spool


@pytest.mark.parametrize("blocked", [2, 8])
def test_replace_contention_preserves_last_good_state(tmp_path, monkeypatch, blocked):
    path = tmp_path / "reader-state.json"
    path.write_bytes(b"old")
    original = spool.os.replace
    calls = []

    def replace(src, dest):
        calls.append(src)
        assert path.read_bytes() == b"old"
        assert src.read_bytes() == b"next"
        if len(calls) <= blocked:
            raise PermissionError("busy")
        original(src, dest)

    monkeypatch.setattr(spool.os, "replace", replace)
    if blocked == 8:
        with pytest.raises(PermissionError):
            spool._atomic_write(path, b"next")
        assert path.read_bytes() == b"old"
        assert len(calls) == 8
    else:
        spool._atomic_write(path, b"next")
        assert path.read_bytes() == b"next"
        assert len(calls) == 3
    assert list(tmp_path.iterdir()) == [path]
