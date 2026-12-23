from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from gridlab.runtime.paired_experiment import OPENING_FIELDS, manifest_identity
from gridlab.runtime.paper_campaign_manifest import (
    PaperOpeningState,
    PaperRunMetadata,
    build_paired_paper_manifest,
)
from gridlab.runtime.paper_campaign_plan import build_paper_campaign_plans
from gridlab.runtime.paper_campaign_preflight import preflight_paper_campaign
from test_ticket181_plan import warmup
from test_ticket181_preflight import BUDGET, NOW, grid


def test_manifest_binds_real_paper_plan_and_preserves_supplied_testnet():
    btc = grid("BTC", "400")
    preflight = preflight_paper_campaign((btc,), now=NOW, budgets=BUDGET)
    plans = build_paper_campaign_plans(preflight, (warmup(btc.symbol),), now=NOW)
    opening = dict.fromkeys(OPENING_FIELDS, [])
    opening.update(base_holdings="0", quote_holdings="400", grid_allocation="400")
    testnet = {
        "origin": "BINANCE_SPOT_TESTNET",
        "run_id": "testnet-run",
        "account_generation_id": "testnet-account",
        "build_digest": "sha256:" + "1" * 64,
        "dependency_digest": "sha256:" + "2" * 64,
        "policy_versions": {"execution": "testnet-v1"},
        "clock_source": "testnet-clock",
        "clock_uncertainty_us": 500,
        "grids": [
            dict(
                opening,
                symbol="BTCUSDT",
                grid_id="testnet-grid",
                epoch_id="testnet-epoch",
                market_generation_id="testnet-generation",
                fees={},
                venue_filters={},
                precision={},
                strategy={"actual": "testnet"},
                execution_assumptions={},
                random_seed=2,
            )
        ],
    }
    original = deepcopy(testnet)
    kwargs = dict(
        experiment_id="experiment",
        starts_at=NOW.value,
        ends_at=NOW.value + timedelta(hours=1),
        preflight=preflight,
        plans=plans,
        paper=PaperRunMetadata(
            "paper-run",
            "paper-account",
            "sha256:" + "3" * 64,
            "sha256:" + "4" * 64,
            {"execution": "paper-v1"},
            "paper-clock",
            100,
        ),
        openings=(PaperOpeningState(btc.grid_id, opening, 1),),
        testnet_run=testnet,
        symbol_pairs=(("BTCUSDT", "BTCUSDT"),),
    )
    manifest, digest = build_paired_paper_manifest(**kwargs)
    assert digest == manifest_identity(manifest)
    assert manifest["runs"]["TESTNET"] == original == testnet
    paper = manifest["runs"]["ENGINEERING_PAPER"]["grids"][0]
    assert paper["epoch_id"] == plans[0].activation.epoch.epoch_id
    assert paper["market_generation_id"] == plans[0].generation_identity
    assert paper["strategy"]["symbol"] == "BTCUSDT"
    testnet["grids"][0]["strategy"] = {"actual": "changed"}
    _, changed = build_paired_paper_manifest(**kwargs)
    assert changed != digest
    with pytest.raises(ValueError, match="opening"):
        build_paired_paper_manifest(**dict(kwargs, openings=()))

    for field, value in (
        ("base_holdings", "1"),
        ("quote_holdings", "399"),
        ("grid_allocation", "401"),
        ("open_orders", ["order"]),
        ("reservations", ["reserved"]),
        ("inventory_lots", ["lot"]),
        ("base_holdings", "NaN"),
    ):
        invalid = dict(opening, **{field: value})
        with pytest.raises(ValueError, match="opening"):
            build_paired_paper_manifest(
                **dict(kwargs, openings=(PaperOpeningState(btc.grid_id, invalid, 1),))
            )
    with pytest.raises(ValueError, match="bounds"):
        build_paired_paper_manifest(**dict(kwargs, starts_at=NOW.value.replace(tzinfo=None)))
    with pytest.raises(ValueError, match="clock"):
        build_paired_paper_manifest(
            **dict(kwargs, paper=replace(kwargs["paper"], clock_uncertainty_us=-1))
        )
    with pytest.raises(ValueError, match="clock"):
        build_paired_paper_manifest(**dict(kwargs, testnet_run=dict(testnet, clock_source=" ")))
    with pytest.raises(ValueError, match="mappings"):
        build_paired_paper_manifest(**dict(kwargs, symbol_pairs=(("BTCUSDT", "ETHUSDT"),)))
    wrong_rules = replace(
        preflight.rules[0], source=replace(preflight.rules[0].source, stream="wrong")
    )
    with pytest.raises(ValueError, match="plan conflicts"):
        build_paired_paper_manifest(
            **dict(kwargs, preflight=replace(preflight, rules=(wrong_rules,)))
        )
    wrong_policy = replace(plans[0].execution_policy, max_open_orders=21)
    with pytest.raises(ValueError, match="plan conflicts"):
        build_paired_paper_manifest(
            **dict(kwargs, plans=(replace(plans[0], execution_policy=wrong_policy),))
        )
