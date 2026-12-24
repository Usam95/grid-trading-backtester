"""Send one bounded global STOP to the local Paper and recorded Testnet sockets."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import socket
import sys
from uuid import UUID, uuid5


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if __name__ in ("__main__", "__mp_main__"):
    sys.dont_write_bytecode = True

from combined_control import CombinedStopCoordinator  # noqa: E402
import paper_cli  # noqa: E402
import recorded_operator  # noqa: E402


def _service_uid(user: str) -> int:
    if not isinstance(user, str) or not user:
        raise ValueError("service account name is required")
    import pwd

    return pwd.getpwnam(user).pw_uid


def _confirmation_id(preview_id: str) -> str:
    preview_uuid = UUID(preview_id)
    return str(uuid5(preview_uuid, "recorded-testnet-stop-confirm"))


class LocalSocketStops:
    """Use each fixture's production local socket client and peer check."""

    def __init__(self, *, paper_socket: Path, paper_server_user: str,
                 paper_run_id: str, testnet_socket: Path, testnet_server_user: str,
                 testnet_run_id: str):
        self.paper_socket = Path(paper_socket)
        self.paper_server_user = paper_server_user
        self.paper_run_id = paper_run_id
        self.testnet_socket = Path(testnet_socket)
        self.testnet_server_user = testnet_server_user
        self.testnet_run_id = testnet_run_id

    def paper(self, *, request_id: str, reason: str, expires_at: str) -> dict:
        # paper_cli.exchange checks SO_PEERCRED against the configured system
        # account before sending this account-scoped stop request.
        paper_cli.SOCKET_PATH = str(self.paper_socket)
        paper_cli.SERVICE_USER = self.paper_server_user
        return paper_cli.exchange({"action": "stop", "run_id": self.paper_run_id,
                                   "request_id": request_id, "reason": reason,
                                   "expires_at": expires_at})

    def testnet(self, *, request_id: str, reason: str, expires_at: str) -> dict:
        # Bind the expected peer to the configured OS service account; the
        # socket path's current owner is not itself an identity authority.
        if self.testnet_socket.is_symlink() or not self.testnet_socket.is_socket():
            raise ValueError("recorded Testnet endpoint is not a Unix socket")
        server_uid = _service_uid(self.testnet_server_user)
        preview = recorded_operator.exchange(self.testnet_socket, server_uid, {
            "action": "preview", "run_id": self.testnet_run_id,
            "request_id": request_id, "target": "stop", "reason": reason,
            "expires_at": expires_at,
        })
        if not preview.get("ok"):
            return {"ok": False, "phase": "preview_rejected"}
        fields = ("preview_id", "digest", "nonce")
        if any(not isinstance(preview.get(field), str) or not preview[field] for field in fields):
            raise ValueError("recorded Testnet STOP preview omitted confirmation fields")
        try:
            preview_id = str(UUID(preview["preview_id"]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("recorded Testnet preview ID is invalid") from exc
        confirm_id = _confirmation_id(preview_id)
        # Confirmation consumes the preview's one-time nonce and request ID.
        return recorded_operator.exchange(self.testnet_socket, server_uid, {
            "action": "confirm", "run_id": self.testnet_run_id,
            "request_id": confirm_id, "preview_id": preview_id,
            "digest": preview["digest"], "nonce": preview["nonce"],
        })


def run(*, database: Path, request_id: str, reason: str, expires_at: str,
        paper_socket: Path, paper_server_user: str, paper_run_id: str,
        testnet_socket: Path, testnet_server_user: str, testnet_run_id: str,
        ack_timeout_seconds: float = 15) -> dict:
    if sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeError("global fixture STOP requires Linux SO_PEERCRED")
    try:
        request_id = str(UUID(request_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("request ID must be a UUID") from exc
    if not paper_server_user or not paper_run_id or not testnet_server_user or not testnet_run_id:
        raise ValueError("both runtime run IDs and both service account names are required")
    if not 0 < ack_timeout_seconds <= 30:
        raise ValueError("acknowledgement timeout must be in (0, 30]")
    transports = LocalSocketStops(
        paper_socket=paper_socket, paper_server_user=paper_server_user,
        paper_run_id=paper_run_id, testnet_socket=testnet_socket,
        testnet_server_user=testnet_server_user, testnet_run_id=testnet_run_id,
    )
    coordinator = CombinedStopCoordinator(
        database, transports.paper, transports.testnet,
        timeout_seconds=ack_timeout_seconds,
    )
    return coordinator.request(request_id, reason, expires_at)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path,
                        help="durable coordinator SQLite path")
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--expires-at", required=True, help="UTC ISO timestamp, at most five minutes ahead")
    parser.add_argument("--paper-socket", type=Path, default=Path("/run/gridlab-paper/operator.sock"))
    parser.add_argument("--paper-server-user", default="gridlab-paper")
    parser.add_argument("--paper-run-id", required=True)
    parser.add_argument("--testnet-socket", type=Path, required=True)
    parser.add_argument("--testnet-server-user", default="gridlab-testnet")
    parser.add_argument("--testnet-run-id", required=True)
    parser.add_argument("--ack-timeout-seconds", type=float, default=15,
                        help="combined acknowledgement deadline (maximum 30 seconds)")
    args = parser.parse_args(argv)
    try:
        result = run(database=args.database, request_id=args.request_id,
                     reason=args.reason, expires_at=args.expires_at,
                     paper_socket=args.paper_socket, paper_server_user=args.paper_server_user,
                     paper_run_id=args.paper_run_id, testnet_socket=args.testnet_socket,
                     testnet_server_user=args.testnet_server_user,
                     testnet_run_id=args.testnet_run_id,
                     ack_timeout_seconds=args.ack_timeout_seconds)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result["status"] == "acknowledged" else 1


if __name__ == "__main__":
    raise SystemExit(main())
