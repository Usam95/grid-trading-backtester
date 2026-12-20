"""Monitoring publication must preserve evidence under Windows contention."""

import json
from pathlib import Path

import pytest

from gridlab.runtime import testnet_observation as observation


@pytest.mark.parametrize("blocked", [2, 8])
def test_observation_publication_retries_boundedly_and_never_accepts_a_lost_write(
    tmp_path, monkeypatch, blocked
):
    target = tmp_path / "status.json"
    target.write_text('{"state":"previous"}\n', encoding="utf-8")
    original = Path.replace
    attempts = []

    def contended_replace(source, destination):
        attempts.append(source)
        assert json.loads(target.read_text(encoding="utf-8"))["state"] == "previous"
        if len(attempts) <= blocked:
            raise PermissionError("simulated sharing violation")
        return original(source, destination)

    monkeypatch.setattr(Path, "replace", contended_replace)
    monkeypatch.setattr(observation.time, "sleep", lambda _: None)

    if blocked == 8:
        with pytest.raises(PermissionError):
            observation._write_json(target, {"state": "new"})
        assert len(attempts) == 8
        assert json.loads(target.read_text(encoding="utf-8"))["state"] == "previous"
    else:
        observation._write_json(target, {"state": "new"})
        assert len(attempts) == 3
        assert json.loads(target.read_text(encoding="utf-8"))["state"] == "new"
