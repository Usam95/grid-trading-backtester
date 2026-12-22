import copy

import pytest

from gridlab.runtime.paired_experiment import GRID_FIELDS, manifest_identity, validate_replay_segment


def manifest():
    runs = {}
    for mode, origin in [
        ("ENGINEERING_PAPER", "BINANCE_SPOT_PRODUCTION"),
        ("TESTNET", "BINANCE_SPOT_TESTNET"),
    ]:
        grid = dict.fromkeys(GRID_FIELDS, "0")
        grid.update(symbol="BTCUSDT", grid_id=mode, epoch_id=mode, market_generation_id=mode)
        runs[mode] = {
            "origin": origin, "run_id": mode, "account_generation_id": mode,
            "build_digest": "sha256:" + "0" * 64, "dependency_digest": "sha256:" + "1" * 64,
            "policy_versions": {"fill": "v1"}, "clock_source": "recorded",
            "clock_uncertainty_us": 100, "grids": [grid],
        }
    return {
        "schema_version": "paired-experiment/v1", "authority": "NON_QUALIFYING",
        "experiment_id": "pilot", "starts_at": "2026-12-22T00:00:00Z",
        "ends_at": "2026-12-22T01:00:00Z", "runs": runs, "symbol_pairs": [["BTCUSDT", "BTCUSDT"]],
    }


def test_manifest_identity_binds_inputs_and_is_independent_of_key_order():
    original = manifest()
    reordered = copy.deepcopy(original)
    reordered["runs"] = dict(reversed(list(reordered["runs"].items())))
    assert manifest_identity(original) == manifest_identity(reordered)
    reordered["runs"]["TESTNET"]["grids"][0]["fees"] = "0.001"
    assert manifest_identity(original) != manifest_identity(reordered)


def test_manifest_rejects_bad_schema_and_symbol():
    value = manifest()
    value["symbol_pairs"][0][1] = "ETHUSDT"
    with pytest.raises(ValueError, match="symbol mapping"):
        manifest_identity(value)
    value["schema_version"] = "paired-experiment/v2"
    with pytest.raises(ValueError, match="unsupported"):
        manifest_identity(value)


def test_segment_rejects_wrong_generation_missing_opening_and_reordered_inputs():
    grid = manifest()["runs"]["TESTNET"]["grids"][0]
    opening = dict(grid, journal_position=3, monotonic_offset_us=0)
    record = dict(grid, journal_position=4, monotonic_offset_us=1, kind="trade",
                  schema_version="paired-replay-input/v1")
    validate_replay_segment(grid, opening, [record])
    with pytest.raises(ValueError, match="generation"):
        validate_replay_segment(grid, opening, [dict(record, market_generation_id="other")])
    with pytest.raises(ValueError, match="durable order"):
        validate_replay_segment(grid, opening, [dict(record, journal_position=5), record])
    with pytest.raises(ValueError, match="opening state"):
        validate_replay_segment(grid, {}, [record])
