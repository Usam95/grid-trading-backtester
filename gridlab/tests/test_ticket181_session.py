import sqlite3
from contextlib import closing

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.runtime.paper_campaign_session import PaperRuntimeSession
from test_ticket181_campaign import preview
from test_ticket181_preflight import NOW


def create(tmp_path, count, clock):
    request = preview(count)
    return PaperRuntimeSession.create(
        tmp_path / "session",
        request,
        confirmation=request.digest,
        source_identity=content_identity("source/v1", "test"),
        build_identity=content_identity("build/v1", "test"),
        now=NOW,
        clock=clock,
    )


@pytest.mark.parametrize("count", (1, 2, 5))
def test_grants_and_stop(tmp_path, count):
    ticks = [0]
    session = create(tmp_path, count, lambda: ticks[0])
    assert session.holdings() == {"USDT": 500}
    for symbol in session.stops:
        with session.dispatch_guard(symbol):
            assert not session.stops[symbol].is_set()
    session.stop("BTCUSDT")
    with pytest.raises(RuntimeError, match="fenced"), session.dispatch_guard("BTCUSDT"):
        pytest.fail()
    if count > 1:
        with session.dispatch_guard("ETHUSDT"):
            assert not session.stops["ETHUSDT"].is_set()
    ticks[0] = 60
    with (
        pytest.raises(RuntimeError, match="fenced"),
        session.dispatch_guard(list(session.stops)[-1]),
    ):
        pytest.fail()
    assert all(event.is_set() for event in session.stops.values())


def test_changed_grant(tmp_path):
    session = create(tmp_path, 2, lambda: 0)
    with closing(sqlite3.connect(session.path)) as db, db:
        db.execute("UPDATE grants SET amount='120' WHERE symbol='ETHUSDT'")
    with pytest.raises(ValueError, match="reconcile"):
        session.holdings()
    with pytest.raises(RuntimeError, match="fenced"), session.dispatch_guard("ETHUSDT"):
        pytest.fail()
