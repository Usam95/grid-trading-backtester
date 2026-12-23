from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import base64
import json

import pytest

from gridlab.runtime.hourly_capture import verified_lines
from gridlab.runtime.binance_public import BinanceHttpResponse
from gridlab.runtime.paper_opening_capture import write_opening_capture, verify_opening_capture
from test_ticket181_history import PublicFixture, SYMBOLS, options, prepare_paper_campaign


@pytest.mark.parametrize("count", [1, 2, 5])
def test_opening_capture_retains_actual_prepared_inputs(tmp_path, count):
    transport = PublicFixture()
    prepared = prepare_paper_campaign(
        "opening-fixture", {symbol: Decimal(75) for symbol in SYMBOLS[:count]},
        **options(transport),
    )
    path = tmp_path / "opening"
    written = write_opening_capture(path, prepared)
    assert verify_opening_capture(path, prepared) == written
    records = [json.loads(line)["record"] for line in verified_lines(path)]
    assert records[0]["preview_digest"] == prepared.preview.digest
    assert records[0]["clock"]["sample_identities"] == list(prepared.clock.sample_identities)
    for record, history, grid, plan in zip(
        records[1:], prepared.histories, prepared.preview.preflight.grids,
        prepared.preview.plans, strict=True,
    ):
        assert record["symbol"] == history.symbol
        assert record["history"]["response_payload"] == history.response_payload
        assert record["history"]["row_payloads"] == list(history.row_payloads)
        assert record["venue_rules"]["digest"]
        assert record["epoch_id"] == plan.activation.epoch.epoch_id
        assert grid.exchange_info.payload_sha256 in json.dumps(record["venue_rules"])
    with pytest.raises(FileExistsError):
        write_opening_capture(path, prepared)
    changed = replace(prepared, clock=replace(
        prepared.clock, uncertainty=prepared.clock.uncertainty + timedelta(seconds=1)
    ))
    with pytest.raises(ValueError, match="differs"):
        verify_opening_capture(path, changed)
    assert len(transport.calls) == 3 + 3 * count


def test_opening_rejects_changed_source_and_incomplete_capture(tmp_path):
    prepared = prepare_paper_campaign(
        "opening-fixture", {SYMBOLS[0]: Decimal(75)}, **options(PublicFixture())
    )
    path = tmp_path / "opening"
    write_opening_capture(path, prepared)
    altered = replace(prepared.histories[0], response_payload="altered")
    with pytest.raises(ValueError, match="checksum"):
        verify_opening_capture(path, replace(prepared, histories=(altered,)))
    manifest_path = path / "segments.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["complete"] = False
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="incomplete"):
        verify_opening_capture(path, prepared)


def test_clock_capture_retains_excluded_sample_without_admitting_it(tmp_path):
    class OutlierClock(PublicFixture):
        def get(self, **kwargs):
            response = super().get(**kwargs)
            if kwargs["path"] == "/api/v3/time" and self.calls.count("/api/v3/time") == 1:
                body = json.loads(response.body)
                body["serverTime"] += 120_000
                return BinanceHttpResponse(200, {}, json.dumps(body).encode())
            return response

    prepared = prepare_paper_campaign(
        "opening-fixture", {SYMBOLS[0]: Decimal(75)}, **options(OutlierClock())
    )
    assert len(prepared.clock_samples) == 3
    assert len(prepared.clock.sample_identities) == 2
    path = tmp_path / "opening"
    write_opening_capture(path, prepared)
    header = json.loads(next(verified_lines(path)))["record"]
    samples = header["clock_samples"]
    assert [s["admitted_for_calibration"] for s in samples] == [False, True, True]
    for row, evidence in zip(samples, prepared.clock_samples, strict=True):
        assert row["identity"] == evidence.identity
        assert base64.b64decode(row["evidence"]["body"]["raw_payload"]["data"]) == evidence.raw_payload
    bad = replace(prepared.clock_samples[0], raw_payload=b"altered")
    with pytest.raises(ValueError, match="clock sample checksum"):
        verify_opening_capture(path, replace(prepared, clock_samples=(bad, *prepared.clock_samples[1:])))
