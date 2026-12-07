from __future__ import annotations

from dataclasses import replace
import json
import sqlite3

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.runtime.isolated import _decode_projection, _encode_projection
from gridlab.runtime import RuntimeProjection, SQLiteModeIsolatedRuntime

from test_ticket21_online_runtime import ingress_policy, runtime_seed


def _paper_seed():
    return replace(runtime_seed(), environment="ENGINEERING_PAPER")


def test_engineering_paper_initial_projection_retains_full_active_epoch() -> None:
    seed = _paper_seed()

    projection = RuntimeProjection.initial(seed)

    assert projection.engineering_paper_active_epoch == seed.active_epoch
    assert projection.engineering_paper_active_epoch.epoch_id == projection.active_epoch_id
    assert projection.engineering_paper_proposed_epoch is None


def test_projection_codec_round_trips_full_active_and_proposed_epochs() -> None:
    seed = _paper_seed()
    proposed = replace(
        seed.active_epoch,
        predecessor_epoch_id=content_identity("ticket108-proposed-predecessor/v1", {}),
    )
    initial = RuntimeProjection.initial(seed)
    projection = replace(
        initial,
        proposed_epoch_id=proposed.epoch_id,
        engineering_paper_proposed_epoch=proposed,
    )

    decoded = _decode_projection(_encode_projection(projection))

    assert decoded == projection
    assert decoded.engineering_paper_active_epoch == seed.active_epoch
    assert decoded.engineering_paper_proposed_epoch == proposed


def test_projection_codec_rejects_malformed_or_mismatched_epoch_identity() -> None:
    seed = _paper_seed()
    projection = RuntimeProjection.initial(seed)
    payload = _encode_projection(projection)
    payload["engineering_paper_active_epoch"]["epoch_id"] = "sha256:wrong"

    with pytest.raises(ValueError, match="identity does not match payload"):
        _decode_projection(payload)

    with pytest.raises(ValueError, match="proposed epoch identity"):
        replace(
            projection,
            proposed_epoch_id="sha256:" + "0" * 64,
            engineering_paper_proposed_epoch=seed.active_epoch,
        )


def test_reopened_runtime_projection_retains_full_active_epoch(tmp_path) -> None:
    path = tmp_path / "paper-runtime.db"
    seed = _paper_seed()
    first = SQLiteModeIsolatedRuntime(path, seed=seed, ingress_policy=ingress_policy())
    before = first.projection()

    reopened = SQLiteModeIsolatedRuntime(path, seed=seed, ingress_policy=ingress_policy())

    assert reopened.projection() == before
    assert reopened.projection().engineering_paper_active_epoch == seed.active_epoch


def test_engineering_paper_runtime_refuses_projection_without_active_epoch(tmp_path) -> None:
    path = tmp_path / "paper-runtime.db"
    seed = _paper_seed()
    runtime = SQLiteModeIsolatedRuntime(path, seed=seed, ingress_policy=ingress_policy())
    with sqlite3.connect(path) as connection:
        row = connection.execute(
            "SELECT projection_json FROM runtime_projection WHERE singleton = 1"
        ).fetchone()
        payload = json.loads(row[0])
        payload["engineering_paper_active_epoch"] = None
        connection.execute(
            "UPDATE runtime_projection SET projection_json = ? WHERE singleton = 1",
            (json.dumps(payload),),
        )

    with pytest.raises(ValueError, match="no persisted active epoch"):
        runtime.projection()


def test_non_paper_projection_epoch_fields_remain_absent() -> None:
    projection = RuntimeProjection.initial(runtime_seed())

    assert projection.engineering_paper_active_epoch is None
    assert projection.engineering_paper_proposed_epoch is None
    decoded = _decode_projection(_encode_projection(projection))
    assert decoded.engineering_paper_active_epoch is None
    assert decoded.engineering_paper_proposed_epoch is None
