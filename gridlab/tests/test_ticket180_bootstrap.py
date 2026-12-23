from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public


def test_validated_bootstrap_tail_is_capture_only(monkeypatch):
    now = datetime(2026, 12, 23, tzinfo=timezone.utc)
    observations = [
        SimpleNamespace(aggregate_trade=SimpleNamespace(
            aggregate_id=i, trade_time=DomainTime(now - timedelta(seconds=age))
        )) for i, age in [(250, 20), (251, 1), (252, 0), (253, 0)]
    ]
    monkeypatch.setattr(public, "BinanceAggregateTradeObservationRecord",
                        lambda **kwargs: SimpleNamespace(**kwargs))
    pipeline = public._BinanceGenerationObservationPipeline.__new__(
        public._BinanceGenerationObservationPipeline
    )
    pipeline._rest_future = Future()
    pipeline._rest_future.set_result(SimpleNamespace(
        disposition=public.BinanceAggregateTradeRestPollDisposition.POLLED,
        next_eligible_monotonic=1,
    ))
    pipeline._failure = None
    pipeline._reconciler = SimpleNamespace(_bootstrap_started=False)
    captured = []
    pipeline._bootstrap_observer = captured.append
    pages = []
    pipeline._page_observer = lambda generation, page: pages.append((generation, page))
    pipeline._wall_clock = lambda: DomainTime(now)
    pipeline.generation = SimpleNamespace(source_identity="generation")
    pipeline.policy = SimpleNamespace(identity="policy", max_exchange_future_skew_seconds=1,
                                      max_aggregate_event_age_seconds=3)
    pipeline._check_aggregate_snapshot = lambda snapshot: None
    pipeline._take_failure = lambda: ()

    def apply(request):
        pipeline._reconciler._bootstrap_started = True
        return SimpleNamespace(
            rest_page=SimpleNamespace(observations=observations),
            reconciliation=SimpleNamespace(snapshot=object(), newly_reconciled=observations[-1:]),
        )

    pipeline._poller = SimpleNamespace(apply_request=apply)
    dispatched = pipeline._complete_rest_request(wait=True)
    assert pages[0][0] == "generation" and pages[0][1].observations == observations
    assert [r.observation.aggregate_trade.aggregate_id for r in captured] == [251, 252, 253]
    assert all(r.generation is pipeline.generation and r.policy_identity == "policy" for r in captured)
    assert [r.observation.aggregate_trade.aggregate_id for r in dispatched] == [253]
