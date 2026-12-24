"""Exercise the verified Paper operator Controller over a local Unix socket.

All exchange history is deterministic fixture data. A real PaperRuntimeSession
and real grid runtimes are opened, but no feed worker or network transport runs.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import threading
from uuid import uuid4

SYMBOLS = ("BTCUSDT", "ETHUSDT")
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
MAX_STATE_BYTES = 16 * 1024 * 1024


class DeterministicPaperTransport:
    """Recorded response fixture satisfying Paper preflight without sockets."""

    def __init__(self):
        self.calls = []

    def get(self, *, path, timeout_seconds, max_response_bytes):
        from gridlab.runtime.binance_public import BinanceHttpResponse

        del timeout_seconds, max_response_bytes
        self.calls.append(path)
        if path == "/api/v3/time":
            data = {"serverTime": int(NOW.timestamp() * 1000)}
        else:
            symbol = path.split("=")[-1]
            data = {"symbols": [{
                "symbol": symbol,
                "status": "TRADING",
                "baseAsset": symbol.removesuffix("USDT"),
                "quoteAsset": "USDT",
                "isSpotTradingAllowed": True,
                "orderTypes": ["LIMIT", "LIMIT_MAKER"],
                "filters": [
                    {"filterType": "PRICE_FILTER", "minPrice": "0.01",
                     "maxPrice": "10000000", "tickSize": "0.01"},
                    {"filterType": "LOT_SIZE", "minQty": "0.00001",
                     "maxQty": "9000", "stepSize": "0.00001"},
                    {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
                ],
            }]}
        return BinanceHttpResponse(200, {}, json.dumps(data).encode())

    def get_klines(self, *, symbol, interval, limit, timeout_seconds, max_response_bytes):
        from gridlab.runtime.binance_public import BinanceHttpResponse

        del interval, limit, timeout_seconds, max_response_bytes
        self.calls.append((symbol, "klines"))
        price = Decimal(100 * (SYMBOLS.index(symbol) + 1))
        rows = []
        for offset in range(-5, 1):
            opened = int((NOW + timedelta(minutes=offset)).timestamp() * 1000)
            rows.append([opened, str(price), str(price + 1), str(price - 1), str(price),
                         "1", opened + 59999, "1", 1, "1", "1", "0"])
        return BinanceHttpResponse(200, {}, json.dumps(rows).encode())


def prepare_recorded(request, transport):
    from gridlab.canonical.events import DomainTime
    from gridlab.runtime.paper_campaign_history import prepare_paper_campaign
    from gridlab.runtime.paper_campaign_preflight import required_launch_budgets

    symbols = tuple(request["symbols"])
    if symbols != SYMBOLS:
        raise ValueError("fixture expects its pinned BTC and ETH grids")
    budgets = required_launch_budgets(len(symbols))
    return prepare_paper_campaign(
        request["run_id"], {symbol: Decimal(75) for symbol in symbols},
        budgets=budgets,
        duration_ms=request["duration_seconds"] * 1000,
        safety_transport=transport, kline_transport=transport,
        wall_clock=lambda: DomainTime(NOW), monotonic=lambda: 0.0,
    )


def build_controller(service, state: Path, policy: dict, identities: dict, *, now=lambda: NOW):
    """Use the real verified Controller and PaperRuntimeSession, without workers."""
    transport = DeterministicPaperTransport()
    controller = service.Controller(state, policy, identities, now=now)

    def prepare(_self, request):
        return prepare_recorded(request, transport)

    def launch(self, uid, run, prepared, symbols, db):
        from gridlab.runtime.paper_campaign_session import PaperRuntimeSession

        del symbols
        prepared.preview.validate_start(prepared.preview.digest, prepared.clock.now())
        path = self.state / run
        path.mkdir(mode=0o700, exist_ok=False)
        db.execute("INSERT INTO launches VALUES(?,?,?,?,?)",
                   (run, prepared.preview.digest, self.identities["source_identity"],
                    self.identities["build_identity"], "fixture-opening"))
        db.commit()
        session = PaperRuntimeSession.create(
            path / "runtime", prepared.preview, confirmation=prepared.preview.digest,
            source_identity=self.identities["source_identity"],
            build_identity=self.identities["build_identity"], now=prepared.clock.now(),
        )
        self.active, self.symbols, self.stops = run, tuple(SYMBOLS), {}
        self.market_clock = prepared.clock
        self.session = session
        self.worker = None
        self.fixture_session = session
        self.fixture_uid = uid

    controller.prepare = prepare.__get__(controller, service.Controller)
    controller.launch = launch.__get__(controller, service.Controller)
    controller.fixture_transport = transport
    return controller


def socket_request(service, controller, request):
    """Run the actual Paper serve_one handler over a Unix socket pair."""
    if not hasattr(socket, "AF_UNIX"):
        # Windows unit tests retain the framing/controller seam only. The
        # executable fixture rejects this path and requires Linux peer creds.
        uid = controller.policy["runs"][request["run_id"]]["account_uids"][0]
        prior_peer_uid = service.peer_uid
        service.peer_uid = lambda _connection: uid

        class InMemoryConnection:
            def __init__(self):
                self.input = BytesIO(json.dumps(request, separators=(",", ":")).encode() + b"\n")
                self.output = bytearray()

            def settimeout(self, _timeout):
                return None

            def makefile(self, _mode):
                return self.input

            def sendall(self, value):
                self.output.extend(value)

        connection = InMemoryConnection()
        try:
            service.serve_one(connection, controller)
        finally:
            service.peer_uid = prior_peer_uid
        return json.loads(bytes(connection.output).split(b"\n", 1)[0])
    client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    errors = []

    def serve():
        try:
            with server:
                service.serve_one(server, controller)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=serve, name="paper-fixture-socket")
    thread.start()
    try:
        with client:
            client.sendall(json.dumps(request, separators=(",", ":")).encode() + b"\n")
            payload = bytearray()
            while b"\n" not in payload:
                chunk = client.recv(min(4096, MAX_STATE_BYTES + 1 - len(payload)))
                if not chunk:
                    raise ValueError("incomplete Paper fixture response")
                payload.extend(chunk)
                if len(payload) > MAX_STATE_BYTES:
                    raise ValueError("Paper fixture response exceeds limit")
    finally:
        thread.join(timeout=5)
    if thread.is_alive() or errors:
        raise RuntimeError("Paper fixture socket handler did not finish cleanly")
    return json.loads(bytes(payload).split(b"\n", 1)[0])


def _request(action, run_id, *, grid=None, **fields):
    request = {"action": action, "run_id": run_id, **fields}
    if grid is not None:
        request["grid"] = grid
    return request


def exercise(service, controller, run_id, account_uid, grid_uid):
    expiry = (NOW + timedelta(minutes=4)).isoformat()
    preview = socket_request(service, controller, _request(
        "preview", run_id, request_id=str(uuid4()), expires_at=expiry,
        symbols=list(SYMBOLS), duration_seconds=180,
    ))
    if not preview.get("ok") or not preview.get("digest"):
        raise RuntimeError(f"Paper preview failed: {preview}")
    confirmed = socket_request(service, controller, _request(
        "confirm", run_id, request_id=str(uuid4()), expires_at=expiry, digest=preview["digest"]
    ))
    if not confirmed.get("ok"):
        raise RuntimeError(f"Paper confirmation failed: {confirmed}")
    health = socket_request(service, controller, _request("health", run_id))
    if not health.get("ok") or set(health.get("grids", {})) != set(SYMBOLS):
        raise RuntimeError(f"Paper health did not expose both grids: {health}")

    pause_id = str(uuid4())
    pause_request = _request("pause", run_id, grid="ETHUSDT", request_id=pause_id,
                             expires_at=expiry, reason="recorded fixture grid pause")
    paused = socket_request(service, controller, pause_request)
    if not paused.get("ok") or not paused.get("applied"):
        raise RuntimeError(f"Paper grid pause failed: {paused}")
    pause_replay = socket_request(service, controller, pause_request)
    if pause_replay != paused:
        raise RuntimeError("Paper grid pause replay was not idempotent")
    eth = controller.fixture_session.runtimes["ETHUSDT"]
    if not eth.runtime.projection().operator_paused:
        raise RuntimeError("Paper runtime did not persist grid pause")

    grid_stop = socket_request(service, controller, _request(
        "stop", run_id, grid="BTCUSDT", request_id=str(uuid4()), expires_at=expiry,
        reason="recorded fixture grid stop",
    ))
    if not grid_stop.get("ok") or not controller.fixture_session.stops["BTCUSDT"].is_set():
        raise RuntimeError(f"Paper grid STOP failed: {grid_stop}")
    account_stop = socket_request(service, controller, _request(
        "stop", run_id, request_id=str(uuid4()), expires_at=expiry,
        reason="recorded fixture account stop",
    ))
    if not account_stop.get("ok") or not all(event.is_set() for event in controller.fixture_session.stops.values()):
        raise RuntimeError(f"Paper account STOP failed: {account_stop}")
    with sqlite3.connect(controller.fixture_session.path) as db:
        phase = db.execute("SELECT phase FROM campaign").fetchone()[0]
        stopped = db.execute("SELECT symbol,stopped FROM grants ORDER BY symbol").fetchall()
    if phase != "stopped" or stopped != [(symbol, 1) for symbol in sorted(SYMBOLS)]:
        raise RuntimeError("Paper account STOP was not durable in the real session journal")
    return {"preview_digest": preview["digest"], "health_grids": len(health["grids"]),
            "pause_acknowledgement": paused["acknowledgements"], "grid_stop": grid_stop["ok"],
            "account_stop": account_stop["ok"], "session_phase": phase}


def load_verified_controller(root: Path):
    root = Path(root).resolve(strict=True)
    sys.path.insert(0, str(root))
    from paper_release import verify_release

    identities = verify_release(root)
    import paper_service

    policy_path = root / "paper-policy.json"
    if policy_path.is_symlink() or policy_path.stat().st_size > MAX_STATE_BYTES:
        raise ValueError("unsafe installed Paper policy")
    policy = json.loads(policy_path.read_text(encoding="utf-8"), object_pairs_hook=paper_service.unique)
    run_id = next(iter(policy["runs"]))
    account_uids = policy["runs"][run_id]["account_uids"]
    account_uid = os.getuid()
    if account_uid not in account_uids:
        raise PermissionError("fixture caller is not an installed Paper account operator")
    grid_uid = account_uid
    state = Path(tempfile.mkdtemp(prefix="gridlab-paper-socket-fixture-"))
    controller = build_controller(paper_service, state, policy, identities)
    return paper_service, controller, run_id, account_uid, grid_uid, state, identities


def run(root: Path) -> dict:
    if sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED") or os.getuid() == 0:
        raise RuntimeError("run with the installed verified release as an authorized non-root Linux operator")
    service, controller, run_id, account_uid, grid_uid, state, identities = load_verified_controller(root)
    try:
        result = exercise(service, controller, run_id, account_uid, grid_uid)
        return {"evidence_class": "offline-deterministic-recorded-inputs",
                "live_actions_enabled": False, "release": identities,
                "operator_uid": account_uid, "result": result}
    finally:
        if controller.session is not None:
            controller.session = None
        # State is a disposable local fixture; only remove files below its newly-created temp root.
        import shutil
        shutil.rmtree(state)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -I fixture_paper.py /opt/gridlab-paper/current")
    print(json.dumps(run(Path(sys.argv[1])), sort_keys=True, indent=2))
