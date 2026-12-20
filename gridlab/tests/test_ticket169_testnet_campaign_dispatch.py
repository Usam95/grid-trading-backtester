from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from gridlab.accounting.allocation import Account, AccountBalance, AllocationProjection
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.events import DomainTime
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.canonical.values import ExactDecimal
import gridlab.runtime.testnet_shared_admission as testnet_shared_admission
from gridlab.runtime.testnet import (
    BinanceTestnetAdapter,
    BinanceTestnetCredential,
    TestnetGeneration,
    preview_plan,
)
from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
from gridlab.runtime.testnet_transport import TestnetHttpResponse, TestnetTransportError
from gridlab.runtime.testnet_campaign_dispatch import (
    DispatchAlreadyAttempted,
    DispatchState,
    SQLiteTestnetDispatchJournal,
    TestnetCampaignPreviewSet,
    TestnetGridDispatchRoute,
    TestnetSymbolDispatchAuthority,
    authorize_campaign_preview_set,
)
from gridlab.runtime.testnet_symbol_decisions import (
    TestnetSymbolVenueRules,
    build_testnet_grid_proposal,
)
from test_ticket167_testnet_symbol_decisions import _policy, _rules, _safety, _window
from test_ticket168_testnet_shared_admission import _manifest


NOW = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
CAMPAIGN = "ticket169-campaign"
GENERATION = "sha256:" + "a" * 64


def _id(name: str) -> str:
    return content_identity("ticket169-fixture/v1", name)


def _ex(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


class _RecordedTransport:
    base_url = "https://testnet.binance.vision"

    def __init__(self, path: Path, *, ambiguous: bool = False) -> None:
        self.path = path
        self.ambiguous = ambiguous
        self.calls: list[tuple[str, str, dict[str, list[str]]]] = []
        self.state_at_send: list[tuple[str, str]] = []

    def request(self, method: str, path: str, *, query: str, api_key: str) -> TestnetHttpResponse:
        parsed = parse_qs(query)
        with sqlite3.connect(self.path) as connection:
            outbox_state = connection.execute(
                "SELECT status FROM testnet_admission_outbox WHERE command_id = ?",
                (self.command_id,),
            ).fetchone()[0]
            dispatch_state = connection.execute(
                "SELECT state FROM testnet_campaign_dispatch_facts WHERE command_id = ?",
                (self.command_id,),
            ).fetchone()[0]
        self.state_at_send.append((outbox_state, dispatch_state))
        self.calls.append((method, path, parsed))
        if self.ambiguous:
            raise TestnetTransportError("recorded_timeout")
        body = {
            "symbol": parsed["symbol"][0],
            "orderId": 8021,
            "clientOrderId": parsed["newClientOrderId"][0],
            "status": "NEW",
        }
        return TestnetHttpResponse(200, {}, body, json.dumps(body, separators=(",", ":")))

    command_id = ""


class _AdmissionView:
    def __init__(self, store: SQLiteTestnetAdmissionStore) -> None:
        self._store = store

    def pending_commands(self):
        return self._store.pending_commands()

    def pending_command(self, command_id):
        return self._store.pending_command(command_id)

    def paired_consequence_authorization(self, command_id):
        return self._store.paired_consequence_authorization(command_id)


class _SettlementPorts:
    def __init__(self, store: SQLiteTestnetAdmissionStore) -> None:
        self._store = store
        self.bindings: list[tuple[str, str]] = []
        self.owner_overrides = {}

    def order_owner(self, command_id: str):
        if command_id in self.owner_overrides:
            return self.owner_overrides[command_id]
        return next((owner for owner in self._store.order_owners() if owner.command_id == command_id), None)

    def bind_venue_order(self, command_id: str, venue_order_id: str, *, bound_at: DomainTime) -> None:
        assert bound_at == NOW
        self.bindings.append((command_id, venue_order_id))


def _scenario(
    path: Path,
    *,
    ambiguous: bool = False,
    binder_error: bool = False,
    gate_error: bool = False,
    transactional_error: bool = False,
    late_gate_error: bool = False,
):
    manifest = _manifest(shared_cap="100.00")
    generation = GENERATION
    account_store = SQLiteTestnetAccountStore(path)
    account_store.pin_campaign(CAMPAIGN, generation, manifest)
    admission = SQLiteTestnetAdmissionStore(path)
    admission.initialize_campaign(CAMPAIGN, generation, initialized_at=NOW)
    proposals = {}
    bindings = []
    for profile in manifest.grids:
        binding = account_store.load_grid_run(CAMPAIGN, generation, profile.grid_id)
        bindings.append(binding)
        evidence = _rules(profile.symbol, NOW).evidence
        if profile.symbol == "BTCUSDT":
            evidence = replace(evidence, minimum_price=_ex("0.10", "price"))
        proposal = build_testnet_grid_proposal(
            profile=profile,
            policy=_policy(),
            candles=_window(profile.symbol, f"stream-{profile.symbol}", NOW, 100),
            venue_rules=TestnetSymbolVenueRules(profile.symbol, evidence),
            bootstrap_evidence=BootstrapEvidence(
                schema_version="bootstrap-evidence/v1",
                complete=True,
                net_base_confirmed=_ex("0", "base_quantity"),
                evidence_id=f"bootstrap-{profile.grid_id}",
            ),
            allocation=replace(
                AllocationProjection.initial(binding.run_id, binding.canonical_allocation_id),
                balances=(AccountBalance("USDT", Account.AVAILABLE, profile.allocated_quote.decimal),),
            ),
            safety=_safety(AdaptationState.RANGE_NORMAL, NOW),
            run_id=binding.run_id,
            allocation_id=binding.canonical_allocation_id,
            decision_time=NOW,
        )
        exact = next(item for item in proposal.decision.intents if item.side == "BUY")
        receipt = admission.admit(
            proposal,
            exact,
            campaign_id=CAMPAIGN,
            account_generation_id=generation,
            idempotency_key=f"admit:{profile.grid_id}",
            admitted_at=NOW,
        )
        assert receipt.admitted and receipt.command is not None
        proposals[profile.grid_id] = (profile, binding, proposal, receipt.command)

    previews = {}
    for grid_id, (profile, binding, proposal, command) in proposals.items():
        previews[grid_id] = preview_plan(
            epoch_id=proposal.epoch.epoch_id,
            symbol=profile.symbol,
            generation_id=generation,
            rules=proposal.epoch.venue_rules,
            rungs=(command,),
            previewed_at=NOW,
            expires_at=DomainTime(NOW.value + timedelta(minutes=2)),
            run_id=binding.run_id,
            allocation_id=binding.canonical_allocation_id,
            configuration_id=proposal.strategy_configuration.configuration_id,
            risk_limits_identity=content_identity(
                "ticket169-risk-limit-fixture/v1", profile.grid_id
            ),
        )
    preview_set = TestnetCampaignPreviewSet.build(
        manifest=manifest,
        campaign_id=CAMPAIGN,
        account_scope_id=bindings[0].account_scope_id,
        account_generation_id=generation,
        bindings=bindings,
        previews_by_grid=previews,
    )
    authorization = authorize_campaign_preview_set(
        preview_set,
        confirmed=True,
        confirmed_preview_set_digest=preview_set.preview_set_digest,
        operator_id="recorded-operator",
        confirmed_at=NOW,
        expires_at=DomainTime(NOW.value + timedelta(minutes=1)),
    )
    credential = BinanceTestnetCredential(
        api_key="recorded-key",
        api_secret="recorded-secret",
        key_vault_version="recorded-version",
    )
    generation_record = TestnetGeneration(
        schema_version="testnet-credential-generation/v1",
        generation_id=generation,
        credential_fingerprint=credential.credential_fingerprint,
        key_vault_version="recorded-version",
        origin_marker_id=_id("origin"),
        established_at=NOW,
        predecessor_generation_id=None,
        reset_detected=False,
    )
    transports = {}
    routes = []
    for grid_id, (profile, binding, proposal, command) in proposals.items():
        transport = _RecordedTransport(path, ambiguous=ambiguous)
        transport.command_id = command.command_id
        transports[grid_id] = transport
        route_authorization = authorization.grid_authorization(grid_id)
        adapter = BinanceTestnetAdapter(
            transport=transport,
            credential=credential,
            symbol=profile.symbol,
            rules=proposal.epoch.venue_rules,
            generation=generation_record,
            authorization=route_authorization,
        )
        routes.append(TestnetGridDispatchRoute(
            grid_id=grid_id,
            symbol=profile.symbol,
            run_id=binding.run_id,
            allocation_id=binding.canonical_allocation_id,
            effective_profile_id=profile.effective_profile_id,
            venue_rules=proposal.epoch.venue_rules,
            generation=generation_record,
            configuration_id=proposal.strategy_configuration.configuration_id,
            risk_limits_identity=content_identity("ticket169-risk-limit-fixture/v1", grid_id),
            adapter=adapter,
        ))
    settlement = _SettlementPorts(admission)
    if binder_error:
        def reject_bind(_command_id: str, _venue_order_id: str, *, bound_at: DomainTime) -> None:
            assert bound_at == NOW
            raise ValueError("recorded binder refusal")

        settlement.bind_venue_order = reject_bind

    gate_calls = 0

    def before_dispatch(_command, _owner, _route, _at):
        nonlocal gate_calls
        gate_calls += 1
        if gate_error or (late_gate_error and gate_calls == 2):
            raise ValueError("recorded dynamic gate refusal")

    def transactional_dispatch_gate(*, connection, **_facts):
        assert connection.in_transaction
        if transactional_error:
            raise ValueError("recorded durable gate refusal")

    authority = TestnetSymbolDispatchAuthority(
        database_path=path,
        admission=_AdmissionView(admission),
        preview_set=preview_set,
        authorization=authorization,
        routes=routes,
        order_owner_lookup=settlement.order_owner,
        bind_venue_order=settlement.bind_venue_order,
        before_dispatch=before_dispatch,
        transactional_dispatch_gate=transactional_dispatch_gate,
    )
    return admission, settlement, authority, authorization, preview_set, transports, proposals


def test_fresh_guard_refusal_after_claim_is_proven_pre_send_and_releasable(tmp_path: Path):
    path = tmp_path / "late-gate.sqlite3"
    admission, _settlement, authority, _authorization, _preview_set, transports, proposals = _scenario(
        path, late_gate_error=True,
    )
    command = proposals["eth-a"][3]

    result = authority.dispatch(command.command_id, dispatched_at=NOW)

    assert result.state is DispatchState.REJECTED
    assert "pre_send_guard_refused:ValueError" in result.reason
    assert transports["eth-a"].calls == []
    assert admission.pending_command(command.command_id) is not None
    fact = SQLiteTestnetDispatchJournal(path).fact(command.command_id)
    assert fact is not None and fact.state is DispatchState.REJECTED
    assert fact.venue_order_id is None
    assert fact.reason == "pre_send_guard_refused:ValueError"


def test_full_campaign_confirmation_routes_exact_owned_commands_and_claims_before_send(tmp_path: Path):
    admission, settlement, authority, authorization, preview_set, transports, proposals = _scenario(
        tmp_path / "campaign.sqlite3"
    )
    assert len(preview_set.grids) == 2
    assert len(authorization.grid_authorizations) == 2
    for grid_id in ("eth-a", "btc-b"):
        command = proposals[grid_id][3]
        transports[grid_id].command_id = command.command_id
        result = authority.dispatch(command.command_id, dispatched_at=NOW)
        assert result.state is DispatchState.ACKNOWLEDGED
        assert result.venue_order_id == "8021"
        assert transports[grid_id].state_at_send == [("DISPATCHED", "IN_FLIGHT")]
        assert transports[grid_id].calls[0][0:2] == ("POST", "/api/v3/order")
        assert transports[grid_id].calls[0][2]["symbol"] == [proposals[grid_id][0].symbol]
        assert settlement.bindings[-1] == (command.command_id, "8021")
        fact = SQLiteTestnetDispatchJournal(tmp_path / "campaign.sqlite3").fact(command.command_id)
        assert fact is not None and fact.state is DispatchState.ACKNOWLEDGED
        assert fact.account_generation_id == GENERATION
    assert len(admission.pending_commands()) == 0


def test_dispatch_looks_up_only_requested_pending_command_by_primary_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    path = tmp_path / "keyed-outbox.sqlite3"
    admission, _settlement, authority, _authorization, _preview_set, _transports, proposals = _scenario(path)
    command = proposals["eth-a"][3]
    assert admission.pending_command(command.command_id) == command
    assert admission.pending_command("missing-command") is None

    decoded_json = []
    decode = testnet_shared_admission._decode_intent

    def record_decode(command_json):
        decoded_json.append(command_json)
        return decode(command_json)

    monkeypatch.setattr(testnet_shared_admission, "_decode_intent", record_decode)
    with sqlite3.connect(path) as connection:
        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT command_json FROM testnet_admission_outbox "
            "WHERE command_id = ? AND status = 'PENDING'",
            (command.command_id,),
        ).fetchone()[3]
    assert "SEARCH testnet_admission_outbox USING INDEX" in plan
    assert "command_id=?" in plan

    result = authority.dispatch(command.command_id, dispatched_at=NOW)
    assert result.state is DispatchState.ACKNOWLEDGED
    assert len(decoded_json) == 1
    assert admission.pending_command(command.command_id) is None


def test_preview_digest_mismatch_and_unowned_command_refuse_before_claim_or_transport(tmp_path: Path):
    admission, settlement, authority, _authorization, preview_set, transports, proposals = _scenario(
        tmp_path / "refusal.sqlite3"
    )
    with pytest.raises(ValueError, match="explicit campaign preview confirmation"):
        authorize_campaign_preview_set(
            preview_set,
            confirmed=False,
            confirmed_preview_set_digest=preview_set.preview_set_digest,
            operator_id="recorded-operator",
            confirmed_at=NOW,
            expires_at=DomainTime(NOW.value + timedelta(minutes=1)),
        )
    with pytest.raises(ValueError, match="confirmed preview-set digest"):
        authorize_campaign_preview_set(
            preview_set,
            confirmed=True,
            confirmed_preview_set_digest=_id("wrong-preview"),
            operator_id="recorded-operator",
            confirmed_at=NOW,
            expires_at=DomainTime(NOW.value + timedelta(minutes=1)),
        )
    command = proposals["eth-a"][3]
    owner = settlement.order_owner(command.command_id)
    settlement.owner_overrides[command.command_id] = replace(owner, symbol="BTCUSDT")
    with pytest.raises(ValueError, match="durable order owner"):
        authority.dispatch(command.command_id, dispatched_at=NOW)
    assert transports["eth-a"].calls == []
    with sqlite3.connect(tmp_path / "refusal.sqlite3") as connection:
        state = connection.execute(
            "SELECT status FROM testnet_admission_outbox WHERE command_id = ?",
            (command.command_id,),
        ).fetchone()[0]
    assert state == "PENDING"
    assert settlement.bindings == []


def test_ambiguous_send_is_durable_and_cannot_be_blindly_retried(tmp_path: Path):
    _admission, _settlement, authority, _authorization, _preview_set, transports, proposals = _scenario(
        tmp_path / "ambiguous.sqlite3", ambiguous=True
    )
    command = proposals["eth-a"][3]
    result = authority.dispatch(command.command_id, dispatched_at=NOW)
    assert result.state is DispatchState.AMBIGUOUS
    fact = SQLiteTestnetDispatchJournal(tmp_path / "ambiguous.sqlite3").fact(command.command_id)
    assert fact is not None and fact.state is DispatchState.AMBIGUOUS
    with pytest.raises(DispatchAlreadyAttempted, match="prior dispatch fact"):
        authority.dispatch(command.command_id, dispatched_at=NOW)
    btc_command = proposals["btc-b"][3]
    with pytest.raises(DispatchAlreadyAttempted, match="campaign has an in-flight or ambiguous"):
        authority.dispatch(btc_command.command_id, dispatched_at=NOW)
    assert len(transports["eth-a"].calls) == 1
    assert transports["btc-b"].calls == []


def test_venue_ack_owner_binding_failure_stays_ambiguous_with_native_order_id(tmp_path: Path):
    _admission, settlement, authority, _authorization, _preview_set, transports, proposals = _scenario(
        tmp_path / "binding-failure.sqlite3", binder_error=True
    )
    command = proposals["eth-a"][3]
    result = authority.dispatch(command.command_id, dispatched_at=NOW)
    assert result.state is DispatchState.AMBIGUOUS
    assert result.venue_order_id == "8021"
    fact = SQLiteTestnetDispatchJournal(tmp_path / "binding-failure.sqlite3").fact(command.command_id)
    assert fact is not None
    assert fact.state is DispatchState.AMBIGUOUS
    assert fact.venue_order_id == "8021"
    assert len(transports["eth-a"].calls) == 1


@pytest.mark.parametrize("transactional_error", [False, True])
def test_dispatch_gates_refuse_before_outbox_claim_or_transport(
    tmp_path: Path, transactional_error: bool
):
    path = tmp_path / f"gate-{transactional_error}.sqlite3"
    _admission, _settlement, authority, _authorization, _preview_set, transports, proposals = _scenario(
        path,
        gate_error=not transactional_error,
        transactional_error=transactional_error,
    )
    command = proposals["eth-a"][3]
    with pytest.raises(ValueError, match="gate refusal"):
        authority.dispatch(command.command_id, dispatched_at=NOW)
    with sqlite3.connect(path) as connection:
        state = connection.execute(
            "SELECT status FROM testnet_admission_outbox WHERE command_id = ?",
            (command.command_id,),
        ).fetchone()[0]
        fact = connection.execute(
            "SELECT 1 FROM testnet_campaign_dispatch_facts WHERE command_id = ?",
            (command.command_id,),
        ).fetchone()
    assert state == "PENDING"
    assert fact is None
    assert transports["eth-a"].calls == []
