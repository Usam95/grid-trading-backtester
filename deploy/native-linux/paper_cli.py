#!/usr/bin/env python3
"""Restricted local client for the Engineering Paper operator socket."""

import argparse
from datetime import datetime, timedelta
import json
import os
import re
import socket
import stat
import struct
import sys
from uuid import UUID

SOCKET_PATH = "/run/gridlab-paper/operator.sock"
SERVICE_USER = "gridlab-paper"
MAX_REQUEST = 4096
MAX_RESPONSE = 65536
TIMEOUT_SECONDS = 5
MUTATIONS = {"preview", "confirm", "pause", "stop"}
READS = {"status", "health", "incidents"}


def build_request(args):
    """Construct only the fields supported by this protocol."""
    action = args.action
    if action not in READS | MUTATIONS or not args.run_id:
        raise ValueError("action and run ID are required")
    request = {"action": action, "run_id": args.run_id}
    if args.grid is not None:
        if not re.fullmatch(r"[A-Z0-9]{1,20}", args.grid):
            raise ValueError("invalid grid symbol")
        request["grid"] = args.grid
    if action in MUTATIONS:
        if not args.request_id or not args.expires_at:
            raise ValueError("mutations require request ID and UTC expiry")
        request["request_id"] = str(UUID(args.request_id))
        value = args.expires_at
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.utcoffset() != timedelta(0):
            raise ValueError("expiry must be UTC")
        request["expires_at"] = value
    elif args.request_id is not None or args.expires_at is not None:
        raise ValueError("read actions do not accept mutation fields")
    if action == "confirm":
        if not args.digest or not re.fullmatch(r"[0-9a-f]{64}", args.digest):
            raise ValueError("confirmation requires a SHA256 digest")
        request["digest"] = args.digest
    elif args.digest is not None:
        raise ValueError("digest is only valid for confirmation")
    if action in {"pause", "stop"}:
        if not args.reason or not args.reason.strip():
            raise ValueError("pause and stop require a reason")
        request["reason"] = args.reason
    elif args.reason is not None:
        raise ValueError("reason is only valid for pause or stop")
    if action == "preview":
        if not args.symbols or not args.duration_seconds or args.duration_seconds <= 0:
            raise ValueError("preview requires symbols and a positive duration")
        if any(not re.fullmatch(r"[A-Z0-9]{1,20}", symbol) for symbol in args.symbols):
            raise ValueError("invalid preview symbol")
        request.update(symbols=args.symbols, duration_seconds=args.duration_seconds)
    elif args.symbols is not None or args.duration_seconds is not None:
        raise ValueError("symbols and duration are only valid for preview")
    return request


def _service_uid():
    import pwd

    return pwd.getpwnam(SERVICE_USER).pw_uid


def exchange(request):
    """Send one bounded frame after verifying the server's OS identity."""
    encoded = json.dumps(request, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
    if len(encoded) > MAX_REQUEST:
        raise ValueError("request exceeds byte limit")
    if not stat.S_ISSOCK(os.lstat(SOCKET_PATH).st_mode):
        raise ValueError("operator endpoint is not a socket")
    uid = _service_uid()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(90 if request.get("action") == "preview" else TIMEOUT_SECONDS)
        client.connect(SOCKET_PATH)
        credentials = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, peer_uid, _ = struct.unpack("3i", credentials)
        if peer_uid != uid:
            raise PermissionError("unexpected operator socket peer")
        client.sendall(encoded)
        response = bytearray()
        while b"\n" not in response:
            chunk = client.recv(min(4096, MAX_RESPONSE + 1 - len(response)))
            if not chunk:
                raise ValueError("incomplete operator response")
            response.extend(chunk)
            if len(response) > MAX_RESPONSE:
                raise ValueError("response exceeds byte limit")
        line, trailing = bytes(response).split(b"\n", 1)
        if trailing:
            raise ValueError("unexpected trailing response data")
    result = json.loads(line.decode("utf-8"))
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        raise ValueError("invalid operator response")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=sorted(READS | MUTATIONS))
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--grid")
    parser.add_argument("--request-id")
    parser.add_argument("--expires-at")
    parser.add_argument("--digest")
    parser.add_argument("--reason")
    parser.add_argument("--symbols", nargs="+")
    parser.add_argument("--duration-seconds", type=int)
    args = parser.parse_args(argv)
    try:
        response = exchange(build_request(args))
    except (OSError, ValueError, KeyError, AttributeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(response, sort_keys=True))
    return 0 if response["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
