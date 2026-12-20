"""Immutable account and credential generation identities shared by runtime contracts."""

from __future__ import annotations

from dataclasses import dataclass

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime


@dataclass(frozen=True, slots=True)
class TestnetAccountMarker:
    """A full REST account snapshot paired with its contemporaneous open orders.

    ``known_order_ids`` means the venue orders present in that ``/openOrders``
    observation. It is not a durable registry of orders that later become
    terminal.
    """

    __test__ = False

    schema_version: str
    account_type: str
    update_time_ms: int
    known_order_ids: tuple[str, ...]
    balances_digest: str

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-account-marker/v1":
            raise ValueError("unsupported testnet account marker schema")
        if not isinstance(self.account_type, str) or not self.account_type:
            raise ValueError("testnet account marker requires an account type")
        if type(self.update_time_ms) is not int or self.update_time_ms < 0:
            raise ValueError("testnet account marker update time must be non-negative")
        known_order_ids = tuple(self.known_order_ids)
        if any(not isinstance(order_id, str) or not order_id for order_id in known_order_ids):
            raise ValueError("testnet account marker order IDs must be non-empty strings")
        object.__setattr__(self, "known_order_ids", tuple(sorted(set(known_order_ids))))

    @property
    def marker_id(self) -> str:
        return content_identity("testnet-account-marker/v1", self)


@dataclass(frozen=True, slots=True)
class TestnetGeneration:
    """The uninterrupted evidence scope of one Testnet credential + account.

    A Testnet reset (Binance periodically wipes virtual accounts) begins a new
    generation. Prior generations are archived, never rewritten, and evidence
    from different generations must not be spliced together.
    """

    __test__ = False

    schema_version: str
    generation_id: str
    credential_fingerprint: str
    key_vault_version: str
    origin_marker_id: str
    established_at: DomainTime
    predecessor_generation_id: str | None
    reset_detected: bool
    closure_reason: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-credential-generation/v1":
            raise ValueError("unsupported testnet generation schema")
        if not self.generation_id.startswith("sha256:"):
            raise ValueError("testnet generation requires a deterministic identity")
        if not self.credential_fingerprint.startswith("sha256:"):
            raise ValueError("testnet generation requires a credential fingerprint")
        if not self.origin_marker_id.startswith("sha256:"):
            raise ValueError("testnet generation requires an origin marker")

    def closed(self, *, reason: str) -> TestnetGeneration:
        return TestnetGeneration(
            schema_version=self.schema_version,
            generation_id=self.generation_id,
            credential_fingerprint=self.credential_fingerprint,
            key_vault_version=self.key_vault_version,
            origin_marker_id=self.origin_marker_id,
            established_at=self.established_at,
            predecessor_generation_id=self.predecessor_generation_id,
            reset_detected=self.reset_detected,
            closure_reason=reason,
        )

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "generation_id": self.generation_id,
            "credential_fingerprint": self.credential_fingerprint,
            "key_vault_version": self.key_vault_version,
            "origin_marker_id": self.origin_marker_id,
            "established_at": self.established_at.identity_payload(),
            "predecessor_generation_id": self.predecessor_generation_id,
            "reset_detected": self.reset_detected,
            "closure_reason": self.closure_reason,
        }
