import pytest

from gridlab.runtime.paper_campaign_runtime import open_grid_runtime, recover_grid_runtime
from gridlab.runtime.isolated import RuntimePhase
from gridlab.canonical._identity import content_identity
from test_ticket181_campaign import preview
from test_ticket181_preflight import NOW


@pytest.mark.parametrize("count", (1, 2, 5))
def test_real_isolated_grid_opening_allocations(tmp_path, count):
    request = preview(count)
    source = content_identity("test-source/v1", "source")
    build = content_identity("test-build/v1", "build")
    opened = []
    for plan, grid in zip(request.plans, request.preflight.grids, strict=True):
        runtime = open_grid_runtime(
            tmp_path / (grid.symbol + ".sqlite3"),
            preview=request,
            symbol=grid.symbol,
            source_identity=source,
            build_identity=build,
            now=NOW,
        )
        projection = runtime.runtime.allocation_projection()
        policy = runtime.options["paper_capital_safety_policy"]
        assert policy.source_commitment_value.decimal + policy.fee_reserve.decimal <= policy.capital_envelope.decimal
        assert projection.run_id == runtime.context.run_id
        assert projection.allocation_id == runtime.context.allocation_id
        assert projection.balance(grid.base_asset) == 0
        assert projection.balance("USDT") == grid.allocation
        assert runtime.seed.active_epoch == plan.activation.epoch
        opened.append(runtime.context.run_id)
    assert len(set(opened)) == count


def test_recovery_requires_matching_existing_journal_and_stays_frozen(tmp_path):
    request = preview(1)
    source = content_identity("test-source/v1", "source")
    build = content_identity("test-build/v1", "build")
    args = dict(preview=request, symbol="BTCUSDT", source_identity=source, build_identity=build)
    path = tmp_path / "btc.sqlite3"
    with pytest.raises(ValueError, match="missing"):
        recover_grid_runtime(path, **args, recovered_at=NOW)
    assert not path.exists()
    opened = open_grid_runtime(path, **args, now=NOW)
    with pytest.raises(ValueError, match="binding"):
        recover_grid_runtime(
            path,
            **(args | {"build_identity": content_identity("test-build/v1", "other")}),
            recovered_at=NOW,
        )
    recovered = recover_grid_runtime(path, **args, recovered_at=NOW)
    assert recovered.context == opened.context
    assert recovered.runtime.projection().runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.runtime.projection().dispatch_interlock_active
    assert (
        recovered.runtime.allocation_projection().balance("USDT")
        == request.preflight.grids[0].allocation
    )
