from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest

from gridlab.accounting.allocation import Account, ReservationState
from gridlab.canonical.configuration import Spacing
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet_profiles import (
    TestnetAccountManifest as _TestnetAccountManifest,
    TestnetGridProfile as _TestnetGridProfile,
)
from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore
from gridlab.runtime.testnet import managed_client_order_id, preview_plan
from gridlab.runtime.contracts import testnet_managed_order_id_for_exact_intent as managed_order_id_for_intent
from gridlab.runtime.testnet_shared_admission import (
    SQLiteTestnetAdmissionStore,
    _sum_active_buy_reservations,
)


NOW = DomainTime(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))


def _quote(value: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind="quote_quantity")


def _profile(
    *, grid_id: str, symbol: str, allocation_id: str, allocated: str,
    principal: str, fee_reserve: str, local_cap: str,
) -> _TestnetGridProfile:
    return _TestnetGridProfile(
        schema_version="testnet-grid-profile/v1",
        grid_id=grid_id,
        symbol=symbol,
        allocation_id=allocation_id,
        allocated_quote=_quote(allocated),
        fee_reserve_quote=_quote(fee_reserve),
        level_count_including_bounds=3,
        spacing=Spacing.GEOMETRIC,
        principal_quote=_quote(principal),
        local_max_open_buy_notional=_quote(local_cap),
        candle_interval="1m",
    )


def _manifest(*, shared_cap: str = "20.00") -> _TestnetAccountManifest:
    cap = Decimal(shared_cap)
    eth_local_limit = min(cap, Decimal("18.00"))
    btc_local_limit = min(cap, Decimal("19.00"))
    eth_principal = min(Decimal("10.00"), cap)
    btc_principal = min(Decimal("12.50"), cap)
    return _TestnetAccountManifest(
        schema_version="testnet-account-manifest/v1",
        logical_account_id="ticket168-synthetic-account",
        environment="testnet",
        quote_asset="USDT",
        total_quote=_quote("150.00"),
        unallocated_quote=_quote("15.00"),
        max_open_buy_notional=_quote(shared_cap),
        grids=(
            _profile(
                grid_id="eth-a", symbol="ETHUSDT", allocation_id="allocation-eth-a",
                allocated="60.00", principal=str(eth_principal), fee_reserve="1.00",
                local_cap=str(eth_local_limit),
            ),
            _profile(
                grid_id="btc-b", symbol="BTCUSDT", allocation_id="allocation-btc-b",
                allocated="75.00", principal=str(btc_principal), fee_reserve="2.00",
                local_cap=str(btc_local_limit),
            ),
        ),
    )


def _proposals(manifest: _TestnetAccountManifest, store: SQLiteTestnetAdmissionStore):
    from gridlab.runtime.testnet_symbol_decisions import build_testnet_grid_proposal
    from test_ticket167_testnet_symbol_decisions import (
        _policy, _rules, _safety, _window,
    )
    from gridlab.canonical.initial_epoch import BootstrapEvidence
    from gridlab.canonical.adaptation import AdaptationState

    bindings = {
        grid.grid_id: store.account_store.load_grid_run("campaign-v1", "generation-v1", grid.grid_id)
        for grid in manifest.grids
    }
    proposals = {}
    for profile in manifest.grids:
        binding = bindings[profile.grid_id]
        window = _window(profile.symbol, f"stream-{profile.symbol}", NOW, 100)
        venue_rules = _rules(profile.symbol, NOW)
        if profile.symbol == "BTCUSDT":
            venue_rules = replace(
                venue_rules,
                evidence=replace(
                    venue_rules.evidence,
                    minimum_price=ExactDecimal.parse("0.10", kind="price"),
                ),
            )
        proposal = build_testnet_grid_proposal(
            profile=profile,
            policy=_policy(),
            candles=window,
            venue_rules=venue_rules,
            bootstrap_evidence=BootstrapEvidence(
                schema_version="bootstrap-evidence/v1",
                complete=True,
                net_base_confirmed=ExactDecimal.parse("0", kind="base_quantity"),
                evidence_id=f"bootstrap-{profile.grid_id}",
            ),
            allocation=store.allocation_projection("campaign-v1", "generation-v1", profile.grid_id),
            safety=_safety(AdaptationState.RANGE_NORMAL, NOW),
            run_id=binding.run_id,
            allocation_id=binding.canonical_allocation_id,
            decision_time=NOW,
        )
        buy = next(intent for intent in proposal.decision.intents if intent.side == "BUY")
        proposals[profile.grid_id] = (proposal, buy)
    return proposals


def _open_store(path: Path, manifest: _TestnetAccountManifest | None = None):
    manifest = manifest or _manifest()
    account_store = SQLiteTestnetAccountStore(path)
    account_store.pin_campaign("campaign-v1", "generation-v1", manifest)
    store = SQLiteTestnetAdmissionStore(path)
    store.initialize_campaign("campaign-v1", "generation-v1", initialized_at=NOW)
    return manifest, store


def _submit(store, proposals, grid_id: str, *, key: str | None = None):
    proposal, intent = proposals[grid_id]
    return store.admit(
        proposal,
        intent,
        campaign_id="campaign-v1",
        account_generation_id="generation-v1",
        idempotency_key=key or f"admit:{grid_id}",
        admitted_at=NOW,
    )


@pytest.mark.parametrize(
    ("first", "second", "expected_headroom"),
    [("eth-a", "btc-b", "10.016"), ("btc-b", "eth-a", "7.52")],
)
def test_v9_shared_cap_is_atomic_and_order_independent_of_cap_math(
    tmp_path: Path, first: str, second: str, expected_headroom: str,
) -> None:
    manifest, store = _open_store(tmp_path / "account.sqlite3")
    proposals = _proposals(manifest, store)

    winner = _submit(store, proposals, first)
    before_refused = store.allocation_projection(
        "campaign-v1", "generation-v1", second
    )
    loser = _submit(store, proposals, second)

    assert winner.admitted is True
    assert winner.command.managed_order_id == managed_order_id_for_intent(
        proposals[first][1]
    )
    assert winner.client_order_id == managed_client_order_id(winner.command)
    assert loser.admitted is False
    assert loser.reason == "shared_open_buy_cap_exceeded"
    assert loser.remaining_shared_buy_headroom == _quote(expected_headroom)
    assert store.allocation_projection("campaign-v1", "generation-v1", second) == before_refused
    assert store.allocation_projection("campaign-v1", "generation-v1", first).balance(
        "USDT", Account.AVAILABLE
    ) > 0
    assert len(store.pending_commands()) == 1


def test_exact_cap_equality_is_accepted_and_idempotent_after_reopen(tmp_path: Path) -> None:
    manifest = _manifest(shared_cap="9.945")
    _, store = _open_store(tmp_path / "account.sqlite3", manifest)
    proposals = _proposals(manifest, store)

    first = _submit(store, proposals, "eth-a", key="exact-limit")
    reopened = SQLiteTestnetAdmissionStore(tmp_path / "account.sqlite3")
    repeated = reopened.admit(
        proposals["eth-a"][0],
        proposals["eth-a"][1],
        campaign_id="campaign-v1",
        account_generation_id="generation-v1",
        idempotency_key="exact-limit",
        admitted_at=NOW,
    )

    assert first.admitted is True
    assert first.command is not None
    proposal = proposals["eth-a"][0]
    preview = preview_plan(
        epoch_id=proposal.epoch.epoch_id,
        symbol=proposal.symbol,
        generation_id="sha256:" + "1" * 64,
        rules=proposal.epoch.venue_rules,
        rungs=(first.command,),
        previewed_at=NOW,
        expires_at=DomainTime(NOW.value + timedelta(minutes=1)),
        configuration_id=proposal.strategy_configuration.configuration_id,
        risk_limits_identity=proposal.strategy_configuration.risk_profile_id,
    )
    assert preview.allocation_id == first.allocation_id
    assert preview.run_id == first.run_id
    assert repeated == first
    assert len(reopened.pending_commands()) == 1
    assert reopened.allocation_projection(
        "campaign-v1", "generation-v1", "eth-a"
    ).balance("USDT", Account.RESERVED) == Decimal("9.945")
    assert repeated.remaining_shared_buy_headroom == _quote("0")


def test_tiny_shared_cap_oversubscription_is_not_rounded_away(tmp_path: Path) -> None:
    manifest = _manifest(shared_cap="22.463999999999999999999999999999999999")
    _, store = _open_store(tmp_path / "account.sqlite3", manifest)
    proposals = _proposals(manifest, store)

    assert _submit(store, proposals, "eth-a").admitted is True
    refused = _submit(store, proposals, "btc-b")

    assert refused.admitted is False
    assert refused.reason == "shared_open_buy_cap_exceeded"
    assert refused.remaining_shared_buy_headroom == _quote(
        "12.479999999999999999999999999999999999"
    )


def test_conflicting_idempotency_key_and_second_campaign_fail_closed(tmp_path: Path) -> None:
    manifest = _manifest()
    _, store = _open_store(tmp_path / "account.sqlite3", manifest)
    proposals = _proposals(manifest, store)
    first = _submit(store, proposals, "eth-a", key="one-key")

    conflict = _submit(store, proposals, "btc-b", key="one-key")
    assert conflict.admitted is False
    assert conflict.reason == "idempotency_key_conflict"
    duplicate_order = _submit(store, proposals, "eth-a", key="different-key")
    assert duplicate_order.admitted is False
    assert duplicate_order.reason == "exact_intent_already_admitted"
    with pytest.raises(ValueError, match="active campaign"):
        store.initialize_campaign("campaign-v2", "generation-v1", initialized_at=NOW)
    assert len(store.pending_commands()) == 1
    assert first.admitted is True


def test_outbox_failure_rolls_back_reservation_owner_and_decision(tmp_path: Path) -> None:
    manifest, store = _open_store(tmp_path / "account.sqlite3")
    proposals = _proposals(manifest, store)
    before = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    with sqlite3.connect(tmp_path / "account.sqlite3") as connection:
        connection.execute(
            "CREATE TRIGGER reject_testnet_outbox BEFORE INSERT ON testnet_admission_outbox "
            "BEGIN SELECT RAISE(ABORT, 'injected outbox failure'); END"
        )

    with pytest.raises(sqlite3.IntegrityError, match="injected outbox failure"):
        _submit(store, proposals, "eth-a")

    assert store.allocation_projection("campaign-v1", "generation-v1", "eth-a") == before
    assert store.pending_commands() == ()
    assert store.order_owners() == ()
    assert store.admission_decision("campaign-v1", "admit:eth-a") is None


def test_concurrent_proposals_cannot_both_reserve_last_shared_capacity(tmp_path: Path) -> None:
    manifest, store = _open_store(tmp_path / "account.sqlite3")
    proposals = _proposals(manifest, store)
    barrier = Barrier(2)

    def submit(grid_id: str):
        barrier.wait()
        return _submit(store, proposals, grid_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(submit, ("eth-a", "btc-b")))

    assert sum(result.admitted for result in results) == 1
    assert len(store.pending_commands()) == 1
    assert len(store.order_owners()) == 1


def test_unknown_reservation_still_consumes_shared_buy_cap(tmp_path: Path) -> None:
    manifest, store = _open_store(tmp_path / "account.sqlite3")
    proposals = _proposals(manifest, store)
    assert _submit(store, proposals, "eth-a").admitted is True
    projection = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    unknown = replace(projection.reservations[0], state=ReservationState.OUTCOME_UNKNOWN)
    projection = replace(projection, reservations=(unknown,))

    assert _sum_active_buy_reservations((projection,)) == Fraction(Decimal("9.984"))


def test_admission_rejects_profile_mismatch_and_stale_observation(tmp_path: Path) -> None:
    manifest, store = _open_store(tmp_path / "account.sqlite3")
    proposals = _proposals(manifest, store)
    proposal, intent = proposals["eth-a"]
    mismatched = replace(
        proposal,
        strategy_configuration=replace(proposal.strategy_configuration, rung_count=4),
    )
    with pytest.raises(ValueError, match="does not match the pinned grid identity and profile"):
        store.admit(
            mismatched, intent, campaign_id="campaign-v1",
            account_generation_id="generation-v1", idempotency_key="altered-profile",
            admitted_at=NOW,
        )
    with pytest.raises(ValueError, match="stale at admission"):
        store.admit(
            proposal, intent, campaign_id="campaign-v1",
            account_generation_id="generation-v1", idempotency_key="stale-market",
            admitted_at=DomainTime(NOW.value + timedelta(days=1)),
        )


def test_admission_rejects_stale_venue_rule_evidence(tmp_path: Path) -> None:
    manifest, store = _open_store(tmp_path / "account.sqlite3")
    proposal, intent = _proposals(manifest, store)["eth-a"]
    stale_rules = replace(
        proposal.epoch.venue_rules,
        observed_at=DomainTime(NOW.value - timedelta(minutes=16)),
    )
    stale_epoch = replace(proposal.epoch, venue_rules=stale_rules)
    stale_intent = replace(
        intent,
        epoch_id=stale_epoch.epoch_id,
        venue_rules_id=stale_rules.evidence_id,
    )
    stale_decision = replace(proposal.decision, intents=(stale_intent,))
    stale_proposal = replace(
        proposal,
        epoch=stale_epoch,
        decision=stale_decision,
    )

    with pytest.raises(ValueError, match="venue rule evidence is stale"):
        store.admit(
            stale_proposal, stale_intent, campaign_id="campaign-v1",
            account_generation_id="generation-v1", idempotency_key="stale-rules",
            admitted_at=NOW,
        )


def test_venue_open_order_limit_counts_foreign_and_fails_closed_when_unknown(
    tmp_path: Path,
) -> None:
    manifest, store = _open_store(tmp_path / "account.sqlite3")
    proposal, intent = _proposals(manifest, store)["eth-a"]
    profile = next(grid for grid in manifest.grids if grid.grid_id == "eth-a")
    allocation = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    rules = replace(proposal.epoch.venue_rules, max_open_orders=10, foreign_open_orders=10)
    bounded = replace(proposal, epoch=replace(proposal.epoch, venue_rules=rules))

    assert SQLiteTestnetAdmissionStore._admission_refusal(
        proposal=bounded, exact_intent=intent, profile=profile, allocation=allocation,
        manifest=manifest, shared_open_buy=Fraction(0),
    ) == "symbol_open_order_headroom_exceeded"
    unknown_rules = replace(rules, max_open_orders=None, foreign_open_orders=0)
    unknown = replace(bounded, epoch=replace(bounded.epoch, venue_rules=unknown_rules))
    assert SQLiteTestnetAdmissionStore._admission_refusal(
        proposal=unknown, exact_intent=intent, profile=profile, allocation=allocation,
        manifest=manifest, shared_open_buy=Fraction(0),
    ) == "symbol_open_order_limit_unknown"
