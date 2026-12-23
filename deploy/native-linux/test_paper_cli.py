import json
import stat
import struct
from types import SimpleNamespace

import pytest

import paper_cli as cli


def args(**values):
    defaults = dict(action="status", run_id="run-1", grid=None, request_id=None,
                    expires_at=None, digest=None, reason=None, symbols=None,
                    duration_seconds=None)
    return SimpleNamespace(**(defaults | values))


def test_request_fields_are_action_scoped():
    assert cli.build_request(args()) == {"action": "status", "run_id": "run-1"}
    mutation = dict(request_id="7e7d0a6b-ecb7-4aae-a830-20c4dc829457",
                    expires_at="2026-01-01T00:00:00Z")
    preview = cli.build_request(args(action="preview", symbols=["BTCUSDT"],
                                     duration_seconds=90, **mutation))
    assert preview["symbols"] == ["BTCUSDT"]
    assert "digest" not in preview and "reason" not in preview
    with pytest.raises(ValueError):
        cli.build_request(args(action="confirm", digest="bad", **mutation))
    with pytest.raises(ValueError):
        cli.build_request(args(action="stop", reason="stop", **(mutation | {"expires_at": "2026-01-01"})))
    with pytest.raises(ValueError):
        cli.build_request(args(action="health", request_id=mutation["request_id"]))
    with pytest.raises(ValueError):
        cli.build_request(args(action="pause", **mutation))


class Client:
    def __init__(self, response=b'{"ok":true}\n', uid=123):
        self.response = response
        self.uid = uid
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def settimeout(self, seconds):
        assert seconds == cli.TIMEOUT_SECONDS

    def connect(self, path):
        assert path == cli.SOCKET_PATH

    def getsockopt(self, *args):
        return struct.pack("3i", 99, self.uid, 99)

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        part, self.response = self.response[:size], self.response[size:]
        return part


def configure(monkeypatch, client, mode=stat.S_IFSOCK):
    monkeypatch.setattr(cli, "os", SimpleNamespace(lstat=lambda path: SimpleNamespace(st_mode=mode)))
    monkeypatch.setattr(cli, "_service_uid", lambda: 123)
    monkeypatch.setattr(cli, "socket", SimpleNamespace(
        AF_UNIX=1, SOCK_STREAM=2, SOL_SOCKET=3, SO_PEERCRED=4,
        socket=lambda *args: client,
    ))


def test_peer_and_frame_validation(monkeypatch):
    client = Client()
    configure(monkeypatch, client)
    assert cli.exchange({"action": "status", "run_id": "r"}) == {"ok": True}
    assert json.loads(client.sent[0]) == {"action": "status", "run_id": "r"}
    assert client.sent[0].endswith(b"\n")
    client.uid = 456
    client.sent.clear()
    with pytest.raises(PermissionError):
        cli.exchange({"action": "status"})
    assert not client.sent
    configure(monkeypatch, Client(), stat.S_IFREG)
    with pytest.raises(ValueError, match="not a socket"):
        cli.exchange({})


@pytest.mark.parametrize("response", [b'{"ok":true}', b'{"ok":"yes"}\n',
                                       b"x" * (cli.MAX_RESPONSE + 1)],
                         ids=["incomplete", "invalid-type", "oversized"])
def test_rejects_invalid_or_oversized_response(monkeypatch, response):
    configure(monkeypatch, Client(response))
    with pytest.raises(ValueError):
        cli.exchange({"action": "status"})
    with pytest.raises(ValueError, match="request exceeds"):
        cli.exchange({"data": "x" * cli.MAX_REQUEST})
