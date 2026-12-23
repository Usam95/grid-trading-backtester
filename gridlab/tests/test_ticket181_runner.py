from contextlib import contextmanager, closing
from decimal import Decimal
import sqlite3
from threading import Barrier

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.runtime import paper_campaign_runner as driver
from test_ticket181_history import PublicFixture, prepare_paper_campaign, SYMBOLS, options


def test_missing_minute_backfill_exact_rows():
    prepared = prepare_paper_campaign(
        "campaign", {s: Decimal(100) for s in SYMBOLS[:2]}, **options(PublicFixture())
    )
    history = prepared.histories[1]
    received = {}

    class Receiver:
        def admit_paper_bootstrap_candles(self, **kwargs):
            received.update(kwargs)

    start = history.latest_sequence - 60_000
    driver.launch._admit_missing_klines(Receiver(), history, start, history.latest_sequence)
    assert received["candles"] == (history.candles[-2],)
    assert received["row_payloads"] == (history.row_payloads[-2],)
    assert received["row_payload_sha256"] == (history.row_payload_sha256[-2],)
    with pytest.raises(ValueError, match="does not cover"):
        driver.launch._admit_missing_klines(Receiver(), history, start, start + 180_000)


def test_concurrent_handoff_failure_fences_all_grids(tmp_path, monkeypatch):
    prepared = prepare_paper_campaign(
        "campaign", {s: Decimal(100) for s in SYMBOLS[:2]}, **options(PublicFixture())
    )
    barrier = Barrier(2)
    opened = []

    @contextmanager
    def empty(plan, clock, stop, recorder):
        assert plan.symbol == plan.configuration.symbol
        opened.append(plan.symbol)
        barrier.wait(timeout=5)
        yield None, iter(())

    monkeypatch.setattr(driver, "campaign_stream", empty)
    path = tmp_path / "run"
    with pytest.raises(RuntimeError, match="ended before live generation"):
        driver.run_campaign(
            path,
            prepared,
            confirmation=prepared.preview.digest,
            source_identity=content_identity("source/v1", "test"),
            build_identity=content_identity("build/v1", "test"),
            recorder=lambda *_: None,
        )
    assert set(opened) == set(SYMBOLS[:2])
    with closing(sqlite3.connect(path / "grants.sqlite3")) as db:
        assert db.execute("SELECT phase FROM campaign").fetchone() == ("stopped",)
        assert db.execute("SELECT sum(stopped) FROM grants").fetchone() == (2,)
