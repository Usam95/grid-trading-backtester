from __future__ import annotations

from backend.research_configurations import build_catalogue, build_review
from backend.schemas import ResearchConfigurationPreviewRequest


def _review(values: dict[str, object]):
    return build_review(
        ResearchConfigurationPreviewRequest(values=values),
        project_id="conditional-project",
    )


def test_catalogue_declares_backend_owned_activation_rules() -> None:
    catalogue = build_catalogue()
    fields = {field.path: field for field in catalogue.fields}

    assert catalogue.schema_version == "research-regime-aware-catalogue/v2"
    assert [
        rule.model_dump()
        for rule in fields["grid.regime.range_lookback_bars"].active_when
    ] == [
        {
            "path": "grid.regime.range_policy",
            "operator": "equals",
            "values": ["rolling"],
        }
    ]
    assert fields["grid.regime.range_atr_multiplier"].active_when[0].values == [
        "atr"
    ]
    assert fields["grid.regime.spacing_atr_multiplier"].active_when[0].path == (
        "grid.spacing"
    )
    assert fields["sizing.martingale_factor"].active_when[0].values == ["martingale"]
    assert fields["sizing.max_martingale_steps"].active_when[0].values == [
        "martingale"
    ]
    assert all(
        fields[path].inactive_reason
        for path in (
            "grid.regime.range_lookback_bars",
            "grid.regime.range_atr_multiplier",
            "grid.regime.spacing_atr_multiplier",
            "sizing.martingale_factor",
            "sizing.max_martingale_steps",
        )
    )


def test_inactive_range_spacing_and_sizing_values_do_not_change_identity() -> None:
    first = _review(
        {
            "grid.regime.range_policy": "rolling",
            "grid.regime.range_atr_multiplier": 4.0,
            "grid.spacing": "arithmetic",
            "grid.regime.spacing_atr_multiplier": 3.0,
            "sizing.mode": "fixed_quote",
            "sizing.martingale_factor": 2.0,
            "sizing.max_martingale_steps": 7,
        }
    )
    second = _review(
        {
            "grid.regime.range_policy": "rolling",
            "grid.regime.range_atr_multiplier": 40.0,
            "grid.spacing": "arithmetic",
            "grid.regime.spacing_atr_multiplier": 30.0,
            "sizing.mode": "fixed_quote",
            "sizing.martingale_factor": 9.0,
            "sizing.max_martingale_steps": 70,
        }
    )

    expected_ignored = {
        "grid.regime.range_atr_multiplier",
        "grid.regime.spacing_atr_multiplier",
        "sizing.martingale_factor",
        "sizing.max_martingale_steps",
    }
    assert first.valid and second.valid
    assert expected_ignored <= set(first.ignored_fields)
    assert expected_ignored.isdisjoint(first.active_fields)
    assert first.configuration_identity == second.configuration_identity


def test_controller_choices_activate_material_values() -> None:
    atr_first = _review(
        {
            "grid.regime.range_policy": "atr",
            "grid.regime.range_atr_multiplier": 2.0,
            "grid.spacing": "atr",
            "grid.regime.spacing_atr_multiplier": 1.0,
            "sizing.mode": "martingale",
            "sizing.martingale_factor": 1.5,
            "sizing.max_martingale_steps": 3,
        }
    )
    atr_second = _review(
        {
            "grid.regime.range_policy": "atr",
            "grid.regime.range_atr_multiplier": 3.0,
            "grid.spacing": "atr",
            "grid.regime.spacing_atr_multiplier": 2.0,
            "sizing.mode": "martingale",
            "sizing.martingale_factor": 2.0,
            "sizing.max_martingale_steps": 4,
        }
    )

    active = {
        "grid.regime.range_atr_multiplier",
        "grid.regime.spacing_atr_multiplier",
        "sizing.martingale_factor",
        "sizing.max_martingale_steps",
    }
    assert atr_first.valid and atr_second.valid
    assert "grid.regime.range_lookback_bars" in atr_first.ignored_fields
    assert active <= set(atr_first.active_fields)
    assert atr_first.configuration_identity != atr_second.configuration_identity
