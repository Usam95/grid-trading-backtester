"""Compatibility for saved grid plans with no managed rung records."""

from backend.gridlab_runs import _grid_trade_evidence_for_run, grid_plan_epoch_records
from backend.research_results import _section_response
from test_ticket58_grid_trade_evidence import _recenter_run


def test_missing_historical_rungs_do_not_claim_complete_coverage():
    result, candles, strategy = _recenter_run()
    trace = _grid_trade_evidence_for_run(
        result=result, candles=candles, dataset={"base_asset": "BTC", "quote_asset": "EUR"},
        snapshot={}, dataset_identity="dataset:legacy", range_identity="range:legacy",
        epoch_records=grid_plan_epoch_records(strategy.epochs),
        transition_records=None, posture_evidence=None, adaptation_policy_present=False,
    )
    saved = trace.model_dump(mode="json")
    saved["rungs"]["items"] = []
    response = _section_response(
        section="grid_and_trades", payload=saved, project_id="project:legacy",
        job_id="job:legacy", ordinal=0, result_id="result:legacy",
        execution_identity=result.execution_provenance.identity,
    )
    assert response.payload.rungs.status == "unavailable"
    assert response.payload.rungs.reason_code == "not_recorded_by_canonical_source"
    assert response.payload.epochs == trace.epochs
    assert response.payload.fills == trace.fills
    assert saved["rungs"]["status"] == "computed"
