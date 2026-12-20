"""Exact, non-qualifying Paper accepted terms bound to a canonical request."""

from __future__ import annotations

from dataclasses import dataclass, field

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.engineering_context import CanonicalOnlineOrderIntentV1
from gridlab.runtime.contracts import (
    CommandAcknowledgement,
    CommandDispatchObservation,
    ManagedCommandIntent,
    VenueOrderState,
)


@dataclass(frozen=True, slots=True)
class PaperOrderAcceptedTermsV1:
    strategy_intent_id: str
    command_id: str
    online_order_intent: CanonicalOnlineOrderIntentV1
    acknowledgement_id: str
    venue_order_id: str
    accepted_price: ExactDecimal
    accepted_base_quantity: ExactDecimal
    accepted_at: DomainTime
    schema_version: str = field(default="engineering-paper-accepted-terms/v1", init=False)
    evidence_authority: str = field(default="NON_QUALIFYING", init=False)

    def __post_init__(self) -> None:
        if not self.strategy_intent_id.startswith("sha256:") or not self.command_id.startswith(
            "sha256:"
        ):
            raise ValueError("accepted terms require canonical strategy and command identities")
        if not self.acknowledgement_id.startswith("sha256:") or not self.venue_order_id:
            raise ValueError("accepted terms require acknowledgement and Paper order identities")
        if self.accepted_price != self.online_order_intent.limit_price:
            raise ValueError("accepted price differs from the canonical requested price")
        if self.accepted_base_quantity != self.online_order_intent.base_quantity:
            raise ValueError("accepted quantity differs from the canonical requested quantity")
        expected_order_id = content_identity(
            "managed-order-identity/v2",
            {
                "run_context_id": self.online_order_intent.run_context_identity,
                "strategy_intent_id": self.strategy_intent_id,
            },
        )
        if self.online_order_intent.managed_order_id != expected_order_id:
            raise ValueError("accepted terms managed order identity differs from strategy intent")

    @property
    def managed_order_id(self) -> str:
        return self.online_order_intent.managed_order_id

    @property
    def accepted_terms_id(self) -> str:
        return content_identity(self.schema_version, self)

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "evidence_authority": self.evidence_authority,
            "strategy_intent_id": self.strategy_intent_id,
            "command_id": self.command_id,
            "online_order_intent": self.online_order_intent.evidence_metadata(),
            "acknowledgement_id": self.acknowledgement_id,
            "venue_order_id": self.venue_order_id,
            "accepted_price": self.accepted_price.to_payload(),
            "accepted_base_quantity": self.accepted_base_quantity.to_payload(),
            "accepted_at": self.accepted_at.identity_payload(),
            "accepted_terms_id": self.accepted_terms_id,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> PaperOrderAcceptedTermsV1:
        from datetime import datetime

        if payload.get("schema_version") != "engineering-paper-accepted-terms/v1":
            raise ValueError("unsupported Paper accepted-terms schema")
        if payload.get("evidence_authority") != "NON_QUALIFYING":
            raise ValueError("Paper accepted terms cannot gain qualifying authority")

        def nested(key: str) -> dict[str, object]:
            value = payload[key]
            if not isinstance(value, dict):
                raise ValueError(f"{key} must be a mapping")
            return dict(value)

        result = cls(
            strategy_intent_id=str(payload["strategy_intent_id"]),
            command_id=str(payload["command_id"]),
            online_order_intent=CanonicalOnlineOrderIntentV1.from_payload(
                nested("online_order_intent")
            ),
            acknowledgement_id=str(payload["acknowledgement_id"]),
            venue_order_id=str(payload["venue_order_id"]),
            accepted_price=ExactDecimal.from_payload(nested("accepted_price")),
            accepted_base_quantity=ExactDecimal.from_payload(nested("accepted_base_quantity")),
            accepted_at=DomainTime(
                datetime.fromisoformat(str(payload["accepted_at"]).replace("Z", "+00:00"))
            ),
        )
        if payload.get("accepted_terms_id") != result.accepted_terms_id:
            raise ValueError("Paper accepted-terms identity differs from its payload")
        return result


def accept_exact_paper_order(
    *,
    command: ManagedCommandIntent,
    observation: CommandDispatchObservation,
    accepted_price: ExactDecimal | None,
    accepted_base_quantity: ExactDecimal | None,
) -> PaperOrderAcceptedTermsV1:
    if command.schema_version != "runtime-command-intent/v2" or command.online_order_intent is None:
        raise ValueError("Paper acceptance requires an exact canonical command")
    if (
        observation.command_id != command.command_id
        or observation.managed_order_id != command.managed_order_id
    ):
        raise ValueError("Paper acknowledgement command identity mismatch")
    if observation.acknowledgement is not CommandAcknowledgement.ACCEPTED:
        raise ValueError("Paper acceptance requires an accepted acknowledgement")
    if observation.venue_order_state is not VenueOrderState.OPEN:
        raise ValueError("Paper acceptance requires an OPEN simulated order")
    if accepted_price is None or accepted_price != command.price:
        raise ValueError("Paper accepted price differs from requested price")
    if accepted_base_quantity is None or accepted_base_quantity != command.quantity:
        raise ValueError("Paper accepted quantity differs from requested quantity")
    assert observation.venue_order_id is not None
    assert command.strategy_intent_id is not None
    return PaperOrderAcceptedTermsV1(
        strategy_intent_id=command.strategy_intent_id,
        command_id=command.command_id,
        online_order_intent=command.online_order_intent,
        acknowledgement_id=observation.observation_id,
        venue_order_id=observation.venue_order_id,
        accepted_price=accepted_price,
        accepted_base_quantity=accepted_base_quantity,
        accepted_at=observation.observed_at,
    )
