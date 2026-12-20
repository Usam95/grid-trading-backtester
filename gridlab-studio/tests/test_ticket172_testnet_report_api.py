from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_report_spool import TestnetReportSpool

import backend.app as app_module
from backend.app import app


def test_testnet_report_api_reads_verified_local_checkpoint_and_binds_download(
    tmp_path: Path, monkeypatch
) -> None:
    spool_directory = tmp_path / "spool"
    reader_directory = tmp_path / "reader"
    monkeypatch.setenv("GRIDLAB_TESTNET_REPORT_SPOOL_DIR", str(spool_directory))
    monkeypatch.setenv("GRIDLAB_TESTNET_REPORT_READER_DIR", str(reader_directory))
    monkeypatch.setenv("GRIDLAB_TESTNET_REPORT_ACCOUNT_ID", "logical-testnet-account")
    monkeypatch.setenv("GRIDLAB_TESTNET_REPORT_ACCOUNT_SCOPE_ID", "scope-testnet-1")
    monkeypatch.setattr(app_module, "_research_store_path", lambda: tmp_path / "studio.sqlite3")
    payload = {
        "schema_version": "testnet-offline-checkpoint/v1",
        "account_id": "logical-testnet-account",
        "account_scope_id": "scope-testnet-1",
        "generation_id": "generation-1",
        "campaign_id": "campaign-1",
        "source_checkpoint_id": "sha256:checkpoint-1",
        "source_positions": {"allocation-1": 7},
        "source_revision": "test-revision",
        "cutoff": "2026-12-11T12:00:00Z",
        "source_times": {"received": "2026-12-11T12:00:01Z"},
        "canonical_account_balances": {"USDT": "15.0000", "ETH": "0.003996"},
        "valuation": {"complete": False, "reason": "native_only_no_valuation_source"},
        "reason_codes": [],
    }
    TestnetReportSpool(spool_directory).publish(
        payload,
        published_at=DomainTime(datetime(2026, 12, 11, 12, 0, 3, tzinfo=timezone.utc)),
    )

    with TestClient(app) as client:
        latest = client.get("/api/studio/testnet-reports/latest")
        assert latest.status_code == 200
        body = latest.json()
        assert body["status"] == "CURRENT"
        assert body["sequence"] == 1
        assert body["checkpoint"]["source_checkpoint_id"] == "sha256:checkpoint-1"
        assert body["checkpoint"]["canonical_account_balances"]["USDT"] == "15.0000"
        assert body["checkpoint"]["canonical_account_balances"]["ETH"] == "0.003996"
        assert body["checkpoint"]["valuation"]["complete"] is False
        assert body["last_good_age_microseconds"] is not None
        assert body["publication_lag_microseconds"] == 3_000_000
        assert body["producer_health"] == "UNKNOWN"

        portable = client.get(
            "/api/studio/testnet-reports/portable",
            params={"checkpoint_id": "sha256:checkpoint-1"},
        )
        assert portable.status_code == 200
        assert portable.headers["content-type"].startswith("application/json")
        assert "attachment;" in portable.headers["content-disposition"]
        artifact = portable.json()
        assert artifact["checkpoint_id"] == body["checkpoint"]["source_checkpoint_id"]
        assert artifact["checkpoint"]["canonical_account_balances"]["USDT"] == "15.0000"

        wrong_checkpoint = client.get(
            "/api/studio/testnet-reports/portable",
            params={"checkpoint_id": "sha256:other"},
        )
        assert wrong_checkpoint.status_code == 404

    # A bad next publication does not erase the last verified checkpoint.
    next_payload = {**payload, "source_checkpoint_id": "sha256:checkpoint-2"}
    second = TestnetReportSpool(spool_directory).publish(next_payload)
    second.payload_path.write_text("corrupt", encoding="utf-8")
    with TestClient(app) as client:
        blocked = client.get("/api/studio/testnet-reports/latest").json()
    assert blocked["status"] == "BLOCKED"
    assert blocked["sequence"] == 1
    assert blocked["checkpoint"]["source_checkpoint_id"] == "sha256:checkpoint-1"
