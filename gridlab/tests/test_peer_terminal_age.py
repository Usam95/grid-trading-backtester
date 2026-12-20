"""Verify peer continuity across elapsed time and a second closed grid cycle."""

from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.runtime.testnet_epoch_finance import _terminal_facts, validate_transition


def test_pair_ages_must_be_reproduced_from_the_originating_trade():
    events = {"buy": dict(side="BUY", exchange_time="2026-12-16T13:16:18.229Z")}
    original = dict(id="pair", origin_fill_id="buy", age_seconds=233.0215, sold_base="0.00022")
    later = dict(original, age_seconds=524.6135)
    early = dict(cutoff="2026-12-16T13:20:11.250500Z")
    late = dict(cutoff="2026-12-16T13:25:02.842500Z")
    prior = _terminal_facts(dict(paired_obligation=original), early, events)
    assert _terminal_facts(dict(paired_obligation=later), late, events) == prior
    edited = dict(later, sold_base="0.00021")
    assert _terminal_facts(dict(paired_obligation=edited), late, events) != prior
    with pytest.raises(ValueError, match="invalid peer pair age"):
        _terminal_facts(dict(paired_obligation=original), late, events)


def test_two_completed_peer_cycles_before_retirement():
    location = os.environ.get("GRIDLAB_R5_EVIDENCE")
    if not location:
        pytest.skip("requires private R5 observation receipts")
    directory = Path(location)
    uri = (directory / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        assert not db.execute("SELECT 1 FROM testnet_campaign_epoch_rotations").fetchall()
        before = json.loads(
            db.execute(
                "SELECT report FROM testnet_epoch_assessments ORDER BY sequence DESC LIMIT 1"
            ).fetchone()[0]
        )
        after = json.loads((directory / "financial-00600.json").read_text(encoding="utf-8"))
        grid = "diagnostic-eth"
        old, new = (
            next(g for g in report["grids"] if g["grid_id"] != grid) for report in (before, after)
        )
        assert len(old["completed_cycles"]) == 1 and len(new["completed_cycles"]) == 2
        assert old["processing_position"] == 6 and new["processing_position"] == 10
        with pytest.raises(ValueError, match="processing_position"):
            validate_transition(before, after, grid_id=grid)
        validate_transition(before, after, grid_id=grid, progress_db=db)
        with pytest.raises(ValueError, match="cannot activate"):
            validate_transition(
                before, after, grid_id=grid, progress_db=db, successor_epoch_id="old"
            )
        for field in ("age_seconds", "intended_price", "id"):
            changed = deepcopy(after)
            peer = next(g for g in changed["grids"] if g["grid_id"] != grid)
            sell = next(o for o in peer["orders"] if o["venue_order_id"] == "5060440")
            sell["paired_obligation"][field] = 233.0215 if field == "age_seconds" else "0"
            del changed["source_checkpoint_id"]
            changed["source_checkpoint_id"] = content_identity(
                "testnet-offline-source-checkpoint/v1", changed
            )
            with pytest.raises(ValueError):
                validate_transition(before, changed, grid_id=grid, progress_db=db)
