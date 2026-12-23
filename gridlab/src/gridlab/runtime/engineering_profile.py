from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import Literal

from gridlab.canonical._identity import content_identity


@dataclass(frozen=True)
class EngineeringPaperProfile:
    strategy_configuration_identity: str
    source_identity: str
    build_identity: str
    release_identity: str
    simulator_identity: str
    market_data_policy_identity: str
    schema_version: Literal["engineering-paper-profile/v1"] = field(
        default="engineering-paper-profile/v1", init=False
    )
    profile_kind: Literal["ENGINEERING_PAPER"] = field(default="ENGINEERING_PAPER", init=False)
    evidence_authority: Literal["NON_QUALIFYING"] = field(default="NON_QUALIFYING", init=False)
    venue: Literal["BINANCE_SPOT"] = field(default="BINANCE_SPOT", init=False)
    execution_mode: Literal["PAPER_SIMULATED"] = field(default="PAPER_SIMULATED", init=False)
    market_data_access: Literal["PUBLIC_ONLY"] = field(default="PUBLIC_ONLY", init=False)
    credential_mode: Literal["NONE"] = field(default="NONE", init=False)
    order_submission: Literal["LOCAL_SIMULATOR_ONLY"] = field(
        default="LOCAL_SIMULATOR_ONLY", init=False
    )

    def __post_init__(self) -> None:
        for field_name in (
            "strategy_configuration_identity",
            "source_identity",
            "build_identity",
            "release_identity",
            "simulator_identity",
            "market_data_policy_identity",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required")
        if not self.market_data_policy_identity.startswith("sha256:"):
            raise ValueError("market_data_policy_identity must be a content identity")

    @cached_property
    def profile_identity(self) -> str:
        return content_identity(
            self.schema_version,
            {
                "schema": self.schema_version,
                "profile_kind": self.profile_kind,
                "evidence_authority": self.evidence_authority,
                "venue": self.venue,
                "execution_mode": self.execution_mode,
                "market_data_access": self.market_data_access,
                "credential_mode": self.credential_mode,
                "order_submission": self.order_submission,
                "strategy_configuration_identity": self.strategy_configuration_identity,
                "source_identity": self.source_identity,
                "build_identity": self.build_identity,
                "release_identity": self.release_identity,
                "simulator_identity": self.simulator_identity,
                "market_data_policy_identity": self.market_data_policy_identity,
            },
        )

    def evidence_metadata(self) -> dict[str, object]:
        return {
            "schema": self.schema_version,
            "profile_kind": self.profile_kind,
            "evidence_authority": self.evidence_authority,
            "venue": self.venue,
            "execution_mode": self.execution_mode,
            "market_data_access": self.market_data_access,
            "credential_mode": self.credential_mode,
            "order_submission": self.order_submission,
            "strategy_configuration_identity": self.strategy_configuration_identity,
            "source_identity": self.source_identity,
            "build_identity": self.build_identity,
            "release_identity": self.release_identity,
            "simulator_identity": self.simulator_identity,
            "market_data_policy_identity": self.market_data_policy_identity,
            "profile_identity": self.profile_identity,
        }

    def bind_run(
        self,
        *,
        run_id: str,
        market_data_generation_identity: str,
    ) -> EngineeringPaperRunIdentity:
        return EngineeringPaperRunIdentity(
            profile_identity=self.profile_identity,
            run_id=run_id,
            market_data_generation_identity=market_data_generation_identity,
        )


@dataclass(frozen=True, slots=True)
class EngineeringPaperRunIdentity:
    profile_identity: str
    run_id: str
    market_data_generation_identity: str
    schema_version: Literal["engineering-paper-run-identity/v1"] = field(
        default="engineering-paper-run-identity/v1", init=False
    )
    profile_kind: Literal["ENGINEERING_PAPER"] = field(default="ENGINEERING_PAPER", init=False)
    evidence_authority: Literal["NON_QUALIFYING"] = field(default="NON_QUALIFYING", init=False)

    def __post_init__(self) -> None:
        if not self.profile_identity.startswith("sha256:") or not self.run_id.startswith("sha256:"):
            raise ValueError("profile and run identities must be content identities")
        if not self.market_data_generation_identity:
            raise ValueError("market-data generation identity is required")

    @property
    def identity(self) -> str:
        return content_identity(
            self.schema_version,
            {
                "schema": self.schema_version,
                "profile_kind": self.profile_kind,
                "evidence_authority": self.evidence_authority,
                "profile_identity": self.profile_identity,
                "run_id": self.run_id,
                "market_data_generation_identity": self.market_data_generation_identity,
            },
        )

    def evidence_metadata(self) -> dict[str, object]:
        return {
            "schema": self.schema_version,
            "profile_kind": self.profile_kind,
            "evidence_authority": self.evidence_authority,
            "profile_identity": self.profile_identity,
            "run_id": self.run_id,
            "market_data_generation_identity": self.market_data_generation_identity,
            "identity": self.identity,
        }
