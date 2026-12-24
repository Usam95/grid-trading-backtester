from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from gridlab.accounting.allocation import (
    Account,
    ValuationObservation,
    current_grid_equity,
    fee_quote_valuation,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.epoch_transition import (
    EpochTransitionEvaluation,
    TransitionPermissions,
    TransitionPhase,
)
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.order_decisions import (
    DecisionCause,
    DecisionKind,
    OrderDecisionInput,
    decide_fill_reaction,
)
from gridlab.canonical.safety import AllowedCommandClass
from gridlab.runtime.testnet import (
    BinanceTestnetAdapter,
    BinanceTestnetCredential,
    TestnetAccountMarker as AccountMarker,
    TestnetGenerationLedger as GenerationLedger,
    managed_client_order_id,
)
from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore
from gridlab.runtime.testnet_bootstrap_policy import default_testnet_bootstrap_policy
from gridlab.runtime.testnet_campaign_dispatch import (
    DispatchState,
    TestnetGridDispatchRoute as GridDispatchRoute,
    authorize_campaign_preview_set,
)
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner as CampaignRunner
from gridlab.runtime.testnet_observation_store import SQLiteTestnetObservationStore
from gridlab.runtime.testnet_reconciliation import collect_rest_campaign_overlap
from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi
from gridlab.runtime.testnet_report_liveness import (
    capture_testnet_local_backup,
    verify_testnet_backup_for_restore,
)
from gridlab.runtime.testnet_shared_admission import (
    SQLiteTestnetAdmissionStore,
    testnet_command_for_fill_reaction as command_for_fill_reaction,
    testnet_command_for_proposal as command_for_proposal,
)
from gridlab.runtime.testnet_symbol_decisions import build_testnet_grid_proposal
from gridlab.runtime.testnet_transport import RecordedExchange, RecordedTestnetTransport
from gridlab.runtime.testnet_user_stream import TestnetUserDataFrame as PrivateFrame
from gridlab.runtime.testnet_user_stream import (
    TestnetUserStreamInterrupted as PrivateStreamInterrupted,
)
from test_ticket164_testnet_transport import (
    exact,
    execution_report,
    order_row,
    response,
    rest_trade,
)
from test_ticket167_testnet_symbol_decisions import _policy, _rules, _safety, _window
from test_ticket168_testnet_shared_admission import NOW, _manifest, _quote
from test_ticket169_testnet_funded_fee import _seed_eth_allocation_with_bnb


def _private_frame(event):
    message = {"event": event}
    return PrivateFrame(
        raw_payload=json.dumps(message),
        message=message,
        event=event,
        subscription_id=1,
        received_at=NOW,
    )


def _priced_window(symbol, reference: Decimal):
    window = _window(symbol, f"stream-{symbol}", NOW, 100)
    return replace(
        window,
        candles=tuple(
            replace(
                candle,
                open=exact(format(reference, "f"), "price"),
                close=exact(format(reference, "f"), "price"),
                high=exact(format(reference * Decimal("1.001"), "f"), "price"),
                low=exact(format(reference * Decimal("0.999"), "f"), "price"),
            )
            for candle in window.candles
        ),
    )


def _fill_reaction_input(proposal, allocation, execution):
    allowed = [AllowedCommandClass.INVENTORY_REDUCING, AllowedCommandClass.PLACEMENT]
    if execution.side == "SELL":
        allowed.append(AllowedCommandClass.REPLACEMENT)
    safety = replace(
        _safety(proposal.epoch.decision.state, NOW),
        allowed_command_classes=tuple(allowed),
    )
    transition = EpochTransitionEvaluation(
        schema_version="epoch-transition-evaluation/v1",
        decision_time=NOW,
        active_epoch_id=proposal.epoch.epoch_id,
        proposed_epoch_id=None,
        current_phase=TransitionPhase.ACTIVE,
        posture=safety.posture,
        decision=proposal.epoch.decision,
        gates=(),
        progress=(),
        permissions=TransitionPermissions(True, True, True, True, True),
        inventory_basis=InventoryBasis(
            basis_id=content_identity("ticket169-inventory-basis/v1", allocation.fingerprint),
            source="canonical-testnet-allocation",
            base_asset="ETH",
            quantity=exact(format(allocation.balance("ETH"), "f"), "base_quantity"),
            authoritative=True,
            reconciled_at=NOW,
        ),
        old_orders=(),
        late_fill_postings=(),
        refusal_reason=None,
        crash_safe=True,
        replacement_activation=None,
        proposed_epoch=None,
        restart_boundaries=(),
    )
    return OrderDecisionInput(
        schema_version="order-decision-input/v2",
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        epoch=proposal.epoch,
        allocation=allocation,
        cause=DecisionCause(
            schema_version="decision-cause/v1",
            kind=DecisionKind.FILL,
            event_id=execution.execution_identity,
            source_system="binance-testnet-private",
            source_stream=execution.source_channel,
            source_sequence=execution.trade_id,
            generation_id=execution.generation_id,
            fill_id=execution.execution_identity,
        ),
        fee_policy_id=proposal.decision.intents[0].fee_policy_id,
        initial_roles=("BUY",),
        transition_evaluation=transition,
        safety_evaluation=safety,
    )


def _cancel_exchange(client_id, venue_id):
    return RecordedExchange(
        "DELETE",
        "/api/v3/order",
        response=response(
            200,
            {
                "status": "CANCELED",
                "origClientOrderId": client_id,
                "orderId": venue_id,
            },
        ),
    )


@pytest.mark.parametrize(
    ("fund_bnb", "stop_partial", "deadline"),
    [
        (False, False, None),
        (True, False, None),
        (False, True, None),
        (False, False, "after_first_order"),
        (False, False, "after_claim"),
        (False, True, "adapt"),
    ],
    ids=[
        "base-and-quote-fees",
        "funded-bnb-fee",
        "grid-and-account-stop",
        "original-deadline",
        "deadline-after-claim",
        "adapt-partial",
    ],
)
def test_pinned_two_grid_preview_dispatch_private_fill_and_rest_overlap(
    tmp_path: Path,
    fund_bnb: bool,
    stop_partial: bool,
    deadline: str | None,
) -> None:
    path = tmp_path / "campaign.sqlite3"
    campaign_id = "recorded-settlement"
    stamp = int(NOW.value.timestamp() * 1000)
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="fixture",
    )
    generation = GenerationLedger(credential).establish(
        AccountMarker(
            schema_version="testnet-account-marker/v1",
            account_type="SPOT",
            update_time_ms=stamp,
            known_order_ids=(),
            balances_digest="fixture-balances",
        ),
        at=NOW,
    )
    generation_id = generation.generation_id
    template = _manifest(shared_cap="40.00")
    manifest = replace(
        template,
        unallocated_quote=_quote("30"),
        grids=tuple(
            replace(
                profile,
                allocated_quote=_quote("60"),
                principal_quote=_quote("15"),
                level_count_including_bounds=2,
            )
            for profile in template.grids
        ),
    )
    account_store = SQLiteTestnetAccountStore(path)
    account_store.pin_campaign(campaign_id, generation_id, manifest)
    store = SQLiteTestnetAdmissionStore(path)
    store.initialize_campaign(campaign_id, generation_id, initialized_at=NOW)
    if fund_bnb:
        _seed_eth_allocation_with_bnb(
            store,
            manifest,
            campaign_id=campaign_id,
            generation_id=generation_id,
        )
    initial_eth = store.allocation_projection(campaign_id, generation_id, "eth-a")
    runner = CampaignRunner(
        path, campaign_id=campaign_id, generation_id=generation_id, clock=lambda: NOW
    )
    proposals = {}
    for profile in manifest.grids:
        binding = account_store.load_grid_run(campaign_id, generation_id, profile.grid_id)
        rules = _rules(profile.symbol, NOW)
        policy = default_testnet_bootstrap_policy(("0.0322580645", "0.035", "0.04", "0.01"))
        reference = Decimal("1550")
        if profile.symbol == "BTCUSDT":
            rules = replace(
                rules,
                evidence=replace(rules.evidence, minimum_price=exact("0.10", "price")),
            )
            policy = _policy()
            reference = Decimal("51282.0512821")
        proposals[profile.symbol] = build_testnet_grid_proposal(
            profile=profile,
            policy=policy,
            candles=_priced_window(profile.symbol, reference),
            venue_rules=rules,
            bootstrap_evidence=BootstrapEvidence(
                schema_version="bootstrap-evidence/v1",
                complete=True,
                net_base_confirmed=exact("0", "base_quantity"),
                evidence_id=f"bootstrap-{profile.grid_id}",
            ),
            allocation=store.allocation_projection(campaign_id, generation_id, profile.grid_id),
            safety=_safety(AdaptationState.RANGE_NORMAL, NOW),
            run_id=binding.run_id,
            allocation_id=binding.canonical_allocation_id,
            decision_time=NOW,
        )
    expiry = DomainTime(NOW.value + timedelta(minutes=1))
    plan = runner.preview_initial_orders(proposals.values(), at=NOW, expires_at=expiry)
    authorization = authorize_campaign_preview_set(
        plan.preview_set,
        confirmed=True,
        confirmed_preview_set_digest=plan.preview_set.preview_set_digest,
        operator_id="fixture-operator",
        confirmed_at=NOW,
        expires_at=expiry,
    )
    commands = {
        symbol: command_for_proposal(proposal, proposal.decision.intents[0])
        for symbol, proposal in proposals.items()
    }
    assert commands["ETHUSDT"].price.decimal == 1500
    assert commands["ETHUSDT"].quantity.decimal == Decimal("0.010")
    assert commands["BTCUSDT"].price.decimal == 50000
    assert commands["BTCUSDT"].quantity.decimal == Decimal("0.0003")
    client_ids = {symbol: managed_client_order_id(command) for symbol, command in commands.items()}
    # Native IDs are symbol-local, including when both orders use the same value.
    venue_id = 123
    order_responses = [
        RecordedExchange(
            "POST",
            "/api/v3/order",
            response=response(
                200,
                {
                    "status": "NEW",
                    "symbol": proposal.symbol,
                    "clientOrderId": client_ids[proposal.symbol],
                    "orderId": venue_id,
                },
            ),
        )
        for proposal in plan.proposals
    ]
    if stop_partial:
        order_responses.extend(
            _cancel_exchange(client_ids[symbol], venue_id) for symbol in ("ETHUSDT", "BTCUSDT")
        )
    transport = RecordedTestnetTransport(order_responses)
    routes = [
        GridDispatchRoute(
            grid_id=proposal.grid_id,
            symbol=proposal.symbol,
            run_id=proposal.run_id,
            allocation_id=proposal.allocation_id,
            effective_profile_id=proposal.effective_profile_id,
            venue_rules=proposal.epoch.venue_rules,
            generation=generation,
            configuration_id=proposal.strategy_configuration.configuration_id,
            risk_limits_identity=proposal.strategy_configuration.risk_profile_id,
            adapter=BinanceTestnetAdapter(
                transport=transport,
                credential=credential,
                symbol=proposal.symbol,
                rules=proposal.epoch.venue_rules,
                generation=generation,
                authorization=authorization.grid_authorization(proposal.grid_id),
            ),
        )
        for proposal in plan.proposals
    ]
    bad_route = replace(routes[0], risk_limits_identity=routes[1].risk_limits_identity)
    with pytest.raises(ValueError, match="dispatch route differs"):
        runner.dispatch_initial_orders(plan, authorization, [bad_route, routes[1]], at=NOW)
    assert store.pending_commands() == ()
    assert transport.calls == []

    if deadline == "after_first_order":
        deadline_runner = CampaignRunner(
            path,
            campaign_id=campaign_id,
            generation_id=generation_id,
            clock=lambda: expiry if transport.calls else NOW,
        )
        with pytest.raises(ValueError, match="deadline"):
            deadline_runner.dispatch_initial_orders(plan, authorization, routes, at=NOW)
        assert len(transport.calls) == 1
        assert runner.settlement.order_owner(commands[plan.proposals[1].symbol].command_id) is None
        return
    if deadline == "after_claim":
        first = plan.proposals[0]
        command = commands[first.symbol]
        deadline_runner = CampaignRunner(
            path,
            campaign_id=campaign_id,
            generation_id=generation_id,
            clock=lambda: expiry if runner.dispatch_journal.fact(command.command_id) else NOW,
        )
        placements = deadline_runner.dispatch_initial_orders(plan, authorization, routes, at=NOW)
        assert len(placements) == 1
        assert placements[0].dispatch.state is DispatchState.REJECTED
        assert transport.calls == []
        assert (
            store.allocation_projection(campaign_id, generation_id, first.grid_id).balance(
                "USDT",
                Account.RESERVED,
            )
            == 15
        )
        assert deadline_runner.stop(grid_id=None, routes=routes, at=expiry) == ()
        final = store.allocation_projection(campaign_id, generation_id, first.grid_id)
        assert final.balance("USDT", Account.RESERVED) == 0
        assert final.balance("USDT", Account.AVAILABLE) == 60
        assert transport.calls == []
        return

    placements = runner.dispatch_initial_orders(plan, authorization, routes, at=NOW)
    assert len(placements) == 2
    assert all(item.dispatch.state is DispatchState.ACKNOWLEDGED for item in placements)
    assert len(set(client_ids.values())) == 2
    assert [parse_qs(query)["symbol"][0] for _, _, query in transport.calls] == [
        proposal.symbol for proposal in plan.proposals
    ]

    before_btc = store.allocation_projection(campaign_id, generation_id, "btc-b")
    before_eth = store.allocation_projection(campaign_id, generation_id, "eth-a")
    for allocation in (before_btc, before_eth):
        assert allocation.balance("USDT", Account.AVAILABLE) == 45
        assert allocation.balance("USDT", Account.RESERVED) == 15
    fee_asset, partial_fee, net_partial = (
        ("BNB", "0.001", "0.004") if fund_bnb else ("ETH", "0.000004", "0.003996")
    )
    eth_trade = execution_report(
        s="ETHUSDT",
        c=client_ids["ETHUSDT"],
        i=venue_id,
        t=42,
        E=stamp,
        T=stamp,
        q=str(commands["ETHUSDT"].quantity.decimal),
        p=str(commands["ETHUSDT"].price.decimal),
        l="0.004",
        z="0.004",
        L="1500",
        n=partial_fee,
        N=fee_asset,
        Z="6",
        Y="6",
    )
    [(observation, settled)] = runner.ingest_private_frames([_private_frame(eth_trade)])
    assert settled.status == "APPLIED"
    assert observation.execution.last_quote_quantity.decimal == Decimal("6")
    eth = store.allocation_projection(campaign_id, generation_id, "eth-a")
    btc = store.allocation_projection(campaign_id, generation_id, "btc-b")
    assert eth.balance("ETH", Account.INVENTORY) == Decimal(net_partial)
    assert eth.balance("USDT", Account.AVAILABLE) == 45
    assert eth.balance("USDT", Account.RESERVED) == 9
    assert btc == before_btc

    order_rows = {
        symbol: order_row(
            symbol=symbol,
            clientOrderId=client_ids[symbol],
            orderId=venue_id,
            updateTime=stamp,
            origQty=str(command.quantity.decimal),
            **(
                {"status": "PARTIALLY_FILLED", "executedQty": "0.004", "cummulativeQuoteQty": "6"}
                if symbol == "ETHUSDT"
                else {}
            ),
        )
        for symbol, command in commands.items()
    }
    eth_rest_trade = rest_trade(
        symbol="ETHUSDT",
        orderId=venue_id,
        time=stamp,
        price="1500",
        qty="0.004",
        quoteQty="6",
        commission=partial_fee,
        commissionAsset=fee_asset,
    )
    locked_quote = (
        commands["BTCUSDT"].quantity.decimal * commands["BTCUSDT"].price.decimal
        + (commands["ETHUSDT"].quantity.decimal - Decimal("0.004"))
        * commands["ETHUSDT"].price.decimal
    )
    balances = [
        {"asset": "ETH", "free": net_partial, "locked": "0"},
        {"asset": "USDT", "free": str(144 - locked_quote), "locked": str(locked_quote)},
    ]
    if fund_bnb:
        balances.append({"asset": "BNB", "free": "0.019", "locked": "0"})
    rest_transport = RecordedTestnetTransport(
        [
            RecordedExchange(
                "GET", "/api/v3/openOrders", response=response(200, [order_rows["BTCUSDT"]])
            ),
            RecordedExchange("GET", "/api/v3/myTrades", response=response(200, [])),
            RecordedExchange(
                "GET", "/api/v3/openOrders", response=response(200, [order_rows["ETHUSDT"]])
            ),
            RecordedExchange("GET", "/api/v3/myTrades", response=response(200, [eth_rest_trade])),
            RecordedExchange(
                "GET",
                "/api/v3/account",
                response=response(
                    200,
                    {
                        "updateTime": stamp,
                        "balances": balances,
                    },
                ),
            ),
        ]
    )
    api = BinanceSpotTestnetRestApi(rest_transport, credential, clock=lambda: NOW)
    overlap = collect_rest_campaign_overlap(
        api,
        symbol_cursors={"BTCUSDT": None, "ETHUSDT": 42},
        account_scope_id=runner.account_scope_id,
        generation_id=generation_id,
    )
    with pytest.raises(ValueError, match="complete pinned symbol set"):
        runner.reconcile_overlap(replace(overlap, symbols=overlap.symbols[1:]), cutoff=NOW)
    with pytest.raises(ValueError, match="after its local cutoff"):
        runner.reconcile_overlap(overlap, cutoff=DomainTime(NOW.value - timedelta(seconds=1)))

    result = runner.reconcile_overlap(overlap, cutoff=NOW)
    assert [receipt.status for receipt in result.receipts] == ["DUPLICATE"]
    assert result.checkpoint.ready_for_admission
    from unittest.mock import patch

    repeated = replace(
        overlap,
        symbols=tuple(replace(item, executions=item.executions * 40) for item in overlap.symbols),
    )
    with patch.object(
        runner.settlement, "execution_batch", wraps=runner.settlement.execution_batch
    ) as batch:
        replay = runner.reconcile_overlap(repeated, cutoff=NOW)
    assert [receipt.status for receipt in replay.receipts] == ["DUPLICATE"] * 40
    assert replay.checkpoint.grid_balances == result.checkpoint.grid_balances
    assert batch.call_count == 1
    assert dict(result.checkpoint.canonical_account_balances)["USDT"].decimal == 144
    assert store.allocation_projection(campaign_id, generation_id, "eth-a") == eth
    assert store.allocation_projection(campaign_id, generation_id, "btc-b") == btc

    if stop_partial:
        standby = CampaignRunner(
            path, campaign_id=campaign_id, generation_id=generation_id, clock=lambda: NOW
        )
        with pytest.raises(ValueError, match="reopened campaign is frozen"):
            standby.dispatch_initial_orders(plan, authorization, routes, at=NOW)
        with pytest.raises(ValueError, match="explicit confirmation"):
            standby.resume(
                authorization,
                result,
                confirmed_checkpoint_id="different-checkpoint",
                operator_id=authorization.operator_id,
                at=NOW,
            )
        standby.resume(
            authorization,
            result,
            confirmed_checkpoint_id=result.checkpoint.checkpoint_id,
            operator_id=authorization.operator_id,
            at=NOW,
        )
        with pytest.raises(ValueError, match="reopened campaign is frozen"):
            runner.dispatch_initial_orders(plan, authorization, routes, at=NOW)
        runner = standby
        receipts_by_symbol = {
            proposal.symbol: item.admission
            for proposal, item in zip(plan.proposals, placements, strict=True)
        }
        eth_command = receipts_by_symbol["ETHUSDT"].command.command_id
        btc_command = receipts_by_symbol["BTCUSDT"].command.command_id
        if deadline == "adapt":
            from gridlab.runtime.testnet_epoch_coordinator import (
                EpochEvidence,
                TestnetEpochCoordinator,
            )
            from gridlab.runtime.testnet_epoch_journal import SQLiteEpochJournal

            owner = runner.settlement.order_owner(eth_command)
            journal = SQLiteEpochJournal(
                path, campaign_id=campaign_id, grid_id="eth-a", run_id=owner.run_id
            )
            coordinator = TestnetEpochCoordinator(
                journal, source_revision="a" * 40, maximum_age=timedelta(seconds=5)
            )
            at = DomainTime(NOW.value + timedelta(seconds=1))
            evidence = EpochEvidence(
                replace(overlap.account_state, received_time=at),
                tuple(
                    replace(o, received_time=at)
                    for item in overlap.symbols
                    for o in item.open_orders
                ),
                at,
                True,
            )
            intent = coordinator.begin(owner.epoch_id, evidence)
            assert intent.buy_ids == (owner.managed_order_id,)
            assert not intent.sell_ids and intent.plan["unbound_pairs"]
            with journal._transaction() as db:
                store.require_placement_open(
                    db, "btc-b", epoch_id=runner.settlement.order_owner(btc_command).epoch_id
                )
                with pytest.raises(ValueError, match="epoch"):
                    store.require_placement_open(db, "eth-a", epoch_id=owner.epoch_id)
            with pytest.raises(ValueError):
                runner.cancel_obsolete_buys(journal, authorization, [bad_route], at=at)
            with pytest.raises(ValueError):
                runner.cancel_obsolete_buys(journal, authorization, routes, at=expiry)
            with (
                patch.object(runner, "_clock", return_value=expiry),
                pytest.raises(ValueError, match="deadline"),
            ):
                runner.cancel_obsolete_buys(journal, authorization, routes, at=at)
            [cancel] = runner.cancel_obsolete_buys(journal, authorization, routes, at=at)
            assert runner.cancel_obsolete_buys(journal, authorization, routes, at=at) == ()
            assert store.stop_for_grid("eth-a") is None
        else:
            [cancel] = runner.stop(grid_id="eth-a", routes=routes, at=NOW)
        assert cancel.placement_command_id == eth_command and cancel.state == "ACKNOWLEDGED"
        assert parse_qs(transport.calls[-1][2])["origClientOrderId"] == [client_ids["ETHUSDT"]]
        if deadline != "adapt":
            assert runner.stop(grid_id="eth-a", routes=routes, at=NOW) == ()

        def cancellation_api(symbol, executions):
            return BinanceSpotTestnetRestApi(
                RecordedTestnetTransport(
                    [
                        RecordedExchange(
                            "GET",
                            "/api/v3/order",
                            response=response(
                                200,
                                {
                                    **order_rows[symbol],
                                    "status": "CANCELED",
                                    **(
                                        {"clientOrderId": "cancel-replacement"}
                                        if deadline == "adapt" and symbol == "ETHUSDT"
                                        else {}
                                    ),
                                },
                            ),
                        ),
                        RecordedExchange(
                            "GET", "/api/v3/myTrades", response=response(200, executions)
                        ),
                    ]
                ),
                credential,
                clock=lambda: NOW,
            )

        reconcile = (
            runner.cancellations.reconcile_retiring_buy
            if deadline == "adapt"
            else runner.cancellations.reconcile_stop
        )
        settled_eth = reconcile(
            eth_command,
            {"ETHUSDT": cancellation_api("ETHUSDT", [eth_rest_trade])},
            at=at if deadline == "adapt" else NOW,
        )
        assert settled_eth.status == "RECONCILED"
        eth = store.allocation_projection(campaign_id, generation_id, "eth-a")
        assert eth.balance("USDT", Account.AVAILABLE) == 54
        assert eth.balance("USDT", Account.RESERVED) == 0
        assert eth.balance("ETH") == Decimal("0.003996")
        assert store.allocation_projection(campaign_id, generation_id, "btc-b") == btc
        assert (
            reconcile(
                eth_command,
                {"ETHUSDT": cancellation_api("ETHUSDT", [eth_rest_trade])},
                at=NOW,
            ).status
            == "ALREADY_RECONCILED"
        )
        [cancel] = runner.stop(grid_id=None, routes=routes, at=NOW)
        assert cancel.placement_command_id == btc_command and cancel.state == "ACKNOWLEDGED"
        assert parse_qs(transport.calls[-1][2])["origClientOrderId"] == [client_ids["BTCUSDT"]]
        assert (
            runner.cancellations.reconcile_stop(
                btc_command,
                {"BTCUSDT": cancellation_api("BTCUSDT", [])},
                at=NOW,
            ).status
            == "RECONCILED"
        )
        assert runner.stop(grid_id=None, routes=routes, at=NOW) == ()
        final_btc = store.allocation_projection(campaign_id, generation_id, "btc-b")
        assert final_btc.balance("USDT", Account.AVAILABLE) == 60
        assert final_btc.balance("USDT", Account.RESERVED) == 0
        assert (
            eth.balance("USDT", Account.AVAILABLE)
            + final_btc.balance("USDT", Account.AVAILABLE)
            + manifest.unallocated_quote.decimal
            == 144
        )
        assert len(transport.calls) == 4
        closing_balances = [
            {"asset": "ETH", "free": "0.003996", "locked": "0"},
            {"asset": "USDT", "free": "144", "locked": "0"},
        ]
        closing_at = DomainTime(NOW.value + timedelta(seconds=1))
        closing_api = BinanceSpotTestnetRestApi(
            RecordedTestnetTransport(
                [
                    RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
                    RecordedExchange("GET", "/api/v3/myTrades", response=response(200, [])),
                    RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
                    RecordedExchange(
                        "GET", "/api/v3/myTrades", response=response(200, [eth_rest_trade])
                    ),
                    RecordedExchange(
                        "GET",
                        "/api/v3/account",
                        response=response(
                            200,
                            {
                                "updateTime": stamp + 1000,
                                "balances": closing_balances,
                            },
                        ),
                    ),
                ]
            ),
            credential,
            clock=lambda: closing_at,
        )
        closing_overlap = collect_rest_campaign_overlap(
            closing_api,
            symbol_cursors={"BTCUSDT": None, "ETHUSDT": 42},
            account_scope_id=runner.account_scope_id,
            generation_id=generation_id,
        )
        closed = runner.reconcile_overlap(closing_overlap, cutoff=closing_at)
        assert not closed.checkpoint.unexplained_native_differences
        if deadline is None:
            import json
            from gridlab.runtime.campaign_capture import seal_testnet_journal
            from gridlab.runtime.hourly_capture import verified_lines
            from gridlab.runtime.paired_replay_codec import decode_payload
            from gridlab.runtime.testnet_campaign_settlement import _decode_execution

            capture = tmp_path / "terminal-capture"
            capture.mkdir()
            seal_testnet_journal(path, capture, campaign_id, generation_id)
            report = json.loads((capture / "terminal.json").read_text())
            assert report["watermark"]["complete"], report["watermark"]["issues"]
            rows = [json.loads(line) for line in verified_lines(capture / "settlements")]
            assert report["rows"] == len(rows) == 1
            event = decode_payload(rows[0]["kind"], rows[0]["payload"])
            assert _decode_execution(event) == observation.execution
            assert "fixture-secret" not in json.dumps(rows)
            from gridlab.runtime.replay_outcomes import export_outcomes, verify_outcomes

            outcomes = capture / "outcomes-settlements.json"
            args = {"origin": "testnet", "watermark": report["watermark"]}
            export_outcomes(path, outcomes, **args)
            result = verify_outcomes(outcomes, **args)
            assert result["counts"]["fills"] == 1
            assert result["counts"]["orders"] >= 1
            assert "terminal_financial_ledger_missing" in result["issues"]
        persisted = SQLiteTestnetObservationStore(
            path,
            account_scope_id=runner.account_scope_id,
            generation_id=generation_id,
        )
        for receipt_id, evidence in (
            ("before-stop", overlap.account_evidence),
            ("after-stop", closing_overlap.account_evidence),
        ):
            persisted.append_balance_snapshot(
                receipt_id=receipt_id,
                received_at=evidence.received_at.identity_payload(),
                balance_body={"balances": evidence.body["balances"]},
                metadata={"source_channel": "signed-rest-fixture"},
            )
        assert persisted.stats().distinct_balance_body_count == 2
        backup = capture_testnet_local_backup(
            path,
            tmp_path / "backup",
            captured_at=closing_at,
            compression="gzip",
        )
        restored_path = tmp_path / "restored.sqlite3"
        verify_testnet_backup_for_restore(
            backup.manifest_path,
            expected_account_scope_id=runner.account_scope_id,
            expected_campaign_id=campaign_id,
            expected_generation_id=generation_id,
            expected_manifest_id=manifest.manifest_id,
            restore_to=restored_path,
        )
        replayed = SQLiteTestnetObservationStore(
            restored_path,
            account_scope_id=runner.account_scope_id,
            generation_id=generation_id,
        )
        assert [
            receipt.balance_body["balances"] for receipt in replayed.iter_balance_snapshots()
        ] == [
            balances,
            closing_balances,
        ]
        restored_admission = SQLiteTestnetAdmissionStore(restored_path)
        assert restored_admission.stop_for_grid("eth-a") == store.stop_for_grid("eth-a")
        assert restored_admission.allocation_projection(campaign_id, generation_id, "eth-a") == eth
        assert (
            restored_admission.allocation_projection(campaign_id, generation_id, "btc-b")
            == final_btc
        )

        def disconnected():
            yield _private_frame(eth_trade)
            raise PrivateStreamInterrupted("fixture stream gap")

        with pytest.raises(PrivateStreamInterrupted):
            list(runner.ingest_private_frames(disconnected()))
        assert runner.settlement.requires_reconciliation()
        return

    # Complete the split BUY, then authorize its backed paired rung sell.
    buy = commands["ETHUSDT"]
    remaining = buy.quantity.decimal - Decimal("0.004")
    remaining_cost = remaining * buy.price.decimal
    terminal_buy = {
        **eth_trade,
        "x": "TRADE",
        "X": "FILLED",
        "t": 43,
        "I": 8002,
        "l": str(remaining),
        "z": str(buy.quantity.decimal),
        "L": str(buy.price.decimal),
        "Y": str(remaining_cost),
        "Z": str(6 + remaining_cost),
        "n": "0" if fund_bnb else "0.000006",
        "N": None if fund_bnb else "ETH",
    }
    [(observation, settled)] = runner.ingest_private_frames([_private_frame(terminal_buy)])
    assert settled.status == "APPLIED"
    proposal = proposals["ETHUSDT"]
    eth_funded = store.allocation_projection(campaign_id, generation_id, "eth-a")
    request = _fill_reaction_input(proposal, eth_funded, observation.execution)
    reaction = decide_fill_reaction(request)
    assert reaction.refusal_reason is None and len(reaction.intents) == 1, reaction
    paired = command_for_fill_reaction(
        reaction.intents[0],
        decision_id=reaction.decision_id,
        source_execution_identity=observation.execution.execution_identity,
    )
    paired_client_id = managed_client_order_id(paired)
    paired_transport = RecordedTestnetTransport(
        [
            RecordedExchange(
                "POST",
                "/api/v3/order",
                response=response(
                    200,
                    {
                        "status": "NEW",
                        "symbol": "ETHUSDT",
                        "clientOrderId": paired_client_id,
                        "orderId": 124,
                    },
                ),
            ),
        ]
    )
    paired_adapter = BinanceTestnetAdapter(
        transport=paired_transport,
        credential=credential,
        symbol="ETHUSDT",
        rules=proposal.epoch.venue_rules,
        generation=generation,
        authorization=authorization.grid_authorization("eth-a"),
    )
    paired_routes = [
        replace(route, adapter=paired_adapter) if route.grid_id == "eth-a" else route
        for route in routes
    ]
    placement = runner.dispatch_paired_sell(
        plan,
        authorization,
        paired_routes,
        grid_id="eth-a",
        decision_input=request,
        source_execution=observation.execution,
        at=NOW,
        refreshed_venue_rules=replace(
            proposal.epoch.venue_rules,
            observed_at=NOW,
            source=EventSource("binance-testnet", "exchangeInfo:ETHUSDT"),
        ),
    )
    assert placement.dispatch.state is DispatchState.ACKNOWLEDGED
    assert parse_qs(paired_transport.calls[0][2])["side"] == ["SELL"]
    assert paired.quantity.decimal == eth_funded.balance("ETH")
    gross_proceeds = paired.quantity.decimal * paired.price.decimal
    quote_fee = Decimal(0) if fund_bnb else gross_proceeds / 1000
    assert paired.price.decimal == 1600
    assert gross_proceeds == Decimal("16" if fund_bnb else "15.984")
    terminal_sell = execution_report(
        E=stamp,
        T=stamp,
        s="ETHUSDT",
        c=paired_client_id,
        S="SELL",
        X="FILLED",
        i=124,
        t=44,
        I=8003,
        q=str(paired.quantity.decimal),
        p=str(paired.price.decimal),
        l=str(paired.quantity.decimal),
        z=str(paired.quantity.decimal),
        L=str(paired.price.decimal),
        n=str(quote_fee),
        N=None if fund_bnb else "USDT",
        Z=str(gross_proceeds),
        Y=str(gross_proceeds),
    )
    balance_delta = {"e": "balanceUpdate", "E": stamp, "a": "USDT", "d": "1"}
    [(sell_observation, sell_receipt)] = runner.ingest_private_frames(
        [_private_frame(terminal_sell)]
    )
    assert sell_receipt.status == "APPLIED"

    def continue_cycle(source_observation, order_id: int, trade_id: int):
        allocation = store.allocation_projection(campaign_id, generation_id, "eth-a")
        request = _fill_reaction_input(
            proposals["ETHUSDT"],
            allocation,
            source_observation.execution,
        )
        decision = decide_fill_reaction(request)
        assert decision.refusal_reason is None and len(decision.intents) == 1, decision
        exact = decision.intents[0]
        command = command_for_fill_reaction(
            exact,
            decision_id=decision.decision_id,
            source_execution_identity=source_observation.execution.execution_identity,
        )
        client_id = managed_client_order_id(command)
        transport = RecordedTestnetTransport(
            [
                RecordedExchange(
                    "POST",
                    "/api/v3/order",
                    response=response(
                        200,
                        {
                            "status": "NEW",
                            "symbol": "ETHUSDT",
                            "clientOrderId": client_id,
                            "orderId": order_id,
                        },
                    ),
                )
            ]
        )
        adapter = BinanceTestnetAdapter(
            transport=transport,
            credential=credential,
            symbol="ETHUSDT",
            rules=proposals["ETHUSDT"].epoch.venue_rules,
            generation=generation,
            authorization=authorization.grid_authorization("eth-a"),
        )
        current_routes = [
            replace(route, adapter=adapter) if route.grid_id == "eth-a" else route
            for route in routes
        ]
        placement = runner.dispatch_fill_reaction(
            plan,
            authorization,
            current_routes,
            grid_id="eth-a",
            decision_input=request,
            source_execution=source_observation.execution,
            at=NOW,
        )
        assert placement.admission is not None and placement.admission.admitted
        assert placement.dispatch.state is DispatchState.ACKNOWLEDGED
        quantity = command.quantity.decimal
        price = command.price.decimal
        gross = quantity * price
        if command.side == "BUY" and fund_bnb:
            commission, commission_asset = "0.001", "BNB"
        elif command.side == "BUY":
            commission, commission_asset = str(quantity / Decimal("1000")), "ETH"
        elif fund_bnb:
            commission, commission_asset = "0", "BNB"
        else:
            commission, commission_asset = str(gross / Decimal("1000")), "USDT"
        event = execution_report(
            E=stamp,
            T=stamp,
            s="ETHUSDT",
            c=client_id,
            S=command.side,
            X="FILLED",
            i=order_id,
            t=trade_id,
            I=8100 + trade_id,
            q=str(quantity),
            p=str(price),
            l=str(quantity),
            z=str(quantity),
            L=str(price),
            n=commission,
            N=commission_asset,
            Z=str(gross),
            Y=str(gross),
        )
        [(observation, receipt)] = runner.ingest_private_frames([_private_frame(event)])
        assert receipt.status == "APPLIED"
        [(duplicate_observation, duplicate_receipt)] = runner.ingest_private_frames(
            [_private_frame(event)],
        )
        assert duplicate_receipt.status == "DUPLICATE"
        assert (
            duplicate_observation.execution.execution_identity
            == observation.execution.execution_identity
        )
        return command, observation, transport

    replacement, replacement_observation, replacement_transport = continue_cycle(
        sell_observation,
        125,
        45,
    )
    assert replacement.side == "BUY"
    assert parse_qs(replacement_transport.calls[0][2])["side"] == ["BUY"]
    paired_again, paired_again_observation, _ = continue_cycle(
        replacement_observation,
        126,
        46,
    )
    assert paired_again.side == "SELL"
    # A second committed sell fill produces the next BUY consequence; keep
    # that consequence unfilled so this accounting checkpoint has no open lot.
    paired_again_request = _fill_reaction_input(
        proposals["ETHUSDT"],
        store.allocation_projection(campaign_id, generation_id, "eth-a"),
        paired_again_observation.execution,
    )
    next_decision = decide_fill_reaction(paired_again_request)
    assert next_decision.refusal_reason is None
    assert len(next_decision.intents) == 1 and next_decision.intents[0].role == "replacement_buy"

    results = list(
        runner.ingest_private_frames(
            [
                _private_frame(balance_delta),
                _private_frame(terminal_sell),
            ]
        )
    )
    assert results[0][0].reconciliation_required and results[0][1] is None
    assert results[1][1].status == "DUPLICATE"
    reopened = CampaignRunner(
        path, campaign_id=campaign_id, generation_id=generation_id, clock=lambda: NOW
    )
    with pytest.raises(ValueError, match="unresolved account evidence"):
        reopened.dispatch_initial_orders(plan, authorization, routes, at=NOW)
    assert len(transport.calls) == 2
    final_eth = store.allocation_projection(campaign_id, generation_id, "eth-a")
    assert final_eth.balance("ETH") == 0
    assert final_eth.balance("USDT") == Decimal("62" if fund_bnb else "61.936032")
    assert len(final_eth.completed_cycles) == 2
    assert store.allocation_projection(campaign_id, generation_id, "btc-b") == btc
    if fund_bnb:
        mark = ValuationObservation.create("BNB", "USDT", "300", "300")
        start = current_grid_equity(initial_eth, quote_asset="USDT", observations=(mark,))
        end = current_grid_equity(final_eth, quote_asset="USDT", observations=(mark,))
        assert start.amount == Decimal("66")
        assert end.amount == Decimal("67.40")
        assert end.amount - start.amount == Decimal("1.40")
        assert final_eth.balance("BNB") == Decimal("0.018")
        fee_value = fee_quote_valuation(final_eth, quote_asset="USDT", observations=(mark,))["BNB"]
        missing_fee = fee_quote_valuation(final_eth, quote_asset="USDT", observations=())["BNB"]
        assert fee_value.native_amount == missing_fee.native_amount == Decimal("0.002")
        assert fee_value.amount == Decimal("0.60")
        assert missing_fee.amount is None
        missing_mark = current_grid_equity(final_eth, quote_asset="USDT", observations=())
        assert missing_mark.amount is None and missing_mark.unavailable_assets == ("BNB",)
