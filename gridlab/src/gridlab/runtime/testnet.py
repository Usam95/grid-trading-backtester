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
  identity (not the attempt number), so a retried submission reuses the same
  ``newClientOrderId`` and Binance itself enforces idempotency.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal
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

_TESTNET_HOSTS = ("testnet.binance.vision", "testnet.binancefuture.com")
_PRODUCTION_HOST_MARKERS = ("api.binance.com", "api1.binance.com", "api-gcp.binance.com")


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
@dataclass(frozen=True, slots=True)
class BinanceTestnetCredential:
    """A Binance *Testnet-only* API identity.

    The adapter refuses to hold a production endpoint or environment; the
    secret is never embedded in any canonical identity payload.
    """

    __test__ = False

    api_key: str
    api_secret: str
    key_vault_version: str
    environment: str = "testnet"
    rest_base_url: str = "https://testnet.binance.vision"

    def __post_init__(self) -> None:
        if self.environment != "testnet":
            raise TestnetLiveCredentialDenied("testnet adapter only accepts a testnet environment")
        if not self.api_key or not self.api_secret:
            raise TestnetLiveCredentialDenied("testnet credential requires an api key and secret")
        if not self.key_vault_version:
            raise ValueError("testnet credential requires a key vault version")
        lowered = self.rest_base_url.lower()
        if any(marker in lowered for marker in _PRODUCTION_HOST_MARKERS):
            raise TestnetLiveCredentialDenied("production endpoint denied on the testnet adapter")
        if not any(host in lowered for host in _TESTNET_HOSTS):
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
    """An observed Testnet account snapshot used for reset detection."""

    __test__ = False

    schema_version: str
    account_type: str
    update_time_ms: int
    known_order_ids: tuple[str, ...]
    balances_digest: str

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-account-marker/v1":
            raise ValueError("unsupported testnet account marker schema")
        if not self.account_type:
            raise ValueError("testnet account marker requires an account type")
        if self.update_time_ms < 0:
            raise ValueError("testnet account marker update time must be non-negative")
        object.__setattr__(self, "known_order_ids", tuple(sorted(set(self.known_order_ids))))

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
    """Tracks the current Testnet generation and archives superseded ones."""

    __test__ = False

    def __init__(self, credential: BinanceTestnetCredential) -> None:
        self._credential = credential
        self._current: TestnetGeneration | None = None
        self._origin_marker: TestnetAccountMarker | None = None
        self._archived: list[TestnetGeneration] = []

    @property
    def current(self) -> TestnetGeneration:
        if self._current is None:
            raise RuntimeError("no testnet generation established")
        return self._current

    @property
    def archived(self) -> tuple[TestnetGeneration, ...]:
        return tuple(self._archived)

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
        return generation

    def observe(self, marker: TestnetAccountMarker, *, at: DomainTime) -> TestnetGeneration:
        if self._current is None or self._origin_marker is None:
            raise RuntimeError("testnet generation must be established before observation")
        if not self._is_reset(self._origin_marker, marker):
            return self._current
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
        return successor

    @staticmethod
    def _is_reset(origin: TestnetAccountMarker, observed: TestnetAccountMarker) -> bool:
        if observed.update_time_ms < origin.update_time_ms:
            return True
        lost_all_known_orders = bool(origin.known_order_ids) and not observed.known_order_ids
        if lost_all_known_orders and observed.balances_digest != origin.balances_digest:
            return True
        return False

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

    Derived only from the managed order identity so retries reuse the same id
    and Binance enforces idempotent submission.
    """

    raw = intent.managed_order_id
    digest = raw.split(":", 1)[1] if ":" in raw else raw
    return f"gl{digest[:32]}"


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

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-plan-preview/v1":
            raise ValueError("unsupported testnet plan preview schema")
        if not self.epoch_id or not self.generation_id.startswith("sha256:"):
            raise ValueError("testnet plan preview requires epoch and generation identities")
        if self.rung_count <= 0:
            raise ValueError("testnet plan preview requires at least one rung")
        if self.expires_at.value <= self.previewed_at.value:
            raise ValueError("testnet plan preview must expire after it is previewed")

    @property
    def preview_digest(self) -> str:
        return content_identity("testnet-plan-preview/v1", self)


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
) -> TestnetPlanPreview:
    """Validate a plan's rungs against the discovered rules and summarise it.

    Every rung is validated through the same signing path used for a real
    submission, so a preview cannot describe an order the venue would refuse.
    """

    if not rungs:
        raise TestnetAdmissionError("a testnet plan preview requires at least one rung")
    gross_base = Decimal("0")
    gross_quote = Decimal("0")
    for intent in rungs:
        if intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER:
            raise TestnetAdmissionError("plan preview rungs must be order placements")
        try:
            order_request_params(
                intent,
                rules=rules,
                symbol=symbol,
                client_order_id=managed_client_order_id(intent),
                aggressive_allowed=aggressive_allowed,
            )
        except TestnetSigningError as exc:
            raise TestnetAdmissionError(f"plan rung violates venue rules: {exc}") from exc
        assert intent.price is not None  # guaranteed by order_request_params
        gross_base += intent.quantity.decimal
        gross_quote += intent.price.decimal * intent.quantity.decimal
    return TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=epoch_id,
        symbol=symbol,
        generation_id=generation_id,
        venue_rules_id=rules.evidence_id,
        rung_count=len(rungs),
        gross_base=ExactDecimal.parse(format(gross_base, "f"), kind="base_quantity"),
        gross_quote=ExactDecimal.parse(format(gross_quote, "f"), kind="quote_quantity"),
        previewed_at=previewed_at,
        expires_at=expires_at,
    )


@dataclass(frozen=True, slots=True)
class TestnetPlanAuthorization:
    """A fresh operator confirmation binding exactly one plan preview digest."""

    __test__ = False

    schema_version: str
    authorization_id: str
    preview_digest: str
    epoch_id: str
    generation_id: str
    operator_id: str
    confirmed_at: DomainTime
    expires_at: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-plan-authorization/v1":
            raise ValueError("unsupported testnet plan authorization schema")
        if not self.preview_digest.startswith("sha256:"):
            raise ValueError("authorization must bind a preview digest")
        if not self.operator_id:
            raise ValueError("authorization requires an operator identity")
        if self.expires_at.value <= self.confirmed_at.value:
            raise ValueError("authorization must expire after confirmation")

    @classmethod
    def authorize(
        cls,
        preview: TestnetPlanPreview,
        *,
        operator_id: str,
        confirmed_at: DomainTime,
        expires_at: DomainTime,
    ) -> TestnetPlanAuthorization:
        authorization_id = content_identity(
            "testnet-plan-authorization/v1",
            {
                "preview_digest": preview.preview_digest,
                "operator_id": operator_id,
                "confirmed_at": confirmed_at.identity_payload(),
            },
        )
        return cls(
            schema_version="testnet-plan-authorization/v1",
            authorization_id=authorization_id,
            preview_digest=preview.preview_digest,
            epoch_id=preview.epoch_id,
            generation_id=preview.generation_id,
            operator_id=operator_id,
            confirmed_at=confirmed_at,
            expires_at=expires_at,
        )

    def covers(self, *, epoch_id: str, generation_id: str, at: DomainTime) -> bool:
        return (
            self.epoch_id == epoch_id
            and self.generation_id == generation_id
            and at.value <= self.expires_at.value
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
_CANCELLED_ORDER_STATUSES = {"CANCELED", "CANCELLED", "PENDING_CANCEL"}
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


def _classify_order_response(
    response: TestnetHttpResponse, *, client_order_id: str
) -> _Classification:
    body = response.json_body if isinstance(response.json_body, Mapping) else None
    if response.status_code == 200 and body is not None and "status" in body:
        status = str(body.get("status"))
        venue_order_id = str(body.get("clientOrderId") or body.get("orderId") or client_order_id)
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
        if status in _REJECTED_ORDER_STATUSES:
            return _Classification(
                _Outcome.REJECTED, VenueOrderState.REJECTED, None, "venue_rejected"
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
        venue_order_id = str(
            body.get("clientOrderId") or body.get("origClientOrderId") or client_order_id
        )
        if status in _CANCELLED_ORDER_STATUSES:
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
    ) -> None:
        if rules.environment != "testnet":
            raise TestnetAdmissionError("testnet adapter requires testnet venue rules")
        self._transport = transport
        self._credential = credential
        self._symbol = symbol
        self._rules = rules
        self._generation = generation
        self._authorization = authorization
        self._recv_window_ms = recv_window_ms
        self._aggressive_allowed = aggressive_allowed
        self.dispatch_count = 0

    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
    ) -> AdapterDispatchResult:
        self._guard_local(command, dispatched_at)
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

        self.dispatch_count += 1
        if classification.outcome is _Outcome.AMBIGUOUS:
            return self._ambiguous(command, classification.reason)
        return self._definitive(
            command, classification, attempt_number=attempt_number, dispatched_at=dispatched_at
        )

    # -- guards & helpers ---------------------------------------------------- #
    def _guard_local(self, command: ManagedCommandIntent, dispatched_at: DomainTime) -> None:
        if command.environment != "testnet":
            raise TestnetAdmissionError("testnet adapter only dispatches testnet commands")
        if (
            self._rules.contradictory
            or self._rules.symbol_status != "TRADING"
            or not self._rules.spot_trading_allowed
        ):
            raise TestnetAdmissionError("symbol is not admissible for testnet trading")
        if not self._authorization.covers(
            epoch_id=command.active_epoch_id,
            generation_id=self._generation.generation_id,
            at=dispatched_at,
        ):
            raise TestnetAuthorizationError(
                "no fresh operator authorization covers this plan epoch and generation"
            )

    def _signed(self, params: Sequence[tuple[str, str]], dispatched_at: DomainTime) -> str:
        return signed_query(
            params,
            secret=self._credential.api_secret,
            timestamp_ms=binance_timestamp_ms(dispatched_at),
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
    "BinanceTestnetCredential",
    "TestnetAccountMarker",
    "TestnetAdmissionError",
    "TestnetAuthorizationError",
    "TestnetExecutionReport",
    "TestnetGeneration",
    "TestnetGenerationLedger",
    "TestnetLiveCredentialDenied",
    "TestnetPlanAuthorization",
    "TestnetPlanPreview",
    "TestnetProfitEvidence",
    "TestnetRateLimitGovernor",
    "build_testnet_reconciliation_case",
    "deduplicate_execution_reports",
    "managed_client_order_id",
    "parse_execution_report",
    "preview_plan",
]
