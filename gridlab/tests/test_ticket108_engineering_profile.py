from __future__ import annotations

from dataclasses import FrozenInstanceError, replace

import pytest

from gridlab.evidence_authority import (
    ENGINEERING_PAPER_PROFILE_KIND,
    ENGINEERING_PAPER_SCHEMA_PREFIX,
    NON_QUALIFYING_EVIDENCE_AUTHORITY,
    is_non_qualifying_evidence,
)
from gridlab.runtime import EngineeringPaperProfile


def _profile(**overrides: str) -> EngineeringPaperProfile:
    profile = EngineeringPaperProfile(
        strategy_configuration_identity="sha256:configuration",
        source_identity="sha256:source",
        build_identity="sha256:build",
        release_identity="sha256:release",
        simulator_identity="sha256:simulator",
        market_data_policy_identity="sha256:market-data-policy",
    )
    return replace(profile, **overrides)


def test_profile_is_immutable_public_data_paper_and_non_qualifying() -> None:
    profile = _profile()
    metadata = profile.evidence_metadata()

    assert profile.profile_kind == "ENGINEERING_PAPER"
    assert profile.evidence_authority == "NON_QUALIFYING"
    assert profile.venue == "BINANCE_SPOT"
    assert profile.execution_mode == "PAPER_SIMULATED"
    assert profile.market_data_access == "PUBLIC_ONLY"
    assert profile.credential_mode == "NONE"
    assert profile.order_submission == "LOCAL_SIMULATOR_ONLY"
    assert profile.evidence_metadata()["market_data_policy_identity"] == (
        "sha256:market-data-policy"
    )
    assert is_non_qualifying_evidence(metadata)

    with pytest.raises(FrozenInstanceError):
        setattr(profile, "evidence_authority", "QUALIFYING")
    with pytest.raises(ValueError, match="init=False"):
        replace(profile, evidence_authority="QUALIFYING")


@pytest.mark.parametrize(
    "field",
    (
        "strategy_configuration_identity",
        "source_identity",
        "build_identity",
        "release_identity",
        "simulator_identity",
        "market_data_policy_identity",
    ),
)
def test_profile_identity_binds_configuration_and_build_inputs(field: str) -> None:
    profile = _profile()
    changed = replace(profile, **{field: "sha256:changed"})

    assert profile.profile_identity.startswith("sha256:")
    assert changed.profile_identity != profile.profile_identity
    assert _profile().profile_identity == profile.profile_identity
    assert profile.evidence_metadata()["profile_identity"] == profile.profile_identity


@pytest.mark.parametrize(
    "metadata",
    (
        {"schema": f"{ENGINEERING_PAPER_SCHEMA_PREFIX}evidence/v1"},
        {"profile_kind": ENGINEERING_PAPER_PROFILE_KIND},
        {"evidence_authority": NON_QUALIFYING_EVIDENCE_AUTHORITY},
    ),
)
def test_formal_gate_marker_rejects_non_qualifying_evidence(metadata: dict[str, str]) -> None:
    assert is_non_qualifying_evidence(metadata)


def test_run_identity_binds_profile_run_and_market_data_generation() -> None:
    profile = _profile()
    run = profile.bind_run(
        run_id="sha256:run",
        market_data_generation_identity="sha256:generation",
    )
    new_generation = profile.bind_run(
        run_id="sha256:run",
        market_data_generation_identity="sha256:next-generation",
    )
    new_run = profile.bind_run(
        run_id="sha256:next-run",
        market_data_generation_identity="sha256:generation",
    )

    assert run.evidence_authority == "NON_QUALIFYING"
    assert run.identity.startswith("sha256:")
    assert run.identity != new_generation.identity
    assert run.identity != new_run.identity
    assert is_non_qualifying_evidence(run.evidence_metadata())

    with pytest.raises(ValueError, match="content identities"):
        profile.bind_run(
            run_id="arbitrary-run",
            market_data_generation_identity="sha256:generation",
        )


@pytest.mark.parametrize(
    "field",
    (
        "strategy_configuration_identity",
        "source_identity",
        "build_identity",
        "release_identity",
        "simulator_identity",
        "market_data_policy_identity",
    ),
)
def test_profile_requires_all_identity_inputs(field: str) -> None:
    with pytest.raises(ValueError, match=f"{field} is required"):
        _profile(**{field: ""})
