import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from gridlab.canonical.configuration import Spacing
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime import testnet_campaign_application as app
from gridlab.runtime.testnet_campaign_control import CampaignBlocked
from gridlab.runtime.testnet_profiles import TestnetAccountManifest, TestnetGridProfile
from gridlab.runtime.testnet_shared_admission import TestnetCampaignLimits
from test_ticket168_testnet_shared_admission import _open_store


def quote(value):
    return ExactDecimal.parse(value, kind="quote_quantity")


def manifest():
    grids = tuple(
        TestnetGridProfile(
            grid_id=s, symbol=s, allocation_id="allocation-" + s,
            allocated_quote=quote("250"), principal_quote=quote("20"),
            fee_reserve_quote=quote("5"), local_max_open_buy_notional=quote("100"),
            level_count_including_bounds=3, spacing=Spacing.GEOMETRIC, candle_interval="1m",
        )
        for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT")
    )
    return TestnetAccountManifest("test", "USDT", quote("3000"), quote("1750"), quote("250"), grids)


def test_five_grid_authorization_is_bounded():
    m = manifest()
    app._validated_stage("stage-b-followon", m, 21600)
    alternative = tuple(
        replace(grid, symbol="BNBUSDT") if grid.symbol == "ADAUSDT" else grid
        for grid in m.grids
    )
    app._validated_stage("stage-b-followon", replace(m, grids=alternative), 21600)
    replacement = replace(m, grids=alternative)
    original_limits = TestnetCampaignLimits("testnet-five-grid-limits/v1")
    replacement_limits = TestnetCampaignLimits("testnet-five-grid-limits/v2")
    assert original_limits.manifest_refusal(m) is None
    assert original_limits.manifest_refusal(replacement) == "campaign_five_grid_allocation_mismatch"
    assert replacement_limits.manifest_refusal(replacement) is None
    assert replacement_limits.manifest_refusal(m) == "campaign_five_grid_allocation_mismatch"
    with pytest.raises(CampaignBlocked):
        app._validated_stage("stage-b-followon", m, 21599)
    with pytest.raises(CampaignBlocked):
        app._validated_stage("stage-b-followon", replace(m, max_open_buy_notional=quote("501")), 21600)
    with pytest.raises(CampaignBlocked):
        app._validated_stage("stage-b-followon", replace(m, grids=m.grids[:-1],
            unallocated_quote=quote("2000")), 21600)
    changed = replace(m.grids[0], allocated_quote=quote("249"))
    with pytest.raises(CampaignBlocked):
        app._validated_stage("stage-b-followon", replace(m, grids=(changed, *m.grids[1:]),
            total_quote=quote("2999")), 21600)


@pytest.mark.parametrize("problem", [None, "changed_cursor", "incomplete", "open", "balance", "owner"])
def test_replacement_checks_original_symbol_history(tmp_path, monkeypatch, problem):
    custody = {"balances": {"USDT": "100"}, "cursors": {"ADAUSDT": 7, "BTCUSDT": 12}}
    receipt = SimpleNamespace(body={"balances": [
        {"asset": "USDT", "free": "99" if problem == "balance" else "100", "locked": "0"}
    ]})
    item = SimpleNamespace(
        symbol="ADAUSDT",
        executions=[SimpleNamespace(trade_id=8 if problem == "changed_cursor" else 7)],
        open_orders=[{}] if problem == "open" else [],
    )
    overlap = SimpleNamespace(complete=problem != "incomplete", symbols=[item], account_evidence=receipt)
    monkeypatch.setattr(app, "collect_rest_campaign_overlap", lambda *args, **kwargs: overlap)
    monkeypatch.setattr(app, "_account_owner", lambda _: "other" if problem == "owner" else "owner")
    io = SimpleNamespace(rest=SimpleNamespace(open_orders=lambda: SimpleNamespace(body=[])))
    args = (io, manifest(), "generation", "owner", custody, {"BTCUSDT": 12, "BNBUSDT": None})
    if problem is None:
        assert app._verify_predecessor_cursors(*args) is None
    else:
        with pytest.raises((CampaignBlocked, ValueError)):
            app._verify_predecessor_cursors(*args)


def test_handoff_preserves_old_and_new_symbol_opening_cursors(tmp_path):
    from gridlab.runtime.testnet_followon_custody import _opening_cursors

    opening = {"campaign_id": "run", "opening_trade_cursors": {"BTCUSDT": 12, "BNBUSDT": None}}
    (tmp_path / "opening.json").write_text(json.dumps(opening), encoding="utf-8")
    custody = {"cursors": {"BTCUSDT": 12, "ADAUSDT": 7}}
    assert _opening_cursors(tmp_path, {"campaign_id": "run"}, custody) == {
        "BTCUSDT": 12, "ADAUSDT": 7, "BNBUSDT": None,
    }
    opening["opening_trade_cursors"]["BTCUSDT"] = 13
    (tmp_path / "opening.json").write_text(json.dumps(opening), encoding="utf-8")
    with pytest.raises(CampaignBlocked, match="opening cursor differs"):
        _opening_cursors(tmp_path, {"campaign_id": "run"}, custody)


def test_collapsed_successor_bounds_hold_adaptation_without_hiding_other_errors(monkeypatch):
    from gridlab.runtime import testnet_auto_epoch

    at = SimpleNamespace(identity_payload=lambda: "time")

    def collapse(*args, **kwargs):
        raise ValueError("immutable policy limits collapse the derived bounds")

    monkeypatch.setattr(testnet_auto_epoch, "successor_fits", collapse)
    refusal = {}
    assert not testnet_auto_epoch._safe_successor_fits(None, None, None, at, refusal=refusal)
    assert refusal["gate_reason"] == "immutable_policy_limits_collapse_derived_bounds"

    def unrelated(*args, **kwargs):
        raise ValueError("different failure")

    monkeypatch.setattr(testnet_auto_epoch, "successor_fits", unrelated)
    with pytest.raises(ValueError, match="different failure"):
        testnet_auto_epoch._safe_successor_fits(None, None, None, at, refusal={})


def test_successor_rejects_missing_or_active_marker(tmp_path, monkeypatch):
    marker = tmp_path / "authority.json"
    with pytest.raises(CampaignBlocked):
        app._five_grid_predecessor(marker, "owner")
    marker.write_text(json.dumps({"stage": "t07final", "active": True}), encoding="utf-8")
    with pytest.raises(CampaignBlocked):
        app._five_grid_predecessor(marker, "owner")


def test_successor_rejects_unqualified_evidence(tmp_path, monkeypatch):
    marker = tmp_path / "authority.json"
    marker.write_text(json.dumps(dict(stage="t07final", active=False, qualified=True,
        readiness_passed=True, duration_seconds=app._STAGES["t07final"][1],
        campaign_id="prior", evidence_directory=str(tmp_path.resolve()))), encoding="utf-8")
    monkeypatch.setattr(app.private_policy, "review", lambda *args: ["invalid"])
    with pytest.raises(CampaignBlocked):
        app._five_grid_predecessor(marker, "owner")


def test_unfilled_deadline_successor_requires_complete_unchanged_custody(tmp_path):
    custody = {"order_authority": False, "inherited": {"outside_new_grids": True},
               "balances": {"BTC": "0.001", "USDT": "100"}}
    marker = {"stage": "stage-b-followon", "active": False, "qualified": False,
              "campaign_id": "prior", "evidence_directory": str(tmp_path),
              "readiness_passed": False, "duration_seconds": 21600,
              "retained_custody": custody}
    status = {"campaign_id": "prior", "state": "STOPPED", "reason": "deadline",
              "readiness_passed": False, "terminal_report_manifest": "manifest",
              "reconciled": True, "order_authority": False, "retained_custody": custody}
    ledger = {"campaign_id": "prior", "source_coverage_complete": True,
              "account_stop_state": {"status": "STOPPED"}, "executions": [],
              "observed_account_balances": custody["balances"],
              "grids": [{"orders": [{"state": "CANCELLED"}]}]}
    for name, value in (("authority.json", marker), ("status.json", status),
                        ("financial-terminal.json", ledger), ("retained-custody.json", custody),
                        ("opening.json", {"account_owner": "owner"})):
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    assert app._five_grid_predecessor(tmp_path / "authority.json", "owner") == custody
    ledger["observed_account_balances"]["BTC"] = "0"
    (tmp_path / "financial-terminal.json").write_text(json.dumps(ledger), encoding="utf-8")
    with pytest.raises(CampaignBlocked):
        app._five_grid_predecessor(tmp_path / "authority.json", "owner")


@pytest.mark.parametrize(
    "reason,module,function",
    [
        ("TestnetReadDeadlineExceeded", "gridlab.runtime.testnet_transport", "request_safe_get"),
        ("ValueError", "gridlab.runtime.testnet_campaign_strategy", "build_campaign_decision_safety"),
    ],
)
def test_stopped_handoff_requires_verified_internal_sell(tmp_path, monkeypatch, reason, module, function):
    from gridlab.runtime import testnet_followon_custody

    custody = {"order_authority": False, "inherited": {"outside_new_grids": True}}
    marker = {"stage": "stage-b-followon", "active": False, "qualified": False,
              "campaign_id": "prior", "evidence_directory": str(tmp_path),
              "readiness_passed": False, "duration_seconds": 21600,
              "retained_custody": custody}
    status = {"campaign_id": "prior", "state": "STOPPED",
              "reason": reason,
              "failure_site": {"module": module, "function": function},
              "readiness_passed": False, "terminal_report_manifest": "manifest",
              "reconciled": True, "order_authority": False, "retained_custody": custody}
    order = {"state": "ACTIVE", "side": "SELL", "execution_state": "INTERNAL_OBLIGATION",
             "command_id": None, "client_order_id": None, "venue_order_id": None,
             "dispatch_state": None}
    ledger = {"campaign_id": "prior", "source_coverage_complete": True,
              "account_stop_state": {"status": "STOPPED"}, "executions": [{}],
              "grids": [{"symbol": "BTCUSDT", "orders": [order]}]}
    for name, value in (("authority.json", marker), ("status.json", status),
                        ("financial-terminal.json", ledger), ("retained-custody.json", custody),
                        ("opening.json", {"account_owner": "owner"})):
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    calls = []

    def verify(*args, **kwargs):
        calls.append(kwargs)
        return custody

    monkeypatch.setattr(testnet_followon_custody, "retain_stopped_campaign", verify)
    assert app._five_grid_predecessor(tmp_path / "authority.json", "owner") == custody
    assert calls == [{"allow_internal_btc_sell": True}]
    order["client_order_id"] = "bound"
    (tmp_path / "financial-terminal.json").write_text(json.dumps(ledger), encoding="utf-8")
    with pytest.raises(CampaignBlocked):
        app._five_grid_predecessor(tmp_path / "authority.json", "owner")


def test_stopped_predecessor_carries_custody_and_trade_cursors_without_order_authority(
    tmp_path, monkeypatch
):
    retained = {"outside_new_grids": True, "order_authority": False}
    marker = tmp_path / "authority.json"
    marker.write_text(json.dumps({
        "stage": "t07final",
        "active": False,
        "qualified": True,
        "readiness_passed": True,
        "duration_seconds": app._STAGES["t07final"][1],
        "campaign_id": "prior",
        "evidence_directory": str(tmp_path),
        "retained_custody": retained,
    }), encoding="utf-8")
    (tmp_path / "opening.json").write_text(json.dumps({
        "stage": "t07final",
        "account_owner": "fixture",
        "campaign_id": "prior",
        "generation_id": "generation",
        "opening_trade_cursors": {"BTCUSDT": 11},
    }), encoding="utf-8")
    (tmp_path / "retained-custody.json").write_text(json.dumps(retained), encoding="utf-8")
    status = {
        "campaign_id": "prior",
        "generation_id": "generation",
        "state": "STOPPED",
        "reconciled": True,
        "order_authority": False,
        "retained_custody": retained,
    }
    (tmp_path / "status.json").write_text(json.dumps(status), encoding="utf-8")
    ledger = {
        "campaign_id": "prior",
        "generation_id": "generation",
        "source_checkpoint_id": "checkpoint",
        "source_coverage_complete": True,
        "account_stop_state": {"status": "STOPPED"},
        "observed_account_balances": {"USDT": "100"},
        "executions": [{"symbol": "BTCUSDT", "trade_id": "12"}],
        "grids": [{
            "grid_id": "old",
            "symbol": "BTCUSDT",
            "allocation_id": "old-allocation",
            "projection_fingerprint": "old-projection",
            "inventory_lots": [],
        }],
    }
    ledger_path = tmp_path / "financial-terminal.json"
    ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
    monkeypatch.setattr(app.private_policy, "review", lambda *_: [])

    proof = app._five_grid_predecessor(marker, "fixture")
    assert proof["order_authority"] is False
    assert proof["inherited"] == retained
    assert proof["cursors"] == {"BTCUSDT": 12}
    assert proof["terminal_grids"] == ledger["grids"]
    ledger["unsettled_native_deltas"] = {"BTC": "0.001"}
    ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
    with pytest.raises(CampaignBlocked, match="custody is inconsistent"):
        app._five_grid_predecessor(marker, "fixture")


def test_campaign_cli_status_and_start_use_current_control_evidence(tmp_path, capsys):
    status = {"campaign_id": "fixture", "generation_id": "generation", "state": "ACTIVE",
              "order_authority": False}
    (tmp_path / "status.json").write_text(json.dumps(status), encoding="utf-8")
    display = status | {"order_authority": True, "display_tick": 1}
    (tmp_path / "active-display.json").write_text(json.dumps(display), encoding="utf-8")
    assert app.main(["status", "--directory", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == display | {"order_authority": False}

    (tmp_path / "preview.json").write_text(
        json.dumps({"preview_set_digest": "reviewed-preview"}), encoding="utf-8"
    )
    start = ["start", "--directory", str(tmp_path), "--operator", " fixture "]
    with pytest.raises(SystemExit) as refusal:
        app.main([*start, "--preview-digest", "stale-preview"])
    assert refusal.value.code == 2
    assert not (tmp_path / "start.json").exists()
    assert app.main([*start, "--preview-digest", "reviewed-preview"]) == 0
    assert json.loads((tmp_path / "start.json").read_text(encoding="utf-8")) == {
        "preview_set_digest": "reviewed-preview",
        "operator_id": "fixture",
    }


def test_campaign_cli_stop_persists_only_the_requested_scope(tmp_path):
    stop = ["stop", "--directory", str(tmp_path)]
    with pytest.raises(SystemExit) as missing:
        app.main(stop)
    assert missing.value.code == 2
    _, store = _open_store(tmp_path / "campaign.sqlite3", manifest())

    assert app.main([*stop, "--grid", "BTCUSDT"]) == 0
    assert store.stopped_grids(("BTCUSDT", "ETHUSDT")) == {"BTCUSDT"}
    assert app.main(stop) == 0
    assert store.stopped_grids(("BTCUSDT", "ETHUSDT")) == {"BTCUSDT", "ETHUSDT"}


def test_campaign_cli_rejects_bad_credentials_file_and_revision_before_loading(tmp_path, monkeypatch):
    def credentials_must_not_load(*_, **__):
        pytest.fail("invalid CLI inputs reached credentials")

    monkeypatch.setattr(app, "EnvironmentTestnetCredentialProvider", credentials_must_not_load)
    with pytest.raises(SystemExit) as filename:
        app.main([
            "reconcile", "--directory", str(tmp_path),
            "--credential-file", str(tmp_path / "unapproved.env"),
        ])
    assert filename.value.code == 2
    with pytest.raises(SystemExit) as revision:
        app.main([
            "run", "--directory", str(tmp_path), "--stage", "stage-b-followon",
            "--manifest", str(tmp_path / "manifest.json"), "--source-revision", "short",
        ])
    assert revision.value.code == 2


@pytest.mark.parametrize("clock_refused", [False, True])
def test_campaign_cli_closes_offline_adapter_when_campaign_returns(
    tmp_path, monkeypatch, capsys, clock_refused
):
    from gridlab.runtime import testnet_campaign_venue

    profile = manifest()
    monkeypatch.setattr(app, "load_testnet_account_manifest", lambda *_args, **_kwargs: profile)
    monkeypatch.setattr(
        app, "EnvironmentTestnetCredentialProvider",
        lambda _: SimpleNamespace(load=lambda: SimpleNamespace(
            api_key="fixture-key", api_secret="fixture-secret", credential_version="fixture",
        )),
    )
    closed = []
    adapter = SimpleNamespace(close=lambda: closed.append(True))
    monkeypatch.setattr(testnet_campaign_venue, "compose_testnet_campaign_io", lambda **_: adapter)

    def offline_run(**options):
        assert options["manifest"] is profile
        assert options["io"] is adapter
        assert options["seconds"] == 21600
        if clock_refused:
            raise app.TestnetApiError(SimpleNamespace(
                json_body={"code": -1021}, status_code=400, retry_after_seconds=None,
            ))
        return True

    monkeypatch.setattr(app, "run_campaign", offline_run)
    exit_code = app.main([
        "run", "--directory", str(tmp_path), "--stage", "stage-b-followon",
        "--manifest", str(tmp_path / "manifest.json"), "--source-revision", "a" * 40,
    ])
    assert closed == [True]
    assert exit_code == int(clock_refused)
    output = capsys.readouterr().out
    if clock_refused:
        assert "Check system clock synchronization" in output
    else:
        assert output == ""
    assert "fixture-secret" not in output


def test_five_grid_zero_fill_retry_requires_unchanged_custody(tmp_path):
    custody = {
        "order_authority": False,
        "inherited": {"outside_new_grids": True},
        "balances": {"USDT": "100"},
    }
    marker = tmp_path / "authority.json"
    marker_payload = {
        "stage": "stage-b-followon",
        "active": False,
        "qualified": False,
        "campaign_id": "halted",
        "evidence_directory": str(tmp_path),
        "retained_custody": custody,
    }
    marker.write_text(json.dumps(marker_payload), encoding="utf-8")
    (tmp_path / "opening.json").write_text(
        json.dumps({"account_owner": "fixture"}), encoding="utf-8"
    )
    (tmp_path / "retained-custody.json").write_text(json.dumps(custody), encoding="utf-8")
    (tmp_path / "status.json").write_text(json.dumps({
        "state": "STOPPED",
        "campaign_id": "halted",
        "reason": "GridPlacementHeld",
        "reconciled": True,
        "order_authority": False,
        "retained_custody": custody,
    }), encoding="utf-8")
    terminal = {
        "campaign_id": "halted",
        "source_coverage_complete": True,
        "executions": [],
        "account_stop_state": {"status": "STOPPED"},
        "grids": [{"orders": [{"state": "CANCELLED"}]}],
        "observed_account_balances": {"USDT": "100.0"},
    }
    terminal_path = tmp_path / "financial-terminal.json"
    terminal_path.write_text(json.dumps(terminal), encoding="utf-8")
    assert app._five_grid_predecessor(marker, "fixture") == custody

    terminal["observed_account_balances"] = {"USDT": "99.99"}
    terminal_path.write_text(json.dumps(terminal), encoding="utf-8")
    with pytest.raises(CampaignBlocked, match="unchanged reconciled custody"):
        app._five_grid_predecessor(marker, "fixture")
    marker.write_text(json.dumps(marker_payload | {"active": True}), encoding="utf-8")
    with pytest.raises(CampaignBlocked, match="stopped predecessor"):
        app._five_grid_predecessor(marker, "fixture")


@pytest.mark.parametrize("account_state", ["flat", "initial_order", "incomplete", "changed"])
def test_five_grid_opening_requires_stable_unowned_account_history(monkeypatch, account_state):
    profile = manifest()
    open_orders = iter(
        [[{"id": 1}], []] if account_state == "initial_order" else
        [[], [{"id": 2}]] if account_state == "changed" else [[], []]
    )
    rest = SimpleNamespace(open_orders=lambda: SimpleNamespace(body=next(open_orders)))
    rows = [
        SimpleNamespace(
            symbol=grid.symbol,
            open_orders=(),
            executions=(SimpleNamespace(trade_id=42),) if grid.symbol == "BTCUSDT" else (),
        )
        for grid in profile.grids
    ]
    account_evidence = object()

    def collect(actual_rest, *, symbol_cursors, account_scope_id, generation_id):
        assert actual_rest is rest
        assert symbol_cursors == {grid.symbol: None for grid in profile.grids}
        assert account_scope_id == app.testnet_account_scope_id(profile)
        assert generation_id == "fixture-generation"
        return SimpleNamespace(
            complete=account_state != "incomplete",
            symbols=rows,
            account_evidence=account_evidence,
        )

    monkeypatch.setattr(app, "collect_rest_campaign_overlap", collect)
    if account_state == "flat":
        snapshot, cursors = app._observe_opening(SimpleNamespace(rest=rest), profile, "fixture-generation")
        assert snapshot is account_evidence
        assert cursors == {
            grid.symbol: 42 if grid.symbol == "BTCUSDT" else None for grid in profile.grids
        }
    else:
        reason = {
            "initial_order": "pre-existing open orders",
            "incomplete": "complete unowned boundary",
            "changed": "account changed",
        }[account_state]
        with pytest.raises(CampaignBlocked, match=reason):
            app._observe_opening(SimpleNamespace(rest=rest), profile, "fixture-generation")


def test_five_grid_limits_are_explicit_and_preserve_order_caps():
    m = manifest()
    limits = TestnetCampaignLimits("testnet-five-grid-limits/v1")
    assert TestnetCampaignLimits().manifest_refusal(m) is not None
    assert limits.manifest_refusal(m) is None
    assert limits.to_payload()["max_order_notional"] == "25"
    assert limits.manifest_refusal(replace(m, grids=m.grids[:-1],
        unallocated_quote=quote("2000"))) == "campaign_five_grid_allocation_mismatch"
    with pytest.raises(ValueError):
        TestnetCampaignLimits("unknown")


def test_dispatch_drains_market_before_freshness_check(monkeypatch):
    from types import SimpleNamespace

    calls = []
    now = object()
    runtime = app.CampaignApplication.__new__(app.CampaignApplication)
    runtime.status = {}
    runtime.monitor = None
    runtime.io = SimpleNamespace(clock=lambda: now)
    runtime.poll_market = lambda: calls.append("poll")
    runtime.shared_ready = lambda at: at is now
    runtime.last_account = object()
    runtime.authorized_fee_policy = "fees"
    runtime.private_geometry = False
    monkeypatch.setattr(app, "_verified_fee_policy", lambda *a, **k: "fees")

    def market(grid, at):
        assert calls == ["poll"] and at is now
        return SimpleNamespace(candles=None, best_bid_offer=None, refusal_reason="stale")

    runtime.active_market = market
    with pytest.raises(app.GridPlacementHeld):
        runtime.placement_guard("grid", object(), object())


def test_five_grid_holds_adaptation_with_paired_inventory():
    from types import SimpleNamespace
    from gridlab.runtime.testnet_auto_epoch import _hold_five_grid_inventory

    projection = SimpleNamespace(lots=[SimpleNamespace(inventory_quantity=1, retained_quantity=0)])
    followon = SimpleNamespace(private_identity=("stage-b-followon",))
    other = SimpleNamespace(private_identity=("t07final",))
    assert _hold_five_grid_inventory(followon, projection)
    assert not _hold_five_grid_inventory(other, projection)
    projection.lots[0].inventory_quantity = 0
    assert not _hold_five_grid_inventory(followon, projection)


def test_starting_dispatch_refreshes_aged_account(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from gridlab.canonical.events import DomainTime

    now = DomainTime(datetime.now(timezone.utc))
    runtime = app.CampaignApplication.__new__(app.CampaignApplication)
    runtime.status = {"state": "STARTING"}
    runtime.monitor = None
    runtime.io = SimpleNamespace(clock=lambda: now)
    runtime.last_account = SimpleNamespace(
        received_at=DomainTime(now.value - timedelta(seconds=3))
    )
    runtime.private_geometry = False
    runtime.authorized_fee_policy = "fees"
    calls = []
    runtime.poll_market = lambda: calls.append("poll")
    runtime.refresh_account = lambda: calls.append("refresh")
    runtime.shared_ready = lambda at: calls == ["poll", "refresh", "poll"]
    monkeypatch.setattr(app, "_verified_fee_policy", lambda *a, **k: "fees")
    runtime.active_market = lambda *a: SimpleNamespace(
        candles=None, best_bid_offer=None, refusal_reason="stale"
    )
    with pytest.raises(app.GridPlacementHeld):
        runtime.placement_guard("grid", object(), now)


def test_successor_hold_never_masks_financial_or_latched_hazards():
    from types import SimpleNamespace
    from gridlab.runtime.testnet_epoch_facts import _transient_successor_refusal

    state = object()
    epoch = SimpleNamespace(decision=SimpleNamespace(state=state))
    safety = SimpleNamespace(reason_codes=("strategy_input_missing_or_stale",),
                             global_stop_latched=False)
    result = SimpleNamespace(safety=safety, adaptation=SimpleNamespace(
        state=state, permits_exposure_increasing_buy=False))
    assert _transient_successor_refusal(result, epoch)
    safety.reason_codes += ("ledger_inconsistent",)
    assert not _transient_successor_refusal(result, epoch)
    safety.reason_codes = ("strategy_input_missing_or_stale",)
    safety.global_stop_latched = True
    assert not _transient_successor_refusal(result, epoch)


def test_rejected_sell_requires_unbound_definitive_dispatch():
    import sqlite3
    from decimal import Decimal
    from types import SimpleNamespace
    from gridlab.runtime.testnet_followon_custody import _proven_rejected_sell

    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE testnet_admission_order_owners
        (grid_id, managed_order_id, command_id, campaign_id, venue_order_id);
        CREATE TABLE testnet_campaign_dispatch_facts
        (command_id, campaign_id, state, venue_order_id, reason, completed_at);
        INSERT INTO testnet_admission_order_owners VALUES ('g','o','c','run',NULL);
        INSERT INTO testnet_campaign_dispatch_facts
        VALUES ('c','run','REJECTED',NULL,'order_would_take_or_rejected','time');
    """)
    order = SimpleNamespace(side="SELL", order_id="o", cumulative_base_quantity=Decimal(0),
                            cumulative_net_base_quantity=Decimal(0))
    assert _proven_rejected_sell(db, "g", order)
    db.execute("UPDATE testnet_campaign_dispatch_facts SET state='UNKNOWN'")
    assert not _proven_rejected_sell(db, "g", order)
    db.execute("UPDATE testnet_campaign_dispatch_facts SET state='REJECTED', venue_order_id='123'")
    assert not _proven_rejected_sell(db, "g", order)
    db.execute("UPDATE testnet_campaign_dispatch_facts SET venue_order_id=NULL")
    order.cumulative_base_quantity = Decimal("0.1")
    assert not _proven_rejected_sell(db, "g", order)
    db.close()


@pytest.mark.parametrize("journal_state", ["clean", "outbox", "owner", "orphan_dispatch", "exit"])
@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_internal_btc_obligation_requires_absence_of_any_dispatch_path(journal_state, side):
    import sqlite3
    from contextlib import closing

    from gridlab.runtime.testnet_followon_custody import _proven_undispatched

    order = SimpleNamespace(
        side=side,
        order_id="paired-sell",
        state=SimpleNamespace(value="ACTIVE"),
        cumulative_base_quantity=0,
        cumulative_net_base_quantity=0,
    )
    row = {
        "managed_order_id": order.order_id,
        "execution_state": "INTERNAL_OBLIGATION",
        "reservations": [],
        "command_id": None,
        "client_order_id": None,
        "venue_order_id": None,
        "dispatch_state": None,
    }
    grid = {"symbol": "BTCUSDT", "orders": [row]}
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE testnet_admission_order_owners
            (command_id, campaign_id, generation_id, grid_id, symbol, managed_order_id);
            CREATE TABLE testnet_admission_outbox (command_id, command_json);
            CREATE TABLE testnet_campaign_dispatch_facts
            (command_id, campaign_id, account_generation_id, grid_id, symbol, state);
        """)
        statements = {
            "outbox": """INSERT INTO testnet_admission_outbox
                VALUES ('sell','{"managed_order_id":"paired-sell"}')""",
            "owner": """INSERT INTO testnet_admission_order_owners
                VALUES ('sell','run','generation','btc','BTCUSDT','paired-sell')""",
            "orphan_dispatch": """INSERT INTO testnet_campaign_dispatch_facts
                VALUES ('sell','run','generation','btc','BTCUSDT','ACKNOWLEDGED')""",
            "exit": """CREATE TABLE testnet_exit_transmissions (source);
                INSERT INTO testnet_exit_transmissions VALUES ('old-lot');""",
        }
        if journal_state != "clean":
            db.executescript(statements[journal_state])
        assert _proven_undispatched(db, grid, order, side) is (journal_state == "clean")
        row["client_order_id"] = "bound-client-order"
        assert not _proven_undispatched(db, grid, order, side)
