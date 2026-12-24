"""Bind the executable offline Testnet rehearsal to a Linux operator.

Run only in the isolated Linux test environment with recorded transports.
No credential file, endpoint override, or external campaign path is accepted.
"""

import json
import os
from pathlib import Path
import socket
import sys
import threading
import time


class RecordedBudget:
    """Reserve each fixture call before dispatch, including retries and closeout."""

    def __init__(self, capacity, *, calls=128):
        from combined_budget import validate_combined_budget

        if type(calls) is not int or calls <= 0:
            raise ValueError("invalid call budget")
        # Synthetic cost per call. This is deliberately separate from exchange weights.
        self.plan = validate_combined_budget(
            symbols=2, paper_duration_ms=180000, testnet_purpose="strategy_run",
            testnet_duration_seconds=4, requested_overlap_seconds=4,
            testnet_request_weight_per_minute=calls * 32, testnet_connections=3,
            capacity_evidence=capacity)
        self.limit = calls
        self.used = 0
        self.lock = threading.Lock()

    def admit(self):
        with self.lock:
            if self.used >= self.limit:
                raise ValueError("recorded request budget exhausted")
            self.used += 1


def authorize(directory, digest, endpoint, operator_uid, plan):
    from gridlab.runtime.testnet_campaign_application import main
    from recorded_operator import RecordedOperator, serve_client

    run = "real-io-rehearsal"
    recording = {"schema": "recorded-testnet-operator/v1", "run_id": run,
                 "evidence_class": "synthetic-recorded",
                 "grids": {symbol: {"status": "preview", "health": {
                     "preview_set_digest": digest, "duration_seconds": 4, "budget": plan}}
                     for symbol in ("BTCUSDT", "ETHUSDT")}}
    policy = {"schema": "recorded-testnet-operators/v1",
              "runs": {run: {"account_uids": [operator_uid], "grid_uids": {}}}}
    controller = RecordedOperator(directory.parent / "operator.sqlite3", recording, policy)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(endpoint))
        endpoint.chmod(0o660)
        server.listen(4)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            server.settimeout(max(0.01, deadline - time.monotonic()))
            conn, _ = server.accept()
            with conn:
                serve_client(conn, controller)
            if all(g["operator_control"] == "start_authorized"
                   for g in controller.status()["grids"].values()):
                if main(["start", "--directory", str(directory), "--preview-digest", digest,
                         "--operator", f"linux-uid:{operator_uid}"]) != 0:
                    raise RuntimeError("recorded START refused")
                return
        raise TimeoutError("no scoped confirmation")


def stop_campaign(directory, now, endpoint, operator_uid):
    from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
    from recorded_operator import RecordedOperator, serve_client

    account = SQLiteTestnetAdmissionStore(directory / "campaign.sqlite3")

    class StopOnly(RecordedOperator):
        def request(self, uid, request):
            if request.get("grid") is not None or (
                    request.get("action") == "preview" and request.get("target") != "stop"):
                raise ValueError("account STOP only")
            outcome = super().request(uid, request)
            if outcome.get("phase") == "recorded_stop":
                account.request_stop(grid_id=None, requested_at=now)
            return outcome

    run = "real-io-rehearsal"
    controller = StopOnly(
        directory.parent / "stop.sqlite3",
        {"run_id": run, "grids": {s: {"status": "active", "health": {}}
                                  for s in ("BTCUSDT", "ETHUSDT")}},
        {"schema": "recorded-testnet-operators/v1",
         "runs": {run: {"account_uids": [operator_uid], "grid_uids": {}}}})
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(endpoint))
        endpoint.chmod(0o660)
        server.listen(4)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            server.settimeout(max(0.01, deadline - time.monotonic()))
            conn, _ = server.accept()
            with conn:
                serve_client(conn, controller)
            if all(g["operator_control"] == "stop" for g in controller.status()["grids"].values()):
                return
        raise TimeoutError("no scoped STOP")


def run():
    if sys.platform != "linux" or not sys.flags.isolated or os.getuid() == 0 or not __debug__:
        raise RuntimeError("requires isolated Linux test environment with assertions")
    import pwd
    import pytest

    state = Path(os.environ["STATE_DIRECTORY"])
    runtime = Path(os.environ["RUNTIME_DIRECTORY"])
    if (not state.name.startswith("gridlab-replay-") or state.name != runtime.name
            or any(state.iterdir()) or os.getuid() != pwd.getpwnam("gridlab-testnet").pw_uid
            or set(os.listdir("/sys/class/net")) != {"lo"}):
        raise RuntimeError("requires fresh private offline fixture service")
    uid = pwd.getpwnam("gridlab-operator").pw_uid
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path.cwd() / "gridlab/tests")]
    from test_testnet_executable_transport_rehearsal import run_recorded_campaign
    from combined_budget import CapacityEvidence

    budget = RecordedBudget(CapacityEvidence("fixture-7000", "injected test ceiling", 7000, 15))

    with pytest.MonkeyPatch.context() as patch:
        report = run_recorded_campaign(
            patch, state, confirm=lambda directory, digest:
            authorize(directory, digest, runtime / "operator.sock", uid, budget.plan),
            admit_request=budget.admit,
            stop=(lambda directory, now: stop_campaign(directory, now, runtime / "stop.sock", uid))
            if sys.argv[1:] == ["--operator-stop"] else None)
    if report["venue_request_count"] != budget.used:
        raise RuntimeError("unmetered recorded request")
    status = report.pop("status")
    if status["state"] != "STOPPED" or not status["reconciled"] or status["order_authority"]:
        raise RuntimeError("recorded campaign did not reconcile")
    print(json.dumps({**report, "state": status["state"], "reason": status["reason"], "reconciled": True,
                      "qualification": False, "evidence_class": "recorded-offline"}))


if __name__ == "__main__":
    run()
