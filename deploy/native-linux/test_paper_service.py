import json
import socket
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

import paper_service as service

NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)
POLICY = {"schema": "paper-operators/v1", "runs": {
    "pilot": {"account_uids": [1000], "grid_uids": {"ETHUSDT": [1001]}}
}}


def command(action, **fields):
    return dict(action=action, request_id=str(uuid4()), run_id="pilot",
                expires_at=(NOW+timedelta(seconds=30)).isoformat(), **fields)


def new(tmp_path, policy=POLICY):
    return service.Controller(tmp_path, policy, {"source_identity": "sha256:" + "1"*64,
                              "build_identity": "sha256:" + "2"*64}, now=lambda: NOW)


def test_scope_expiry_and_unauthenticated_fields(tmp_path):
    ctl = new(tmp_path)
    for uid, request in (
        (1001, command("stop", reason="halt")),
        (1001, command("stop", grid="BTCUSDT", reason="halt")),
        (1002, {"action":"status", "run_id":"pilot"}),
        (1000, dict(command("stop", reason="halt"), operator_id="root")),
        (1000, dict(command("pause", reason="halt"), expires_at=NOW.isoformat())),
        (1000, dict(command("stop", reason="halt"), run_id="../pilot")),
        (1000, command("preview", symbols=["BTCUSDT"]*2, duration_seconds=10)),
    ):
        with pytest.raises((ValueError, PermissionError)):
            ctl.request(uid, request)
    assert ctl.request(1001, {"action":"status", "run_id":"pilot", "grid":"ETHUSDT"})["phase"] == "frozen"


def test_confirmation_replay_restart_and_scoped_stop(tmp_path, monkeypatch):
    ctl = new(tmp_path)
    digest = "f"*64
    preview = SimpleNamespace(digest="sha256:"+digest)
    monkeypatch.setattr(ctl, "prepare", lambda req: SimpleNamespace(preview=preview))
    calls = []
    monkeypatch.setattr(ctl, "launch", lambda *args: calls.append(args))
    req = command("preview", symbols=["ETHUSDT","BTCUSDT"], duration_seconds=90)
    result = ctl.request(1000, req)
    assert ctl.request(1000, req) == result
    assert len(result["digest"]) == 64
    with pytest.raises(ValueError):
        ctl.request(1000, dict(req, duration_seconds=80))
    wrong = command("confirm", digest="0"*64)
    with pytest.raises(ValueError):
        ctl.request(1000, wrong)
    confirm = command("confirm", digest=result["digest"])
    assert ctl.request(1000, confirm)["ok"]
    assert ctl.request(1000, confirm)["ok"] and len(calls) == 1
    stops = []
    ctl.active, ctl.symbols = "pilot", ["BTCUSDT", "ETHUSDT"]
    ctl.session = SimpleNamespace(stop=lambda symbol, reason: stops.append((symbol, reason)))
    stop = command("stop", grid="ETHUSDT", reason="operator")
    ctl.request(1001, stop)
    ctl.request(1001, stop)
    assert stops == [("ETHUSDT","operator")]
    assert new(tmp_path).request(1000, {"action":"status", "run_id":"pilot"})["phase"] == "frozen"
    assert len(calls) == 1


def test_restart_invalidates_pending_confirmation(tmp_path, monkeypatch):
    ctl = new(tmp_path)
    prepared = SimpleNamespace(preview=SimpleNamespace(digest="sha256:"+"e"*64))
    monkeypatch.setattr(ctl, "prepare", lambda req: prepared)
    result = ctl.request(1000, command("preview", symbols=["ETHUSDT"], duration_seconds=90))
    with pytest.raises(ValueError):
        new(tmp_path).request(1000, command("confirm", digest=result["digest"]))


def test_incompatible_interrupted_release_is_reported_without_disabling_new_runs(tmp_path):
    from contextlib import closing
    import sqlite3

    ctl = new(tmp_path)
    with closing(sqlite3.connect(ctl.db)) as db, db:
        db.execute("INSERT INTO launches VALUES(?,?,?,?,?)", (
            "pilot", "sha256:"+"b"*64, ctl.identities["source_identity"],
            "sha256:"+"c"*64, "starting",
        ))
    policy = {
        **POLICY,
        "runs": {**POLICY["runs"], "fresh": POLICY["runs"]["pilot"]},
    }
    restarted = new(tmp_path, policy)
    status = restarted.request(1000, {"action": "status", "run_id": "pilot"})
    assert status["phase"] == "recovery_required"
    assert status["recovery_error"] == "incompatible_frozen_release"
    refused = restarted.request(
        1000,
        command("preview", symbols=["BTCUSDT"], duration_seconds=3600),
    )
    assert refused == {"ok": False, "error": "recovery_required", "run_id": "pilot"}
    assert restarted.request(1000, {"action": "status", "run_id": "fresh"})["phase"] == "frozen"
    assert not (tmp_path/"pilot").exists()


def test_invalid_interrupted_checkpoint_does_not_take_service_offline(tmp_path):
    from contextlib import closing
    import sqlite3

    ctl = new(tmp_path)
    runtime = tmp_path / "pilot" / "runtime"
    runtime.mkdir(parents=True)
    checkpoint = runtime / "preview.json"
    checkpoint.write_text("{}", encoding="utf-8")
    with closing(sqlite3.connect(ctl.db)) as db, db:
        db.execute("INSERT INTO launches VALUES(?,?,?,?,?)", (
            "pilot", "sha256:"+"b"*64, ctl.identities["source_identity"],
            ctl.identities["build_identity"], "starting",
        ))

    policy = {
        **POLICY,
        "runs": {**POLICY["runs"], "fresh": POLICY["runs"]["pilot"]},
    }
    restarted = new(tmp_path, policy)

    status = restarted.request(1000, {"action": "status", "run_id": "pilot"})
    assert status["phase"] == "recovery_required"
    assert status["recovery_error"] == "ValueError"
    refused = restarted.request(
        1000,
        command("preview", symbols=["BTCUSDT"], duration_seconds=3600),
    )
    assert refused == {"ok": False, "error": "recovery_required", "run_id": "pilot"}
    assert restarted.request(1000, {"action": "status", "run_id": "fresh"})["phase"] == "frozen"
    assert checkpoint.read_text(encoding="utf-8") == "{}"


def test_linux_peer_credentials_and_duplicate_keys(tmp_path):
    if not hasattr(socket, "SO_PEERCRED"):
        pytest.skip("Linux socket credentials")
    import os
    ctl = new(tmp_path)
    client, server = socket.socketpair()
    with client, server:
        client.sendall(b'{"action":"status","action":"health","run_id":"pilot"}\n')
        assert service.peer_uid(server) == os.getuid()
        service.serve_one(server, ctl)
        assert not json.loads(client.recv(1024))["ok"]


def test_health_uses_calibrated_time_only_and_retains_source_timestamp(tmp_path):
    import sqlite3
    from contextlib import closing

    db_path = tmp_path / "market.sqlite3"
    stamp = NOW.isoformat()
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE paper_current_evidence(singleton,depth_ingress,aggregate_ingress)")
        db.execute("INSERT INTO paper_current_evidence VALUES(1,1,NULL)")
        db.execute("CREATE TABLE runtime_journal(ingress_sequence,item_json)")
        db.execute("INSERT INTO runtime_journal VALUES(1,?)",
                   (json.dumps({"event":{"event_time":stamp}}),))
    for now in (None, NOW-timedelta(seconds=32)):
        frozen = service.freshness(db_path, now)
        assert frozen["quote_age_ms"] is None and frozen["quote_at"] == stamp
    assert service.freshness(db_path, NOW+timedelta(milliseconds=700))["quote_age_ms"] == 700


def test_status_reports_persisted_campaign_worker_stop_reason(tmp_path):
    ctl = new(tmp_path)
    runtime = tmp_path/"pilot"/"runtime"
    runtime.mkdir(parents=True)
    result = SimpleNamespace(
        stop_reason="runtime_disabled",
        start_confirmed=True,
        paper_dispatches=1,
        records_seen=3199,
        trade_freshness_pauses=2,
    )
    payload = service.campaign_outcome_payload(
        run_id="pilot",
        preview_digest="sha256:"+"a"*64,
        duration_ms=3_600_000,
        source_identity=ctl.identities["source_identity"],
        build_identity=ctl.identities["build_identity"],
        worker_results={"BTCUSDT": result},
    )
    (runtime/"campaign-outcome.json").write_text(json.dumps(payload), encoding="utf-8")

    status = ctl.request(1000, {"action":"status", "run_id":"pilot"})

    assert status["campaign_outcome"]["worker_results"]["BTCUSDT"] == {
        "stop_reason":"runtime_disabled",
        "start_confirmed":True,
        "paper_dispatches":1,
        "records_seen":3199,
        "trade_freshness_pauses":2,
    }
