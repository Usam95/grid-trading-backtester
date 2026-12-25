"""Frozen-by-default Linux Engineering Paper operator service."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import stat
import struct
import sys
import threading
from uuid import UUID

ROOT = Path(__file__).resolve().parent
if __name__ in ("__main__", "__mp_main__"):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
STATE = Path("/var/lib/gridlab-paper")
SOCKET = Path("/run/gridlab-paper/operator.sock")
SYMBOLS = {"BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"}
READS = {"health", "status", "incidents"}
FIELDS = {"preview": {"symbols", "duration_seconds"}, "confirm": {"digest"},
          "stop": {"reason"}, "pause": {"reason"}}


def utc():
    return datetime.now(timezone.utc)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def validate_policy(document):
    if (set(document) != {"schema", "runs"} or document["schema"] != "paper-operators/v1"
            or not isinstance(document["runs"], dict) or not document["runs"]):
        raise ValueError("invalid operator policy")
    for run, grants in document["runs"].items():
        if (not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", run)
                or set(grants) != {"account_uids", "grid_uids"}
                or not isinstance(grants["grid_uids"], dict)
                or not set(grants["grid_uids"]) <= SYMBOLS):
            raise ValueError("invalid scope")
        for uids in (grants["account_uids"], *grants["grid_uids"].values()):
            if (not isinstance(uids, list) or not uids or
                    any(type(uid) is not int or not 0 < uid < 2**32-1 for uid in uids)):
                raise ValueError("invalid operator UID")
    return document


def authorize(policy, uid, request):
    run, action, symbol = request.get("run_id"), request.get("action"), request.get("grid")
    grants = policy["runs"].get(run)
    if not grants or (uid not in grants["account_uids"]
                      and uid not in grants["grid_uids"].get(symbol, [])):
        raise PermissionError("unauthorized operator scope")
    fields = {"run_id", "action"}
    if "grid" in request:
        if symbol not in SYMBOLS or action in ("preview", "confirm"):
            raise ValueError("invalid grid")
        fields.add("grid")
    if action not in READS:
        if action not in FIELDS:
            raise ValueError("unsupported action")
        fields.update(FIELDS[action], {"request_id", "expires_at"})
    if fields != set(request):
        raise ValueError("unexpected command fields")
    if action == "preview":
        symbols = request["symbols"]
        seconds = request["duration_seconds"]
        if (not isinstance(symbols, list) or len(symbols) not in (1, 2, 5)
                or len(set(symbols)) != len(symbols) or not set(symbols) <= SYMBOLS
                or type(seconds) is not int or not 1 <= seconds <= 86400):
            raise ValueError("invalid preview")
    if action in ("stop", "pause"):
        reason = request["reason"]
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 160 or not reason.isprintable():
            raise ValueError("invalid reason")
    return run, action, symbol


def freshness(path, now):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
        row = db.execute(
            "SELECT d.item_json,a.item_json FROM paper_current_evidence e "
            "LEFT JOIN runtime_journal d ON d.ingress_sequence=e.depth_ingress "
            "LEFT JOIN runtime_journal a ON a.ingress_sequence=e.aggregate_ingress "
            "WHERE e.singleton=1"
        ).fetchone()
        result = {}
        for key, raw in zip(("quote_age_ms", "trade_age_ms"), row or (None, None)):
            stamp = json.loads(raw)["event"]["event_time"] if raw else None
            result[key.removesuffix("_age_ms")+"_at"] = stamp
            event = datetime.fromisoformat(stamp) if stamp else None
            result[key] = ((now-event)//timedelta(milliseconds=1)
                           if now is not None and event is not None and now >= event else None)
        return result


def campaign_outcome_payload(
    *, run_id, preview_digest, duration_ms, source_identity, build_identity, worker_results
):
    """Keep normal worker exits inspectable after the campaign is sealed."""
    return {
        "schema": "paper-campaign-outcome/v1",
        "run_id": run_id,
        "preview_digest": preview_digest,
        "duration_ms": duration_ms,
        "source_identity": source_identity,
        "build_identity": build_identity,
        "worker_results": {
            symbol: {
                "stop_reason": result.stop_reason,
                "start_confirmed": result.start_confirmed,
                "paper_dispatches": result.paper_dispatches,
                "records_seen": result.records_seen,
                "trade_freshness_pauses": result.trade_freshness_pauses,
            }
            for symbol, result in sorted(worker_results.items())
        },
    }


class Controller:
    """One serialized operator endpoint. Only runtime APIs can mutate grid journals."""

    def __init__(self, state, policy, release, *, now=utc):
        self.state, self.policy, self.now = state, validate_policy(policy), now
        self.identities = {key:release[key] for key in ("source_identity", "build_identity")}
        self.pending = self.session = self.active = self.worker = None
        self.market_clock = None
        self.lock = threading.RLock()
        self.stops = {}
        self.recovery_required = {}
        self.db = state / "commands.sqlite3"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, uid INTEGER, "
                       "run TEXT, command TEXT, received TEXT, result TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS launches(run TEXT PRIMARY KEY, preview TEXT, "
                       "source TEXT, build TEXT, outcome TEXT)")
            db.execute("UPDATE commands SET result=? WHERE result IS NULL",
                       (json.dumps({"ok": False, "error": "interrupted"}),))
        self.recover()

    def recover(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            for run, digest, source, build, phase in db.execute("SELECT * FROM launches").fetchall():
                if phase == "closed":
                    continue
                if (run not in self.policy["runs"] or source != self.identities["source_identity"]
                        or build != self.identities["build_identity"]):
                    self.recovery_required[run] = "incompatible_frozen_release"
                    continue
                from gridlab.canonical.events import DomainTime
                from gridlab.runtime.paper_campaign_recovery import recover_stopped_campaign

                try:
                    recover_stopped_campaign(self.state/run/"runtime", expected_digest=digest,
                                             source_identity=source, build_identity=build,
                                             clock=lambda: DomainTime(self.now()))
                except Exception as error:
                    # Preserve the run for matching-release recovery while keeping
                    # unrelated, fresh run IDs available through the service.
                    self.recovery_required[run] = type(error).__name__
                    continue
                db.execute("UPDATE launches SET outcome='closed' WHERE run=?", (run,))

    def request(self, uid, request):
        run, action, grid = authorize(self.policy, uid, request)
        if run in self.recovery_required:
            if action in READS:
                return self.status(run, grid, action)
            return {"ok": False, "error": "recovery_required", "run_id": run}
        with self.lock:
            if action in READS:
                return self.status(run, grid, action)
            key = request["request_id"]
            if not isinstance(key, str) or str(UUID(key)) != key:
                raise ValueError("invalid request ID")
            raw = json.dumps(request, sort_keys=True, allow_nan=False)
            with closing(sqlite3.connect(self.db)) as db:
                prior = db.execute("SELECT uid,command,result FROM commands WHERE id=?", (key,)).fetchone()
                if prior:
                    if prior[:2] != (uid, raw) or not prior[2]:
                        raise ValueError("conflicting request")
                    return json.loads(prior[2])
                now = self.now()
                expiry = datetime.fromisoformat(request["expires_at"])
                if expiry.utcoffset() != timedelta(0) or not now < expiry <= now+timedelta(minutes=5):
                    raise ValueError("invalid expiry")
                db.execute("INSERT INTO commands VALUES(?,?,?,?,?,NULL)",
                           (key, uid, run, raw, now.isoformat()))
                db.commit()
                try:
                    result = self.apply(uid, run, action, grid, request, expiry, db)
                except Exception:
                    db.execute("UPDATE commands SET result=? WHERE id=?",
                               (json.dumps({"ok":False,"error":"refused"}), key))
                    db.commit()
                    raise
                result.update(ok=True, request_id=key)
                db.execute("UPDATE commands SET result=? WHERE id=?", (json.dumps(result), key))
                db.commit()
                return result

    def prepare(self, request):
        from gridlab.runtime.paper_campaign_history import prepare_paper_campaign
        from gridlab.runtime.paper_campaign_preflight import PaperCampaignBudgets

        return prepare_paper_campaign(
            request["run_id"], {s:Decimal(75) for s in request["symbols"]},
            budgets=PaperCampaignBudgets(25, 6603, 110000, 256 * 1024 * 1024, 225),
            duration_ms=request["duration_seconds"]*1000,
        )

    def apply(self, uid, run, action, grid, request, expiry, db):
        if action == "preview":
            if self.active or (self.state/run).exists():
                raise ValueError("already launched")
            self.pending = None
            prepared = self.prepare(request)
            if self.now() >= expiry:
                raise ValueError("preview expired")
            payload = [uid, request, prepared.preview.digest, self.identities]
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            self.pending = (uid, run, digest, prepared, expiry, request["symbols"])
            return {"digest": digest, "symbols": request["symbols"], "duration_seconds":request["duration_seconds"],
                    "allocation_per_grid_usdt":"75", "release":self.identities}
        if action == "confirm":
            if (self.active or not self.pending or self.pending[:3] != (uid,run,request["digest"])
                    or self.now() >= self.pending[4]):
                raise ValueError("no matching preview")
            prepared, symbols = self.pending[3], self.pending[5]
            self.pending = None
            self.launch(uid, run, prepared, symbols, db)
            return {"phase":"starting"}
        if self.active != run:
            if action == "stop" and self.pending and self.pending[1] == run and grid is None:
                self.pending = None
                return {"phase":"cancelled_preview"}
            raise ValueError("run not active")
        if grid is not None and grid not in self.symbols:
            raise ValueError("unbound grid")
        if action == "stop":
            self.stops[grid] = request["reason"]
            if self.session is not None:
                self.session.stop(grid, reason=request["reason"])
            return {"phase":"stop_requested"}
        if self.session is None or None in self.stops or grid in self.stops:
            raise ValueError("run unavailable")
        return self.pause(uid, request, expiry, [grid] if grid else self.symbols)

    def pause(self, uid, request, expiry, symbols):
        from gridlab.canonical.events import DomainTime
        from gridlab.runtime.isolated import OperatorCommandKind, OperatorCommandRequest

        receipts = {}
        for symbol in symbols:
            if symbol in self.stops:
                continue
            grid = self.session.runtimes[symbol]
            remaining = expiry - self.now()
            now = self.market_clock.now()
            key = request["request_id"]+"-"+symbol
            command = OperatorCommandRequest(
                "operator-command-request/v1", OperatorCommandKind.PAUSE, f"linux-uid:{uid}",
                "ENGINEERING_PAPER", grid.seed.run_id, key, key, now, DomainTime(now.value + remaining),
            )
            receipt = grid.runtime.admit_operator_command(command, admitted_at=now)
            receipts[symbol] = receipt.lifecycle.value
        return {"acknowledgements": receipts, "applied": bool(receipts) and
                all(value=="APPLIED" for value in receipts.values())}

    def launch(self, uid, run, prepared, symbols, db):
        from gridlab.runtime.paper_campaign_workers import run_isolated_campaign

        preview = prepared.preview
        preview.validate_start(preview.digest, prepared.clock.now())
        path = self.state/run
        path.mkdir(mode=0o700, exist_ok=False)
        db.execute("INSERT INTO launches VALUES(?,?,?,?,?)",
                   (run, preview.digest, self.identities["source_identity"],
                    self.identities["build_identity"], "starting"))
        db.commit()
        self.active, self.symbols, self.stops = run, symbols, {}
        self.market_clock = prepared.clock

        def ready(session):
            with self.lock:
                for symbol, reason in self.stops.items():
                    session.stop(symbol, reason=reason)
                self.session = session

        def execute():
            outcome = "failed"
            try:
                worker_results = run_isolated_campaign(
                    path/"runtime", prepared, confirmation=preview.digest,
                    **self.identities, on_ready=ready, operator_id=f"linux-uid:{uid}"
                )
                from gridlab.runtime.paper_launch import _write_json_atomically

                _write_json_atomically(
                    path/"runtime"/"campaign-outcome.json",
                    campaign_outcome_payload(
                        run_id=run,
                        preview_digest=preview.digest,
                        duration_ms=preview.duration_ms,
                        source_identity=self.identities["source_identity"],
                        build_identity=self.identities["build_identity"],
                        worker_results=worker_results,
                    ),
                )
                outcome = "closed"
            finally:
                with self.lock, closing(sqlite3.connect(self.db)) as conn, conn:
                    self.session = self.active = None
                    conn.execute("UPDATE launches SET outcome=? WHERE run=?", (outcome, run))

        self.worker = threading.Thread(target=execute, name="paper-campaign")
        self.worker.start()

    def status(self, run, grid, action):
        active = run == self.active
        reply = {"ok": True, "phase":"frozen", "run_id":run}
        if run in self.recovery_required:
            reply["phase"] = "recovery_required"
            reply["recovery_error"] = self.recovery_required[run]
        with closing(sqlite3.connect(self.db)) as db:
            row = db.execute("SELECT outcome FROM launches WHERE run=?", (run,)).fetchone()
            if row:
                reply["outcome"] = row[0]
            campaign_outcome = self.state/run/"runtime"/"campaign-outcome.json"
            if campaign_outcome.is_file():
                reply["campaign_outcome"] = json.loads(
                    campaign_outcome.read_text(encoding="utf-8")
                )
            if action == "incidents":
                reply["incidents"] = [
                    {"at": at, "action": req["action"], "result":json.loads(result)}
                    for at, raw, result in db.execute(
                        "SELECT received,command,result FROM commands WHERE run=? AND result IS NOT NULL "
                        "ORDER BY rowid DESC LIMIT 50", (run,))
                    if (req := json.loads(raw)).get("grid") == grid and
                    (req["action"] in ("stop","pause") or not json.loads(result)["ok"])
                ]
        if active:
            reply.pop("outcome", None)
            reply["phase"] = "supervised" if self.session else "starting"
            if None in self.stops or grid in self.stops:
                reply["phase"] = "stop_requested"
        if action == "health":
            reply["grids"] = {}
            for symbol in ([grid] if grid else sorted(SYMBOLS)):
                path = self.state/run
                journal = path/"runtime"/(symbol+".sqlite3")
                if journal.is_file():
                    observed = self.market_clock.now().value if active and self.market_clock else None
                    info = freshness(journal, observed)
                    if active and self.session and symbol in self.session.runtimes:
                        projection = self.session.runtimes[symbol].runtime.projection()
                        info["runtime_phase"] = projection.runtime_phase.value
                        info["paused"] = projection.operator_paused
                        info["dispatch_interlock"] = projection.dispatch_interlock_active
                    manifest = path/symbol/"segments.json"
                    info["sealed"] = bool(manifest.exists() and json.loads(manifest.read_text())["complete"])
                    reply["grids"][symbol] = info
        return reply


def peer_uid(conn):
    raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", raw)[1]


def serve_one(conn, controller):
    conn.settimeout(2)
    try:
        uid = peer_uid(conn)
        with conn.makefile("rb") as stream:
            raw = stream.readline(4097)
        if len(raw)>4096 or not raw.endswith(b"\n"):
            raise ValueError("invalid frame")
        request = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if type(request) is not dict:
            raise ValueError("expected object")
        result = controller.request(uid, request)
    except Exception as error:
        result = {"ok":False, "error":type(error).__name__}
    conn.sendall(json.dumps(result, allow_nan=False).encode()+b"\n")


def main():
    if sys.platform != "linux" or os.geteuid()==0 or not sys.flags.isolated:
        raise RuntimeError("Linux isolated non-root Python required")
    from paper_release import verify_release

    release = verify_release(ROOT)
    from gridlab.runtime.paper_campaign_recovery import writer_lease
    policy = json.loads((ROOT/"paper-policy.json").read_text(), object_pairs_hook=unique)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    with writer_lease(STATE, "operator"), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        controller = Controller(STATE, policy, release)
        if SOCKET.exists():
            if not stat.S_ISSOCK(SOCKET.lstat().st_mode):
                raise ValueError("unsafe existing socket path")
            SOCKET.unlink()
        server.bind(str(SOCKET))
        SOCKET.chmod(0o660)
        server.listen(8)
        server.settimeout(0.5)
        try:
            while not stopping.is_set():
                try:
                    conn, _ = server.accept()
                    with conn:
                        serve_one(conn, controller)
                except (TimeoutError, BrokenPipeError, ConnectionResetError):
                    continue
        finally:
            with controller.lock:
                controller.stops[None] = "service_shutdown"
                if controller.session:
                    controller.session.stop(reason="service_shutdown")
            if controller.worker:
                controller.worker.join()
            SOCKET.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
