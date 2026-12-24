"""Transport-independent coordinator for a global Paper and Testnet STOP."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from queue import Empty, Queue
import sqlite3
import threading
import time
from uuid import UUID


_SCOPES = ("paper", "testnet")
_MAX_REASON = 160
_MAX_LIFETIME = timedelta(minutes=5)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("expiry must be an ISO UTC timestamp")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("expiry must be an ISO UTC timestamp") from exc
    if result.utcoffset() != timedelta(0):
        raise ValueError("expiry must be UTC")
    return result


class CombinedStopCoordinator:
    """Record one global STOP and call both scoped transports independently.

    Each transport is a callable accepting ``request_id``, ``reason`` and
    ``expires_at`` keyword arguments. It must return a mapping with a boolean
    ``ok`` acknowledgement. This coordinator adds no authentication or venue
    authority; callers must provide already-authorized, scoped transports.
    """

    def __init__(self, database: Path, paper_stop, testnet_stop, *,
                 now=utc_now, timeout_seconds: float = 5.0):
        if not callable(paper_stop) or not callable(testnet_stop):
            raise ValueError("both scoped STOP transports are required")
        if not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 30:
            raise ValueError("acknowledgement timeout must be in (0, 30] seconds")
        self.database = Path(database)
        self.transports = {"paper": paper_stop, "testnet": testnet_stop}
        self.now = now
        self.timeout_seconds = float(timeout_seconds)
        self._lock = threading.Lock()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.database) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""CREATE TABLE IF NOT EXISTS combined_stops (
                request_id TEXT PRIMARY KEY,
                reason TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                paper_json TEXT NOT NULL,
                testnet_json TEXT NOT NULL
            )""")

    def request(self, request_id: str, reason: str, expires_at: str) -> dict:
        """Submit once; return durable per-runtime acknowledgements or failures."""
        try:
            request_id = str(UUID(request_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("request_id must be a UUID") from exc
        if (not isinstance(reason, str) or not reason.strip() or len(reason) > _MAX_REASON
                or not reason.isprintable()):
            raise ValueError("reason must be printable text of 1 to 160 characters")
        expires = _utc(expires_at)
        instant = self.now()
        if instant.tzinfo is None or instant.utcoffset() != timedelta(0):
            raise ValueError("coordinator clock must be UTC")
        if expires <= instant or expires > instant + _MAX_LIFETIME:
            raise ValueError("STOP expiry must be in the next five minutes")

        with self._lock:
            with sqlite3.connect(self.database, timeout=5) as db:
                db.execute("PRAGMA synchronous=FULL")
                row = db.execute(
                    "SELECT reason, expires_at, paper_json, testnet_json "
                    "FROM combined_stops WHERE request_id=?", (request_id,)
                ).fetchone()
                if row is not None:
                    if row[:2] != (reason, expires_at):
                        raise ValueError("request_id was already used for a different STOP")
                    return self._result(request_id, row[2], row[3], replayed=True)
                pending = json.dumps({"status": "pending"}, separators=(",", ":"))
                db.execute(
                    "INSERT INTO combined_stops VALUES(?,?,?,?,?,?)",
                    (request_id, reason, expires_at, instant.isoformat(), pending, pending),
                )

            request = {"request_id": request_id, "reason": reason, "expires_at": expires_at}
            # One deadline applies to both concurrently invoked transports.
            # A shared completion queue lets either result be persisted without
            # waiting for the other runtime's socket to return.
            results = Queue()
            deadline = time.monotonic() + self.timeout_seconds
            def invoke(scope):
                try:
                    acknowledgement = self.transports[scope](**request)
                    results.put((scope, time.monotonic(), True, acknowledgement))
                except BaseException as exc:
                    results.put((scope, time.monotonic(), False, type(exc).__name__))
            for scope in _SCOPES:
                threading.Thread(target=invoke, args=(scope,), daemon=True,
                                 name=f"combined-stop-{scope}").start()
            pending_scopes = set(_SCOPES)

            def persist_completion(scope, completed_at, succeeded, payload):
                if scope not in pending_scopes:
                    return
                if completed_at > deadline:
                    outcome = {"status": "timeout"}
                elif not succeeded:
                    outcome = {"status": "transport_error", "error": payload}
                elif not isinstance(payload, dict) or type(payload.get("ok")) is not bool:
                    outcome = {"status": "invalid_acknowledgement"}
                else:
                    safe_ack = {"ok": payload["ok"]}
                    phase = payload.get("phase")
                    if isinstance(phase, str) and phase.isprintable() and len(phase) <= 80:
                        safe_ack["phase"] = phase
                    outcome = {"status": "acknowledged" if safe_ack["ok"] else "rejected",
                               "acknowledgement": safe_ack}
                self._save_scope(request_id, scope, outcome)
                pending_scopes.remove(scope)

            while pending_scopes:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    completion = results.get(timeout=remaining)
                except Empty:
                    break
                persist_completion(*completion)

            # A transport can finish between the timeout wake-up and this drain.
            # Its own completion timestamp, not dequeue order, decides whether
            # it met the shared deadline.
            while True:
                try:
                    completion = results.get_nowait()
                except Empty:
                    break
                persist_completion(*completion)
            for scope in tuple(pending_scopes):
                self._save_scope(request_id, scope, {"status": "timeout"})
                pending_scopes.remove(scope)
            return self.get(request_id)

    def _save_scope(self, request_id: str, scope: str, outcome: dict) -> None:
        with sqlite3.connect(self.database, timeout=5) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute(f"UPDATE combined_stops SET {scope}_json=? WHERE request_id=?",
                       (json.dumps(outcome, sort_keys=True, separators=(",", ":")), request_id))

    @staticmethod
    def _result(request_id: str, paper_json: str, testnet_json: str, *, replayed=False) -> dict:
        outcomes = {"paper": json.loads(paper_json), "testnet": json.loads(testnet_json)}
        states = {item["status"] for item in outcomes.values()}
        status = ("in_progress" if "pending" in states else
                  "acknowledged" if states == {"acknowledged"} else "partial_failure")
        return {"request_id": request_id, "status": status,
                "replayed": replayed, "runtimes": outcomes}

    def get(self, request_id: str) -> dict:
        """Read durable outcomes without invoking either scoped transport."""
        request_id = str(UUID(request_id))
        with sqlite3.connect(self.database, timeout=5) as db:
            row = db.execute("SELECT paper_json,testnet_json FROM combined_stops WHERE request_id=?",
                             (request_id,)).fetchone()
        if row is None:
            raise KeyError(request_id)
        return self._result(request_id, row[0], row[1])
