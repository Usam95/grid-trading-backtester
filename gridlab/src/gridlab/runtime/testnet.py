"""Binance Spot Testnet mode adapter (Ticket 27).

This module maps the canonical venue port (`ModeAdapter`) onto Binance Spot
Testnet REST/stream evidence without changing any domain policy. It is the
environment boundary for a `Testnet Run`: API orders and virtual-account
outcomes are authoritatively handled by Binance Testnet, while this code only
signs requests, classifies venue responses into canonical dispatch evidence,
and enforces the fail-closed recovery contracts.

Design invariants (safety critical):

* Exact numbers travel as :class:`ExactDecimal`/``Decimal`` strings; never float.
* ``dispatch`` returns exactly two shapes to the runtime:
    - a populated ``ingress_item`` carrying a definitive venue outcome
      (``ACCEPTED`` or ``REJECTED``), or
    - ``ingress_item is None`` with a reason, which the runtime records as
      ``OUTCOME_UNKNOWN`` (the ambiguous / fail-closed path that hands the
      command to reconciliation).
* Local refusals that never touched the venue (missing/expired plan
  authorization, a live-credential/endpoint leak, or a plan that violates the
  discovered venue rules) *raise* before any transport call. Nothing is sent
  and the runtime freezes loudly rather than implying a possible venue effect.
* Managed client order identities are derived only from the managed order
  identity (not the attempt number). Each placement dispatch is one-shot;
  an ambiguous result is resolved through authenticated reads, never by
  automatically resubmitting the placement.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from urllib.parse import urlsplit

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.clock_ports import PlacementClock
from gridlab.runtime.contracts import (
    TestnetAccountState,
    TestnetAssetBalance,
    TestnetExecution,
    TestnetOrderUpdate,
)
from gridlab.runtime.isolated import (
    AdapterDispatchResult,
    CommandAcknowledgement,
    CommandDispatchObservation,
    CommandIntentKind,
    IngressItemKind,
    ManagedCommandIntent,
    RuntimeIngressItem,
    VenueOrderState,
)
from gridlab.runtime.reconciliation import (
    ReconciliationCase,
    ReconciliationItem,
    ReconciliationMateriality,
    ReconciliationResolution,
    ReconciliationScope,
    ReconciliationSection,
    ReconciliationSectionKind,
    ReconciliationState,
    ReconciliationStopState,
)
from gridlab.runtime.testnet_signing import (
    TestnetSigningError,
    binance_timestamp_ms,
    cancel_request_params,
    order_request_params,
    signed_query,
)
from gridlab.runtime.testnet_transport import (
    TestnetHttpResponse,
    TestnetRestTransport,
    TestnetTransportError,
)

_TESTNET_HOSTS = {"testnet.binance.vision", "api1.testnet.binance.vision"}
_PRODUCTION_HOST_MARKERS = {"api.binance.com", "api1.binance.com", "api-gcp.binance.com"}


def _require_sha256(value: str, *, name: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 71
        or not value.startswith("sha256:")
        or any(character not in "0123456789abcdef" for character in value[7:])
    ):
        raise ValueError(f"{name} must be a SHA-256 identity")


# --------------------------------------------------------------------------- #
# Local, fail-closed refusals (raised before any transport call).
# --------------------------------------------------------------------------- #
class TestnetAuthorizationError(RuntimeError):
    """A dispatch was attempted without a fresh, matching plan authorization."""

    __test__ = False


class TestnetLiveCredentialDenied(RuntimeError):
    """A production credential or endpoint was presented to the Testnet adapter."""

    __test__ = False


class TestnetAdmissionError(RuntimeError):
    """A command cannot be admitted against the discovered venue rules."""

    __test__ = False


# --------------------------------------------------------------------------- #
# Credentials and credential generations.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True, repr=False)
class BinanceTestnetCredential:
    """A Binance *Testnet-only* API identity.

    The adapter refuses to hold a production endpoint or environment; the
    secret is never embedded in any canonical identity payload.
    """

    __test__ = False

    api_key: str = field(repr=False)
    api_secret: str = field(repr=False)
    key_vault_version: str
    environment: str = "testnet"
    rest_base_url: str = "https://testnet.binance.vision"

    def __repr__(self) -> str:
        return (
            "BinanceTestnetCredential("
            f"environment={self.environment!r}, "
            f"key_vault_version={self.key_vault_version!r}, "
            "credentials=<redacted>)"
        )

    def __post_init__(self) -> None:
        if self.environment != "testnet":
            raise TestnetLiveCredentialDenied("testnet adapter only accepts a testnet environment")
        if not self.api_key or not self.api_secret:
            raise TestnetLiveCredentialDenied("testnet credential requires an api key and secret")
        if not self.key_vault_version:
            raise ValueError("testnet credential requires a key vault version")
        parsed_endpoint = urlsplit(self.rest_base_url)
        endpoint_host = (parsed_endpoint.hostname or "").lower()
        if endpoint_host in _PRODUCTION_HOST_MARKERS:
            raise TestnetLiveCredentialDenied("production endpoint denied on the testnet adapter")
        if parsed_endpoint.scheme != "https" or endpoint_host not in _TESTNET_HOSTS:
            raise TestnetLiveCredentialDenied(
                "testnet credential requires a recognised testnet endpoint"
            )

    @property
    def credential_fingerprint(self) -> str:
        api_key_digest = hashlib.sha256(self.api_key.encode("utf-8")).hexdigest()
        return content_identity(
            "testnet-credential/v1",
            {"key_vault_version": self.key_vault_version, "api_key_digest": api_key_digest},
        )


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


def testnet_account_marker_from_rest_snapshot(
    account_payload: Mapping[str, object],
    open_orders: Iterable[TestnetOrderUpdate],
) -> TestnetAccountMarker:
    """Build a reset marker from a full REST account snapshot and open orders.

    ``known_order_ids`` records the reconciled ``/openOrders`` view only. Its
    contents can shrink when an order fills or is canceled, so the generation
    ledger does not use disappearance alone as reset evidence.
    """

    account_type = _required_text(account_payload, "accountType")
    update_time_ms = account_payload.get("updateTime")
    if type(update_time_ms) is not int or update_time_ms < 0:
        raise ValueError("Testnet account snapshot requires a non-negative integer updateTime")
    raw_balances = account_payload.get("balances")
    if not isinstance(raw_balances, Sequence) or isinstance(raw_balances, (str, bytes)):
        raise ValueError("Testnet account snapshot requires a full balance sequence")
    balance_facts: list[dict[str, object]] = []
    seen_assets: set[str] = set()
    for raw_balance in raw_balances:
        if not isinstance(raw_balance, Mapping):
            raise ValueError("Testnet account snapshot balance row must be an object")
        asset = _required_text(raw_balance, "asset")
        if asset in seen_assets:
            raise ValueError("Testnet account snapshot contains a duplicate asset")
        seen_assets.add(asset)
        free = _required_native_decimal(raw_balance, "free")
        locked = _required_native_decimal(raw_balance, "locked")
        balance = TestnetAssetBalance(asset=asset, free=free, locked=locked)
        balance_facts.append(
            {
                "asset": balance.asset,
                "free": balance.free.identity_payload(),
                "locked": balance.locked.identity_payload(),
            }
        )
    balance_facts.sort(key=lambda item: str(item["asset"]))
    order_ids: list[str] = []
    for order_update in open_orders:
        if type(order_update) is not TestnetOrderUpdate:
            raise TypeError("Testnet account marker open orders must be normalized order updates")
        order_ids.append(order_update.venue_order_id)
    return TestnetAccountMarker(
        schema_version="testnet-account-marker/v1",
        account_type=account_type,
        update_time_ms=update_time_ms,
        known_order_ids=tuple(order_ids),
        balances_digest=content_identity("testnet-marker-balances/v1", tuple(balance_facts)),
    )


testnet_account_marker_from_rest_snapshot.__test__ = False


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


@dataclass(frozen=True, slots=True)
class TestnetGenerationObservation:
    """The per-observation reset decision returned to durable runtime callers."""

    __test__ = False

    generation: TestnetGeneration
    reset_detected: bool
    reset_reason: str | None
    reconciliation_required: bool
    reconciliation_reason: str | None
    previous_marker_id: str
    observed_marker_id: str

    def __post_init__(self) -> None:
        if type(self.generation) is not TestnetGeneration:
            raise TypeError("generation observation requires a TestnetGeneration")
        if self.reset_detected != (self.reset_reason is not None):
            raise ValueError("reset observation must pair its decision and reason")
        if self.reconciliation_required != (self.reconciliation_reason is not None):
            raise ValueError("reconciliation observation must pair its decision and reason")
        if self.reset_detected and self.reconciliation_required:
            raise ValueError("a reset observation cannot also be an unresolved divergence")
        if not self.previous_marker_id.startswith("sha256:") or not self.observed_marker_id.startswith(
            "sha256:"
        ):
            raise ValueError("generation observation requires marker identities")


def _generation_identity(
    *,
    credential_fingerprint: str,
    key_vault_version: str,
    origin_marker_id: str,
    predecessor: str | None,
) -> str:
    return content_identity(
        "testnet-credential-generation/v1",
        {
            "credential_fingerprint": credential_fingerprint,
            "key_vault_version": key_vault_version,
            "origin_marker_id": origin_marker_id,
            "predecessor_generation_id": predecessor,
        },
    )


class TestnetGenerationLedger:
    """Track clean Testnet markers and archive superseded generations.

    An account update-time rollback against the latest clean marker is a reset
    signal, but Binance does not guarantee every periodic Testnet reset rolls
    ``updateTime`` backward. Unexplained disappearance of previously open
    orders is therefore a reconciliation-required outcome, never proof of a
    reset by itself. A caller must reconcile terminal statuses before advancing
    the latest marker.
    """

    __test__ = False

    def __init__(self, credential: BinanceTestnetCredential) -> None:
        self._credential = credential
        self._current: TestnetGeneration | None = None
        self._origin_marker: TestnetAccountMarker | None = None
        self._latest_marker: TestnetAccountMarker | None = None
        self._archived: list[TestnetGeneration] = []

    @property
    def current(self) -> TestnetGeneration:
        if self._current is None:
            raise RuntimeError("no testnet generation established")
        return self._current

    @property
    def archived(self) -> tuple[TestnetGeneration, ...]:
        return tuple(self._archived)

    @property
    def origin_marker(self) -> TestnetAccountMarker:
        if self._origin_marker is None:
            raise RuntimeError("no testnet generation established")
        return self._origin_marker

    @property
    def latest_marker(self) -> TestnetAccountMarker:
        if self._latest_marker is None:
            raise RuntimeError("no clean Testnet account marker established")
        return self._latest_marker

    @classmethod
    def restore(
        cls,
        credential: BinanceTestnetCredential,
        *,
        generation: TestnetGeneration,
        origin_marker: TestnetAccountMarker,
        latest_marker: TestnetAccountMarker,
        archived: Sequence[TestnetGeneration] = (),
    ) -> TestnetGenerationLedger:
        """Restore a persisted generation without re-establishing its identity."""

        if type(credential) is not BinanceTestnetCredential:
            raise TypeError("Testnet generation restore requires a Binance Testnet credential")
        if type(generation) is not TestnetGeneration:
            raise TypeError("persisted Testnet generation has an invalid type")
        if type(origin_marker) is not TestnetAccountMarker or type(latest_marker) is not TestnetAccountMarker:
            raise TypeError("persisted Testnet generation requires origin and latest markers")
        fingerprint = credential.credential_fingerprint
        if (
            generation.credential_fingerprint != fingerprint
            or generation.key_vault_version != credential.key_vault_version
        ):
            raise TestnetLiveCredentialDenied(
                "persisted Testnet generation does not match the active credential"
            )
        if generation.closure_reason is not None:
            raise TestnetAdmissionError("a closed Testnet generation cannot be restored")
        if generation.origin_marker_id != origin_marker.marker_id:
            raise TestnetAdmissionError("persisted Testnet origin marker does not match its generation")
        if origin_marker.account_type != latest_marker.account_type:
            raise TestnetAdmissionError("persisted Testnet markers have different account types")
        if latest_marker.update_time_ms < origin_marker.update_time_ms:
            raise TestnetAdmissionError("persisted latest Testnet marker predates its generation origin")
        if generation.generation_id != _generation_identity(
            credential_fingerprint=generation.credential_fingerprint,
            key_vault_version=generation.key_vault_version,
            origin_marker_id=generation.origin_marker_id,
            predecessor=generation.predecessor_generation_id,
        ):
            raise TestnetAdmissionError("persisted Testnet generation identity is inconsistent")

        archived_generations = tuple(archived)
        archived_ids: set[str] = set()
        for item in archived_generations:
            if type(item) is not TestnetGeneration:
                raise TypeError("persisted archived Testnet generations have an invalid type")
            if item.generation_id in archived_ids or item.generation_id == generation.generation_id:
                raise TestnetAdmissionError("persisted Testnet generation history contains duplicates")
            archived_ids.add(item.generation_id)
            if (
                item.credential_fingerprint != fingerprint
                or item.key_vault_version != credential.key_vault_version
                or item.closure_reason is None
                or item.generation_id
                != _generation_identity(
                    credential_fingerprint=item.credential_fingerprint,
                    key_vault_version=item.key_vault_version,
                    origin_marker_id=item.origin_marker_id,
                    predecessor=item.predecessor_generation_id,
                )
            ):
                raise TestnetAdmissionError("persisted archived Testnet generation is inconsistent")
        for previous, following in zip(archived_generations, archived_generations[1:]):
            if following.predecessor_generation_id != previous.generation_id:
                raise TestnetAdmissionError("persisted Testnet generation history is discontinuous")
        if archived_generations and generation.predecessor_generation_id != archived_generations[-1].generation_id:
            raise TestnetAdmissionError("persisted Testnet predecessor does not match archived history")

        ledger = cls(credential)
        ledger._current = generation
        ledger._origin_marker = origin_marker
        ledger._latest_marker = latest_marker
        ledger._archived = list(archived_generations)
        return ledger

    def establish(self, marker: TestnetAccountMarker, *, at: DomainTime) -> TestnetGeneration:
        if self._current is not None:
            raise RuntimeError("testnet generation already established")
        fingerprint = self._credential.credential_fingerprint
        generation = TestnetGeneration(
            schema_version="testnet-credential-generation/v1",
            generation_id=_generation_identity(
                credential_fingerprint=fingerprint,
                key_vault_version=self._credential.key_vault_version,
                origin_marker_id=marker.marker_id,
                predecessor=None,
            ),
            credential_fingerprint=fingerprint,
            key_vault_version=self._credential.key_vault_version,
            origin_marker_id=marker.marker_id,
            established_at=at,
            predecessor_generation_id=None,
            reset_detected=False,
        )
        self._current = generation
        self._origin_marker = marker
        self._latest_marker = marker
        return generation

    def observe(
        self,
        marker: TestnetAccountMarker,
        *,
        at: DomainTime,
        reconciled_terminal_order_ids: Iterable[str] = (),
    ) -> TestnetGeneration:
        """Compatibility wrapper; use ``observe_with_result`` to gate divergences."""

        observation = self.observe_with_result(
            marker,
            at=at,
            reconciled_terminal_order_ids=reconciled_terminal_order_ids,
        )
        if observation.reconciliation_required:
            raise TestnetAdmissionError(
                f"Testnet account marker requires reconciliation: {observation.reconciliation_reason}"
            )
        return observation.generation

    def observe_with_result(
        self,
        marker: TestnetAccountMarker,
        *,
        at: DomainTime,
        reconciled_terminal_order_ids: Iterable[str] = (),
    ) -> TestnetGenerationObservation:
        if self._current is None or self._origin_marker is None or self._latest_marker is None:
            raise RuntimeError("testnet generation must be established before observation")
        previous_marker = self._latest_marker
        terminal_order_ids = frozenset(reconciled_terminal_order_ids)
        if any(not isinstance(order_id, str) or not order_id for order_id in terminal_order_ids):
            raise ValueError("reconciled terminal order IDs must be non-empty strings")
        if marker.account_type != previous_marker.account_type:
            return TestnetGenerationObservation(
                generation=self._current,
                reset_detected=False,
                reset_reason=None,
                reconciliation_required=True,
                reconciliation_reason="testnet_account_type_changed",
                previous_marker_id=previous_marker.marker_id,
                observed_marker_id=marker.marker_id,
            )
        reset_reason = self._reset_reason(previous_marker, marker)
        if reset_reason is None:
            missing_order_ids = set(previous_marker.known_order_ids) - set(marker.known_order_ids)
            unexplained_order_ids = missing_order_ids - terminal_order_ids
            if unexplained_order_ids:
                return TestnetGenerationObservation(
                    generation=self._current,
                    reset_detected=False,
                    reset_reason=None,
                    reconciliation_required=True,
                    reconciliation_reason="known_open_orders_disappeared_without_terminal_status",
                    previous_marker_id=previous_marker.marker_id,
                    observed_marker_id=marker.marker_id,
                )
            self._latest_marker = marker
            return TestnetGenerationObservation(
                generation=self._current,
                reset_detected=False,
                reset_reason=None,
                reconciliation_required=False,
                reconciliation_reason=None,
                previous_marker_id=previous_marker.marker_id,
                observed_marker_id=marker.marker_id,
            )

        superseded = self._current.closed(reason="testnet_account_reset_detected")
        self._archived.append(superseded)
        fingerprint = self._credential.credential_fingerprint
        successor = TestnetGeneration(
            schema_version="testnet-credential-generation/v1",
            generation_id=_generation_identity(
                credential_fingerprint=fingerprint,
                key_vault_version=self._credential.key_vault_version,
                origin_marker_id=marker.marker_id,
                predecessor=superseded.generation_id,
            ),
            credential_fingerprint=fingerprint,
            key_vault_version=self._credential.key_vault_version,
            origin_marker_id=marker.marker_id,
            established_at=at,
            predecessor_generation_id=superseded.generation_id,
            reset_detected=True,
        )
        self._current = successor
        self._origin_marker = marker
        self._latest_marker = marker
        return TestnetGenerationObservation(
            generation=successor,
            reset_detected=True,
            reset_reason=reset_reason,
            reconciliation_required=False,
            reconciliation_reason=None,
            previous_marker_id=previous_marker.marker_id,
            observed_marker_id=marker.marker_id,
        )

    @staticmethod
    def _reset_reason(previous: TestnetAccountMarker, observed: TestnetAccountMarker) -> str | None:
        if observed.update_time_ms < previous.update_time_ms:
            return "account_update_time_regressed_from_latest_clean_marker"
        return None

    def assert_single_generation(self, generation_ids: Iterable[str]) -> None:
        """Splice guard: reject evidence spanning more than the current generation."""
        distinct = set(generation_ids)
        if not distinct:
            return
        if distinct - {self.current.generation_id}:
            raise TestnetAdmissionError("evidence may not be spliced across testnet generations")


# --------------------------------------------------------------------------- #
# Bounded plan preview and fresh operator authorization.
# --------------------------------------------------------------------------- #
def managed_client_order_id(intent: ManagedCommandIntent) -> str:
    """Deterministic <=36 char Binance ``newClientOrderId`` for a managed order.

    The stable ID is for ownership/correlation across the one-shot placement
    and read-only reconciliation path. It does not make placement retries safe.
    """

    raw = intent.managed_order_id
    digest = raw.split(":", 1)[1] if ":" in raw else raw
    return f"gl{digest[:32]}"


def _domain_time_from_payload(value: object, *, field_name: str) -> DomainTime:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be an ISO-8601 string")
    return DomainTime(datetime.fromisoformat(value.replace("Z", "+00:00")))


def _exact_decimal_from_payload(value: object, *, field_name: str) -> ExactDecimal:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be an exact-decimal payload")
    return ExactDecimal.from_payload(dict(value))


class TestnetStartRefusal(ValueError):
    """Fail-closed refusal of a Testnet START with a stable, secret-free reason code."""

    __test__ = False

    REASON_CODES = frozenset(
        {
            "PREVIEW_DIGEST_MISMATCH",
            "PREVIEW_EXPIRED",
            "PLAN_TERMS_CHANGED",
            "VENUE_RULES_CHANGED",
            "MARKET_EVIDENCE_CHANGED",
            "MARKET_EVIDENCE_STALE",
            "ACCOUNT_STATE_CHANGED",
            "SAFETY_POSTURE_REFUSED",
            "CLOCK_OR_FRESHNESS_FAILURE",
            "STARTUP_EVIDENCE_STALE",
            "RUNTIME_NOT_STARTABLE",
            "CLASSIFICATION_UNCONFIRMED",
            "STRATEGY_ELIGIBILITY_CHANGED",
            "FILL_PROFILE_PAIRED_ECONOMICS_REFUSED",
            "FILL_PROFILE_BUY_NOT_PASSIVE",
            "START_PRECONDITION_FAILED",
        }
    )

    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        if reason_code not in self.REASON_CODES:
            raise ValueError("unsupported Testnet START refusal reason code")
        super().__init__(message)
        self.reason_code = reason_code
        self.details = dict(details or {})

    def report(self) -> dict[str, object]:
        return {
            "schema_version": "testnet-start-refusal/v1",
            "status": "REFUSED",
            "reason_code": self.reason_code,
            "message": str(self),
            "details": self.details,
            "order_actions": "none",
            "credentials_included": False,
        }

@dataclass(frozen=True, slots=True)
class TestnetPlanOrderTerms:
    """Secret-free exact order terms shown in a Testnet plan preview."""

    __test__ = False

    schema_version: str
    intent_fingerprint: str
    command_schema_version: str
    command_kind: str
    managed_order_id: str
    client_order_id: str
    symbol: str
    side: str
    quantity: ExactDecimal
    price: ExactDecimal
    notional: ExactDecimal
    order_style: str
    order_type: str
    time_in_force: str | None
    aggressive_allowed: bool
    wire_parameters: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-plan-order-terms/v1":
            raise ValueError("unsupported Testnet plan order terms schema")
        if not self.intent_fingerprint.startswith("sha256:"):
            raise ValueError("plan order terms require an intent fingerprint")
        if self.command_schema_version not in {
            "runtime-command-intent/v1",
            "runtime-command-intent/v3",
        }:
            raise ValueError("plan order terms require a supported Testnet command schema")
        if self.command_kind not in {
            CommandIntentKind.BOOTSTRAP_BUY.value,
            CommandIntentKind.PLACE_RUNG_ORDER.value,
            CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER.value,
        }:
            raise ValueError("plan order terms require a placement command kind")
        if not all(
            isinstance(value, str) and value
            for value in (
                self.managed_order_id,
                self.client_order_id,
                self.symbol,
                self.order_style,
            )
        ):
            raise ValueError("plan order terms require public order identities and style")
        if not self.managed_order_id.startswith("sha256:"):
            raise ValueError("plan order terms require a managed order identity")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("plan order terms side must be BUY or SELL")
        if (
            self.quantity.kind != "base_quantity"
            or self.price.kind != "price"
            or self.notional.kind != "quote_quantity"
            or self.quantity.decimal <= 0
            or self.price.decimal <= 0
            or self.notional.decimal <= 0
        ):
            raise ValueError("plan order terms require positive exact financial amounts")
        if self.notional.decimal != self.price.decimal * self.quantity.decimal:
            raise ValueError("plan order notional does not match exact quantity and price")
        if self.order_type not in {"LIMIT", "LIMIT_MAKER"}:
            raise ValueError("plan order terms have an unsupported Binance order type")
        if self.order_type == "LIMIT" and self.time_in_force != "GTC":
            raise ValueError("LIMIT order terms require GTC time in force")
        if self.order_type == "LIMIT_MAKER" and self.time_in_force is not None:
            raise ValueError("LIMIT_MAKER terms cannot carry time in force")
        if type(self.aggressive_allowed) is not bool:
            raise TypeError("aggressive_allowed must be a boolean")
        if not isinstance(self.wire_parameters, tuple) or any(
            not isinstance(pair, tuple)
            or len(pair) != 2
            or any(not isinstance(item, str) for item in pair)
            for pair in self.wire_parameters
        ):
            raise TypeError("wire_parameters must be an immutable tuple of string pairs")
        parameters = dict(self.wire_parameters)
        if len(parameters) != len(self.wire_parameters):
            raise ValueError("wire_parameters must not contain duplicate keys")
        if (
            parameters.get("symbol") != self.symbol
            or parameters.get("side") != self.side
            or parameters.get("type") != self.order_type
            or parameters.get("quantity") != self.quantity.canonical
            or parameters.get("price") != self.price.canonical
            or parameters.get("newClientOrderId") != self.client_order_id
            or parameters.get("newOrderRespType") != "FULL"
            or parameters.get("timeInForce") != self.time_in_force
        ):
            raise ValueError("wire parameters do not match the typed plan order terms")

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "intent_fingerprint": self.intent_fingerprint,
            "command_schema_version": self.command_schema_version,
            "command_kind": self.command_kind,
            "managed_order_id": self.managed_order_id,
            "client_order_id": self.client_order_id,
            "symbol": self.symbol,
            "side": self.side,
            "quantity": self.quantity.to_payload(),
            "price": self.price.to_payload(),
            "notional": self.notional.to_payload(),
            "order_style": self.order_style,
            "order_type": self.order_type,
            "time_in_force": self.time_in_force,
            "aggressive_allowed": self.aggressive_allowed,
            "wire_parameters": [list(pair) for pair in self.wire_parameters],
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> TestnetPlanOrderTerms:
        expected = {
            "schema_version",
            "intent_fingerprint",
            "command_schema_version",
            "command_kind",
            "managed_order_id",
            "client_order_id",
            "symbol",
            "side",
            "quantity",
            "price",
            "notional",
            "order_style",
            "order_type",
            "time_in_force",
            "aggressive_allowed",
            "wire_parameters",
        }
        if set(payload) != expected:
            raise ValueError("Testnet plan order terms payload has unexpected fields")
        wire = payload["wire_parameters"]
        if not isinstance(wire, (list, tuple)) or any(
            not isinstance(pair, (list, tuple)) or len(pair) != 2 for pair in wire
        ):
            raise ValueError("wire_parameters payload must be a sequence of string pairs")
        return cls(
            schema_version=cast(str, payload["schema_version"]),
            intent_fingerprint=cast(str, payload["intent_fingerprint"]),
            command_schema_version=cast(str, payload["command_schema_version"]),
            command_kind=cast(str, payload["command_kind"]),
            managed_order_id=cast(str, payload["managed_order_id"]),
            client_order_id=cast(str, payload["client_order_id"]),
            symbol=cast(str, payload["symbol"]),
            side=cast(str, payload["side"]),
            quantity=_exact_decimal_from_payload(payload["quantity"], field_name="quantity"),
            price=_exact_decimal_from_payload(payload["price"], field_name="price"),
            notional=_exact_decimal_from_payload(payload["notional"], field_name="notional"),
            order_style=cast(str, payload["order_style"]),
            order_type=cast(str, payload["order_type"]),
            time_in_force=cast(str | None, payload["time_in_force"]),
            aggressive_allowed=cast(bool, payload["aggressive_allowed"]),
            wire_parameters=tuple((cast(str, pair[0]), cast(str, pair[1])) for pair in wire),
        )


@dataclass(frozen=True, slots=True)
class TestnetPlanPreview:
    """A bounded, expiring preview of one immutable Testnet plan (grid epoch)."""

    __test__ = False

    schema_version: str
    epoch_id: str
    symbol: str
    generation_id: str
    venue_rules_id: str
    rung_count: int
    gross_base: ExactDecimal
    gross_quote: ExactDecimal
    previewed_at: DomainTime
    expires_at: DomainTime
    order_intents: tuple[TestnetPlanOrderTerms, ...] = ()
    intent_fingerprint: str = ""
    run_id: str | None = None
    allocation_id: str | None = None
    configuration_id: str | None = None
    risk_limits_identity: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version not in {"testnet-plan-preview/v1", "testnet-plan-preview/v2"}:
            raise ValueError("unsupported testnet plan preview schema")
        if not self.epoch_id or not self.generation_id.startswith("sha256:"):
            raise ValueError("testnet plan preview requires epoch and generation identities")
        if self.rung_count <= 0:
            raise ValueError("testnet plan preview requires at least one rung")
        if self.expires_at.value <= self.previewed_at.value:
            raise ValueError("testnet plan preview must expire after it is previewed")
        object.__setattr__(self, "order_intents", tuple(self.order_intents))
        if self.schema_version == "testnet-plan-preview/v1":
            if self.order_intents or self.intent_fingerprint:
                raise ValueError("legacy v1 previews cannot carry version 2 intent terms")
            return
        if len(self.order_intents) != self.rung_count or any(
            not isinstance(item, TestnetPlanOrderTerms) for item in self.order_intents
        ):
            raise ValueError("version 2 preview requires exact terms for every rung")
        if (
            self.gross_base.kind != "base_quantity"
            or self.gross_quote.kind != "quote_quantity"
            or sum((item.quantity.decimal for item in self.order_intents), Decimal("0"))
            != self.gross_base.decimal
            or sum((item.notional.decimal for item in self.order_intents), Decimal("0"))
            != self.gross_quote.decimal
        ):
            raise ValueError("preview totals do not match exact order terms")
        _require_sha256(self.intent_fingerprint, name="intent fingerprint")
        expected_fingerprint = content_identity(
            "testnet-plan-intent-set/v1",
            tuple(item.intent_fingerprint for item in self.order_intents),
        )
        if self.intent_fingerprint != expected_fingerprint:
            raise ValueError("preview intent fingerprint does not match its exact order terms")
        context = (self.run_id, self.allocation_id, self.configuration_id, self.risk_limits_identity)
        if any(value is not None for value in context):
            if any(not isinstance(value, str) or not value for value in context):
                raise ValueError("Testnet plan context identities must be all present or all absent")
            for value, name in zip(
                context,
                ("run ID", "allocation ID", "configuration ID", "risk limits identity"),
            ):
                _require_sha256(cast(str, value), name=name)
        if any(item.command_schema_version == "runtime-command-intent/v3" for item in self.order_intents):
            if any(value is None for value in context):
                raise ValueError("canonical v3 previews require run, allocation, configuration, and risk identities")

    @property
    def preview_digest(self) -> str:
        if self.schema_version == "testnet-plan-preview/v1":
            return content_identity(
                "testnet-plan-preview/v1",
                {
                    "schema_version": self.schema_version,
                    "epoch_id": self.epoch_id,
                    "symbol": self.symbol,
                    "generation_id": self.generation_id,
                    "venue_rules_id": self.venue_rules_id,
                    "rung_count": self.rung_count,
                    "gross_base": self.gross_base,
                    "gross_quote": self.gross_quote,
                    "previewed_at": self.previewed_at,
                    "expires_at": self.expires_at,
                },
            )
        return content_identity("testnet-plan-preview/v2", self)

    def to_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "epoch_id": self.epoch_id,
            "symbol": self.symbol,
            "generation_id": self.generation_id,
            "venue_rules_id": self.venue_rules_id,
            "rung_count": self.rung_count,
            "gross_base": self.gross_base.to_payload(),
            "gross_quote": self.gross_quote.to_payload(),
            "previewed_at": self.previewed_at.identity_payload(),
            "expires_at": self.expires_at.identity_payload(),
        }
        if self.schema_version == "testnet-plan-preview/v2":
            payload["order_intents"] = [item.to_payload() for item in self.order_intents]
            payload["intent_fingerprint"] = self.intent_fingerprint
            payload["run_id"] = self.run_id
            payload["allocation_id"] = self.allocation_id
            payload["configuration_id"] = self.configuration_id
            payload["risk_limits_identity"] = self.risk_limits_identity
        return payload

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> TestnetPlanPreview:
        schema_version = payload.get("schema_version")
        base_fields = {
            "schema_version",
            "epoch_id",
            "symbol",
            "generation_id",
            "venue_rules_id",
            "rung_count",
            "gross_base",
            "gross_quote",
            "previewed_at",
            "expires_at",
        }
        if schema_version == "testnet-plan-preview/v1":
            expected = base_fields
            order_intents: tuple[TestnetPlanOrderTerms, ...] = ()
            intent_fingerprint = ""
        elif schema_version == "testnet-plan-preview/v2":
            expected = base_fields | {
                "order_intents",
                "intent_fingerprint",
                "run_id",
                "allocation_id",
                "configuration_id",
                "risk_limits_identity",
            }
            raw_orders = payload.get("order_intents")
            if not isinstance(raw_orders, (list, tuple)):
                raise ValueError("order_intents payload must be a sequence")
            order_intents = tuple(
                TestnetPlanOrderTerms.from_payload(cast(Mapping[str, object], item))
                for item in raw_orders
                if isinstance(item, Mapping)
            )
            if len(order_intents) != len(raw_orders):
                raise ValueError("order_intents payload contains an invalid entry")
            intent_fingerprint = cast(str, payload.get("intent_fingerprint"))
        else:
            raise ValueError("unsupported Testnet plan preview schema")
        if set(payload) != expected:
            raise ValueError("Testnet plan preview payload has unexpected fields")
        if type(payload["rung_count"]) is not int:
            raise ValueError("rung_count must be an integer")
        return cls(
            schema_version=cast(str, schema_version),
            epoch_id=cast(str, payload["epoch_id"]),
            symbol=cast(str, payload["symbol"]),
            generation_id=cast(str, payload["generation_id"]),
            venue_rules_id=cast(str, payload["venue_rules_id"]),
            rung_count=cast(int, payload["rung_count"]),
            gross_base=_exact_decimal_from_payload(payload["gross_base"], field_name="gross_base"),
            gross_quote=_exact_decimal_from_payload(payload["gross_quote"], field_name="gross_quote"),
            previewed_at=_domain_time_from_payload(payload["previewed_at"], field_name="previewed_at"),
            expires_at=_domain_time_from_payload(payload["expires_at"], field_name="expires_at"),
            order_intents=order_intents,
            intent_fingerprint=intent_fingerprint,
            run_id=cast(str | None, payload.get("run_id")),
            allocation_id=cast(str | None, payload.get("allocation_id")),
            configuration_id=cast(str | None, payload.get("configuration_id")),
            risk_limits_identity=cast(str | None, payload.get("risk_limits_identity")),
        )


def _plan_order_intent_fingerprint(
    intent: ManagedCommandIntent,
    *,
    symbol: str,
    generation_id: str,
    rules: VenueRuleEvidence,
    aggressive_allowed: bool,
    run_id: str | None,
    allocation_id: str | None,
    configuration_id: str | None,
    risk_limits_identity: str | None,
    wire_parameters: tuple[tuple[str, str], ...],
) -> str:
    return content_identity(
        "testnet-plan-order-intent/v1",
        {
            "command_id": intent.command_id,
            "active_epoch_id": intent.active_epoch_id,
            "generation_id": generation_id,
            "symbol": symbol,
            "venue_rules_id": rules.evidence_id,
            "aggressive_allowed": aggressive_allowed,
            "run_id": run_id,
            "allocation_id": allocation_id,
            "configuration_id": configuration_id,
            "risk_limits_identity": risk_limits_identity,
            "wire_parameters": wire_parameters,
        },
    )


def _plan_order_terms(
    intent: ManagedCommandIntent,
    *,
    symbol: str,
    generation_id: str,
    rules: VenueRuleEvidence,
    aggressive_allowed: bool,
    run_id: str | None,
    allocation_id: str | None,
    configuration_id: str | None,
    risk_limits_identity: str | None,
) -> TestnetPlanOrderTerms:
    client_order_id = managed_client_order_id(intent)
    wire_parameters = order_request_params(
        intent,
        rules=rules,
        symbol=symbol,
        client_order_id=client_order_id,
        aggressive_allowed=aggressive_allowed,
    )
    parameters = dict(wire_parameters)
    assert intent.price is not None  # enforced by order_request_params
    notional = intent.price.decimal * intent.quantity.decimal
    return TestnetPlanOrderTerms(
        schema_version="testnet-plan-order-terms/v1",
        intent_fingerprint=_plan_order_intent_fingerprint(
            intent,
            symbol=symbol,
            generation_id=generation_id,
            rules=rules,
            aggressive_allowed=aggressive_allowed,
            run_id=run_id,
            allocation_id=allocation_id,
            configuration_id=configuration_id,
            risk_limits_identity=risk_limits_identity,
            wire_parameters=wire_parameters,
        ),
        command_schema_version=intent.schema_version,
        command_kind=intent.command_kind.value,
        managed_order_id=intent.managed_order_id,
        client_order_id=client_order_id,
        symbol=symbol,
        side=intent.side,
        quantity=intent.quantity,
        price=intent.price,
        notional=ExactDecimal.parse(format(notional, "f"), kind="quote_quantity"),
        order_style=intent.order_style,
        order_type=parameters["type"],
        time_in_force=parameters.get("timeInForce"),
        aggressive_allowed=aggressive_allowed,
        wire_parameters=wire_parameters,
    )


def preview_plan(
    *,
    epoch_id: str,
    symbol: str,
    generation_id: str,
    rules: VenueRuleEvidence,
    rungs: Sequence[ManagedCommandIntent],
    previewed_at: DomainTime,
    expires_at: DomainTime,
    aggressive_allowed: bool = False,
    run_id: str | None = None,
    allocation_id: str | None = None,
    configuration_id: str | None = None,
    risk_limits_identity: str | None = None,
) -> TestnetPlanPreview:
    """Validate a plan's rungs against the discovered rules and summarise it.

    Every rung is validated through the same signing path used for a real
    submission, so a preview cannot describe an order the venue would refuse.
    """

    if not rungs:
        raise TestnetAdmissionError("a testnet plan preview requires at least one rung")
    command_schemas = {intent.schema_version for intent in rungs}
    if len(command_schemas) != 1:
        raise TestnetAdmissionError("plan preview rungs may not mix command schemas")
    if "runtime-command-intent/v3" in command_schemas:
        exact_orders = tuple(intent.exact_order_intent for intent in rungs)
        if any(exact is None for exact in exact_orders):
            raise TestnetAdmissionError("canonical v3 plan preview requires exact order intents")
        derived_run_ids = {cast(Any, exact).run_id for exact in exact_orders}
        derived_allocation_ids = {cast(Any, exact).allocation_id for exact in exact_orders}
        if len(derived_run_ids) != 1 or len(derived_allocation_ids) != 1:
            raise TestnetAdmissionError("plan preview rungs must share one run and allocation")
        derived_run_id = next(iter(derived_run_ids))
        derived_allocation_id = next(iter(derived_allocation_ids))
        if run_id is not None and run_id != derived_run_id:
            raise TestnetAdmissionError("preview run ID differs from canonical order intent")
        if allocation_id is not None and allocation_id != derived_allocation_id:
            raise TestnetAdmissionError("preview allocation ID differs from canonical order intent")
        run_id = derived_run_id
        allocation_id = derived_allocation_id
        if configuration_id is None or risk_limits_identity is None:
            raise TestnetAdmissionError(
                "canonical v3 plan preview requires configuration and risk limits identities"
            )
    context = (run_id, allocation_id, configuration_id, risk_limits_identity)
    if any(value is not None for value in context) and any(
        not isinstance(value, str) or not value for value in context
    ):
        raise TestnetAdmissionError("preview context identities must be all present or all absent")
    for value, name in zip(
        context,
        ("run ID", "allocation ID", "configuration ID", "risk limits identity"),
    ):
        if value is not None:
            try:
                _require_sha256(value, name=name)
            except ValueError as exc:
                raise TestnetAdmissionError(f"preview {name} must be a SHA-256 identity") from exc
    gross_base = Decimal("0")
    gross_quote = Decimal("0")
    order_intents: list[TestnetPlanOrderTerms] = []
    for intent in rungs:
        if intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER:
            raise TestnetAdmissionError("plan preview rungs must be order placements")
        if (
            intent.schema_version == "runtime-command-intent/v3"
            and intent.active_epoch_id != epoch_id
        ):
            raise TestnetAdmissionError("plan preview rung does not belong to the previewed epoch")
        try:
            terms = _plan_order_terms(
                intent,
                symbol=symbol,
                generation_id=generation_id,
                rules=rules,
                aggressive_allowed=aggressive_allowed,
                run_id=run_id,
                allocation_id=allocation_id,
                configuration_id=configuration_id,
                risk_limits_identity=risk_limits_identity,
            )
        except TestnetSigningError as exc:
            raise TestnetAdmissionError(f"plan rung violates venue rules: {exc}") from exc
        order_intents.append(terms)
        assert intent.price is not None  # guaranteed by order_request_params
        gross_base += intent.quantity.decimal
        gross_quote += intent.price.decimal * intent.quantity.decimal
    order_terms = tuple(order_intents)
    return TestnetPlanPreview(
        schema_version="testnet-plan-preview/v2",
        epoch_id=epoch_id,
        symbol=symbol,
        generation_id=generation_id,
        venue_rules_id=rules.evidence_id,
        rung_count=len(rungs),
        gross_base=ExactDecimal.parse(format(gross_base, "f"), kind="base_quantity"),
        gross_quote=ExactDecimal.parse(format(gross_quote, "f"), kind="quote_quantity"),
        previewed_at=previewed_at,
        expires_at=expires_at,
        order_intents=order_terms,
        intent_fingerprint=content_identity(
            "testnet-plan-intent-set/v1",
            tuple(item.intent_fingerprint for item in order_terms),
        ),
        run_id=run_id,
        allocation_id=allocation_id,
        configuration_id=configuration_id,
        risk_limits_identity=risk_limits_identity,
    )


@dataclass(frozen=True, slots=True)
class TestnetPlanAuthorization:
    """A fresh confirmation binding one preview and its allowed order intents."""

    __test__ = False

    schema_version: str
    authorization_id: str
    preview_digest: str
    epoch_id: str
    generation_id: str
    operator_id: str
    confirmed_at: DomainTime
    expires_at: DomainTime
    intent_fingerprint: str | None = None
    allowed_intent_fingerprints: tuple[str, ...] = ()
    run_id: str | None = None
    allocation_id: str | None = None
    configuration_id: str | None = None
    risk_limits_identity: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version not in {
            "testnet-plan-authorization/v1",
            "testnet-plan-authorization/v2",
        }:
            raise ValueError("unsupported testnet plan authorization schema")
        if not self.preview_digest.startswith("sha256:"):
            raise ValueError("authorization must bind a preview digest")
        if not self.operator_id:
            raise ValueError("authorization requires an operator identity")
        if self.expires_at.value <= self.confirmed_at.value:
            raise ValueError("authorization must expire after confirmation")
        object.__setattr__(self, "allowed_intent_fingerprints", tuple(self.allowed_intent_fingerprints))
        if self.schema_version == "testnet-plan-authorization/v1":
            if self.intent_fingerprint is not None or self.allowed_intent_fingerprints or any(
                value is not None
                for value in (
                    self.run_id,
                    self.allocation_id,
                    self.configuration_id,
                    self.risk_limits_identity,
                )
            ):
                raise ValueError("legacy v1 authorization cannot carry version 2 intent membership")
            if self._authorization_identity() != self.authorization_id:
                raise ValueError("authorization ID does not match its immutable scope and membership")
            return
        if self.intent_fingerprint is None:
            raise ValueError("version 2 authorization requires an intent fingerprint")
        _require_sha256(self.intent_fingerprint, name="authorization intent fingerprint")
        if not self.allowed_intent_fingerprints:
            raise ValueError("version 2 authorization requires placement intent membership")
        for fingerprint in self.allowed_intent_fingerprints:
            _require_sha256(fingerprint, name="allowed intent fingerprint")
        expected_fingerprint = content_identity(
            "testnet-plan-intent-set/v1", self.allowed_intent_fingerprints
        )
        if self.intent_fingerprint != expected_fingerprint:
            raise ValueError("authorization membership does not match its intent fingerprint")
        context = (self.run_id, self.allocation_id, self.configuration_id, self.risk_limits_identity)
        if any(value is not None for value in context):
            if any(not isinstance(value, str) or not value for value in context):
                raise ValueError("authorization context identities must be all present or all absent")
            for value, name in zip(
                context,
                ("run ID", "allocation ID", "configuration ID", "risk limits identity"),
            ):
                _require_sha256(cast(str, value), name=name)
        if self._authorization_identity() != self.authorization_id:
            raise ValueError("authorization ID does not match its immutable scope and membership")

    def _authorization_identity(self) -> str:
        if self.schema_version == "testnet-plan-authorization/v1":
            return content_identity(
                "testnet-plan-authorization/v1",
                {
                    "preview_digest": self.preview_digest,
                    "operator_id": self.operator_id,
                    "confirmed_at": self.confirmed_at.identity_payload(),
                },
            )
        return content_identity(
            "testnet-plan-authorization/v2",
            {
                "preview_digest": self.preview_digest,
                "intent_fingerprint": self.intent_fingerprint,
                "allowed_intent_fingerprints": self.allowed_intent_fingerprints,
                "run_id": self.run_id,
                "allocation_id": self.allocation_id,
                "configuration_id": self.configuration_id,
                "risk_limits_identity": self.risk_limits_identity,
                "operator_id": self.operator_id,
                "confirmed_at": self.confirmed_at.identity_payload(),
                "expires_at": self.expires_at.identity_payload(),
            },
        )

    @classmethod
    def authorize(
        cls,
        preview: TestnetPlanPreview,
        *,
        operator_id: str,
        confirmed_at: DomainTime,
        expires_at: DomainTime,
    ) -> TestnetPlanAuthorization:
        if preview.schema_version != "testnet-plan-preview/v2" or not preview.order_intents:
            raise TestnetAuthorizationError(
                "a fresh version 2 preview with exact order terms is required for placement"
            )
        if expires_at.value <= confirmed_at.value:
            raise ValueError("authorization must expire after confirmation")
        authorization_id = content_identity(
            "testnet-plan-authorization/v2",
            {
                "preview_digest": preview.preview_digest,
                "intent_fingerprint": preview.intent_fingerprint,
                "allowed_intent_fingerprints": tuple(
                    item.intent_fingerprint for item in preview.order_intents
                ),
                "run_id": preview.run_id,
                "allocation_id": preview.allocation_id,
                "configuration_id": preview.configuration_id,
                "risk_limits_identity": preview.risk_limits_identity,
                "operator_id": operator_id,
                "confirmed_at": confirmed_at.identity_payload(),
                "expires_at": expires_at.identity_payload(),
            },
        )
        return cls(
            schema_version="testnet-plan-authorization/v2",
            authorization_id=authorization_id,
            preview_digest=preview.preview_digest,
            epoch_id=preview.epoch_id,
            generation_id=preview.generation_id,
            operator_id=operator_id,
            confirmed_at=confirmed_at,
            expires_at=expires_at,
            intent_fingerprint=preview.intent_fingerprint,
            allowed_intent_fingerprints=tuple(
                item.intent_fingerprint for item in preview.order_intents
            ),
            run_id=preview.run_id,
            allocation_id=preview.allocation_id,
            configuration_id=preview.configuration_id,
            risk_limits_identity=preview.risk_limits_identity,
        )

    def covers(self, *, epoch_id: str, generation_id: str, at: DomainTime) -> bool:
        return (
            self.epoch_id == epoch_id
            and self.generation_id == generation_id
            and at.value < self.expires_at.value
        )

    def covers_cancel(self, *, generation_id: str) -> bool:
        """Keep registered risk-reducing cancels available within this account generation."""

        return self.generation_id == generation_id

    def covers_intent(
        self,
        intent: ManagedCommandIntent,
        *,
        symbol: str,
        generation_id: str,
        rules: VenueRuleEvidence,
        aggressive_allowed: bool,
        at: DomainTime,
        run_id: str | None = None,
        allocation_id: str | None = None,
        configuration_id: str | None = None,
        risk_limits_identity: str | None = None,
        consequence_authorization: TestnetPlanConsequenceAuthorization | None = None,
    ) -> bool:
        """Check scope and exact signed placement terms against durable consent."""

        if (
            self.schema_version != "testnet-plan-authorization/v2"
            or not self.covers(
                epoch_id=intent.active_epoch_id,
                generation_id=generation_id,
                at=at,
            )
            or intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER
            or (run_id is not None and run_id != self.run_id)
            or (allocation_id is not None and allocation_id != self.allocation_id)
            or (configuration_id is not None and configuration_id != self.configuration_id)
            or (risk_limits_identity is not None and risk_limits_identity != self.risk_limits_identity)
        ):
            return False
        try:
            fingerprint = _plan_order_terms(
                intent,
                symbol=symbol,
                generation_id=generation_id,
                rules=rules,
                aggressive_allowed=aggressive_allowed,
                run_id=self.run_id,
                allocation_id=self.allocation_id,
                configuration_id=self.configuration_id,
                risk_limits_identity=self.risk_limits_identity,
            ).intent_fingerprint
        except TestnetSigningError:
            return False
        if fingerprint in self.allowed_intent_fingerprints:
            return consequence_authorization is None
        if consequence_authorization is None:
            return False
        return consequence_authorization.covers_intent(
            self,
            intent,
            symbol=symbol,
            generation_id=generation_id,
            rules=rules,
            aggressive_allowed=aggressive_allowed,
            at=at,
            run_id=run_id,
            allocation_id=allocation_id,
            configuration_id=configuration_id,
            risk_limits_identity=risk_limits_identity,
        )

    def to_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "authorization_id": self.authorization_id,
            "preview_digest": self.preview_digest,
            "epoch_id": self.epoch_id,
            "generation_id": self.generation_id,
            "operator_id": self.operator_id,
            "confirmed_at": self.confirmed_at.identity_payload(),
            "expires_at": self.expires_at.identity_payload(),
        }
        if self.schema_version == "testnet-plan-authorization/v2":
            payload["intent_fingerprint"] = self.intent_fingerprint
            payload["allowed_intent_fingerprints"] = list(self.allowed_intent_fingerprints)
            payload["run_id"] = self.run_id
            payload["allocation_id"] = self.allocation_id
            payload["configuration_id"] = self.configuration_id
            payload["risk_limits_identity"] = self.risk_limits_identity
        return payload

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> TestnetPlanAuthorization:
        schema_version = payload.get("schema_version")
        base_fields = {
            "schema_version",
            "authorization_id",
            "preview_digest",
            "epoch_id",
            "generation_id",
            "operator_id",
            "confirmed_at",
            "expires_at",
        }
        if schema_version == "testnet-plan-authorization/v1":
            expected = base_fields
            intent_fingerprint = None
            allowed: tuple[str, ...] = ()
        elif schema_version == "testnet-plan-authorization/v2":
            expected = base_fields | {
                "intent_fingerprint",
                "allowed_intent_fingerprints",
                "run_id",
                "allocation_id",
                "configuration_id",
                "risk_limits_identity",
            }
            raw_allowed = payload.get("allowed_intent_fingerprints")
            if not isinstance(raw_allowed, (list, tuple)) or any(
                not isinstance(item, str) for item in raw_allowed
            ):
                raise ValueError("allowed_intent_fingerprints payload must be a string sequence")
            allowed = tuple(raw_allowed)
            intent_fingerprint = cast(str, payload.get("intent_fingerprint"))
        else:
            raise ValueError("unsupported Testnet plan authorization schema")
        if set(payload) != expected:
            raise ValueError("Testnet plan authorization payload has unexpected fields")
        return cls(
            schema_version=cast(str, schema_version),
            authorization_id=cast(str, payload["authorization_id"]),
            preview_digest=cast(str, payload["preview_digest"]),
            epoch_id=cast(str, payload["epoch_id"]),
            generation_id=cast(str, payload["generation_id"]),
            operator_id=cast(str, payload["operator_id"]),
            confirmed_at=_domain_time_from_payload(payload["confirmed_at"], field_name="confirmed_at"),
            expires_at=_domain_time_from_payload(payload["expires_at"], field_name="expires_at"),
            intent_fingerprint=intent_fingerprint,
            allowed_intent_fingerprints=allowed,
            run_id=cast(str | None, payload.get("run_id")),
            allocation_id=cast(str | None, payload.get("allocation_id")),
            configuration_id=cast(str | None, payload.get("configuration_id")),
            risk_limits_identity=cast(str | None, payload.get("risk_limits_identity")),
        )


@dataclass(frozen=True, slots=True)
class TestnetPlanConsequenceAuthorization:
    """Durable, single-intent proof for one fill-caused paired order."""

    __test__ = False

    schema_version: str
    proof_id: str
    original_authorization_id: str
    original_preview_digest: str
    generation_id: str
    run_id: str
    allocation_id: str
    configuration_id: str
    risk_limits_identity: str
    source_execution_identity: str
    source_trade_id: int
    source_execution_side: str
    source_account_scope_id: str
    source_managed_order_id: str
    source_symbol: str
    symbol: str
    cause_id: str
    rung_id: str
    paired_rung_id: str
    role: str
    intent_command_id: str
    intent_fingerprint: str
    issued_at: DomainTime
    expires_at: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-plan-consequence-authorization/v1":
            raise ValueError("unsupported Testnet plan consequence authorization schema")
        for value, name in (
            (self.proof_id, "proof ID"),
            (self.original_authorization_id, "original authorization ID"),
            (self.original_preview_digest, "original preview digest"),
            (self.generation_id, "generation ID"),
            (self.run_id, "run ID"),
            (self.allocation_id, "allocation ID"),
            (self.configuration_id, "configuration ID"),
            (self.risk_limits_identity, "risk limits identity"),
            (self.source_execution_identity, "source execution identity"),
            (self.source_account_scope_id, "source account scope ID"),
            (self.source_managed_order_id, "source managed order ID"),
            (self.intent_command_id, "intent command ID"),
            (self.intent_fingerprint, "intent fingerprint"),
        ):
            _require_sha256(value, name=name)
        if type(self.source_trade_id) is not int or self.source_trade_id < 0:
            raise ValueError("source trade ID must be non-negative")
        if self.source_execution_side not in {"BUY", "SELL"}:
            raise ValueError("source execution side must be BUY or SELL")
        if not all(
            isinstance(value, str) and value
            for value in (
                self.source_symbol,
                self.symbol,
                self.cause_id,
                self.rung_id,
                self.paired_rung_id,
            )
        ):
            raise ValueError("consequence proof requires source, cause, and rung identities")
        _require_sha256(self.cause_id, name="canonical cause ID")
        if self.role not in {"paired_sell", "replacement_buy"}:
            raise ValueError("consequence proof role must be a paired SELL or replacement BUY")
        if self.source_symbol != self.symbol:
            raise ValueError("source fill symbol must match the paired order symbol")
        if not isinstance(self.issued_at, DomainTime) or not isinstance(self.expires_at, DomainTime):
            raise TypeError("consequence proof times must be DomainTime values")
        if self.issued_at.value > self.expires_at.value:
            raise ValueError("consequence proof cannot be issued after its original authorization expires")
        if self._proof_identity() != self.proof_id:
            raise ValueError("consequence proof ID does not match its immutable bindings")

    def _proof_identity(self) -> str:
        return content_identity(
            "testnet-plan-consequence-authorization/v1",
            {
                "schema_version": self.schema_version,
                "original_authorization_id": self.original_authorization_id,
                "original_preview_digest": self.original_preview_digest,
                "generation_id": self.generation_id,
                "run_id": self.run_id,
                "allocation_id": self.allocation_id,
                "configuration_id": self.configuration_id,
                "risk_limits_identity": self.risk_limits_identity,
                "source_execution_identity": self.source_execution_identity,
                "source_trade_id": self.source_trade_id,
                "source_execution_side": self.source_execution_side,
                "source_account_scope_id": self.source_account_scope_id,
                "source_managed_order_id": self.source_managed_order_id,
                "source_symbol": self.source_symbol,
                "symbol": self.symbol,
                "cause_id": self.cause_id,
                "rung_id": self.rung_id,
                "paired_rung_id": self.paired_rung_id,
                "role": self.role,
                "intent_command_id": self.intent_command_id,
                "intent_fingerprint": self.intent_fingerprint,
                "issued_at": self.issued_at.identity_payload(),
                "expires_at": self.expires_at.identity_payload(),
            },
        )

    @classmethod
    def issue(
        cls,
        authorization: TestnetPlanAuthorization,
        intent: ManagedCommandIntent,
        *,
        source_execution: TestnetExecution,
        symbol: str,
        rules: VenueRuleEvidence,
        aggressive_allowed: bool,
        issued_at: DomainTime,
    ) -> TestnetPlanConsequenceAuthorization:
        """Build a one-command proof from an admitted authenticated execution.

        Runtime must call this only after durably admitting and binding the
        source execution to its managed order and validating the source fill to
        canonical paired-rung causal relation. The proof identity alone cannot
        establish that relation. This value does not grant sibling intents;
        every dispatch recomputes and compares its exact command.
        """

        if authorization.schema_version != "testnet-plan-authorization/v2":
            raise TestnetAuthorizationError("follow-on orders require a version 2 plan authorization")
        if any(
            value is None
            for value in (
                authorization.run_id,
                authorization.allocation_id,
                authorization.configuration_id,
                authorization.risk_limits_identity,
            )
        ):
            raise TestnetAuthorizationError("follow-on orders require full plan context identities")
        exact = intent.exact_order_intent
        if (
            intent.schema_version != "runtime-command-intent/v3"
            or intent.command_kind is not CommandIntentKind.PLACE_RUNG_ORDER
            or exact is None
            or exact.role not in {"paired_sell", "replacement_buy"}
            or exact.run_id != authorization.run_id
            or exact.allocation_id != authorization.allocation_id
            or exact.epoch_id != authorization.epoch_id
            or exact.venue_rules_id != rules.evidence_id
            or intent.active_epoch_id != authorization.epoch_id
            or intent.strategy_intent_id != exact.strategy_intent_id
        ):
            raise TestnetAuthorizationError("follow-on intent is not a canonical paired consequence")
        if (
            type(source_execution) is not TestnetExecution
            or source_execution.environment != "testnet"
            or source_execution.generation_id != authorization.generation_id
            or source_execution.symbol != symbol
            or source_execution.managed_order_id is None
        ):
            raise TestnetAuthorizationError("source fill is outside the authorized Testnet scope")
        if (
            (exact.role == "paired_sell" and (intent.side != "SELL" or source_execution.side != "BUY"))
            or (
                exact.role == "replacement_buy"
                and (intent.side != "BUY" or source_execution.side != "SELL")
            )
        ):
            raise TestnetAuthorizationError("follow-on side does not match its source fill role")
        if source_execution.received_time.value > issued_at.value:
            raise TestnetAuthorizationError("consequence proof predates its authenticated source fill")
        if not authorization.covers(
            epoch_id=intent.active_epoch_id,
            generation_id=authorization.generation_id,
            at=issued_at,
        ):
            raise TestnetAuthorizationError("original placement authorization has expired")
        try:
            terms = _plan_order_terms(
                intent,
                symbol=symbol,
                generation_id=authorization.generation_id,
                rules=rules,
                aggressive_allowed=aggressive_allowed,
                run_id=authorization.run_id,
                allocation_id=authorization.allocation_id,
                configuration_id=authorization.configuration_id,
                risk_limits_identity=authorization.risk_limits_identity,
            )
        except TestnetSigningError as exc:
            raise TestnetAdmissionError(f"follow-on intent violates venue rules: {exc}") from exc
        if terms.intent_fingerprint in authorization.allowed_intent_fingerprints:
            raise TestnetAuthorizationError("initial-plan intents do not need a consequence proof")
        values: dict[str, object] = {
            "schema_version": "testnet-plan-consequence-authorization/v1",
            "original_authorization_id": authorization.authorization_id,
            "original_preview_digest": authorization.preview_digest,
            "generation_id": authorization.generation_id,
            "run_id": cast(str, authorization.run_id),
            "allocation_id": cast(str, authorization.allocation_id),
            "configuration_id": cast(str, authorization.configuration_id),
            "risk_limits_identity": cast(str, authorization.risk_limits_identity),
            "source_execution_identity": source_execution.execution_identity,
            "source_trade_id": source_execution.trade_id,
            "source_execution_side": source_execution.side,
            "source_account_scope_id": source_execution.account_scope_id,
            "source_managed_order_id": source_execution.managed_order_id,
            "source_symbol": source_execution.symbol,
            "symbol": symbol,
            "cause_id": exact.cause_id,
            "rung_id": exact.rung_id,
            "paired_rung_id": exact.paired_rung_id,
            "role": exact.role,
            "intent_command_id": intent.command_id,
            "intent_fingerprint": terms.intent_fingerprint,
            "issued_at": issued_at,
            "expires_at": authorization.expires_at,
        }
        proof_id = content_identity(
            "testnet-plan-consequence-authorization/v1",
            {
                **values,
                "issued_at": issued_at.identity_payload(),
                "expires_at": authorization.expires_at.identity_payload(),
            },
        )
        return cls(proof_id=proof_id, **values)

    def covers_intent(
        self,
        authorization: TestnetPlanAuthorization,
        intent: ManagedCommandIntent,
        *,
        symbol: str,
        generation_id: str,
        rules: VenueRuleEvidence,
        aggressive_allowed: bool,
        at: DomainTime,
        run_id: str | None = None,
        allocation_id: str | None = None,
        configuration_id: str | None = None,
        risk_limits_identity: str | None = None,
    ) -> bool:
        if (
            authorization.schema_version != "testnet-plan-authorization/v2"
            or self.original_authorization_id != authorization.authorization_id
            or self.original_preview_digest != authorization.preview_digest
            or self.generation_id != generation_id
            or self.generation_id != authorization.generation_id
            or self.run_id != authorization.run_id
            or self.allocation_id != authorization.allocation_id
            or self.configuration_id != authorization.configuration_id
            or self.risk_limits_identity != authorization.risk_limits_identity
            or self.expires_at != authorization.expires_at
            or not authorization.covers(
                epoch_id=intent.active_epoch_id,
                generation_id=generation_id,
                at=at,
            )
            or at.value < self.issued_at.value
            or at.value >= self.expires_at.value
            or (run_id is not None and run_id != self.run_id)
            or (allocation_id is not None and allocation_id != self.allocation_id)
            or (configuration_id is not None and configuration_id != self.configuration_id)
            or (risk_limits_identity is not None and risk_limits_identity != self.risk_limits_identity)
        ):
            return False
        exact = intent.exact_order_intent
        if (
            intent.schema_version != "runtime-command-intent/v3"
            or intent.command_kind is not CommandIntentKind.PLACE_RUNG_ORDER
            or exact is None
            or exact.role not in {"paired_sell", "replacement_buy"}
            or exact.run_id != self.run_id
            or exact.allocation_id != self.allocation_id
            or exact.epoch_id != authorization.epoch_id
            or exact.cause_id != self.cause_id
            or exact.rung_id != self.rung_id
            or exact.paired_rung_id != self.paired_rung_id
            or exact.role != self.role
            or (
                self.role == "paired_sell"
                and (intent.side != "SELL" or self.source_execution_side != "BUY")
            )
            or (
                self.role == "replacement_buy"
                and (intent.side != "BUY" or self.source_execution_side != "SELL")
            )
            or exact.venue_rules_id != rules.evidence_id
            or intent.command_id != self.intent_command_id
            or symbol != self.symbol
            or self.source_symbol != symbol
        ):
            return False
        try:
            terms = _plan_order_terms(
                intent,
                symbol=symbol,
                generation_id=generation_id,
                rules=rules,
                aggressive_allowed=aggressive_allowed,
                run_id=self.run_id,
                allocation_id=self.allocation_id,
                configuration_id=self.configuration_id,
                risk_limits_identity=self.risk_limits_identity,
            )
        except TestnetSigningError:
            return False
        return terms.intent_fingerprint == self.intent_fingerprint

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "proof_id": self.proof_id,
            "original_authorization_id": self.original_authorization_id,
            "original_preview_digest": self.original_preview_digest,
            "generation_id": self.generation_id,
            "run_id": self.run_id,
            "allocation_id": self.allocation_id,
            "configuration_id": self.configuration_id,
            "risk_limits_identity": self.risk_limits_identity,
            "source_execution_identity": self.source_execution_identity,
            "source_trade_id": self.source_trade_id,
            "source_execution_side": self.source_execution_side,
            "source_account_scope_id": self.source_account_scope_id,
            "source_managed_order_id": self.source_managed_order_id,
            "source_symbol": self.source_symbol,
            "symbol": self.symbol,
            "cause_id": self.cause_id,
            "rung_id": self.rung_id,
            "paired_rung_id": self.paired_rung_id,
            "role": self.role,
            "intent_command_id": self.intent_command_id,
            "intent_fingerprint": self.intent_fingerprint,
            "issued_at": self.issued_at.identity_payload(),
            "expires_at": self.expires_at.identity_payload(),
        }

    @classmethod
    def from_payload(
        cls, payload: Mapping[str, object]
    ) -> TestnetPlanConsequenceAuthorization:
        expected = {
            "schema_version",
            "proof_id",
            "original_authorization_id",
            "original_preview_digest",
            "generation_id",
            "run_id",
            "allocation_id",
            "configuration_id",
            "risk_limits_identity",
            "source_execution_identity",
            "source_trade_id",
            "source_execution_side",
            "source_account_scope_id",
            "source_managed_order_id",
            "source_symbol",
            "symbol",
            "cause_id",
            "rung_id",
            "paired_rung_id",
            "role",
            "intent_command_id",
            "intent_fingerprint",
            "issued_at",
            "expires_at",
        }
        if set(payload) != expected or type(payload.get("source_trade_id")) is not int:
            raise ValueError("Testnet consequence proof payload has unexpected fields")
        return cls(
            schema_version=cast(str, payload["schema_version"]),
            proof_id=cast(str, payload["proof_id"]),
            original_authorization_id=cast(str, payload["original_authorization_id"]),
            original_preview_digest=cast(str, payload["original_preview_digest"]),
            generation_id=cast(str, payload["generation_id"]),
            run_id=cast(str, payload["run_id"]),
            allocation_id=cast(str, payload["allocation_id"]),
            configuration_id=cast(str, payload["configuration_id"]),
            risk_limits_identity=cast(str, payload["risk_limits_identity"]),
            source_execution_identity=cast(str, payload["source_execution_identity"]),
            source_trade_id=cast(int, payload["source_trade_id"]),
            source_execution_side=cast(str, payload["source_execution_side"]),
            source_account_scope_id=cast(str, payload["source_account_scope_id"]),
            source_managed_order_id=cast(str, payload["source_managed_order_id"]),
            source_symbol=cast(str, payload["source_symbol"]),
            symbol=cast(str, payload["symbol"]),
            cause_id=cast(str, payload["cause_id"]),
            rung_id=cast(str, payload["rung_id"]),
            paired_rung_id=cast(str, payload["paired_rung_id"]),
            role=cast(str, payload["role"]),
            intent_command_id=cast(str, payload["intent_command_id"]),
            intent_fingerprint=cast(str, payload["intent_fingerprint"]),
            issued_at=_domain_time_from_payload(payload["issued_at"], field_name="issued_at"),
            expires_at=_domain_time_from_payload(payload["expires_at"], field_name="expires_at"),
        )


# --------------------------------------------------------------------------- #
# Private user-stream execution reports (dedup by identity + commission).
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class TestnetExecutionReport:
    """A canonical projection of one Binance ``executionReport`` user event."""

    __test__ = False

    schema_version: str
    symbol: str
    client_order_id: str
    venue_order_id: str
    trade_id: int | None
    execution_type: str
    order_status: str
    last_filled_quantity: ExactDecimal
    cumulative_filled_quantity: ExactDecimal
    commission: ExactDecimal
    commission_asset: str
    event_time: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-execution-report/v1":
            raise ValueError("unsupported testnet execution report schema")
        if not self.client_order_id or not self.venue_order_id:
            raise ValueError("execution reports require order identities")
        if not self.execution_type or not self.order_status:
            raise ValueError("execution reports require execution type and status")
        if self.commission.kind not in {"quote_quantity", "base_quantity"}:
            raise ValueError("commission must be an exact base or quote quantity")
        if self.commission.decimal < 0:
            raise ValueError("commission cannot be negative")

    @property
    def execution_id(self) -> str:
        return content_identity("testnet-execution-report/v1", self)


def parse_execution_report(message: Mapping[str, object]) -> TestnetExecutionReport:
    """Parse a raw Binance ``executionReport`` user-data message (event type ``e``)."""

    if message.get("e") != "executionReport":
        raise ValueError("message is not a Binance executionReport")
    trade_id_raw = message.get("t")
    trade_id = int(trade_id_raw) if isinstance(trade_id_raw, int) and trade_id_raw >= 0 else None
    commission_asset = message.get("N")
    commission_raw = message.get("n")
    if commission_asset is None or not isinstance(commission_raw, str):
        # No fee recorded on this report (e.g. a NEW ack); model a zero fee in
        # the quote asset so downstream accounting stays exact.
        commission_asset = str(commission_asset or message.get("N") or "")
        commission = ExactDecimal.parse("0", kind="quote_quantity")
    else:
        commission = ExactDecimal.parse(commission_raw, kind="quote_quantity")
    if not commission_asset:
        commission_asset = "UNKNOWN"
    return TestnetExecutionReport(
        schema_version="testnet-execution-report/v1",
        symbol=str(message["s"]),
        client_order_id=str(message["c"]),
        venue_order_id=str(message["i"]),
        trade_id=trade_id,
        execution_type=str(message["x"]),
        order_status=str(message["X"]),
        last_filled_quantity=ExactDecimal.parse(str(message.get("l", "0")), kind="base_quantity"),
        cumulative_filled_quantity=ExactDecimal.parse(
            str(message.get("z", "0")), kind="base_quantity"
        ),
        commission=commission,
        commission_asset=str(commission_asset),
        event_time=DomainTime(_utc_from_ms(int(cast(Any, message["E"])))),
    )


def deduplicate_execution_reports(
    messages: Iterable[Mapping[str, object]], *, seen: set[str] | None = None
) -> tuple[TestnetExecutionReport, ...]:
    """Deduplicate execution reports by authoritative identity + exact commission.

    The execution identity already includes the commission quantity and asset,
    so a redelivered event collapses to one record while a genuinely different
    fee (a distinct fill) is retained.
    """

    tracked = seen if seen is not None else set()
    unique: list[TestnetExecutionReport] = []
    for message in messages:
        report = parse_execution_report(message)
        if report.execution_id in tracked:
            continue
        tracked.add(report.execution_id)
        unique.append(report)
    return tuple(unique)


def decode_execution_report(
    message: Mapping[str, object],
    *,
    account_scope_id: str,
    generation_id: str,
    received_at: DomainTime,
    source_channel: str,
    source_payload: str | bytes | None = None,
) -> tuple[TestnetOrderUpdate, TestnetExecution | None]:
    """Normalize one authenticated executionReport into state and trade facts.

    Every accepted report yields an order-state update. It yields an individual
    execution only when Binance supplies a real non-sentinel trade ID and all
    actual last-fill, quote, price, and commission fields. Cumulative values
    are retained solely for gap reconciliation.
    """

    event = message.get("event")
    payload = event if isinstance(event, Mapping) else message
    if payload.get("e") != "executionReport":
        raise ValueError("message is not a Binance executionReport")
    if not account_scope_id or not generation_id:
        raise ValueError("authenticated Testnet facts require account and generation scope")
    if not source_channel:
        raise ValueError("authenticated Testnet facts require a source channel")

    symbol = _required_text(payload, "s")
    venue_order_id = _required_identifier(payload, "i")
    execution_type = _required_text(payload, "x")
    client_order_id = _required_text(payload, "c")
    if execution_type == "CANCELED" and payload.get("C") not in (None, ""):
        client_order_id = _required_text(payload, "C")
    order_status = _required_text(payload, "X")
    side = _required_text(payload, "S")
    if side not in {"BUY", "SELL"}:
        raise ValueError("executionReport side must be BUY or SELL")
    original_quantity = _required_native_decimal(payload, "q")
    cumulative_base = _required_native_decimal(payload, "z")
    cumulative_quote = _required_native_decimal(payload, "Z")
    last_base = _required_native_decimal(payload, "l")
    transaction_time = _domain_time_from_field(payload, "T")
    event_payload_hash = _source_payload_sha256(payload, source_payload)
    execution_identity = _execution_report_identity(
        symbol=symbol,
        venue_order_id=venue_order_id,
        execution_id=payload.get("I"),
        execution_type=execution_type,
        order_status=order_status,
        transaction_time=transaction_time,
        cumulative_base=cumulative_base,
        cumulative_quote=cumulative_quote,
    )
    order_update = TestnetOrderUpdate(
        schema_version="testnet-order-update/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        symbol=symbol,
        client_order_id=client_order_id,
        venue_order_id=venue_order_id,
        execution_type=execution_type,
        order_status=order_status,
        original_base_quantity=original_quantity,
        cumulative_base_quantity=cumulative_base,
        cumulative_quote_quantity=cumulative_quote,
        exchange_update_time=transaction_time,
        received_time=received_at,
        source_channel=source_channel,
        source_event_identity=execution_identity,
        source_payload_sha256=event_payload_hash,
    )

    trade_id_raw = payload.get("t")
    if (
        execution_type != "TRADE"
        or last_base.decimal <= 0
        or type(trade_id_raw) is not int
        or trade_id_raw < 0
    ):
        return order_update, None

    # Missing last-fill evidence is not reconstructed from cumulative fields.
    last_price_raw = payload.get("L")
    last_quote_raw = payload.get("Y")
    commission_raw = payload.get("n")
    commission_asset_raw = payload.get("N")
    if (
        not isinstance(last_price_raw, str)
        or not isinstance(last_quote_raw, str)
        or not isinstance(commission_raw, str)
        or (commission_asset_raw is not None and not isinstance(commission_asset_raw, str))
    ):
        return order_update, None

    last_price = _parse_exact_decimal(last_price_raw, field="L", kind="price")
    last_quote = _parse_exact_decimal(
        last_quote_raw,
        field="Y",
        kind="native_asset_quantity",
    )
    commission = _parse_exact_decimal(
        commission_raw,
        field="n",
        kind="native_asset_quantity",
    )
    if last_price.decimal <= 0 or last_quote.decimal <= 0:
        return order_update, None
    if commission.decimal < 0:
        raise ValueError("executionReport commission cannot be negative")
    if isinstance(commission_asset_raw, str) and commission_asset_raw:
        commission_asset: str | None = commission_asset_raw
    elif commission.decimal == 0:
        commission_asset = None
    else:
        return order_update, None

    trade_source_identity = content_identity(
        "binance-testnet-trade/v1",
        {
            "environment": "testnet",
            "account_scope_id": account_scope_id,
            "generation_id": generation_id,
            "symbol": symbol,
            "trade_id": trade_id_raw,
        },
    )
    execution = TestnetExecution(
        schema_version="testnet-execution/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        symbol=symbol,
        client_order_id=client_order_id,
        venue_order_id=venue_order_id,
        managed_order_id=None,
        trade_id=trade_id_raw,
        side=side,
        last_base_quantity=last_base,
        last_quote_quantity=last_quote,
        last_price=last_price,
        commission_quantity=commission,
        commission_asset=commission_asset,
        exchange_transaction_time=transaction_time,
        received_time=received_at,
        source_channel=source_channel,
        source_event_identity=trade_source_identity,
        source_payload_sha256=event_payload_hash,
    )
    return order_update, execution


def decode_testnet_order_response(
    row: Mapping[str, object],
    *,
    account_scope_id: str,
    generation_id: str,
    received_at: DomainTime,
    source_payload: str | bytes | None = None,
    source_channel: str = "binance-testnet-rest-order-query",
) -> TestnetOrderUpdate:
    """Normalize a REST order-query/open-order row without inventing an event type."""

    symbol = _required_text(row, "symbol")
    client_order_id = _required_text(row, "clientOrderId")
    venue_order_id = _required_identifier(row, "orderId")
    order_status = _required_text(row, "status")
    original_quantity = _required_native_decimal(row, "origQty")
    cumulative_base = _required_native_decimal(row, "executedQty")
    cumulative_quote = _required_native_decimal(row, "cummulativeQuoteQty")
    exchange_update_time = _domain_time_from_field(row, "updateTime")
    payload_hash = _source_payload_sha256(row, source_payload)
    source_event_identity = content_identity(
        "binance-testnet-order-snapshot-source/v1",
        {
            "environment": "testnet",
            "account_scope_id": account_scope_id,
            "generation_id": generation_id,
            "symbol": symbol,
            "venue_order_id": venue_order_id,
            "order_status": order_status,
            "exchange_update_time": exchange_update_time.identity_payload(),
            "cumulative_base_quantity": cumulative_base.identity_payload(),
            "cumulative_quote_quantity": cumulative_quote.identity_payload(),
        },
    )
    return TestnetOrderUpdate(
        schema_version="testnet-order-update/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        symbol=symbol,
        client_order_id=client_order_id,
        venue_order_id=venue_order_id,
        execution_type=None,
        order_status=order_status,
        original_base_quantity=original_quantity,
        cumulative_base_quantity=cumulative_base,
        cumulative_quote_quantity=cumulative_quote,
        exchange_update_time=exchange_update_time,
        received_time=received_at,
        source_channel=source_channel,
        source_event_identity=source_event_identity,
        source_payload_sha256=payload_hash,
    )


def decode_testnet_my_trade(
    row: Mapping[str, object],
    *,
    account_scope_id: str,
    generation_id: str,
    received_at: DomainTime,
    source_payload_sha256: str,
    source_channel: str = "binance-testnet-rest-myTrades",
) -> TestnetExecution:
    """Normalize one authenticated REST ``myTrades`` row using native facts."""

    symbol = _required_text(row, "symbol")
    client_order_id_raw = row.get("clientOrderId")
    if client_order_id_raw is not None and (
        not isinstance(client_order_id_raw, str) or not client_order_id_raw
    ):
        raise ValueError("myTrades clientOrderId, when present, must be non-empty text")
    client_order_id = client_order_id_raw
    venue_order_id = _required_identifier(row, "orderId")
    trade_id_raw = row.get("id")
    if type(trade_id_raw) is not int or trade_id_raw < 0:
        raise ValueError("myTrades rows require a non-negative exchange trade ID")
    is_buyer = row.get("isBuyer")
    if type(is_buyer) is not bool:
        raise ValueError("myTrades isBuyer must be boolean")
    side = "BUY" if is_buyer else "SELL"
    base_quantity = _required_native_decimal(row, "qty")
    quote_quantity = _required_native_decimal(row, "quoteQty")
    price = _required_exact_decimal_field(row, "price", kind="price")
    commission = _required_native_decimal(row, "commission")
    commission_asset_raw = row.get("commissionAsset")
    if commission.decimal < 0:
        raise ValueError("myTrades commission cannot be negative")
    if isinstance(commission_asset_raw, str) and commission_asset_raw:
        commission_asset: str | None = commission_asset_raw
    elif commission.decimal == 0:
        commission_asset = None
    else:
        raise ValueError("myTrades with non-zero commission requires its actual asset")
    transaction_time = _domain_time_from_field(row, "time")
    source_event_identity = content_identity(
        "binance-testnet-trade/v1",
        {
            "environment": "testnet",
            "account_scope_id": account_scope_id,
            "generation_id": generation_id,
            "symbol": symbol,
            "trade_id": trade_id_raw,
        },
    )
    return TestnetExecution(
        schema_version="testnet-execution/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        symbol=symbol,
        client_order_id=client_order_id,
        venue_order_id=venue_order_id,
        managed_order_id=None,
        trade_id=trade_id_raw,
        side=side,
        last_base_quantity=base_quantity,
        last_quote_quantity=quote_quantity,
        last_price=price,
        commission_quantity=commission,
        commission_asset=commission_asset,
        exchange_transaction_time=transaction_time,
        received_time=received_at,
        source_channel=source_channel,
        source_event_identity=source_event_identity,
        source_payload_sha256=source_payload_sha256,
    )


def decode_testnet_account_state(
    payload: Mapping[str, object],
    *,
    account_scope_id: str,
    generation_id: str,
    received_at: DomainTime,
    source_channel: str,
    source_payload: str | bytes | None = None,
) -> TestnetAccountState:
    """Normalize REST account or ``outboundAccountPosition`` balances."""

    event = payload.get("event")
    event_payload = event if isinstance(event, Mapping) else payload
    is_stream_event = event_payload.get("e") == "outboundAccountPosition"
    raw_balances = event_payload.get("B") if is_stream_event else event_payload.get("balances")
    if not isinstance(raw_balances, Sequence) or isinstance(raw_balances, (str, bytes)):
        raise ValueError("Testnet account evidence requires a balance sequence")
    balances: list[TestnetAssetBalance] = []
    seen_assets: set[str] = set()
    for raw_balance in raw_balances:
        if not isinstance(raw_balance, Mapping):
            raise ValueError("Testnet account balance row must be an object")
        asset_field, free_field, locked_field = ("a", "f", "l") if is_stream_event else (
            "asset",
            "free",
            "locked",
        )
        asset = _required_text(raw_balance, asset_field)
        if asset in seen_assets:
            raise ValueError("Testnet account evidence contains a duplicate asset")
        seen_assets.add(asset)
        balances.append(
            TestnetAssetBalance(
                asset=asset,
                free=_required_native_decimal(raw_balance, free_field),
                locked=_required_native_decimal(raw_balance, locked_field),
            )
        )
    update_field = "u" if is_stream_event else "updateTime"
    exchange_update_time = _domain_time_from_field(event_payload, update_field)
    payload_hash = _source_payload_sha256(payload, source_payload)
    source_identity_payload = {
        "environment": "testnet",
        "account_scope_id": account_scope_id,
        "generation_id": generation_id,
        "exchange_update_time": exchange_update_time.identity_payload(),
        "source_payload_sha256": payload_hash,
    }
    if not is_stream_event:
        # REST account snapshots are polls, not one-shot exchange events. An
        # unchanged response must still refresh its local receipt freshness on
        # restart and preview reconciliation.
        source_identity_payload["received_at"] = received_at
    source_event_identity = content_identity(
        "binance-testnet-account-state-source/v1",
        source_identity_payload,
    )
    return TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        observation_kind="changed_balances" if is_stream_event else "account_snapshot",
        balances=tuple(sorted(balances, key=lambda balance: balance.asset)),
        exchange_update_time=exchange_update_time,
        received_time=received_at,
        source_channel=source_channel,
        source_event_identity=source_event_identity,
        source_payload_sha256=payload_hash,
    )


def _execution_report_identity(
    *,
    symbol: str,
    venue_order_id: str,
    execution_id: object,
    execution_type: str,
    order_status: str,
    transaction_time: DomainTime,
    cumulative_base: ExactDecimal,
    cumulative_quote: ExactDecimal,
) -> str:
    return content_identity(
        "binance-testnet-order-update-source/v1",
        {
            "symbol": symbol,
            "venue_order_id": venue_order_id,
            "execution_id": execution_id,
            "execution_type": execution_type,
            "order_status": order_status,
            "transaction_time": transaction_time.identity_payload(),
            "cumulative_base_quantity": cumulative_base.identity_payload(),
            "cumulative_quote_quantity": cumulative_quote.identity_payload(),
        },
    )


def _required_text(payload: Mapping[str, object], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Testnet evidence requires non-empty {field}")
    return value


def _required_identifier(payload: Mapping[str, object], field: str) -> str:
    value = payload.get(field)
    if type(value) is int and value >= 0:
        return str(value)
    if isinstance(value, str) and value:
        return value
    raise ValueError(f"Testnet evidence requires a non-negative {field}")


def _required_native_decimal(payload: Mapping[str, object], field: str) -> ExactDecimal:
    return _required_exact_decimal_field(payload, field, kind="native_asset_quantity")


def _required_exact_decimal_field(
    payload: Mapping[str, object],
    field: str,
    *,
    kind: str,
) -> ExactDecimal:
    raw = payload.get(field)
    if not isinstance(raw, str):
        raise ValueError(f"Testnet evidence requires decimal-string {field}")
    return _parse_exact_decimal(raw, field=field, kind=kind)


def _parse_exact_decimal(raw: str, *, field: str, kind: str) -> ExactDecimal:
    try:
        parsed = ExactDecimal.parse(raw, kind=kind)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Testnet evidence has an invalid {field} decimal") from exc
    if parsed.decimal < 0:
        raise ValueError(f"Testnet evidence {field} cannot be negative")
    return parsed


def _domain_time_from_field(payload: Mapping[str, object], field: str) -> DomainTime:
    milliseconds = payload.get(field)
    if type(milliseconds) is not int or milliseconds < 0:
        raise ValueError(f"Testnet evidence requires non-negative integer millisecond {field}")
    return DomainTime(_utc_from_ms(milliseconds))


def _source_payload_sha256(
    payload: Mapping[str, object], source_payload: str | bytes | None
) -> str:
    if isinstance(source_payload, bytes):
        raw = source_payload
    elif isinstance(source_payload, str):
        raw = source_payload.encode("utf-8")
    else:
        raw = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


# --------------------------------------------------------------------------- #
# Rate-limit / ban discipline.
# --------------------------------------------------------------------------- #
@dataclass
class TestnetRateLimitGovernor:
    """Tracks request weight and ban windows surfaced by the venue."""

    __test__ = False

    max_weight: int
    used_weight: int = 0
    banned_until_ms: int | None = None

    def observe(self, response: TestnetHttpResponse, *, now_ms: int) -> None:
        weight = response.used_weight
        if weight is not None:
            self.used_weight = weight
        if response.status_code == 418:
            retry = response.retry_after_seconds or 0
            self.banned_until_ms = now_ms + retry * 1000

    def should_pause(self, *, now_ms: int) -> bool:
        if self.banned_until_ms is not None and now_ms < self.banned_until_ms:
            return True
        return self.used_weight >= self.max_weight


# --------------------------------------------------------------------------- #
# Testnet profit evidence (never satisfies production gates).
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class TestnetProfitEvidence:
    """Retained Testnet P&L that can never satisfy a production economic gate."""

    __test__ = False

    schema_version: str
    generation_id: str
    realized_quote: ExactDecimal
    fees_quote: ExactDecimal
    computed_at: DomainTime
    environment: str = "testnet"

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-profit-evidence/v1":
            raise ValueError("unsupported testnet profit evidence schema")
        if self.environment != "testnet":
            raise ValueError("testnet profit evidence must be tagged testnet")

    @property
    def qualifies_production_gates(self) -> bool:
        return False

    @property
    def production_gate_reason(self) -> str:
        return "testnet_evidence_never_satisfies_production_economic_gates"


# --------------------------------------------------------------------------- #
# Response classification.
# --------------------------------------------------------------------------- #
class _Outcome(str, Enum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class _Classification:
    outcome: _Outcome
    venue_order_state: VenueOrderState
    venue_order_id: str | None
    reason: str


_ACCEPTED_ORDER_STATUSES = {"NEW", "PARTIALLY_FILLED", "ACCEPTED"}
_FILLED_ORDER_STATUSES = {"FILLED"}
_CANCELLED_ORDER_STATUSES = {"CANCELED", "CANCELLED"}
_REJECTED_ORDER_STATUSES = {"REJECTED", "EXPIRED", "EXPIRED_IN_MATCH"}

# Definitive venue rejections (order was not placed / no exposure created).
_DEFINITIVE_REJECT_CODES = {
    -2010: "order_would_take_or_rejected",  # LIMIT_MAKER would immediately match, or new-order reject
    -1013: "filter_failure",
    -1021: "clock_rejected",
    -2014: "permission_denied",
    -2015: "permission_denied",
    -1022: "signature_invalid",
    -1100: "illegal_parameter",
    -1102: "mandatory_parameter_missing",
}
# Ambiguous failures: the request may or may not have reached matching.
_AMBIGUOUS_CODES = {
    -1003: "rate_limited",
    -1001: "internal_disconnect",
    -1007: "timeout_awaiting_venue",
}


def _acknowledged_venue_order_id(
    body: Mapping[str, object], *, client_id_field: str, expected_client_id: str
) -> str | None:
    """Keep the native venue identity separate from either client ID."""
    if body.get(client_id_field) != expected_client_id:
        return None
    try:
        order_id = _required_identifier(body, "orderId")
    except ValueError:
        return None
    return order_id if order_id.isascii() and order_id.isdecimal() else None


def _classify_order_response(
    response: TestnetHttpResponse, *, client_order_id: str
) -> _Classification:
    body = response.json_body if isinstance(response.json_body, Mapping) else None
    if response.status_code == 200 and body is not None and "status" in body:
        status = str(body.get("status"))
        if status in _REJECTED_ORDER_STATUSES:
            return _Classification(
                _Outcome.REJECTED, VenueOrderState.REJECTED, None, "venue_rejected"
            )
        venue_order_id = _acknowledged_venue_order_id(
            body, client_id_field="clientOrderId", expected_client_id=client_order_id
        )
        if venue_order_id is None:
            return _Classification(
                _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, "unverified_order_identity"
            )
        if status in _FILLED_ORDER_STATUSES:
            return _Classification(
                _Outcome.ACCEPTED, VenueOrderState.FILLED, venue_order_id, "venue_filled"
            )
        if status in _ACCEPTED_ORDER_STATUSES:
            return _Classification(
                _Outcome.ACCEPTED, VenueOrderState.OPEN, venue_order_id, "venue_accepted"
            )
        if status in _CANCELLED_ORDER_STATUSES:
            return _Classification(
                _Outcome.ACCEPTED, VenueOrderState.CANCELLED, venue_order_id, "venue_cancelled"
            )
        return _Classification(
            _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, f"unmapped_status:{status}"
        )
    if response.status_code == 200:
        return _Classification(
            _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, "malformed_response"
        )
    return _classify_error(response)


def _classify_cancel_response(
    response: TestnetHttpResponse, *, client_order_id: str
) -> _Classification:
    body = response.json_body if isinstance(response.json_body, Mapping) else None
    if response.status_code == 200 and body is not None and "status" in body:
        status = str(body.get("status"))
        if status in _CANCELLED_ORDER_STATUSES:
            venue_order_id = _acknowledged_venue_order_id(
                body, client_id_field="origClientOrderId", expected_client_id=client_order_id
            )
            if venue_order_id is None:
                return _Classification(
                    _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, "unverified_cancel_identity"
                )
            return _Classification(
                _Outcome.ACCEPTED, VenueOrderState.CANCELLED, venue_order_id, "venue_cancelled"
            )
        return _Classification(
            _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, f"unmapped_cancel_status:{status}"
        )
    if response.status_code == 200:
        return _Classification(
            _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, "malformed_response"
        )
    if body is not None and body.get("code") == -2011:
        # Unknown order on cancel: the local view and venue disagree; hand it to
        # reconciliation rather than assert a definitive outcome.
        return _Classification(
            _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, "cancel_unknown_order"
        )
    return _classify_error(response)


def _classify_error(response: TestnetHttpResponse) -> _Classification:
    body = response.json_body if isinstance(response.json_body, Mapping) else None
    if response.status_code == 418:
        return _Classification(_Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, "banned")
    if response.status_code == 429:
        return _Classification(_Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, "rate_limited")
    if response.status_code >= 500:
        return _Classification(
            _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, "venue_server_error"
        )
    code = body.get("code") if body is not None else None
    if isinstance(code, int):
        if code in _DEFINITIVE_REJECT_CODES:
            return _Classification(
                _Outcome.REJECTED, VenueOrderState.REJECTED, None, _DEFINITIVE_REJECT_CODES[code]
            )
        if code in _AMBIGUOUS_CODES:
            return _Classification(
                _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, _AMBIGUOUS_CODES[code]
            )
        return _Classification(
            _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, f"unmapped_error:{code}"
        )
    return _Classification(
        _Outcome.AMBIGUOUS, VenueOrderState.UNKNOWN, None, f"unmapped_http:{response.status_code}"
    )


# --------------------------------------------------------------------------- #
# The adapter.
# --------------------------------------------------------------------------- #
class BinanceTestnetAdapter:
    """Maps the canonical venue port onto Binance Spot Testnet REST evidence."""

    __test__ = False

    environment = "testnet"

    def __init__(
        self,
        *,
        transport: TestnetRestTransport,
        credential: BinanceTestnetCredential,
        symbol: str,
        rules: VenueRuleEvidence,
        generation: TestnetGeneration,
        authorization: TestnetPlanAuthorization,
        recv_window_ms: int = 5000,
        aggressive_allowed: bool = False,
        clock: PlacementClock | None = None,
    ) -> None:
        if rules.environment != "testnet":
            raise TestnetAdmissionError("testnet adapter requires testnet venue rules")
        transport_base_url = getattr(transport, "base_url", None)
        parsed_transport = urlsplit(transport_base_url) if isinstance(transport_base_url, str) else None
        credential_host = (urlsplit(credential.rest_base_url).hostname or "").lower()
        transport_host = (
            (parsed_transport.hostname or "").lower() if parsed_transport is not None else ""
        )
        if (
            parsed_transport is None
            or parsed_transport.scheme != "https"
            or transport_host not in _TESTNET_HOSTS
            or transport_host != credential_host
        ):
            raise TestnetLiveCredentialDenied(
                "Testnet adapter transport must match the credential's official Spot Testnet host"
            )
        self._transport = transport
        self._credential = credential
        self._symbol = symbol
        self._rules = rules
        self._generation = generation
        self._authorization = authorization
        self._recv_window_ms = recv_window_ms
        self._aggressive_allowed = aggressive_allowed
        self._clock = clock
        self.dispatch_count = 0

    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
        follow_on_authorization: TestnetPlanConsequenceAuthorization | None = None,
    ) -> AdapterDispatchResult:
        self._guard_local(
            command,
            dispatched_at,
            follow_on_authorization=follow_on_authorization,
        )
        client_order_id = managed_client_order_id(command)
        try:
            if command.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER:
                query = self._signed(
                    cancel_request_params(
                        command, symbol=self._symbol, client_order_id=client_order_id
                    ),
                    dispatched_at,
                )
                response = self._transport.request(
                    "DELETE", "/api/v3/order", query=query, api_key=self._credential.api_key
                )
                classification = _classify_cancel_response(
                    response, client_order_id=client_order_id
                )
            else:
                query = self._signed(
                    order_request_params(
                        command,
                        rules=self._rules,
                        symbol=self._symbol,
                        client_order_id=client_order_id,
                        aggressive_allowed=self._aggressive_allowed,
                    ),
                    dispatched_at,
                )
                response = self._transport.request(
                    "POST", "/api/v3/order", query=query, api_key=self._credential.api_key
                )
                classification = _classify_order_response(response, client_order_id=client_order_id)
        except TestnetSigningError as exc:
            # A plan that violates the discovered venue rules must never be sent.
            raise TestnetAdmissionError(f"command violates venue rules: {exc}") from exc
        except TestnetTransportError as exc:
            return self._ambiguous(command, f"transport_failure:{exc.reason}")

        if isinstance(response.json_body, Mapping) and response.json_body.get("code") == -1021:
            invalidate_clock = getattr(self._clock, "record_timestamp_rejection", None)
            if invalidate_clock is not None:
                invalidate_clock()

        self.dispatch_count += 1
        if classification.outcome is _Outcome.AMBIGUOUS:
            return self._ambiguous(command, classification.reason)
        return self._definitive(
            command, classification, attempt_number=attempt_number, dispatched_at=dispatched_at
        )

    # -- guards & helpers ---------------------------------------------------- #
    def _guard_local(
        self,
        command: ManagedCommandIntent,
        dispatched_at: DomainTime,
        *,
        follow_on_authorization: TestnetPlanConsequenceAuthorization | None = None,
    ) -> None:
        if command.environment != "testnet":
            raise TestnetAdmissionError("testnet adapter only dispatches testnet commands")
        if (
            self._rules.contradictory
            or self._rules.symbol_status != "TRADING"
            or not self._rules.spot_trading_allowed
        ):
            raise TestnetAdmissionError("symbol is not admissible for testnet trading")
        if command.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER:
            if not self._authorization.covers_cancel(
                generation_id=self._generation.generation_id,
            ):
                raise TestnetAuthorizationError(
                    "cancel does not match the authorized Testnet account generation"
                )
            return
        if self._clock is not None:
            try:
                self._clock.require_placement_ready()
            except Exception as exc:
                raise TestnetAdmissionError(
                    "Testnet order placement requires fresh validated clock evidence"
                ) from exc
        try:
            # Keep venue-rule refusals as admission errors before evaluating the
            # operator's exact placement membership.
            order_request_params(
                command,
                rules=self._rules,
                symbol=self._symbol,
                client_order_id=managed_client_order_id(command),
                aggressive_allowed=self._aggressive_allowed,
            )
        except TestnetSigningError as exc:
            raise TestnetAdmissionError(f"command violates venue rules: {exc}") from exc
        if not self._authorization.covers_intent(
            command,
            symbol=self._symbol,
            generation_id=self._generation.generation_id,
            rules=self._rules,
            aggressive_allowed=self._aggressive_allowed,
            at=dispatched_at,
            consequence_authorization=follow_on_authorization,
        ):
            raise TestnetAuthorizationError(
                "placement terms are not part of the confirmed plan or an authenticated fill consequence"
            )

    def _signed(self, params: Sequence[tuple[str, str]], dispatched_at: DomainTime) -> str:
        return signed_query(
            params,
            secret=self._credential.api_secret,
            timestamp_ms=binance_timestamp_ms(
                self._clock.now()
                if self._clock is not None
                else dispatched_at
            ),
            recv_window_ms=self._recv_window_ms,
        )

    def _ambiguous(self, command: ManagedCommandIntent, reason: str) -> AdapterDispatchResult:
        return AdapterDispatchResult(
            schema_version="runtime-adapter-dispatch-result/v1",
            command_id=command.command_id,
            transmitted=True,
            ingress_item=None,
            reason=reason,
        )

    def _definitive(
        self,
        command: ManagedCommandIntent,
        classification: _Classification,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
    ) -> AdapterDispatchResult:
        acknowledgement = (
            CommandAcknowledgement.ACCEPTED
            if classification.outcome is _Outcome.ACCEPTED
            else CommandAcknowledgement.REJECTED
        )
        observation = CommandDispatchObservation(
            schema_version="runtime-command-dispatch-observation/v1",
            command_id=command.command_id,
            managed_order_id=command.managed_order_id,
            acknowledgement=acknowledgement,
            venue_order_id=classification.venue_order_id,
            venue_order_state=classification.venue_order_state,
            observed_at=dispatched_at,
            reason=classification.reason,
            attempt_number=attempt_number,
        )
        event = CanonicalEvent.create(
            schema=observation.schema_version,
            source=EventSource("binance-testnet", self.environment),
            source_event_key=f"{command.command_id}:{attempt_number}",
            source_sequence=attempt_number,
            event_time=observation.observed_at,
            received_time=observation.observed_at,
            correlation_id=command.correlation_id,
            causation_id=command.command_id,
            payload={
                "command_id": observation.command_id,
                "managed_order_id": observation.managed_order_id,
                "acknowledgement": observation.acknowledgement.value,
                "venue_order_id": observation.venue_order_id,
                "venue_order_state": observation.venue_order_state.value,
                "reason": observation.reason,
            },
        )
        return AdapterDispatchResult(
            schema_version="runtime-adapter-dispatch-result/v1",
            command_id=command.command_id,
            transmitted=True,
            ingress_item=RuntimeIngressItem(
                schema_version="runtime-ingress-item/v1",
                kind=IngressItemKind.COMMAND_ACKNOWLEDGEMENT,
                event=event,
                command_observation=observation,
            ),
            reason=classification.reason,
        )


# --------------------------------------------------------------------------- #
# Reconciliation helper.
# --------------------------------------------------------------------------- #
def build_testnet_reconciliation_case(
    *,
    scope: ReconciliationScope,
    run_id: str,
    evaluated_at: DomainTime,
    processing_sequence: int,
    runtime_phase: str,
    safety_posture: str,
    stop_state: ReconciliationStopState,
    sections: Mapping[ReconciliationSectionKind, Sequence[ReconciliationItem]],
) -> ReconciliationCase:
    """Assemble a complete Testnet reconciliation case.

    Section kinds not supplied are filled with a single explicit ``RECONCILED``
    no-difference item so the case honestly covers every reconciliation
    dimension without fabricating a difference.
    """

    built: list[ReconciliationSection] = []
    unresolved = 0
    material = 0
    for kind in ReconciliationSectionKind:
        items = tuple(sections.get(kind, ()))
        if not items:
            items = (_reconciled_placeholder(kind, evaluated_at),)
        for item in items:
            if item.state is not ReconciliationState.RECONCILED:
                unresolved += 1
            if item.materiality is ReconciliationMateriality.DECISION_MATERIAL:
                material += 1
        built.append(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1", kind=kind, items=items
            )
        )
    case_id = content_identity(
        "runtime-reconciliation-case/v1",
        {"run_id": run_id, "scope": scope.value, "evaluated_at": evaluated_at.identity_payload()},
    )
    return ReconciliationCase(
        schema_version="runtime-reconciliation-case/v1",
        case_id=case_id,
        scope=scope,
        run_id=run_id,
        environment="testnet",
        evaluated_at=evaluated_at,
        processing_sequence=processing_sequence,
        runtime_phase=runtime_phase,
        safety_posture=safety_posture,
        stop_state=stop_state,
        requires_operator_choice=unresolved > 0,
        unresolved_item_count=unresolved,
        material_item_count=material,
        sections=tuple(built),
    )


def _reconciled_placeholder(
    kind: ReconciliationSectionKind, evaluated_at: DomainTime
) -> ReconciliationItem:
    fact = (("kind", kind.value), ("difference", "none"))
    return ReconciliationItem(
        schema_version="runtime-reconciliation-item/v1",
        expected_fact=fact,
        observed_fact=fact,
        source="binance-testnet",
        event_time=None,
        observed_at=evaluated_at,
        processing_boundary="testnet-reconciliation",
        difference=(("difference", "none"),),
        state=ReconciliationState.RECONCILED,
        materiality=ReconciliationMateriality.IMMATERIAL,
        deadline=None,
        resolution=ReconciliationResolution.NO_ACTION,
    )


def _utc_from_ms(milliseconds: int) -> datetime:
    return datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc)


# Re-exported for callers that assemble their own reconciliation facts.
__all__ = [
    "BinanceTestnetAdapter",
    "TestnetStartRefusal",
    "BinanceTestnetCredential",
    "TestnetAccountMarker",
    "TestnetAdmissionError",
    "TestnetAuthorizationError",
    "TestnetExecutionReport",
    "TestnetGeneration",
    "TestnetGenerationLedger",
    "TestnetGenerationObservation",
    "TestnetLiveCredentialDenied",
    "TestnetPlanAuthorization",
    "TestnetPlanConsequenceAuthorization",
    "TestnetPlanOrderTerms",
    "TestnetPlanPreview",
    "TestnetProfitEvidence",
    "TestnetRateLimitGovernor",
    "build_testnet_reconciliation_case",
    "decode_execution_report",
    "decode_testnet_account_state",
    "decode_testnet_my_trade",
    "decode_testnet_order_response",
    "deduplicate_execution_reports",
    "managed_client_order_id",
    "parse_execution_report",
    "preview_plan",
    "testnet_account_marker_from_rest_snapshot",
]
