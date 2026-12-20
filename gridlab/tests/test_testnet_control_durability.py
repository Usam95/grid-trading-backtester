"""Exercise file and parent directory ordering independently from venue I/O."""

import json
import os
from types import SimpleNamespace

import pytest

from gridlab.runtime import testnet_campaign_application as application
from gridlab.runtime import testnet_observation as observation


def test_queued_display_is_drained_on_clean_shutdown(tmp_path, monkeypatch):
    from threading import Event

    release = Event()
    with application._ActiveStatus(tmp_path / "status.json") as writer:
        shutdown = writer.worker.shutdown

        def finish(**kwargs):
            shutdown(**kwargs)
            release.set()

        monkeypatch.setattr(writer.worker, "shutdown", finish)
        writer.worker.submit(release.wait, 3)
        writer.offer({"state": "ACTIVE", "order_authority": True})
    display = json.loads((tmp_path / "active-display.json").read_bytes())
    assert display == {"state": "ACTIVE", "order_authority": False}


@pytest.mark.parametrize(
    "filename", ["authority.json", "authorization.json", "preview.json", "start.json"]
)
@pytest.mark.parametrize("platform", ["nt", "posix"])
def test_publish_syncs_parent_after_file(tmp_path, monkeypatch, filename, platform):
    path = tmp_path / filename
    write = application._new_json if filename == "start.json" else observation._write_json
    payload = {"value": 7}
    events = []
    directory_fd = -101

    def sync(fd):
        if fd == directory_fd:
            events.append("directory")
        else:
            assert os.fstat(fd).st_size > 0
            events.append("file")

    def open_directory(parent, flags):
        assert parent == path.parent
        assert flags == os.O_RDONLY | 0x10000
        assert json.loads(path.read_text()) == payload
        events.append("open")
        return directory_fd

    def close_directory(fd):
        assert fd == directory_fd
        events.append("close")

    calls = SimpleNamespace(
        name=platform,
        O_RDONLY=os.O_RDONLY,
        O_DIRECTORY=0x10000,
        open=open_directory,
        fsync=sync,
        close=close_directory,
    )
    monkeypatch.setattr(application, "os", calls)
    monkeypatch.setattr(observation, "os", calls)
    write(path, payload)
    assert events == (["file", "open", "directory", "close"] if platform == "posix" else ["file"])
    if filename == "start.json":
        with pytest.raises(FileExistsError):
            write(path, {"value": 8})
    assert json.loads(path.read_text()) == payload


@pytest.mark.parametrize("write", [application._new_json, observation._write_json])
def test_parent_sync_permission_failure_is_not_a_rename_retry(tmp_path, monkeypatch, write):
    path = tmp_path / "control.json"
    closed = []

    def sync(fd):
        if fd == -101:
            raise PermissionError("directory sync failed")

    calls = SimpleNamespace(
        name="posix",
        O_RDONLY=os.O_RDONLY,
        O_DIRECTORY=0x10000,
        open=lambda *_: -101,
        fsync=sync,
        close=closed.append,
    )
    monkeypatch.setattr(application, "os", calls)
    monkeypatch.setattr(observation, "os", calls)
    with pytest.raises(PermissionError, match="directory sync failed"):
        write(path, {"value": 7})
    assert closed == [-101]
    assert json.loads(path.read_text()) == {"value": 7}


@pytest.mark.parametrize(
    ("blocked_attempts", "winerror", "published"),
    [(8, 32, True), (99, 32, False), (8, None, False)],
)
def test_control_replace_bounds_windows_sharing_retries(
    tmp_path, monkeypatch, blocked_attempts, winerror, published
):
    path = tmp_path / "status.json"
    path.write_text('{"value":1}', encoding="utf-8")
    original_replace = type(path).replace
    waits = []
    attempts = 0

    def replace(source, target):
        nonlocal attempts
        attempts += 1
        assert json.loads(path.read_text(encoding="utf-8")) == {"value": 1}
        if attempts <= blocked_attempts:
            error = PermissionError("fixture status held by a reader")
            error.winerror = winerror
            raise error
        return original_replace(source, target)

    monkeypatch.setattr(type(path), "replace", replace)
    monkeypatch.setattr(
        observation, "time", SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append)
    )
    if published:
        observation._write_json(path, {"value": 2})
        assert attempts == 9
    else:
        with pytest.raises(PermissionError, match="held by a reader"):
            observation._write_json(path, {"value": 2})
        assert attempts <= (12 if winerror == 32 else 8)
    assert sum(waits) <= 0.9
    assert json.loads(path.read_text(encoding="utf-8")) == {"value": 2 if published else 1}


@pytest.mark.skipif(os.name != "posix", reason="requires native directory file descriptors")
def test_real_posix_control_directory(tmp_path):
    path = tmp_path / "control.json"
    application._new_json(path, {"value": 1})
    observation._write_json(path, {"value": 2})
    assert json.loads(path.read_text()) == {"value": 2}
