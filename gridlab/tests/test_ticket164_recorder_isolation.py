"""Recorder failure between durable claim and wire dispatch fences the campaign."""

import socket
import sqlite3
from contextlib import closing
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import gridlab.runtime.testnet_campaign_application as campaign_application
from gridlab.runtime.paper import PaperSimulationEngine
from gridlab.runtime.testnet_campaign_application import CampaignApplication, _record_capture
from gridlab.runtime.testnet_campaign_dispatch import DispatchAlreadyAttempted, DispatchState
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner as CampaignRunner
from test_ticket169_testnet_campaign_runner import (
    test_pinned_two_grid_preview_dispatch_private_fill_and_rest_overlap as recorded_campaign,
)


def test_capture_failure_after_claim_cannot_send_or_renew(tmp_path, monkeypatch):
    def deny_network(*args, **kwargs):
        raise AssertionError("recorded test must not use a network")

    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_network)
    app = CampaignApplication.__new__(CampaignApplication)
    app.campaign_capture = SimpleNamespace(failed=Event())
    app.runner = SimpleNamespace(admission=SimpleNamespace(request_stop=Mock()))
    app.io = SimpleNamespace(clock=lambda: now[0])
    app.poll_market = Mock()
    app.status = {"state": "ACTIVE"}
    app.shared_ready = lambda at: True
    app.last_account = object()
    app.private_geometry = False
    app.authorized_fee_policy = "fixture"
    app.active_market = lambda grid, at: SimpleNamespace(best_bid_offer=object())
    monkeypatch.setattr(campaign_application, "_verified_fee_policy", lambda *a, **k: "fixture")
    monkeypatch.setattr(campaign_application, "_market_ready", lambda market: True)
    monkeypatch.setattr(campaign_application, "_maker_would_cross", lambda *a: False)
    original = CampaignRunner.dispatch_initial_orders
    now = []

    class Checked(Exception):
        pass

    def dispatch_with_fault(runner, plan, authorization, routes, *, at, **kwargs):
        now.append(at)
        calls = []

        def guarded(grid_id, command, observed_at):
            calls.append(command.command_id)
            if len(calls) == 2:
                # The durable claim exists, but no request has reached the transport.
                fact = runner.dispatch_journal.fact(command.command_id)
                assert fact.state is DispatchState.IN_FLIGHT
                _record_capture(app, Mock(side_effect=OSError("recorder backpressure")))
                with pytest.raises((TypeError, AttributeError, ValueError)):
                    PaperSimulationEngine.restore(None)
            app.placement_guard(grid_id, command, observed_at)

        runner._placement_guard = guarded
        placements = original(runner, plan, authorization, routes, at=at, **kwargs)
        assert len(placements) == 1
        assert placements[0].dispatch.state is DispatchState.REJECTED
        command_id = calls[0]
        assert calls == [command_id, command_id]
        assert all(route.adapter.dispatch_count == 0 for route in routes)
        fact = runner.dispatch_journal.fact(command_id)
        assert fact.state is DispatchState.REJECTED
        app.runner.admission.request_stop.assert_called()
        app.campaign_capture.failed.clear()
        assert app._capture_fault
        def durable_state():
            with closing(sqlite3.connect(runner._path)) as db:
                return (
                    tuple(db.execute(
                        "SELECT command_id, status FROM testnet_admission_outbox ORDER BY command_id"
                    )),
                    tuple(db.execute(
                        "SELECT command_id, state FROM testnet_campaign_dispatch_facts ORDER BY command_id"
                    )),
                    runner.admission.allocation_projection(
                        runner.campaign_id, runner.generation_id, plan.proposals[0].grid_id
                    ),
                )

        fenced = durable_state()
        reopened = CampaignRunner(
            runner._path, campaign_id=runner.campaign_id,
            generation_id=runner.generation_id, clock=lambda: at,
            placement_guard=app.placement_guard,
        )
        authority = reopened._dispatch_authority(plan.preview_set, authorization, routes)
        with pytest.raises(DispatchAlreadyAttempted):
            authority.dispatch(command_id, dispatched_at=at)
        assert reopened.dispatch_journal.fact(command_id) == fact
        assert durable_state() == fenced
        assert all(route.adapter.dispatch_count == 0 for route in routes)
        raise Checked

    monkeypatch.setattr(CampaignRunner, "dispatch_initial_orders", dispatch_with_fault)
    with pytest.raises(Checked):
        recorded_campaign(tmp_path, False, False, None)
