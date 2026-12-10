from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import EvidenceCondition
from gridlab.runtime.clock_ports import PlacementClock
from gridlab.runtime.testnet_application import (
    _create_testnet_rest_api,
    _observed_testnet_clock_evidence,
)
from gridlab.runtime.testnet_clock import (
    MAX_SAMPLE_AGE_SECONDS,
    BinanceSpotTestnetClock,
    TestnetClockCheck as _TestnetClockCheck,
    TestnetClockUnavailable as _TestnetClockUnavailable,
)
from gridlab.runtime.testnet_clock_policy import (
    TESTNET_CLOCK_POLICY,
    evaluate_clock_policy,
)
from gridlab.runtime.testnet_private_api import TestnetRestEvidence as _TestnetRestEvidence
from gridlab.runtime.testnet_signing import binance_timestamp_ms
from gridlab.runtime.testnet_transport import (
    TestnetHttpResponse as _TestnetHttpResponse,
    TestnetReadRetryPolicy as _TestnetReadRetryPolicy,
)


UTC = timezone.utc
TESTNET_REST_BASE = "https://testnet.binance.vision"
_RETRY_POLICY = _TestnetReadRetryPolicy(
    max_attempts=1,
    attempt_timeout_seconds=2.0,
    total_deadline_seconds=8.0,
    initial_backoff_seconds=0.01,
    max_backoff_seconds=0.1,
)


class _ManualTime:
    def __init__(
        self,
        *,
        server_minus_host_ms: int = 0,
        round_trip_seconds: float = 0.020,
        wall_jump_ms: int = 0,
    ) -> None:
        self.wall = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
        self.monotonic_value = 10.0
        self.server_minus_host_ms = server_minus_host_ms
        self.round_trip_seconds = round_trip_seconds
        self.wall_jump_ms = wall_jump_ms
        self.response_residual_ms = 0

    def now(self) -> DomainTime:
        return DomainTime(self.wall)

    def monotonic(self) -> float:
        return self.monotonic_value

    def advance(self, seconds: float, *, wall_jump_ms: int = 0) -> None:
        self.monotonic_value += seconds
        self.wall += timedelta(seconds=seconds, milliseconds=wall_jump_ms)


class _ClockTransport:
    base_url = TESTNET_REST_BASE

    def __init__(self, source: _ManualTime) -> None:
        self.source = source
        self.calls: list[tuple[str, str, str, str | None]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> _TestnetHttpResponse:
        self.calls.append((method, path, query, api_key))
        start = self.source.wall
        rtt = self.source.round_trip_seconds
        server_time_ms = int(start.timestamp() * 1000 + rtt * 500)
        server_time_ms += self.source.server_minus_host_ms
        server_time_ms += self.source.response_residual_ms
        self.source.advance(rtt, wall_jump_ms=self.source.wall_jump_ms)
        body = (
            {"serverTime": server_time_ms}
            if path == "/api/v3/time"
            else {"accountType": "SPOT", "balances": []}
        )
        return _TestnetHttpResponse(
            status_code=200,
            headers={},
            json_body=body,
            raw=json.dumps(body, separators=(",", ":")),
        )


def _discipline(
    *,
    source: _ManualTime | None = None,
) -> tuple[_ManualTime, _ClockTransport, BinanceSpotTestnetClock]:
    source = source or _ManualTime()
    transport = _ClockTransport(source)
    discipline = BinanceSpotTestnetClock(
        transport,
        local_clock=source.now,
        monotonic=source.monotonic,
        sleep=lambda _: None,
        retry_policy=_RETRY_POLICY,
    )
    return source, transport, discipline


def _independent_observation(
    discipline: BinanceSpotTestnetClock,
    transport: _ClockTransport,
) -> _TestnetClockCheck:
    request_started_at = discipline.now()
    response = transport.request("GET", "/api/v3/time")
    evidence = _TestnetRestEvidence(
        method="GET",
        path="/api/v3/time",
        body=response.json_body,
        raw_payload=response.raw,
        received_at=discipline.now(),
        status_code=response.status_code,
    )
    return discipline.observe(evidence, request_started_at=request_started_at)


def test_host_drift_is_corrected_and_signing_and_safety_share_one_clock() -> None:
    source = _ManualTime(server_minus_host_ms=-659)
    transport = _ClockTransport(source)
    credential = SimpleNamespace(
        api_key="fixture-key",
        api_secret="fixture-secret",
        rest_base_url=TESTNET_REST_BASE,
    )
    api, discipline, effective_clock = _create_testnet_rest_api(
        credential,
        local_clock=source.now,
        monotonic=source.monotonic,
        rest_api_factory=None,
        transport_factory=lambda: transport,
    )

    assert isinstance(discipline, PlacementClock)
    assert effective_clock.__self__ is discipline
    assert api._clock is effective_clock
    assert api._timestamp_clock is effective_clock
    assert discipline.placement_ready is False

    request_started_at = effective_clock()
    time_response = api.server_time()
    clock_evidence = _observed_testnet_clock_evidence(
        discovery=SimpleNamespace(server_time_response=time_response),
        request_started_at=request_started_at,
        clock_discipline=discipline,
    )
    assert clock_evidence.condition is EvidenceCondition.HEALTHY
    assert discipline.placement_ready is True

    report = discipline.report()
    raw_deviation = Decimal(report["raw_local_clock_deviation_ms"])
    applied_correction = Decimal(report["applied_correction_ms"])
    assert Decimal("658") <= raw_deviation <= Decimal("660")
    assert Decimal("-660") <= applied_correction <= Decimal("-658")
    assert report["calibration_quality"]["healthy"] is True
    assert Decimal(report["calibration_quality"]["uncertainty_ms"]) <= Decimal("500")

    expected_timestamp = binance_timestamp_ms(effective_clock())
    api.account()
    _, path, query, api_key = transport.calls[-1]
    assert path == "/api/v3/account"
    assert api_key == "fixture-key"
    assert int(parse_qs(query)["timestamp"][0]) == expected_timestamp


def test_preview_refusal_keeps_exact_clock_quality_reason(tmp_path, monkeypatch, capsys) -> None:
    from gridlab.runtime import testnet_application, testnet_rules
    from gridlab.runtime.testnet import TestnetStartRefusal

    source, transport, discipline = _discipline()
    discipline.synchronize()
    source.round_trip_seconds = 0.980
    source.response_residual_ms = 501

    def discover(*args, **kwargs):
        response = transport.request("GET", "/api/v3/time")
        return SimpleNamespace(
            server_time_response=_TestnetRestEvidence(
                "GET", "/api/v3/time", response.json_body, response.raw,
                discipline.now(), response.status_code,
            ),
            venue_rules=SimpleNamespace(environment="testnet"),
        )

    def refuse_initial_account(**kwargs):
        assert not discipline.placement_ready
        raise TestnetStartRefusal("SAFETY_POSTURE_REFUSED", "clock_observation_unhealthy")

    monkeypatch.setattr(testnet_rules, "discover_testnet_venue_rules", discover)
    monkeypatch.setattr(
        testnet_application,
        "_create_testnet_rest_api",
        lambda *args, **kwargs: (
            SimpleNamespace(open_orders=refuse_initial_account), discipline, discipline.now
        ),
    )
    monkeypatch.setenv("GRIDLAB_TESTNET_API_KEY", "fixture-key")
    monkeypatch.setenv("GRIDLAB_TESTNET_API_SECRET", "fixture-secret")
    destination = tmp_path / "clock-refusal.json"
    assert testnet_application.main(
        ["plan-preview", "--evidence-file", str(destination)],
        clock=source.now,
        environ={
            "GRIDLAB_TESTNET_DATABASE": str(tmp_path / "preview.sqlite3"),
            "GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT": "25",
        },
    ) == 4
    refusal = json.loads(destination.read_text())
    assert refusal == json.loads(capsys.readouterr().out)
    assert refusal["order_actions"] == "none"
    report = refusal["details"]["clock_sync"]
    assert report["reason"] == "clock_corrected_residual_exceeded"
    assert report["validation_reason"] == report["reason"]
    assert report["placement_ready"] is False
    assert Decimal(report["corrected_residual_ms"]) > 500
    assert "fixture-secret" not in destination.read_text()


def test_calibration_sample_alone_never_opens_the_placement_gate() -> None:
    _, transport, discipline = _discipline()

    discipline.synchronize()

    assert discipline.placement_ready is False
    with pytest.raises(_TestnetClockUnavailable, match="fresh validated clock evidence"):
        discipline.require_placement_ready()
    assert _independent_observation(discipline, transport).healthy is True
    assert discipline.placement_ready is True


def test_stale_calibration_blocks_placements_but_keeps_effective_time_available() -> None:
    source, transport, discipline = _discipline()
    discipline.synchronize()
    assert _independent_observation(discipline, transport).healthy is True
    before_expiry = discipline.now()

    source.advance(MAX_SAMPLE_AGE_SECONDS + 1)

    after_expiry = discipline.now()
    assert after_expiry.value > before_expiry.value
    assert discipline.placement_ready is False
    with pytest.raises(_TestnetClockUnavailable):
        discipline.require_placement_ready()
    report = discipline.report()
    assert report["healthy"] is False
    assert report["reason"] == "clock_calibration_stale"
    assert report["calibration_quality"]["sample_age_seconds"] > MAX_SAMPLE_AGE_SECONDS


def test_raw_host_deviation_and_applied_correction_track_a_later_wall_jump() -> None:
    source, transport, discipline = _discipline()
    discipline.synchronize()
    assert _independent_observation(discipline, transport).healthy is True
    calibrated_now = discipline.now()

    source.advance(0, wall_jump_ms=650)
    source.server_minus_host_ms = -650

    assert discipline.now() == calibrated_now
    assert _independent_observation(discipline, transport).healthy is True
    report = discipline.report()
    assert Decimal("649") <= Decimal(report["raw_local_clock_deviation_ms"]) <= Decimal("651")
    assert Decimal("-651") <= Decimal(report["applied_correction_ms"]) <= Decimal("-649")
    assert report["calibration_quality"]["healthy"] is True


def test_round_trip_latency_is_included_in_uncertainty_and_rejects_placement() -> None:
    source = _ManualTime(round_trip_seconds=1.0)
    _, _, discipline = _discipline(source=source)

    with pytest.raises(_TestnetClockUnavailable, match="clock_calibration_uncertainty_exceeded"):
        discipline.synchronize()

    assert discipline.now() == source.now()
    assert discipline.placement_ready is False
    assert discipline.report()["calibration_quality"]["sample_count"] == 0


def test_failed_calibration_keeps_signed_reads_available_but_rejects_safety_evidence() -> None:
    source = _ManualTime(round_trip_seconds=1.0)
    transport = _ClockTransport(source)
    credential = SimpleNamespace(
        api_key="fixture-key",
        api_secret="fixture-secret",
        rest_base_url=TESTNET_REST_BASE,
    )
    api, discipline, effective_clock = _create_testnet_rest_api(
        credential,
        local_clock=source.now,
        monotonic=source.monotonic,
        rest_api_factory=None,
        transport_factory=lambda: transport,
    )

    assert discipline.placement_ready is False
    request_started_at = effective_clock()
    server_time_evidence = api.server_time()
    clock_evidence = _observed_testnet_clock_evidence(
        discovery=SimpleNamespace(server_time_response=server_time_evidence),
        request_started_at=request_started_at,
        clock_discipline=discipline,
    )
    assert clock_evidence.condition is EvidenceCondition.REJECTED

    account_evidence = api.account()

    assert account_evidence.path == "/api/v3/account"
    assert transport.calls[-1][1] == "/api/v3/account"
    with pytest.raises(_TestnetClockUnavailable):
        discipline.require_placement_ready()


def test_independent_observation_uses_800ms_combined_bound_and_500ms_residual_bound() -> None:
    source, transport, discipline = _discipline()
    discipline.synchronize()
    source.round_trip_seconds = 1.0

    latency_check = _independent_observation(discipline, transport)

    assert latency_check.healthy is True
    assert latency_check.uncertainty_ms > Decimal("500")
    assert latency_check.uncertainty_ms <= Decimal("800")
    assert discipline.placement_ready is True

    source.round_trip_seconds = 0.020
    source.response_residual_ms = 490
    residual_check = _independent_observation(discipline, transport)
    assert residual_check.healthy is True
    assert abs(residual_check.residual_ms) == Decimal("490")
    assert abs(residual_check.residual_ms) + residual_check.uncertainty_ms <= Decimal("800")


def test_slow_offset_check_fails_closed_and_can_revalidate_before_next_calibration() -> None:
    source, transport, discipline = _discipline(source=_ManualTime(
        server_minus_host_ms=120, round_trip_seconds=0.420,
    ))
    discipline.synchronize()
    assert _independent_observation(discipline, transport).healthy
    source.round_trip_seconds = 0.547
    source.response_residual_ms = 505
    failed = _independent_observation(discipline, transport)
    assert failed.reason == "clock_corrected_residual_exceeded"
    assert abs(failed.residual_ms) > Decimal("500")
    assert not discipline.placement_ready
    assert not discipline.refresh_due
    assert not discipline.validation_retry_due

    source.advance(0.5)
    assert discipline.validation_retry_due
    source.round_trip_seconds = 0.420
    source.response_residual_ms = 0
    assert _independent_observation(discipline, transport).healthy
    assert discipline.placement_ready
    assert not discipline.validation_retry_due


def test_repeated_uncertainty_failures_recalibrate_before_routine_refresh() -> None:
    source, transport, discipline = _discipline(source=_ManualTime(round_trip_seconds=0.900))
    discipline.synchronize()
    assert _independent_observation(discipline, transport).reason == "clock_combined_uncertainty_exceeded"
    assert not discipline.refresh_due
    assert not discipline.early_recalibration_due
    source.advance(0.5)
    assert _independent_observation(discipline, transport).reason == "clock_combined_uncertainty_exceeded"
    assert not discipline.refresh_due
    source.advance(5)
    assert discipline.refresh_due
    assert discipline.early_recalibration_due
    assert not discipline.placement_ready

    source.round_trip_seconds = 0.390
    assert discipline.refresh_if_due()
    assert not discipline.refresh_due
    assert not discipline.placement_ready
    assert _independent_observation(discipline, transport).healthy
    assert discipline.placement_ready


@pytest.mark.parametrize(
    ("residual", "uncertainty", "accepted", "reason"),
    [
        ("0", "400", True, None),
        ("50", "450", True, None),
        ("27.5", "527", True, None),
        ("50", "550", True, None),
        ("100", "600", True, None),
        ("103.5", "621", True, None),
        ("50", "700", True, None),
        ("49", "750", True, None),
        ("50", "750", True, None),
        ("50.1", "750", False, "clock_effective_bound_exceeded"),
        ("51", "750", False, "clock_effective_bound_exceeded"),
        ("500", "300", True, None),
        ("-500", "300", True, None),
        ("500.0001", "0", False, "clock_corrected_residual_exceeded"),
        ("-500.0001", "0", False, "clock_corrected_residual_exceeded"),
        ("0", "800", True, None),
        ("0", "800.0001", False, "clock_combined_uncertainty_exceeded"),
        ("500", "300.0001", False, "clock_effective_bound_exceeded"),
    ],
)
def test_clock_policy_boundaries_are_inclusive_and_distinct(
    residual, uncertainty, accepted, reason,
) -> None:
    decision = evaluate_clock_policy(Decimal(residual), Decimal(uncertainty))
    assert decision.accepted is accepted
    assert decision.reason_code == reason
    report = decision.report()
    assert report["effective_bound_ms"] == "800"
    assert report["max_measured_residual_ms"] == "500"
    assert report["combined_effective_bound_ms"] == format(
        decision.combined_effective_bound_ms, "f"
    )


def test_testnet_clock_policy_report_preserves_calibration_limits() -> None:
    report = TESTNET_CLOCK_POLICY.report()
    assert report["policy_version"] == "binance-spot-testnet-clock/v2"
    assert report["scope"] == "binance-spot-testnet"
    assert report["calibration"]["max_correction_uncertainty_ms"] == "500"
    assert report["calibration"]["max_sample_offset_spread_ms"] == "500"
    assert report["validation_max_round_trip_ms"] == "1000"


def test_timestamp_rejection_invalidates_placement_until_fresh_calibration_and_validation() -> None:
    source, transport, discipline = _discipline()
    discipline.synchronize()
    assert _independent_observation(discipline, transport).healthy
    assert discipline.placement_ready

    discipline.record_timestamp_rejection()

    assert not discipline.placement_ready
    assert discipline.report()["reason"] == "clock_timestamp_rejected"
    assert not discipline.refresh_due
    source.advance(5)
    assert discipline.refresh_due
    assert discipline.refresh_if_due()
    assert not discipline.placement_ready
    assert _independent_observation(discipline, transport).healthy
    assert discipline.placement_ready


def test_timestamp_rejection_during_renewal_blocks_installation() -> None:
    source, transport, discipline = _discipline()
    initial = discipline.synchronize()
    assert _independent_observation(discipline, transport).healthy
    source.advance(60)
    request = transport.request
    prior_calls = len(transport.calls)

    def reject_during_check(*args, **kwargs):
        response = request(*args, **kwargs)
        if len(transport.calls) == prior_calls + 4:
            discipline.record_timestamp_rejection()
        return response

    transport.request = reject_during_check
    with pytest.raises(_TestnetClockUnavailable, match="clock_timestamp_rejected_during_calibration"):
        discipline.renew()
    assert not discipline.placement_ready
    assert discipline.report()["reason"] == "clock_timestamp_rejected"
    assert discipline.report()["calibration_evidence_id"] == initial.evidence_id


@pytest.mark.parametrize(("age", "residual", "prior_ready", "expected"), [
    (60, 0, True, True),
    (60, 490, True, True),
    (91, 0, False, True),
])
def test_scheduled_renewal_retains_prior_until_independent_result(age, residual, prior_ready, expected) -> None:
    source, transport, discipline = _discipline()
    initial = discipline.synchronize()
    assert _independent_observation(discipline, transport).healthy
    source.advance(age)
    observed_during_read = []

    request = transport.request
    prior_calls = len(transport.calls)

    def validate(*args, **kwargs):
        if len(transport.calls) == prior_calls + 3:
            observed_during_read.append((
                discipline.placement_ready, discipline.report()["calibration_evidence_id"],
            ))
            source.response_residual_ms = residual
        return request(*args, **kwargs)

    transport.request = validate
    _, _, check = discipline.renew()
    assert observed_during_read == [(prior_ready, initial.evidence_id)]
    assert check.healthy is expected
    assert discipline.placement_ready is expected
    assert discipline.report()["calibration_evidence_id"] != initial.evidence_id


def test_wall_clock_jump_during_calibration_is_rejected() -> None:
    source = _ManualTime(wall_jump_ms=125)
    _, _, discipline = _discipline(source=source)

    with pytest.raises(_TestnetClockUnavailable, match="fewer_than_two_usable"):
        discipline.synchronize()

    assert discipline.now() == source.now()
    assert discipline.report()["healthy"] is False


def test_server_time_step_invalidates_a_previously_healthy_calibration() -> None:
    source, _, discipline = _discipline()
    discipline.synchronize()
    assert _independent_observation(discipline, _ClockTransport(source)).healthy is True
    source.advance(60)
    source.server_minus_host_ms = 2500

    assert discipline.refresh_due is True
    assert discipline.refresh_if_due() is False

    report = discipline.report()
    assert report["healthy"] is False
    assert report["placement_ready"] is False
    assert report["reason"] == "server_time_recalibration_step_exceeds_uncertainty"
