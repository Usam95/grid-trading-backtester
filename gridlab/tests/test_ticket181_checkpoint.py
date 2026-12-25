import json

import pytest

from gridlab.runtime.paper_campaign_checkpoint import read_preview, write_preview
from test_ticket181_campaign import preview


@pytest.mark.parametrize("count", [1, 2, 5])
def test_preview_checkpoint_reconstructs_exact_inputs(tmp_path, count):
    original = preview(count)
    path = tmp_path / "preview.json"
    write_preview(path, original)
    recovered = read_preview(path, original.digest)
    assert recovered == original
    assert recovered.digest == original.digest
    assert (
        recovered.budgets.depth_recovery_seconds
        == original.budgets.depth_recovery_seconds
    )
    assert (
        recovered.preflight.grids[0].exchange_info.raw_payload
        == original.preflight.grids[0].exchange_info.raw_payload
    )
    with pytest.raises(FileExistsError):
        write_preview(path, original)
    with pytest.raises(ValueError):
        read_preview(path, "wrong")


def test_checkpoint_rejects_tamper_and_partial_write(tmp_path):
    original = preview(1)
    path = tmp_path / "preview.json"
    write_preview(path, original)
    data = json.loads(path.read_bytes())
    data["grids"][0]["exchange_info"]["raw_payload"] = "Y29ycnVwdA=="
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        read_preview(path, original.digest)
    path.write_bytes(b'{"version":')
    with pytest.raises(ValueError):
        read_preview(path, original.digest)


def test_checkpoint_rejects_changed_candle_even_with_pinned_digest(tmp_path):
    original = preview(1)
    path = tmp_path / "preview.json"
    write_preview(path, original)
    data = json.loads(path.read_bytes())
    data["warmups"][0]["candles"][0]["close"] = "12345"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        read_preview(path, original.digest)
