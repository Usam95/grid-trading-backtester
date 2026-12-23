import pytest
from gridlab.runtime.paper_campaign_recovery import recover_stopped_campaign, writer_lease
from test_ticket181_session import create, NOW


def test_recovery_requires_exclusive_writers_and_keeps_old_dispatch_fenced(tmp_path):
    old = create(tmp_path, 2, lambda: 0)
    directory = old.directory
    arguments = dict(
        expected_digest=old.preview.digest,
        source_identity=old._binding[1],
        build_identity=old._binding[2],
        clock=lambda: NOW,
    )
    with writer_lease(directory, "BTCUSDT"):
        with pytest.raises(RuntimeError, match="still active"):
            recover_stopped_campaign(directory, **arguments)
    with pytest.raises(ValueError, match="binding"):
        recover_stopped_campaign(directory, **dict(arguments, build_identity="wrong"))
    for _ in range(2):
        assert recover_stopped_campaign(directory, **arguments) == {"USDT": 500}
    with pytest.raises(RuntimeError, match="fenced"), old.dispatch_guard("BTCUSDT"):
        pytest.fail("stale writer dispatched")
    assert old.holdings() == {"USDT": 500}
