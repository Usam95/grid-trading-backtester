"""Ticket 182's offline opening restoration contract."""

import json
from decimal import Decimal

import pytest

from gridlab.runtime.hourly_capture import verified_lines
from gridlab.runtime.paper_opening_capture import write_opening_capture
from gridlab.runtime.replay_opening import _json_line, restore_opening
from gridlab.runtime.testnet_opening_capture import write_testnet_opening_capture
from test_ticket180_paper_opening_capture import PublicFixture, SYMBOLS, options, prepare_paper_campaign
from test_ticket180_testnet_opening import _inputs as _make_testnet_inputs


def test_restore_paper_opening_offline_has_source_bound_initial_state(tmp_path):
    prepared = prepare_paper_campaign(
        "restore-paper-fixture", {SYMBOLS[0]: Decimal("75")}, **options(PublicFixture())
    )
    path = tmp_path / "paper"
    write_opening_capture(path, prepared)

    restored = restore_opening(path, "production_public")

    assert restored["campaign_id"] == "restore-paper-fixture"
    assert set(restored["symbols"]) == {SYMBOLS[0]}
    grid = restored["symbols"][SYMBOLS[0]]
    assert grid["run_id"] is None
    assert grid["allocation_id"] is None
    assert grid["initial_holdings"][-1]["quantity"] == "75"
    assert len(grid["candles"]) == 5
    json.dumps(restored)


def test_restore_testnet_opening_binds_grid_generation_and_exact_candles(tmp_path):
    inputs = _make_testnet_inputs(tmp_path)
    path = tmp_path / "testnet"
    write_testnet_opening_capture(path, **inputs)

    restored = restore_opening(path, "testnet")

    assert restored["campaign_id"] == "opening-fixture"
    assert restored["account_generation_id"] == inputs["plan"].preview_set.account_generation_id
    assert set(restored["symbols"]) == {"ETHUSDT", "BTCUSDT"}
    for symbol, grid in restored["symbols"].items():
        assert grid["generation_id"] == inputs["markets"][grid["grid_id"]].candles.generation_identity
        assert grid["run_id"] == inputs["plan"].preview_set.grid(grid["grid_id"]).run_id
        assert grid["preview_identity"] == inputs["plan"].preview_set.grid(grid["grid_id"]).preview.preview_digest
        assert len(grid["candles"]) == 6
        assert grid["candles"][0]["sequence"] + 5 * 60_000 == grid["candles"][-1]["sequence"]
    json.dumps(restored)


@pytest.mark.parametrize("origin", ["production_public", "testnet"])
def test_restore_rejects_wrong_origin_and_corrupt_segment(tmp_path, origin):
    prepared = prepare_paper_campaign(
        "restore-corruption-fixture", {SYMBOLS[0]: Decimal("75")}, **options(PublicFixture())
    )
    paper = tmp_path / "paper"
    write_opening_capture(paper, prepared)
    testnet = tmp_path / "testnet"
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    write_testnet_opening_capture(testnet, **_make_testnet_inputs(inputs_dir))
    path = paper if origin == "production_public" else testnet
    wrong = "testnet" if origin == "production_public" else "production_public"
    with pytest.raises(ValueError, match="origin"):
        restore_opening(path, wrong)
    part = next(path.glob("*.jsonl.gz"))
    raw = part.read_bytes()
    part.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0x01]))
    with pytest.raises(ValueError):
        restore_opening(path, origin)


def test_restore_rejects_reordered_capture_positions(tmp_path):
    prepared = prepare_paper_campaign(
        "restore-order-fixture", {SYMBOLS[0]: Decimal("75")}, **options(PublicFixture())
    )
    path = tmp_path / "paper"
    write_opening_capture(path, prepared)
    assert len(list(verified_lines(path))) > 1
    rows = [json.loads(line) for line in verified_lines(path)]
    assert rows[0]["position"] == 1
    rows[0]["position"] = 2
    with pytest.raises(ValueError):
        _json_line(json.dumps(rows[0]).encode(), 1)
