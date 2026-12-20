"""Exercise bounded authority against real offline campaign and epoch journals."""

from dataclasses import replace
from contextlib import closing
from decimal import Decimal
import sqlite3

import pytest

from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.epoch_transition import evaluate_flat_transition
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.canonical.order_decisions import OrderDecisionInput, decide_initial_orders
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet_campaign_dispatch import authorize_campaign_preview_set
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner
from gridlab.runtime.testnet_campaign_session import ADAPTATION_POLICY
from gridlab.runtime.testnet_symbol_decisions import build_testnet_grid_proposal
import test_testnet_epoch_coordinator as fixture
from test_testnet_epoch_coordinator import _facts, _time
from test_ticket167_testnet_symbol_decisions import _policy, _rules, _safety, _window
from test_ticket168_testnet_shared_admission import NOW


campaign = fixture.campaign


def _setup(campaign, enroll=True):
    make, source, owner, evidence, cancel, _, buy, store = campaign
    coordinator = make()
    journal = coordinator.journal
    runner = TestnetCampaignRunner(
        journal._path,
        campaign_id=owner.campaign_id,
        generation_id=owner.generation_id,
    )
    session = runner.session
    binding = store.account_store.load_grid_run(owner.campaign_id, owner.generation_id, "btc-b")
    rules = _rules("BTCUSDT", NOW)
    rules = replace(
        rules,
        evidence=replace(
            rules.evidence,
            minimum_price=ExactDecimal.parse("0.10", kind="price"),
        ),
    )
    btc = build_testnet_grid_proposal(
        profile=binding.profile,
        policy=_policy(),
        candles=_window("BTCUSDT", "fixture", NOW, 100),
        venue_rules=rules,
        bootstrap_evidence=BootstrapEvidence.incomplete(),
        allocation=store.allocation_projection(owner.campaign_id, owner.generation_id, "btc-b"),
        safety=_safety(AdaptationState.RANGE_NORMAL, NOW),
        run_id=binding.run_id,
        allocation_id=binding.canonical_allocation_id,
        decision_time=NOW,
    )

    def preview(proposal):
        return runner.preview_initial_orders(
            (btc, proposal), at=NOW, expires_at=_time(90)
        ).preview_set

    old = preview(source)
    authorization = authorize_campaign_preview_set(
        old,
        confirmed=True,
        confirmed_preview_set_digest=old.preview_set_digest,
        operator_id="fixture",
        confirmed_at=NOW,
        expires_at=_time(60),
    )
    session.start(authorization, at=NOW)
    if enroll:
        session.enroll_adaptation(old, authorization, at=NOW)
    coordinator.begin(source.epoch.epoch_id, evidence(0, active=True))
    cancel()
    facts = _facts(source, owner, 1)
    assessed = coordinator.reassess(facts, evidence(1))
    transition = evaluate_flat_transition(
        replace(facts, activation_committed=True), available_quote=Decimal(60)
    )
    epoch = transition.proposed_epoch
    assert epoch.epoch_id == assessed.successor_epoch_id
    cause = replace(source.cause, event_id=epoch.derivation_causation_id)
    decision = decide_initial_orders(
        OrderDecisionInput(
            schema_version="order-decision-input/v2",
            run_id=source.run_id,
            allocation_id=source.allocation_id,
            epoch=epoch,
            cause=cause,
            fee_policy_id=buy.fee_policy_id,
            initial_roles=("BUY",),
            safety_evaluation=facts.safety,
            transition_evaluation=transition,
            allocation=store.allocation_projection(owner.campaign_id, owner.generation_id, "eth-a"),
        )
    )
    assert decision.intents, decision
    successor = replace(source, epoch=epoch, cause=cause, decision=decision)
    new = preview(successor)
    with pytest.raises(ValueError):
        session.rotate(old, authorization, new, journal, proposal=successor, at=_time(1))
    coordinator.activate(assessed.evidence_id, evidence(2))
    return session, old, authorization, new, journal, successor


def test_atomic_successor_preserves_exact_deadline_and_other_grid(campaign):
    session, old, auth, new, journal, proposal = _setup(campaign)
    next_auth = session.rotate(old, auth, new, journal, proposal=proposal, at=_time(3))
    assert next_auth.confirmed_at == auth.confirmed_at and next_auth.operator_id == auth.operator_id
    assert next_auth.expires_at == auth.expires_at
    assert next_auth.grid_authorization("btc-b") == auth.grid_authorization("btc-b")
    assert next_auth.grid_authorization("eth-a").epoch_id == proposal.epoch.epoch_id
    assert next_auth.covers(new, confirmed_at=_time(4))
    session.require_current(next_auth, at=_time(4))
    with pytest.raises(ValueError):
        session.require_current(next_auth, at=auth.expires_at)
    with pytest.raises(ValueError):
        session.rotate(old, auth, new, journal, proposal=proposal, at=_time(4))
    with closing(sqlite3.connect(journal._path)) as db:
        assert db.execute(
            "SELECT policy,original_authorization FROM testnet_campaign_adaptation_consent"
        ).fetchone() == (
            ADAPTATION_POLICY,
            auth.authorization_id,
        )
        assert db.execute(
            "SELECT previous_authorization,successor_authorization FROM testnet_campaign_epoch_rotations"
        ).fetchall() == [
            (auth.authorization_id, next_auth.authorization_id),
        ]


def test_start_alone_never_enrolls_adaptation(campaign):
    session, old, auth, new, journal, proposal = _setup(campaign, enroll=False)
    with pytest.raises(ValueError, match="consent"):
        session.rotate(old, auth, new, journal, proposal=proposal, at=_time(3))
    session.require_current(auth, at=_time(3))


def test_rejections_do_not_consume_authority(campaign):
    session, old, auth, new, journal, proposal = _setup(campaign)
    make, *_, store = campaign
    with pytest.raises(ValueError):
        session.enroll_adaptation(old, auth, at=_time(3))
    for candidate, source, at, proposed in (
        (old, journal, 3, proposal),
        (replace(new, manifest_id="wrong"), journal, 3, proposal),
        (replace(new, grids=new.grids[1:]), journal, 3, proposal),
        (new, make().journal, 3, proposal),
        (new, journal, 1, proposal),
        (new, journal, 8, proposal),
        (new, journal, 60, proposal),
        (
            new,
            journal,
            3,
            replace(proposal, local_max_open_buy_notional=proposal.decision.intents[0].price),
        ),
    ):
        with pytest.raises(ValueError):
            session.rotate(old, auth, candidate, source, proposal=proposed, at=_time(at))
    store.request_stop(grid_id=None, requested_at=_time(3))
    with pytest.raises(ValueError, match="STOP"):
        session.rotate(old, auth, new, journal, proposal=proposal, at=_time(3))
    with closing(sqlite3.connect(journal._path)) as db:
        assert db.execute("SELECT COUNT(*) FROM testnet_campaign_epoch_rotations").fetchone() == (
            0,
        )


@pytest.mark.parametrize(
    "statement,reason",
    [
        ("UPDATE testnet_campaign_adaptation_consent SET policy='unknown'", "consent"),
        ("UPDATE testnet_admission_metadata SET decision_sequence=decision_sequence+1", "ledger"),
        (
            "UPDATE testnet_admission_allocations SET fingerprint='changed' WHERE grid_id='btc-b'",
            "ledger",
        ),
        ("INSERT INTO testnet_campaign_limits VALUES (1,'{}')", "policy"),
    ],
)
def test_durable_changes_invalidate_activation(campaign, statement, reason):
    session, old, auth, new, journal, proposal = _setup(campaign)
    with closing(sqlite3.connect(journal._path)) as db, db:
        db.execute(statement)
    with pytest.raises(ValueError, match=reason):
        session.rotate(old, auth, new, journal, proposal=proposal, at=_time(3))
    session.require_current(auth, at=_time(3))


def test_fully_rehashed_change_to_unrelated_grid_is_rejected(campaign):
    session, old, auth, new, journal, proposal = _setup(campaign)
    store = campaign[-1].account_store
    manifest = store.load_pinned_manifest(auth.campaign_id, auth.account_generation_id)
    changed = type(new).build(
        manifest=manifest,
        campaign_id=auth.campaign_id,
        account_scope_id=auth.account_scope_id,
        account_generation_id=auth.account_generation_id,
        bindings=tuple(
            store.load_grid_run(auth.campaign_id, auth.account_generation_id, item.grid_id)
            for item in new.grids
        ),
        previews_by_grid={
            "btc-b": replace(new.grid("btc-b").preview, expires_at=_time(88)),
            "eth-a": new.grid("eth-a").preview,
        },
    )
    with pytest.raises(ValueError, match="exactly one"):
        session.rotate(old, auth, changed, journal, proposal=proposal, at=_time(3))
    session.require_current(auth, at=_time(3))
