import json

from gridlab.runtime.capture_intervals import CaptureIntervals


def open_generation(report, identity, position):
    report.observe("source_open", {"generation": {"source_identity": identity}}, position, position * 10)


def stream(report, key, fingerprint, position):
    report.observe("public_market", {"kind": "AGGREGATE_TRADE", "source_sequence": key,
                                    "content_fingerprint": fingerprint}, position, position * 10)


def test_observed_boundaries_incidents_and_no_certification():
    report = CaptureIntervals("BTCUSDT", "production_public")
    open_generation(report, "one", 1)
    stream(report, 10, "a", 2)
    stream(report, 10, "a", 3)
    stream(report, 10, "b", 4)
    stream(report, 12, "c", 5)
    report.observe("rest_aggregate", {"observation": {"aggregate_trade": {"aggregate_id": 12}}}, 6, 60)
    report.observe("source_incident", {"incident": {"kind": "QUEUE_OVERFLOW"}}, 7, 70)
    report.observe("source_incident", {"incident": {"kind": "DEPTH_SEQUENCE_GAP"}}, 8, 80)
    report.observe("source_close", {"quality": "HEALTHY"}, 9, 90)
    open_generation(report, "two", 10)
    stream(report, 20, "d", 11)
    result = report.report()
    assert result["generation_count"] == 2
    assert result["incident_counts"] == {"duplicate": 1, "divergent_duplicate": 1,
        "observed_sequence_jump": 1, "rest_after_stream_overlap": 1, "backlog": 1,
        "gap": 1, "generation_reset": 1, "missing_terminal": 1}
    assert result["generations"][0]["close"]["position"] == 9
    assert result["generations"][1]["close"] is None
    assert result["generations"][0]["observed_sources"]["stream:AGGREGATE_TRADE"]["count"] == 4
    assert result["complete_intervals"] == []
    assert result["authority"] == "diagnostic_only"
    assert json.loads(json.dumps(result)) == result
    result["generations"].clear()
    assert len(report.report()["generations"]) == 2


def test_bounded_samples_and_reset_do_not_claim_continuity():
    report = CaptureIntervals("ETHUSDT", "testnet")
    for i in range(150):
        open_generation(report, str(i), i * 2 + 1)
        report.observe("source_close", {"quality": "DEGRADED"}, i * 2 + 2, i * 20 + 20)
    result = report.report()
    assert result["generation_count"] == 150
    assert len(result["generations"]) == 64
    assert result["generations_truncated"]
    assert result["incident_counts"]["degraded_terminal"] == 150
    assert len(result["incidents"]) == 256
    assert result["incidents_truncated"]


def test_missing_terminal_and_unverified_bridge_remain_explicit():
    report = CaptureIntervals("BTCUSDT", "testnet")
    open_generation(report, "one", 1)
    report.observe("depth_snapshot", {"bridge_status": "REJECT"}, 2, 20)
    open_generation(report, "two", 3)
    result = report.report()
    assert result["incident_counts"]["missing_terminal"] == 2
    assert result["incident_counts"]["unverified_depth_bridge"] == 1
    assert report.report() == result


def test_rest_pages_record_observed_boundaries_and_cursor_regression():
    report = CaptureIntervals("BTCUSDT", "testnet")
    open_generation(report, "one", 1)
    for position, cursor in ((2, 20), (3, 10)):
        report.observe("rest_page", {"page_identity": str(position), "requested_from_id": cursor,
                                    "source_payload": "opaque"}, position, position * 10)
    result = report.report()
    assert result["generations"][0]["observed_sources"]["rest:PAGE"]["count"] == 2
    assert result["incident_counts"]["rest_cursor_regression"] == 1
