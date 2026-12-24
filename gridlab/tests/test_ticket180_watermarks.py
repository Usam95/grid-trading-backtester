import json
import sqlite3

import pytest

from gridlab.runtime.capture_watermarks import record_watermarks, verify_watermarks
from gridlab.runtime.paper_campaign_session import PaperRuntimeSession
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from test_ticket181_campaign import preview
from test_ticket181_preflight import NOW
from test_ticket168_testnet_shared_admission import _open_store


def test_paper_runtime_snapshot_binds_grid_and_stopped_grant(tmp_path):
    request = preview(2)
    directory = tmp_path / "paper"
    session = PaperRuntimeSession.create(directory, request, confirmation=request.digest, now=NOW,
                                         source_identity="sha256:" + "1" * 64,
                                         build_identity="sha256:" + "2" * 64)
    grid = session.runtimes["BTCUSDT"]
    run = grid.seed.run_id
    generation = next(plan.generation_identity for plan in request.plans if plan.symbol == "BTCUSDT")
    path = directory / "BTCUSDT.sqlite3"
    control = directory / "grants.sqlite3"
    kwargs = dict(mode="paper", campaign_id=run, generation_id=generation, control_path=control)
    assert not record_watermarks(path, **kwargs)["terminal_boundary_observed"]
    session.stop(reason="fixture")
    watermark = record_watermarks(path, **kwargs)
    assert watermark["terminal_boundary_observed"]
    assert watermark["tables"]["runtime_journal"]["rows"] >= 0
    assert verify_watermarks(path, watermark, control_path=control)
    assert "fixture" not in json.dumps(watermark)
    with pytest.raises(ValueError, match="identity"):
        record_watermarks(path, **(kwargs | {"generation_id": "wrong"}))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE runtime_metadata SET seed_id='changed'")
    with pytest.raises(ValueError, match="differs"):
        verify_watermarks(path, watermark, control_path=control)


def test_paper_watermark_accepts_hourly_capture_above_diagnostic_limit(tmp_path):
    request = preview(2)
    directory = tmp_path / "paper-large-capture"
    session = PaperRuntimeSession.create(directory, request, confirmation=request.digest, now=NOW,
                                         source_identity="sha256:" + "1" * 64,
                                         build_identity="sha256:" + "2" * 64)
    grid = session.runtimes["BTCUSDT"]
    run = grid.seed.run_id
    generation = next(plan.generation_identity for plan in request.plans if plan.symbol == "BTCUSDT")
    path = directory / "BTCUSDT.sqlite3"
    control = directory / "grants.sqlite3"
    session.stop(reason="fixture")

    item_json = json.dumps({"payload": "x" * (1024 * 1024 - 20)})
    with sqlite3.connect(path) as db:
        db.executemany(
            """INSERT INTO runtime_ingress (
                   item_id, source_system, source_stream, source_generation_identity,
                   source_event_key, admitted_at, item_json, item_bytes
               ) VALUES (?, 'fixture', 'trade', ?, ?, ?, ?, ?)""",
            [
                (f"large-{index}", generation, f"large-event-{index}", str(NOW),
                 item_json, len(item_json.encode()))
                for index in range(65)
            ],
        )

    watermark = record_watermarks(
        path, mode="paper", campaign_id=run, generation_id=generation, control_path=control
    )
    assert watermark["tables"]["runtime_ingress"]["rows"] >= 65
    assert "unprocessed_paper_ingress" in watermark["issues"]


def test_testnet_snapshot_binds_postings_and_detects_missing_tail(tmp_path):
    path = tmp_path / "testnet.sqlite3"
    _, store = _open_store(path)
    SQLiteTestnetCampaignSettlementStore(path)
    store.request_stop(grid_id=None, requested_at=NOW)
    kwargs = dict(mode="testnet", campaign_id="campaign-v1", generation_id="generation-v1")
    watermark = record_watermarks(path, **kwargs)
    assert watermark["terminal_boundary_observed"]
    assert verify_watermarks(path, watermark)
    with pytest.raises(ValueError, match="identity"):
        record_watermarks(path, **(kwargs | {"generation_id": "wrong"}))
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM testnet_admission_posting_batches WHERE allocation_id="
                   "(SELECT allocation_id FROM testnet_admission_posting_batches LIMIT 1)")
    incomplete = record_watermarks(path, **kwargs)
    assert not incomplete["complete"]
    assert "projection_watermark_mismatch" in incomplete["issues"]
    with pytest.raises(ValueError, match="differs"):
        verify_watermarks(path, watermark)
